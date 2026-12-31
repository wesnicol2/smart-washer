"""Persistent, manually started telemetry sessions and best-effort cycle interpretation."""

from __future__ import annotations

import json
import logging
import math
import re
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from smart_washer.household import HouseholdWasher
from smart_washer.providers import Provider, ProviderError, now, redact, snapshot

LOG = logging.getLogger(__name__)
DISK_RESERVE = 100 * 1024 * 1024
SESSION_DURATION = timedelta(hours=24)
RUNNING = {"active", "paused"}
NOT_RUNNING = {"idle", "standby", "delayed", "endofcycle"}
FAILED = {"fault", "error", "aborted", "canceled", "cancelled"}
_UNSET = object()
_FULLNESS = ("quarter", "half", "threequarters", "full")
_ODOR = ("none", "slight", "moderate", "strong")


class RecordingError(Exception):
    pass


class RecordingNotFound(RecordingError):
    pass


class RecordingConflict(RecordingError):
    pass


def parsed_time(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(UTC) if stamp.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def enum(value, prefix):
    if isinstance(value, str) and value.startswith(prefix):
        return value.removeprefix(prefix)
    return None


def machine_state(value):
    """Interpret only the exact observed washer service; never discard raw data."""
    raw = value.get("raw", {})
    if not isinstance(raw, dict) or str(raw.get("presence", "")).upper() != "ONLINE":
        return None
    services = raw.get("services")
    if not isinstance(services, list):
        return None
    candidates = [
        svc
        for svc in services
        if isinstance(svc, dict)
        and svc.get("serviceType") == "cloud.smarthq.service.laundry.state.v1"
        and svc.get("domainType") == "cloud.smarthq.domain.laundry"
        and svc.get("serviceDeviceType") == "cloud.smarthq.device.washer"
    ]
    if len(candidates) != 1:
        return None
    svc = candidates[0]
    state = svc.get("state")
    if not isinstance(state, dict):
        return None
    cycle = enum(state.get("cycle"), "cloud.smarthq.type.laundry.cycle.")
    status = enum(state.get("runStatus"), "cloud.smarthq.type.runstatus.")
    stamp = parsed_time(svc.get("lastStateTime"))
    received = parsed_time(value.get("receivedAt"))
    if (
        status not in RUNNING | NOT_RUNNING | FAILED
        or (status in RUNNING and (not cycle or cycle == "invalid"))
        or stamp is None
        or received is None
        or (stamp - received).total_seconds() > 30
    ):
        return None
    return cycle or "invalid", status, stamp, received


_SUMMARY = """
    SELECT sessions.*,
    (SELECT count(*) FROM samples WHERE session_id=sessions.id AND kind!='error') AS sample_count,
    (SELECT count(*) FROM samples WHERE session_id=sessions.id AND kind='error') AS error_count,
    (SELECT received_at FROM samples WHERE session_id=sessions.id AND kind!='error'
      ORDER BY id DESC LIMIT 1) AS last_successful_at
    FROM sessions
"""


class Recorder:
    def __init__(
        self, directory: Path, provider: Provider, household: HouseholdWasher, interval: int = 20
    ):
        self.path = directory / "recordings.sqlite3"
        self.provider = provider
        self.household = household
        self.interval = max(5, interval)
        self.lock = threading.RLock()
        self._poll_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.thread: threading.Thread | None = None
        self._auth_generation = 0
        self._failures = 0
        self._storage_problem = None
        self._exports: dict[str, int] = {}

        # All schema changes are additive; do not reinterpret legacy/automatic history.
        with self.db(write=True) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, device_id TEXT NOT NULL, source TEXT NOT NULL,
                    started_at TEXT NOT NULL, ended_at TEXT, status TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                    received_at TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(sessions)")}
            for name, definition in (
                ("origin", "TEXT NOT NULL DEFAULT 'legacy'"),
                ("cycle", "TEXT"),
                ("start_known", "INTEGER"),
                ("reason", "TEXT"),
                ("name", "TEXT"),
                ("products_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("load_grams", "TEXT"),
                ("load_fullness", "TEXT"),
                ("prewash_odor", "TEXT"),
                ("postwash_odor", "TEXT"),
                ("notes", "TEXT NOT NULL DEFAULT ''"),
                ("revision", "INTEGER NOT NULL DEFAULT 0"),
                ("expires_at", "TEXT"),
                ("last_checked_at", "TEXT"),
                ("health_state", "TEXT"),
                ("health_message", "TEXT"),
                ("classified_sample_id", "INTEGER NOT NULL DEFAULT 0"),
                ("last_state_sample_id", "INTEGER"),
                ("continuity_lost", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE sessions ADD COLUMN {name} {definition}")
            db.execute("CREATE INDEX IF NOT EXISTS samples_session ON samples(session_id)")
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_manual_session
                ON sessions (origin) WHERE origin='manual' AND status='recording'
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS cycle_segments (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, cycle TEXT NOT NULL,
                    start_known INTEGER NOT NULL, status TEXT NOT NULL,
                    started_at TEXT NOT NULL, ended_at TEXT, reason TEXT,
                    first_sample_id INTEGER NOT NULL, last_sample_id INTEGER NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS segments_session
                ON cycle_segments(session_id,first_sample_id)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS session_notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                    created_at TEXT NOT NULL, text TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS notes_session ON session_notes(session_id)")
            db.execute("""
                UPDATE sessions SET status='interrupted',
                ended_at=COALESCE((SELECT max(received_at) FROM samples WHERE session_id=sessions.id),
                                  started_at),
                reason='Previous recorder replaced by manual session recording'
                WHERE status='recording' AND origin!='manual'
            """)
            active = self._active_row(db)

        self.path.chmod(0o600)
        if active:
            # If a prior process saved raw data but stopped before classification, replay it.
            try:
                self._classify_pending(active["id"])
            except (RecordingError, sqlite3.Error, OSError):
                LOG.warning("Could not resume cycle interpretation yet.")
            try:
                with self.db(write=True) as db:
                    row = self._active_row(db)
                    if row:
                        ts = min(parsed_time(now()), parsed_time(row["expires_at"])).isoformat()
                        self._gap(
                            db,
                            row["id"],
                            "Recording service restarted; observations may be missing.",
                            ts,
                        )
                        self._health(
                            db, row["id"], "waiting", "Recording restored; awaiting capture."
                        )
            except (RecordingError, sqlite3.Error, OSError):
                self._storage_problem = active["id"]
            with self.db(write=True) as db:
                self._expire(db)

    @contextmanager
    def db(self, *, write=False, consistent=False):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        try:
            with connection:
                if write:
                    connection.execute("BEGIN IMMEDIATE")
                elif consistent:
                    connection.execute("BEGIN")
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _active_row(db):
        return db.execute(
            "SELECT * FROM sessions WHERE origin='manual' AND status='recording'"
        ).fetchone()

    def _row(self, db, session_id):
        row = db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            raise RecordingNotFound("Recording not found.")
        return row

    def _summary(self, db, row):
        result = dict(row)
        result["products"] = json.loads(result.pop("products_json"))
        result["product_ratios"] = self._product_ratios(result["products"], result["load_grams"])
        for key in ("classified_sample_id", "last_state_sample_id", "continuity_lost"):
            result.pop(key)
        result["timestampedNotes"] = [
            dict(note)
            for note in db.execute(
                "SELECT created_at,text FROM session_notes WHERE session_id=? ORDER BY id",
                (row["id"],),
            )
        ]
        if self._storage_problem == row["id"] and row["status"] == "recording":
            result["health_state"] = "storage_unavailable"
            result["health_message"] = (
                "History storage unavailable; recording paused until space recovers."
            )
        return result

    def _summary_row(self, db, session_id):
        row = db.execute(_SUMMARY + " WHERE sessions.id=?", (session_id,)).fetchone()
        if row is None:
            raise RecordingNotFound("Recording not found.")
        return self._summary(db, row)

    @property
    def active(self):
        with self.lock, self.db(write=True) as db:
            self._expire(db)
            row = self._active_row(db)
            return row["id"] if row else None

    def status(self):
        with self.lock, self.db(write=True) as db:
            self._expire(db)
            row = self._active_row(db)
            if row is None:
                return {
                    "state": "idle",
                    "message": "Ready to record a laundry session.",
                    "lastCheckedAt": None,
                    "lastSuccessfulAt": None,
                    "activeRecordingId": None,
                    "runStatus": None,
                }
            summary = self._summary_row(db, row["id"])
            last = self._latest_sample(db, row["id"])
            observed = machine_state(last["payload"]) if last else None
            return {
                "state": summary["health_state"] or "waiting",
                "message": summary["health_message"] or "Awaiting first saved observation.",
                "lastCheckedAt": summary["last_checked_at"],
                "lastSuccessfulAt": summary["last_successful_at"],
                "activeRecordingId": row["id"],
                "runStatus": observed[1] if observed else None,
            }

    @staticmethod
    def _health(db, session_id, state, message):
        db.execute(
            "UPDATE sessions SET health_state=?,health_message=? WHERE id=?",
            (state, message, session_id),
        )

    def list(self):
        with self.lock, self.db(write=True) as db:
            self._expire(db)
        with self.db(consistent=True) as db:
            rows = db.execute(_SUMMARY + " ORDER BY started_at DESC, id DESC").fetchall()
            return [self._summary(db, row) for row in rows]

    @staticmethod
    def _sample(row):
        if row is None:
            return None
        return {**dict(row), "payload": json.loads(row["payload"])}

    def _latest_sample(self, db, session_id):
        return self._sample(
            db.execute(
                """SELECT id,received_at,kind,payload FROM samples
                   WHERE session_id=? AND kind!='error' ORDER BY id DESC LIMIT 1""",
                (session_id,),
            ).fetchone()
        )

    def _details(self, db, session_id):
        summary = self._summary_row(db, session_id)
        cycles = [
            dict(row)
            for row in db.execute(
                """SELECT id,cycle,start_known,status,started_at,ended_at,reason,
                          first_sample_id,last_sample_id
                   FROM cycle_segments WHERE session_id=? ORDER BY first_sample_id""",
                (session_id,),
            )
        ]
        return {
            **summary,
            "schemaVersion": 2,
            "captureMethod": "periodic snapshots (not event stream)",
            "cycles": cycles,
            "latestSample": self._latest_sample(db, session_id),
        }

    def details(self, session_id):
        with self.lock, self.db(write=True) as db:
            self._expire(db)
        with self.db(consistent=True) as db:
            return self._details(db, session_id)

    def _space(self, size=0):
        if shutil.disk_usage(self.path.parent).free < DISK_RESERVE + size * 2:
            raise RecordingConflict("Insufficient disk space; history capture paused.")

    def _insert(self, db, session_id, kind, payload, received=None):
        encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        self._space(len(encoded.encode()))
        cursor = db.execute(
            "INSERT INTO samples(session_id,received_at,kind,payload) VALUES (?,?,?,?)",
            (session_id, received or payload.get("receivedAt") or now(), kind, encoded),
        )
        return cursor.lastrowid

    def _gap(self, db, session_id, message, timestamp=None, **extra):
        # Coalesce an ongoing identical failure, but keep each distinct failure and recovery.
        last = db.execute(
            "SELECT kind,payload FROM samples WHERE session_id=? ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if last and last["kind"] == "error" and json.loads(last["payload"]).get("error") == message:
            return
        self._insert(db, session_id, "error", {"error": message, **extra}, timestamp)

    def begin(self):
        with self.lock, self.db(write=True) as db:
            self._expire(db)
            row = self._active_row(db)
            if row is not None:
                return self._summary_row(db, row["id"])
            selected = self.household.get()
            if not selected or not self.provider.status().get("connected"):
                raise RecordingConflict("Connect SmartHQ and select the household washer first.")
            self._space()
            session_id = uuid.uuid4().hex
            started = parsed_time(now())
            expires = started + SESSION_DURATION
            db.execute(
                """INSERT INTO sessions
                   (id,device_id,source,started_at,status,origin,name,expires_at,
                    health_state,health_message)
                   VALUES (?,?,?,?,'recording','manual','Laundry session',?,
                           'waiting','Recording started; awaiting first saved observation.')""",
                (
                    session_id,
                    selected["deviceId"],
                    self.provider.source,
                    started.isoformat(),
                    expires.isoformat(),
                ),
            )
            self._storage_problem = None
            self._failures = 0
            summary = self._summary_row(db, session_id)
        self.wake_event.set()
        return summary

    def _end(self, db, row, status, ended_at):
        session_id = row["id"]
        reason = "24-hour recording limit reached." if status == "timed_out" else None
        if self._storage_problem == session_id or row["health_state"] == "storage_unavailable":
            storage_reason = "Recording ended while telemetry storage was unavailable; observations may be missing."
            reason = f"{reason} {storage_reason}" if reason else storage_reason
        db.execute(
            """UPDATE sessions SET status=?,ended_at=?,reason=?,health_state='idle',
               health_message=? WHERE id=?""",
            (status, ended_at, reason, "Recording ended.", session_id),
        )
        db.execute(
            """UPDATE cycle_segments SET status='interrupted',
               ended_at=(SELECT received_at FROM samples WHERE id=cycle_segments.last_sample_id),
               reason=CASE WHEN reason IS NULL THEN 'Recording ended before cycle completion was observed'
                      ELSE reason || '; recording ended before completion was observed' END
               WHERE session_id=? AND status='recording'""",
            (session_id,),
        )
        if self._storage_problem == session_id:
            self._storage_problem = None

    def _expire(self, db):
        row = self._active_row(db)
        if row and parsed_time(now()) >= parsed_time(row["expires_at"]):
            self._end(db, row, "timed_out", row["expires_at"])
            self.wake_event.set()

    def finish(self, session_id):
        with self.lock, self.db(write=True) as db:
            self._expire(db)
            row = self._row(db, session_id)
            if row["origin"] != "manual":
                raise RecordingConflict("Only a manual session can be finished.")
            if row["status"] == "recording":
                self._end(db, row, "finished", now())
            result = self._summary_row(db, session_id)
        self.wake_event.set()
        return result

    @staticmethod
    def _product_ratios(products, load_grams):
        load = Decimal(load_grams) if load_grams is not None else None
        return [
            {
                "name": product["name"],
                "grams_per_1000g": (
                    str(
                        (Decimal(product["grams"]) * 1000 / load).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                    )
                    if load is not None and product["grams"] is not None
                    else None
                ),
            }
            for product in products
        ]

    @staticmethod
    def _load_weight(grams):
        if grams is None:
            return None
        try:
            if isinstance(grams, bool):
                raise ValueError
            value = Decimal(str(grams))
            if not value.is_finite() or not 0 < value < 1_000_000:
                raise ValueError
            # Enforce six whole and six fractional digits just as the API does.
            bounded = value.quantize(Decimal("0.000001"))
            if value != bounded:
                raise ValueError
            if value.as_tuple().exponent < -6:
                value = bounded
            return format(value, "f")
        except (InvalidOperation, ValueError) as exc:
            raise RecordingConflict(
                "Dry laundry weight must be a positive decimal in grams with up to six decimal places."
            ) from exc

    @staticmethod
    def _assessment(value, options, label):
        if value is not None and value not in options:
            raise RecordingConflict(f"Invalid {label} assessment.")
        return value

    @staticmethod
    def _metadata(name, products, notes):
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise RecordingConflict("Session name must contain between 1 and 120 characters.")
        if not isinstance(notes, str) or len(notes) > 10000:
            raise RecordingConflict("Session notes are too long.")
        if not isinstance(products, list) or len(products) > 100:
            raise RecordingConflict("A session can contain up to 100 products.")
        clean = []
        for product in products:
            if not isinstance(product, dict):
                raise RecordingConflict("Invalid product entry.")
            title, grams = product.get("name"), product.get("grams")
            if not isinstance(title, str) or not title.strip() or len(title) > 120:
                raise RecordingConflict("Each product needs a name.")
            if grams is not None:
                grams = str(grams)
                if not re.fullmatch(r"(?:[0-9]{1,16}(?:\.[0-9]{1,16})?|\.[0-9]{1,16})", grams):
                    raise RecordingConflict(
                        "Product quantity must be a nonnegative decimal in grams."
                    )
            clean.append({"name": title.strip(), "grams": grams})
        return name.strip(), json.dumps(clean, ensure_ascii=False, separators=(",", ":")), notes

    def update(
        self,
        session_id,
        name,
        products,
        notes,
        revision,
        *,
        load_grams=_UNSET,
        load_fullness=_UNSET,
        prewash_odor=_UNSET,
        postwash_odor=_UNSET,
    ):
        name, encoded, notes = self._metadata(name, products, notes)
        with self.lock, self.db(write=True) as db:
            self._expire(db)
            row = self._row(db, session_id)
            if row["origin"] != "manual":
                raise RecordingConflict("Only manual session details can be edited.")
            if row["revision"] != revision:
                raise RecordingConflict(
                    "Session details changed in another browser. Reload before saving."
                )
            load_grams = (
                row["load_grams"] if load_grams is _UNSET else self._load_weight(load_grams)
            )
            load_fullness = (
                row["load_fullness"]
                if load_fullness is _UNSET
                else self._assessment(load_fullness, _FULLNESS, "load fullness")
            )
            prewash_odor = (
                row["prewash_odor"]
                if prewash_odor is _UNSET
                else self._assessment(prewash_odor, _ODOR, "pre-wash odor")
            )
            postwash_odor = (
                row["postwash_odor"]
                if postwash_odor is _UNSET
                else self._assessment(postwash_odor, _ODOR, "post-wash odor")
            )
            self._space(
                sum(
                    len(value.encode())
                    for value in (
                        encoded,
                        notes,
                        load_grams,
                        load_fullness,
                        prewash_odor,
                        postwash_odor,
                    )
                    if value is not None
                )
            )
            db.execute(
                """UPDATE sessions SET name=?,products_json=?,notes=?,load_grams=?,load_fullness=?,
                     prewash_odor=?,postwash_odor=?,revision=revision+1
                   WHERE id=?""",
                (
                    name,
                    encoded,
                    notes,
                    load_grams,
                    load_fullness,
                    prewash_odor,
                    postwash_odor,
                    session_id,
                ),
            )
            return self._details(db, session_id)

    def add_note(self, session_id, text):
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise RecordingConflict("Observation must contain between 1 and 2000 characters.")
        with self.lock, self.db(write=True) as db:
            self._expire(db)
            row = self._row(db, session_id)
            if row["origin"] != "manual":
                raise RecordingConflict("Only manual sessions can contain observations.")
            self._space(len(text.encode()))
            db.execute(
                "INSERT INTO session_notes(session_id,created_at,text) VALUES (?,?,?)",
                (session_id, now(), text.strip()),
            )
            return self._details(db, session_id)

    def samples(self, session_id, after=0, limit=100, cycle_id=None):
        with self.db(consistent=True) as db:
            self._row(db, session_id)
            args = [session_id, max(0, int(after))]
            query = "SELECT id,received_at,kind,payload FROM samples WHERE session_id=? AND id>?"
            if cycle_id is not None:
                cycle = db.execute(
                    """SELECT first_sample_id,last_sample_id FROM cycle_segments
                       WHERE id=? AND session_id=?""",
                    (cycle_id, session_id),
                ).fetchone()
                if cycle is None:
                    raise RecordingNotFound("Cycle not found in this recording.")
                query += " AND id>=? AND id<=?"
                args.extend((cycle["first_sample_id"], cycle["last_sample_id"]))
            limit = max(1, min(200, int(limit)))
            rows = db.execute(query + " ORDER BY id LIMIT ?", (*args, limit + 1)).fetchall()
            items = [self._sample(row) for row in rows[:limit]]
            return {
                "samples": items,
                "nextCursor": items[-1]["id"] if items else max(0, int(after)),
                "hasMore": len(rows) > limit,
            }

    def iter_export(self, session_id):
        # Freeze metadata, counts and watermark in the same read transaction. Never hold an
        # SQLite connection, a WAL snapshot, or a recorder lock across yields to a slow client.
        # Samples are immutable and deletion is blocked until all exports of this session end.
        with self.lock:
            with self.db(write=True) as db:
                self._expire(db)
                details = self._details(db, session_id)
                watermark = db.execute(
                    "SELECT COALESCE(max(id),0) FROM samples WHERE session_id=?", (session_id,)
                ).fetchone()[0]
                exported_at = now()
            self._exports[session_id] = self._exports.get(session_id, 0) + 1
        try:
            details.update({"exportedAt": exported_at, "sampleWatermark": watermark})
            yield json.dumps(redact(details, export=True), ensure_ascii=False)[:-1] + ',"samples":['
            cursor = 0
            first = True
            while cursor < watermark:
                with self.db() as db:
                    batch = db.execute(
                        """SELECT id,received_at,kind,payload FROM samples
                           WHERE session_id=? AND id>? AND id<=? ORDER BY id LIMIT 8""",
                        (session_id, cursor, watermark),
                    ).fetchall()
                if not batch:
                    break
                for row in batch:
                    if not first:
                        yield ","
                    first = False
                    yield json.dumps(redact(self._sample(row), export=True), ensure_ascii=False)
                    cursor = row["id"]
            yield "]}"
        finally:
            with self.lock:
                count = self._exports[session_id] - 1
                if count:
                    self._exports[session_id] = count
                else:
                    del self._exports[session_id]

    def delete(self, session_id):
        with self.lock, self.db(write=True) as db:
            self._expire(db)
            row = self._row(db, session_id)
            if row["status"] == "recording":
                raise RecordingConflict("Cannot delete an active recording.")
            if self._exports.get(session_id):
                raise RecordingConflict("Wait for the recording export to finish.")
            db.execute("DELETE FROM sessions WHERE id=?", (session_id,))

    def authorization_changed(self):
        with self.lock:
            self._auth_generation += 1
            self._failures = 0
            try:
                with self.db(write=True) as db:
                    self._expire(db)
                    row = self._active_row(db)
                    if row:
                        self._gap(
                            db,
                            row["id"],
                            "SmartHQ authorization changed; observations may be missing.",
                        )
                        self._health(
                            db, row["id"], "waiting", "Authorization renewed; awaiting capture."
                        )
            except (RecordingError, sqlite3.Error, OSError):
                with suppress(sqlite3.Error):
                    self._storage_problem = self.active
        self.wake_event.set()

    @staticmethod
    def _active_segment(db, session_id):
        return db.execute(
            """SELECT * FROM cycle_segments WHERE session_id=? AND status='recording'
               ORDER BY first_sample_id DESC LIMIT 1""",
            (session_id,),
        ).fetchone()

    @staticmethod
    def _segment_uncertainty(db, segment):
        if segment:
            db.execute(
                """UPDATE cycle_segments SET reason=COALESCE(reason,
                   'Observation gap or ambiguous state; cycle boundaries may be incomplete')
                   WHERE id=?""",
                (segment["id"],),
            )

    @staticmethod
    def _segment_end(db, segment, status, ended_at, last_sample_id, reason=None):
        existing_reason = segment["reason"]
        if reason and existing_reason:
            reason = existing_reason + "; " + reason
        elif not reason:
            reason = existing_reason
        db.execute(
            """UPDATE cycle_segments SET status=?,ended_at=?,last_sample_id=?,reason=?
               WHERE id=?""",
            (status, ended_at, last_sample_id, reason, segment["id"]),
        )

    def _classify_one(self, db, session, sample):
        sid = session["id"]
        sample_id = sample["id"]
        segment = self._active_segment(db, sid)
        if sample["kind"] == "error":
            self._segment_uncertainty(db, segment)
            if segment:
                db.execute(
                    "UPDATE cycle_segments SET last_sample_id=? WHERE id=?",
                    (sample_id, segment["id"]),
                )
            db.execute(
                "UPDATE sessions SET continuity_lost=1,classified_sample_id=? WHERE id=?",
                (sample_id, sid),
            )
            return

        observed = machine_state(json.loads(sample["payload"]))
        prev = None
        if session["last_state_sample_id"]:
            row = db.execute(
                "SELECT payload FROM samples WHERE id=?", (session["last_state_sample_id"],)
            ).fetchone()
            if row:
                prev = machine_state(json.loads(row["payload"]))
        if observed is None or (
            prev
            and (observed[2] < prev[2] or (observed[2] == prev[2] and observed[:2] != prev[:2]))
        ):
            self._segment_uncertainty(db, segment)
            if segment:
                db.execute(
                    "UPDATE cycle_segments SET last_sample_id=? WHERE id=?",
                    (sample_id, segment["id"]),
                )
            db.execute(
                "UPDATE sessions SET continuity_lost=1,classified_sample_id=? WHERE id=?",
                (sample_id, sid),
            )
            return

        cycle, status, stamp, received = observed
        gap = session["continuity_lost"] or (
            prev and (received - prev[3]).total_seconds() > max(60, 3 * self.interval)
        )
        if gap:
            self._segment_uncertainty(db, segment)
            if segment:
                segment = self._active_segment(db, sid)
        db.execute(
            """UPDATE sessions SET last_state_sample_id=?,classified_sample_id=?,continuity_lost=0
               WHERE id=?""",
            (sample_id, sample_id, sid),
        )

        if segment:
            if segment["cycle"] != cycle and cycle != "invalid":
                # The sample announcing a different cycle belongs to the new cycle, not both.
                previous_boundary = segment["last_sample_id"]
                end_at = db.execute(
                    "SELECT received_at FROM samples WHERE id=?", (previous_boundary,)
                ).fetchone()[0]
                self._segment_end(
                    db,
                    segment,
                    "uncertain",
                    end_at,
                    previous_boundary,
                    "Cycle changed before completion was observed",
                )
            elif status == "endofcycle" and segment["cycle"] == cycle:
                self._segment_end(db, segment, "completed", stamp.isoformat(), sample_id)
                return
            elif status in FAILED:
                self._segment_end(
                    db,
                    segment,
                    "failed",
                    stamp.isoformat(),
                    sample_id,
                    "Washer reported an unsuccessful outcome",
                )
                return
            elif status in NOT_RUNNING:
                self._segment_end(
                    db,
                    segment,
                    "uncertain",
                    stamp.isoformat(),
                    sample_id,
                    "Washer stopped without observed completion",
                )
                return
            else:
                db.execute(
                    "UPDATE cycle_segments SET last_sample_id=? WHERE id=?",
                    (sample_id, segment["id"]),
                )
                return

        if status in RUNNING:
            age = (received - stamp).total_seconds()
            if age > max(180, 3 * self.interval):
                return
            known = bool(
                prev
                and not gap
                and prev[1] in NOT_RUNNING
                and stamp > prev[2]
                and (stamp - prev[3]).total_seconds() >= -5
                and (received - prev[3]).total_seconds() <= max(60, 3 * self.interval)
                and status == "active"
                and stamp >= parsed_time(session["started_at"])
            )
            db.execute(
                """INSERT INTO cycle_segments
                   (id,session_id,cycle,start_known,status,started_at,first_sample_id,last_sample_id)
                   VALUES (?,?,?,?,'recording',?,?,?)""",
                (
                    uuid.uuid4().hex,
                    sid,
                    cycle,
                    int(known),
                    (stamp if known else received).isoformat(),
                    sample_id,
                    sample_id,
                ),
            )

    def _classify_pending(self, session_id):
        # Classification is a second transaction. Crashes or unexpected decoder input cannot
        # undo an observation, and any unprocessed rows can be replayed on restart.
        with self.db(write=True) as db:
            row = self._row(db, session_id)
            if row["origin"] != "manual" or row["status"] != "recording":
                return
            samples = db.execute(
                """SELECT id,received_at,kind,payload FROM samples
                   WHERE session_id=? AND id>? ORDER BY id""",
                (session_id, row["classified_sample_id"]),
            )
            for sample in samples:
                self._classify_one(db, row, sample)
                row = self._row(db, session_id)

    def _storage_failure(self, session_id):
        self._storage_problem = session_id
        with suppress(sqlite3.Error, OSError), self.db(write=True) as db:
            row = self._active_row(db)
            if row and row["id"] == session_id:
                self._health(
                    db,
                    session_id,
                    "storage_unavailable",
                    "History storage unavailable; capture paused.",
                )

    def _retry_delay(self, error=None):
        self._failures = min(self._failures + 1, 16)
        delay = max(self.interval, min(300, self.interval * 2 ** (self._failures - 1)))
        retry_after = getattr(error, "retry_after", None)
        if isinstance(retry_after, (int, float)) and math.isfinite(retry_after):
            delay = max(delay, retry_after)
        return delay

    def _record_failed_poll(self, session_id, message, state="unavailable", **extra):
        try:
            with self.db(write=True) as db:
                row = self._active_row(db)
                if not row or row["id"] != session_id:
                    return
                self._gap(db, session_id, message, **extra)
                self._health(db, session_id, state, message)
            self._classify_pending(session_id)
        except (RecordingError, sqlite3.Error, OSError):
            self._storage_failure(session_id)

    def poll_once(self):
        # One in-flight upstream request; no database/recorder lock held across the network.
        with self._poll_lock:
            session_id = None
            try:
                with self.lock:
                    with self.db(write=True) as db:
                        self._expire(db)
                        row = self._active_row(db)
                        if row is None:
                            return self.interval
                        session_id, device_id = row["id"], row["device_id"]
                        selected = self.household.get()
                        if (
                            row["source"] != self.provider.source
                            or not selected
                            or selected["deviceId"] != device_id
                        ):
                            unavailable = "Household washer selection changed; capture paused to protect recording."
                        elif not self.provider.status().get("connected"):
                            unavailable = "SmartHQ authorization unavailable; reconnect to resume this session."
                        else:
                            unavailable = None
                        generation = self._auth_generation
                        if unavailable is None:
                            self._space()
                            db.execute(
                                "UPDATE sessions SET last_checked_at=? WHERE id=?",
                                (now(), session_id),
                            )
                    if unavailable:
                        self._record_failed_poll(
                            session_id,
                            unavailable,
                            state="authorization_required"
                            if "authorization" in unavailable
                            else "unavailable",
                        )
                        return self._retry_delay()
                try:
                    payload = snapshot(self.provider, device_id)
                    if (
                        not isinstance(payload.get("raw"), dict)
                        or payload["raw"].get("deviceId") != device_id
                    ):
                        raise ProviderError("Unexpected SmartHQ device identity.")
                except ProviderError as error:
                    with self.lock:
                        with self.db(write=True) as db:
                            self._expire(db)
                            row = self._active_row(db)
                            if (
                                not row
                                or row["id"] != session_id
                                or generation != self._auth_generation
                            ):
                                return self.interval
                        status_code = getattr(error, "status_code", None)
                        retry_after = getattr(error, "retry_after", None)
                        message = str(error) or "SmartHQ read failed."
                        state = (
                            "authorization_required"
                            if (status_code == 401 or not self.provider.status().get("connected"))
                            else "unavailable"
                        )
                        info = {}
                        if isinstance(status_code, int):
                            info["statusCode"] = status_code
                        if isinstance(retry_after, (int, float)) and math.isfinite(retry_after):
                            info["retryAfterSeconds"] = retry_after
                        self._record_failed_poll(session_id, message, state=state, **info)
                        return self._retry_delay(error)
                with self.lock:
                    with self.db(write=True) as db:
                        self._expire(db)
                        current = self._active_row(db)
                        selected = self.household.get()
                        if (
                            current is None
                            or current["id"] != session_id
                            or generation != self._auth_generation
                            or not selected
                            or selected["deviceId"] != device_id
                        ):
                            return self.interval
                        if (
                            self._storage_problem == session_id
                            or current["health_state"] == "storage_unavailable"
                        ):
                            self._gap(
                                db,
                                session_id,
                                "History storage was unavailable; observations may be missing.",
                            )
                        # Commit every successful response, including idle, stale, offline or
                        # unknown machine states, before attempting to classify it.
                        initial = not db.execute(
                            "SELECT 1 FROM samples WHERE session_id=? AND kind!='error' LIMIT 1",
                            (session_id,),
                        ).fetchone()
                        self._insert(db, session_id, "initial" if initial else "poll", payload)
                        self._health(db, session_id, "recording", "Telemetry saved.")
                    self._storage_problem = None
                    self._failures = 0
                    try:
                        self._classify_pending(session_id)
                    except Exception:
                        LOG.warning("Telemetry saved, but cycle interpretation was incomplete.")
                        with suppress(sqlite3.Error), self.db(write=True) as db:
                            self._health(
                                db,
                                session_id,
                                "recording",
                                "Telemetry saved; cycle interpretation incomplete.",
                            )
                return self.interval
            except (RecordingError, sqlite3.Error, OSError):
                if session_id:
                    with self.lock:
                        self._storage_failure(session_id)
                return self._retry_delay()
            except Exception:
                LOG.error("Unexpected recording worker error.")
                if session_id:
                    with self.lock:
                        self._record_failed_poll(
                            session_id, "Unexpected capture error; observations may be missing."
                        )
                return self._retry_delay()

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.stop_event.clear()
            self.wake_event.set()
            self.thread = threading.Thread(target=self._run, daemon=True, name="washer-recorder")
            self.thread.start()

    def _run(self):
        while not self.stop_event.is_set():
            self.wake_event.clear()
            if self.stop_event.is_set():
                break
            try:
                if self.active is None:
                    self.wake_event.wait()
                    continue
                delay = self.poll_once()
                with self.db() as db:
                    row = self._active_row(db)
                    if row:
                        delay = min(
                            delay,
                            max(
                                0,
                                (
                                    parsed_time(row["expires_at"]) - parsed_time(now())
                                ).total_seconds(),
                            ),
                        )
                    else:
                        delay = 0
            except Exception:
                LOG.error("Recording worker could not inspect session state.")
                delay = min(300, max(self.interval, 1))
            self.wake_event.wait(delay)

    def close(self):
        self.stop_event.set()
        self.wake_event.set()
        if self.thread:
            self.thread.join(timeout=30)
