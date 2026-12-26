import sqlite3
import time
from datetime import UTC, datetime, timedelta

import pytest

from smart_washer.household import HouseholdWasher
from smart_washer.providers import MockProvider, ProviderError
from smart_washer.recordings import Recorder, RecordingError


class TraceProvider(MockProvider):
    """Synthetic SmartHQ response shaped like the actual captured washer data."""

    source = "smarthq-v2"

    def __init__(self):
        super().__init__()
        self.failure = False
        self.presence = "ONLINE"
        self.requests = []
        self.set_state("idle")

    def set_state(self, status, cycle="towels", *, subcycle="wash", timestamp=None, remaining=2000):
        self.laundry = {
            "serviceType": "cloud.smarthq.service.laundry.state.v1",
            "domainType": "cloud.smarthq.domain.laundry",
            "serviceDeviceType": "cloud.smarthq.device.washer",
            "serviceId": "laundry",
            "supportedCommands": [],
            "lastStateTime": timestamp or datetime.now(UTC).isoformat(),
            "config": {"laundryModeSupported": False, "cyclesAvailable": []},
            "state": {
                "runStatus": "cloud.smarthq.type.runstatus." + status,
                "cycle": "cloud.smarthq.type.laundry.cycle." + cycle,
                "subCycle": "cloud.smarthq.type.laundry.subcycle." + subcycle,
                "laundrySoil": "cloud.smarthq.type.laundry.soil.extraheavy",
                "laundrySpin": "cloud.smarthq.type.laundry.spin.extrahigh",
                "laundryTemperature": "cloud.smarthq.type.laundry.temperature.warm",
                "laundryRinse": "cloud.smarthq.type.laundry.rinse.off",
                "timeRemaining": remaining,
            },
        }

    def device(self, device_id):
        self.requests.append(device_id)
        if self.failure:
            raise ProviderError("SmartHQ unavailable.")
        return {
            **self.summary,
            "deviceId": device_id,
            "presence": self.presence,
            "services": [self.laundry],
        }


def selected_recorder(tmp_path, provider=None):
    provider = provider or TraceProvider()
    household = HouseholdWasher(tmp_path, provider)
    household.select(provider.summary)
    return Recorder(tmp_path, provider, household), provider, household


def observe(recorder, provider, status, cycle="towels", **kwargs):
    provider.set_state(status, cycle, **kwargs)
    recorder.poll_once()


def test_idle_and_delayed_no_archive_then_two_independent_long_runs(tmp_path, monkeypatch):
    clock = [datetime.now(UTC) - timedelta(hours=2)]
    monkeypatch.setattr("smart_washer.providers.now", lambda: clock[0].isoformat())
    monkeypatch.setattr("smart_washer.recordings.now", lambda: clock[0].isoformat())
    r, p, _ = selected_recorder(tmp_path)

    def advance(status, cycle="towels", **kwargs):
        clock[0] += timedelta(seconds=20)
        observe(r, p, status, cycle, timestamp=clock[0].isoformat(), **kwargs)

    for state in ("idle", "standby", "delayed"):
        advance(state)
        assert r.active is None
        assert r.list() == []

    advance("active", subcycle="fill")
    sid = r.active
    assert sid is not None
    assert r.details(sid)["origin"] == "automatic"
    assert r.details(sid)["cycle"] == "towels"
    assert r.details(sid)["start_known"]

    # The previous recorder terminated at 250 observations or at one hour.
    # A long-running appliance must not split merely because samples accumulate.
    for _ in range(260):
        advance("active")
    advance("paused")
    assert r.active == sid
    advance("active", subcycle="spin", remaining=0)
    assert r.active == sid  # Countdown is not a completion signal.
    advance("endofcycle", remaining=35)
    assert r.active is None
    first = r.details(sid)
    assert first["status"] == "completed"
    assert first["ended_at"] is not None
    assert datetime.fromisoformat(first["ended_at"]) - datetime.fromisoformat(
        first["started_at"]
    ) > timedelta(hours=1)
    assert len(first["samples"]) >= 263
    assert first["samples"][0]["payload"]["raw"]["services"][0]["state"]["subCycle"].endswith(
        ".fill"
    )
    assert first["samples"][-1]["payload"]["raw"]["services"][0]["state"]["runStatus"].endswith(
        ".endofcycle"
    )

    for state in ("endofcycle", "idle"):
        advance(state)
    assert len(r.list()) == 1
    assert len(r.details(sid)["samples"]) == len(first["samples"])

    advance("active", "rinseandspin")
    second_id = r.active
    assert second_id and second_id != sid
    advance("endofcycle", "rinseandspin")
    assert len(r.list()) == 2
    assert r.details(second_id)["cycle"] == "rinseandspin"
    assert r.details(second_id)["status"] == "completed"


