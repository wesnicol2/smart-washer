"""One persistent appliance selection per provider, shared by the household."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from smart_washer.providers import Provider

WASHER_TYPE = "cloud.smarthq.device.washer"
TARGET_MODEL = "GFW510SCN2WW"


def washer_candidate(device: dict) -> bool:
    """Only explicitly identified washers are selectable, never other appliances."""
    kind = device.get("deviceType")
    model = device.get("modelNumber") or device.get("model")
    return kind == WASHER_TYPE or (not kind and model == TARGET_MODEL)


def _text(value, default: str) -> str:
    return value[:256] if isinstance(value, str) and value.strip() else default


class HouseholdWasher:
    def __init__(self, directory: Path, provider: Provider):
        self.path = directory / "household.sqlite3"
        self.source = provider.source
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS washer (
                    source TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    model TEXT NOT NULL
                )
            """)
        self.path.chmod(0o600)

    def get(self) -> dict | None:
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            row = db.execute(
                "SELECT device_id,name,model FROM washer WHERE source=?", (self.source,)
            ).fetchone()
        if row is None:
            return None
        return {"deviceId": row[0], "name": row[1], "model": row[2]}

    def select(self, device: dict) -> dict:
        name = _text(device.get("deviceName") or device.get("nickname"), "Washer")
        model = _text(device.get("modelNumber") or device.get("model"), "")
        device_id = device["deviceId"]
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute(
                """INSERT INTO washer(source,device_id,name,model) VALUES (?,?,?,?)
                ON CONFLICT(source) DO UPDATE SET device_id=excluded.device_id,
                name=excluded.name, model=excluded.model""",
                (self.source, device_id, name, model),
            )
        return {"deviceId": device_id, "name": name, "model": model}

    def clear(self) -> None:
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("DELETE FROM washer WHERE source=?", (self.source,))
