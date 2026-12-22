"""Explicit, bounded local discovery sessions; no idle telemetry storage."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from smart_washer.providers import Provider, ProviderError, now, snapshot

MAX_SECONDS = 60 * 60
MAX_SAMPLES = 250
MAX_SESSION_BYTES = 10 * 1024 * 1024
MAX_STORED_BYTES = 100 * 1024 * 1024
MAX_SESSIONS = 200
LOG = logging.getLogger(__name__)


class RecordingError(Exception):
    pass


class Recorder:
    def __init__(self, directory: Path, provider: Provider, interval: int = 20):
        self.path = directory / "recordings.sqlite3"
        self.provider = provider
        self.interval = max(5, interval)
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.active: str | None = None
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
            db.execute(
                """UPDATE sessions SET status='interrupted', ended_at=?
                          WHERE status='recording'""",
                (now(),),
            )
        self.path.chmod(0o600)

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

    def _append(self, session_id, kind, payload):
        encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        size = len(encoded.encode())
        with self.db() as db:
            session_count, session_size = db.execute(
                "SELECT count(*),coalesce(sum(length(CAST(payload AS BLOB))),0) FROM samples WHERE session_id=?",
                (session_id,),
            ).fetchone()
            total_size = db.execute(
                "SELECT coalesce(sum(length(CAST(payload AS BLOB))),0) FROM samples"
            ).fetchone()[0]
            if (
                session_count >= MAX_SAMPLES
                or session_size + size > MAX_SESSION_BYTES
                or total_size + size > MAX_STORED_BYTES
            ):
                raise RecordingError("Recording storage limit reached.")
            db.execute(
                "INSERT INTO samples(session_id,received_at,kind,payload) VALUES (?,?,?,?)",
                (session_id, now(), kind, encoded),
            )

    def _capture(self, session_id, device_id, kind):
        try:
            value = snapshot(self.provider, device_id)
        except ProviderError as error:
            self._append(session_id, "error", {"attempt": kind, "error": str(error)})
            return False
        self._append(session_id, kind, value)
        return True

    def start(self, device_id):
        with self.lock:
            if self.active:
                raise RecordingError("A discovery session is already running.")
            with self.db() as db:
                if db.execute("SELECT count(*) FROM sessions").fetchone()[0] >= MAX_SESSIONS:
                    raise RecordingError(
                        "Delete or export older recordings before starting another."
                    )
            # Explicit device verification occurs before accepting a recording.
            selected = snapshot(self.provider, device_id)
            session_id = uuid.uuid4().hex
            with self.db() as db:
                db.execute(
                    "INSERT INTO sessions VALUES (?,?,?,?,NULL,'recording')",
                    (session_id, device_id, self.provider.source, now()),
                )
            try:
                self._append(session_id, "initial", selected)
            except RecordingError:
                self._finish(session_id, "limit_reached")
                raise
            self.active = session_id
            self.stop_event.clear()
            self.thread = threading.Thread(
                target=self._run, args=(session_id, device_id), daemon=True
            )
            self.thread.start()
            return session_id

    def _finish(self, session_id, status):
        with self.db() as db:
            db.execute(
                "UPDATE sessions SET status=?,ended_at=? WHERE id=?", (status, now(), session_id)
            )

    def _run(self, session_id, device_id):
        deadline = time.monotonic() + MAX_SECONDS
        status = "completed"
        try:
            while time.monotonic() < deadline:
                if self.stop_event.wait(min(self.interval, max(0, deadline - time.monotonic()))):
                    break
                if time.monotonic() < deadline:
                    self._capture(session_id, device_id, "poll")
            else:
                status = "duration_limit"
            if not self._capture(session_id, device_id, "final"):
                status = "final_snapshot_failed"
        except RecordingError:
            status = "limit_reached"
        except Exception:
            # Unexpected errors may contain upstream data; do not log exception text.
            LOG.error("Discovery recorder stopped after an internal error.")
            status = "error"
        finally:
            with self.lock:
                self._finish(session_id, status)
                self.active = None

    def stop(self, session_id):
        with self.lock:
            if self.active != session_id:
                raise RecordingError("This session is not currently recording.")
            self.stop_event.set()
        return {"id": session_id, "status": "stopping"}

    def delete(self, session_id):
        with self.lock:
            if self.active == session_id:
                raise RecordingError("Stop the recording before deleting it.")
            with self.db() as db:
                result = db.execute("DELETE FROM sessions WHERE id=?", (session_id,))
                if result.rowcount != 1:
                    raise RecordingError("Recording not found.")

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=30)