def test_mid_cycle_discovery_does_not_claim_known_start(tmp_path):
    r, p, _ = selected_recorder(tmp_path)
    observe(r, p, "active")
    assert r.active is not None
    assert not r.details(r.active)["start_known"]


@pytest.mark.parametrize("terminal", ["idle", "standby"])
def test_no_explicit_completion_is_not_success(tmp_path, terminal):
    r, p, _ = selected_recorder(tmp_path)
    observe(r, p, "idle")
    observe(r, p, "active")
    sid = r.active
    observe(r, p, terminal)
    assert r.active is None
    assert r.details(sid)["status"] in {"uncertain", "interrupted"}


def test_different_cycle_without_completion_never_merges_runs(tmp_path):
    r, p, _ = selected_recorder(tmp_path)
    observe(r, p, "active")
    first_id = r.active
    observe(r, p, "active", "selfclean")
    assert r.active and r.active != first_id
    assert r.details(first_id)["status"] in {"uncertain", "interrupted"}
    assert r.details(r.active)["cycle"] == "selfclean"
    assert not r.details(r.active)["start_known"]


def test_stale_cached_active_and_offline_do_not_create_phantom_runs(tmp_path):
    r, p, _ = selected_recorder(tmp_path)
    observed_yesterday = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    observe(r, p, "active", timestamp=observed_yesterday)
    assert r.active is None
    p.presence = "OFFLINE"
    observe(r, p, "active")
    assert r.active is None
    assert r.list() == []


def test_errors_mark_gap_only_while_recording_and_recovery_is_conservative(tmp_path):
    r, p, _ = selected_recorder(tmp_path)
    p.failure = True
    r.poll_once()
    assert r.list() == []
    p.failure = False
    observe(r, p, "idle")
    observe(r, p, "active")
    sid = r.active
    p.failure = True
    r.poll_once()
    assert r.active == sid
    assert any(s["kind"] == "error" for s in r.details(sid)["samples"])
    p.failure = False
    observe(r, p, "active", subcycle="rinse")
    assert r.active == sid
    observe(r, p, "idle")
    assert r.details(sid)["status"] in {"uncertain", "interrupted"}


def test_out_of_order_cached_completion_does_not_end_current_run(tmp_path):
    r, p, _ = selected_recorder(tmp_path)
    observe(r, p, "active")
    sid = r.active
    started = p.laundry["lastStateTime"]
    observe(
        r,
        p,
        "endofcycle",
        timestamp=(datetime.fromisoformat(started) - timedelta(seconds=20)).isoformat(),
    )
    assert r.active == sid
    assert r.details(sid)["status"] == "recording"
    assert any(s["kind"] == "error" for s in r.details(sid)["samples"])
    observe(r, p, "endofcycle")
    assert r.details(sid)["status"] == "completed"


def test_explicit_failure_is_not_reclassified_as_completion(tmp_path):
    r, p, _ = selected_recorder(tmp_path)
    observe(r, p, "active")
    sid = r.active
    observe(r, p, "error")
    assert r.active is None
    assert r.details(sid)["status"] == "failed"


