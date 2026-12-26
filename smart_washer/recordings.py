"""Persist observed machine cycles, never idle snapshots."""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from smart_washer.household import HouseholdWasher
from smart_washer.providers import Provider, ProviderError, now, snapshot

LOG = logging.getLogger(__name__)
DISK_RESERVE = 100 * 1024 * 1024
RUNNING = {"active", "paused"}
NOT_RUNNING = {"idle", "standby", "delayed", "endofcycle"}
FAILED = {"fault", "error", "aborted", "canceled", "cancelled"}


class RecordingError(Exception):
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
    """Only the observed washer laundry service drives lifecycle decisions."""
    raw = value.get("raw", {})
    if str(raw.get("presence", "")).upper() != "ONLINE":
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


class Recorder:
    def __init__(
        self, directory: Path, provider: Provider, household: HouseholdWasher, interval: int = 20
    ):
        self.path = directory / "recordings.sqlite3"
        self.provider = provider
        self.household = household
        self.interval = max(5, interval)
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.active: str | None = None
        self.observed = None
        self.device_id = None
        self.suppressed = False
        self.monitor = {
            "state": "waiting",
            "message": "Waiting for the household washer.",
            "lastCheckedAt": None,
            "runStatus": None,
            "activeRecordingId": None,
        }
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, device_id TEXT NOT NULL, source TEXT NOT NULL,
                    started_at TEXT NOT NULL, ended_at TEXT, status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                    received_at TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS samples_session ON samples(session_id);
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(sessions)")}
            for name, definition in (
                ("origin", "TEXT NOT NULL DEFAULT 'legacy'"),
                ("cycle", "TEXT"),
                ("start_known", "INTEGER"),
                ("reason", "TEXT"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE sessions ADD COLUMN {name} {definition}")
            db.execute(
                """UPDATE sessions SET status='interrupted', ended_at=?,
                   reason='Legacy manual recording interrupted by restart'
                   WHERE status='recording' AND origin='legacy'""",
                (now(),),
            )
            selected = household.get()
            # Only resume the selected washer from this provider; preserve other history.
            rows = db.execute(
                """SELECT * FROM sessions WHERE status='recording' AND origin='automatic'
                   AND source=? ORDER BY started_at DESC""",
                (provider.source,),
            ).fetchall()
            for row in rows:
                if self.active is None and selected and row["device_id"] == selected["deviceId"]:
                    self.active = row["id"]
                    self.device_id = row["device_id"]
                    last = db.execute(
                        """SELECT payload FROM samples WHERE session_id=? AND kind!='error'
                           ORDER BY id DESC LIMIT 1""",
                        (self.active,),
                    ).fetchone()
                    if last:
                        self.observed = machine_state(json.loads(last["payload"]))
                else:
                    db.execute(
                        """UPDATE sessions SET status='interrupted',ended_at=(
                           SELECT max(received_at) FROM samples WHERE session_id=sessions.id),
                           reason='Monitoring configuration changed' WHERE id=?""",
                        (row["id"],),
                    )
        self.path.chmod(0o600)
        self.restart_gap = bool(self.active)

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def status(self):
        return {**self.monitor, "activeRecordingId": self.active}

    def _status(self, state, message, run_status=None):
        self.monitor = {
            "state": state,
            "message": message,
            "lastCheckedAt": now(),
            "runStatus": run_status,
        }

    def list(self):
        with self.db() as db:
            return [
                dict(row)
                for row in db.execute("""
                SELECT sessions.*, (SELECT count(*) FROM samples
                 WHERE session_id=sessions.id AND kind!='error') AS sample_count,
                (SELECT count(*) FROM samples WHERE session_id=sessions.id AND kind='error') AS error_count
                FROM sessions ORDER BY started_at DESC
            """)
            ]

    def details(self, session_id):
        with self.db() as db:
            session = db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
            if session is None:
                raise RecordingError("Recording not found.")
            samples = [
                {**dict(row), "payload": json.loads(row["payload"])}
                for row in db.execute(
                    "SELECT received_at,kind,payload FROM samples WHERE session_id=? ORDER BY id",
                    (session_id,),
                )
            ]
        return {
            **dict(session),
            "schemaVersion": 1,
            "captureMethod": "periodic snapshots (not event stream)",
            "samples": samples,
        }

    def _space(self, size=0):
        if shutil.disk_usage(self.path.parent).free < DISK_RESERVE + size * 2:
            raise RecordingError("Insufficient disk space; history capture paused.")

    def _insert(self, db, session_id, kind, payload):
        encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        self._space(len(encoded.encode()))
        db.execute(
            "INSERT INTO samples(session_id,received_at,kind,payload) VALUES (?,?,?,?)",
            (session_id, payload.get("receivedAt", now()), kind, encoded),
        )

    def _append(self, kind, payload):
        with self.db() as db:
            self._insert(db, self.active, kind, payload)

    def _gap(self, message):
        if self.active:
            self._append("error", {"error": message})

    def _begin(self, device_id, cycle, stamp, received, known, payload):
        session_id = uuid.uuid4().hex
        with self.db() as db:
            self._space()
            db.execute(
                """INSERT INTO sessions
                   (id,device_id,source,started_at,status,origin,cycle,start_known)
                   VALUES (?,?,?,?,'recording','automatic',?,?)""",
                (
                    session_id,
                    device_id,
                    self.provider.source,
                    (stamp if known else received).isoformat(),
                    cycle,
                    int(known),
                ),
            )
            self._insert(db, session_id, "initial", payload)
        self.active = session_id

    def _finish(self, status, reason, stamp=None, payload=None):
        if not self.active:
            return
        with self.db() as db:
            if payload is not None:
                self._insert(db, self.active, "final", payload)
            db.execute(
                """UPDATE sessions SET status=?, ended_at=COALESCE(?,(
                   SELECT max(received_at) FROM samples WHERE session_id=sessions.id)),
                   reason=? WHERE id=?""",
                (status, stamp.isoformat() if stamp else None, reason, self.active),
            )
        self.active = None

    def interrupt(self, reason):
        """Explicit configuration changes never combine separate appliances."""
        with self.lock:
            self._finish("interrupted", reason)
            self.observed = None
            self.device_id = None
            self.suppressed = False
            self.restart_gap = False

    def authorization_changed(self):
        with self.lock:
            try:
                self._gap("SmartHQ authorization changed; observations may be missing.")
            except (RecordingError, sqlite3.Error, OSError):
                self._status("storage_unavailable", "Unable to save monitoring gap.")

    def _unavailable(self, message):
        self._gap(message)
        self._status("unavailable", message)

    def poll_once(self):
        with self.lock:
            try:
                self._poll()
            except (RecordingError, sqlite3.Error, OSError):
                # Never delete historical data or open a new partial run every poll.
                self.suppressed = True
                with suppress(sqlite3.Error, OSError):
                    self._finish("uncertain", "Recording storage unavailable")
                self._status(
                    "storage_unavailable", "History storage unavailable; check free space."
                )
            except Exception:
                LOG.error("Automatic cycle monitor encountered an internal error.")
                try:
                    self._unavailable("Monitoring error; observations may be missing.")
                except (RecordingError, sqlite3.Error, OSError):
                    self._status("storage_unavailable", "Unable to save monitoring gap.")

    def _poll(self):
        selected = self.household.get()
        device_id = selected["deviceId"] if selected else None
        if device_id != self.device_id:
            self.interrupt("Household washer changed")
            self.device_id = device_id
        if self.restart_gap:
            self._gap("Monitor restarted; observations may be missing.")
            self.restart_gap = False
        if not device_id or not self.provider.status().get("connected"):
            self._status("waiting", "Connect and select the household washer.")
            if self.active:
                self._gap("SmartHQ connection unavailable.")
            return
        try:
            payload = snapshot(self.provider, device_id)
        except ProviderError:
            self._unavailable("SmartHQ read failed; observations may be missing.")
            return
        observed = machine_state(payload)
        if observed is None:
            self._unavailable("Washer offline or laundry state unavailable.")
            return
        cycle, status, stamp, received = observed
        prev = self.observed
        if prev and (stamp < prev[2] or (stamp == prev[2] and (cycle, status) != prev[:2])):
            self._unavailable("Out-of-order washer state; observations may be missing.")
            return
        self.observed = observed
        if (
            self.active
            and prev
            and (received - prev[3]).total_seconds() > max(60, 3 * self.interval)
        ):
            self._gap("Observation gap between successful snapshots.")
        if self.suppressed:
            if status in NOT_RUNNING | FAILED:
                self.suppressed = False
            else:
                self._status("storage_unavailable", "Current cycle was not fully recorded.", status)
                return
        if self.active:
            with self.db() as db:
                row = db.execute("SELECT cycle FROM sessions WHERE id=?", (self.active,)).fetchone()
            if row["cycle"] != cycle and cycle != "invalid":
                self._finish("uncertain", "Cycle changed before completion was observed")
            elif status == "endofcycle" and row["cycle"] == cycle:
                self._finish("completed", None, stamp, payload)
                self._status("monitoring", "Wash completed. Watching for the next cycle.", status)
                return
            elif status in FAILED:
                self._finish("failed", "Washer reported an unsuccessful outcome", stamp, payload)
                self._status("monitoring", "Wash ended unsuccessfully.", status)
                return
            elif status in NOT_RUNNING:
                self._finish(
                    "uncertain", "Washer stopped without observed completion", stamp, payload
                )
            else:
                self._append("poll", payload)
                self._status("recording", "Recording the current wash.", status)
                return
        if status in RUNNING:
            age = (received - stamp).total_seconds()
            if age > max(180, 3 * self.interval):
                self._status("unavailable", "Waiting for fresh active-cycle telemetry.", status)
                return
            known = bool(
                prev
                and prev[1] in NOT_RUNNING
                and stamp > prev[2]
                and (stamp - prev[3]).total_seconds() >= -5
                and (received - prev[3]).total_seconds() <= max(60, 3 * self.interval)
                and status == "active"
            )
            self._begin(device_id, cycle, stamp, received, known, payload)
            self._status("recording", "Recording the current wash.", status)
        else:
            self._status("monitoring", "Watching for the next wash.", status)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True, name="washer-monitor")
        self.thread.start()

    def _run(self):
        while not self.stop_event.is_set():
            self.poll_once()
            self.stop_event.wait(self.interval)

    def delete(self, session_id):
        with self.lock:
            if self.active == session_id:
                raise RecordingError("Cannot delete a wash while it is being recorded.")
            with self.db() as db:
                result = db.execute("DELETE FROM sessions WHERE id=?", (session_id,))
                if result.rowcount != 1:
                    raise RecordingError("Recording not found.")

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=30)