def test_restart_preserves_runs_and_marks_observation_gap(tmp_path):
    r, p, household = selected_recorder(tmp_path)
    observe(r, p, "idle")
    observe(r, p, "active")
    sid = r.active
    r.close()
    restarted = Recorder(tmp_path, p, household)
    observe(restarted, p, "active", subcycle="rinse")
    assert restarted.active == sid
    samples = restarted.details(sid)["samples"]
    assert any(s["kind"] in {"error", "gap"} for s in samples)
    observe(restarted, p, "endofcycle")
    assert restarted.details(sid)["status"] == "completed"


def test_legacy_recordings_survive_schema_migration(tmp_path):
    # Recreate the deployed, pre-automatic schema rather than assuming column order
    # in the new schema. The old observations must remain exportable.
    with sqlite3.connect(tmp_path / "recordings.sqlite3") as db:
        db.executescript("""
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY, device_id TEXT NOT NULL, source TEXT NOT NULL,
                started_at TEXT NOT NULL, ended_at TEXT, status TEXT NOT NULL
            );
            CREATE TABLE samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                received_at TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            );
            INSERT INTO sessions VALUES ('old','demo-washer','smarthq-v2','2026-01-01',NULL,'recording');
            INSERT INTO samples(session_id,received_at,kind,payload)
                VALUES ('old','2026-01-01','initial','{"legacy":true}');
        """)
    r, _, _ = selected_recorder(tmp_path)
    old = r.details("old")
    assert old["origin"] == "legacy"
    assert old["status"] == "interrupted"
    assert old["samples"][0]["payload"] == {"legacy": True}
    assert r.active is None
    r.delete("old")
    assert r.list() == []


def test_background_monitor_records_without_browser_and_cannot_delete_active(tmp_path):
    r, p, _ = selected_recorder(tmp_path)
    r.interval = 0.02
    p.set_state("active")
    r.start()
    try:
        for _ in range(100):
            if r.active and len(r.details(r.active)["samples"]) >= 2:
                break
            time.sleep(0.02)
        sid = r.active
        assert sid and len(r.details(sid)["samples"]) >= 2
        with pytest.raises(RecordingError):
            r.delete(sid)
        p.set_state("endofcycle")
        for _ in range(100):
            if not r.active:
                break
            time.sleep(0.02)
        assert r.details(sid)["status"] == "completed"
        assert r.active is None
    finally:
        r.close()


def test_only_selected_household_washer_is_polled(tmp_path):
    p = TraceProvider()
    household = HouseholdWasher(tmp_path, p)
    r = Recorder(tmp_path, p, household)
    p.set_state("active")
    r.poll_once()
    assert p.requests == []
    assert r.list() == []
    household.select({**p.summary, "deviceId": "selected-washer"})
    r.poll_once()
    assert p.requests == ["selected-washer"]
    assert r.details(r.active)["device_id"] == "selected-washer"


def test_storage_guard_preserves_old_history_and_avoids_repeated_fragments(tmp_path, monkeypatch):
    from collections import namedtuple

    r, p, _ = selected_recorder(tmp_path)
    observe(r, p, "idle")
    observe(r, p, "active")
    complete = r.active
    observe(r, p, "endofcycle")

    usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr("smart_washer.recordings.shutil.disk_usage", lambda _: usage(100, 99, 1))
    observe(r, p, "active")
    assert r.status()["state"] == "storage_unavailable"
    for _ in range(3):
        observe(r, p, "active")
    assert r.active is None
    assert len(r.list()) == 1
    assert r.details(complete)["status"] == "completed"

    monkeypatch.setattr(
        "smart_washer.recordings.shutil.disk_usage", lambda _: usage(10**10, 0, 10**10)
    )
    observe(r, p, "active")
    assert r.active is None  # Don't turn a partially lost wash into a fresh complete run.
    observe(r, p, "endofcycle")
    observe(r, p, "active")
    assert r.active and r.active != complete
