import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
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
        self.connected = True
        self.identity_override = None
        self.presence = "ONLINE"
        self.requests = []
        self.set_state("idle")

    def status(self):
        return {**super().status(), "connected": self.connected}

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
            "deviceId": self.identity_override or device_id,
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


@pytest.fixture
def clock(monkeypatch):
    # A controllable source/receipt clock makes cycle boundaries and the deadline
    # deterministic, without racing the real-time capture thread.
    stamp = [datetime.now(UTC)]
    monkeypatch.setattr("smart_washer.providers.now", lambda: stamp[0].isoformat())
    monkeypatch.setattr("smart_washer.recordings.now", lambda: stamp[0].isoformat())
    return stamp


def advance(r, p, clock, state, cycle="towels", *, seconds=20, **kwargs):
    clock[0] += timedelta(seconds=seconds)
    observe(r, p, state, cycle, timestamp=clock[0].isoformat(), **kwargs)


def read_samples(r, sid, cycle_id=None):
    cursor = 0
    all_samples = []
    while True:
        page = r.samples(sid, after=cursor, limit=100, cycle_id=cycle_id)
        all_samples.extend(page["samples"])
        if not page["hasMore"]:
            break
        assert page["nextCursor"] > cursor
        cursor = page["nextCursor"]
    ids = [item["id"] for item in all_samples]
    assert ids == sorted(set(ids))
    return all_samples


def test_no_polling_or_auto_history_outside_manual_session(tmp_path):
    r, p, _ = selected_recorder(tmp_path)
    p.set_state("active")
    r.poll_once()
    assert p.requests == []
    assert r.list() == []
    r.interval = 0.02
    r.start()
    try:
        time.sleep(0.12)
        assert p.requests == []
        assert r.list() == []
    finally:
        r.close()


def test_start_requires_selected_authorized_washer(tmp_path):
    p = TraceProvider()
    household = HouseholdWasher(tmp_path, p)
    r = Recorder(tmp_path, p, household)
    with pytest.raises(RecordingError):
        r.begin()
    assert r.list() == []
    household.select(p.summary)
    p.connected = False
    with pytest.raises(RecordingError):
        r.begin()
    assert r.list() == []
    assert p.requests == []


def test_manual_session_records_all_raw_states_even_when_unclassifiable(tmp_path, clock):
    r, p, _ = selected_recorder(tmp_path)
    opened = r.begin()
    sid = opened["id"]
    assert opened["origin"] == "manual"
    assert opened["status"] == "recording"
    assert r.active == sid
    assert p.requests == []  # Start committed independently of SmartHQ.
    assert datetime.fromisoformat(opened["expires_at"]) - datetime.fromisoformat(
        opened["started_at"]
    ) == timedelta(hours=24)

    advance(r, p, clock, "idle")
    advance(r, p, clock, "delayed")
    advance(r, p, clock, "unexpected")
    p.presence = "OFFLINE"
    advance(r, p, clock, "active")
    p.presence = "ONLINE"
    # The cached API response is still a successful raw observation even when
    # its washer state is too stale to treat it as a new cycle.
    clock[0] += timedelta(seconds=20)
    observe(r, p, "active", timestamp=(clock[0] - timedelta(days=1)).isoformat())
    detail = r.details(sid)
    assert detail["status"] == "recording"
    assert detail["cycles"] == []
    assert detail["sample_count"] == 5
    samples = [s for s in read_samples(r, sid) if "raw" in s["payload"]]
    assert len(samples) == 5
    assert samples[3]["payload"]["raw"]["presence"] == "OFFLINE"
    assert samples[2]["payload"]["raw"]["services"][0]["state"]["runStatus"].endswith(".unexpected")
    assert "samples" not in detail  # Detail endpoint must stay lightweight.
    assert detail["latestSample"]["id"] == samples[-1]["id"]


def test_one_manual_session_groups_multiple_cycles_and_never_stops_automatically(tmp_path, clock):
    r, p, _ = selected_recorder(tmp_path)
    sid = r.begin()["id"]
    advance(r, p, clock, "idle")
    advance(r, p, clock, "active", subcycle="fill")
    # Long cycles used to hit the legacy one-hour/250-observation cutoff.
    for _ in range(260):
        advance(r, p, clock, "active")
    advance(r, p, clock, "paused")
    advance(r, p, clock, "active", subcycle="spin", remaining=0)
    assert r.details(sid)["cycles"][-1]["status"] == "recording"
    advance(r, p, clock, "endofcycle", remaining=35)
    for _ in range(3):
        advance(r, p, clock, "idle", "rinseandspin")
        advance(r, p, clock, "active", "rinseandspin", subcycle="rinse")
        advance(r, p, clock, "endofcycle", "rinseandspin")
    advance(r, p, clock, "idle")
    assert r.active == sid  # Finishing the machine is not finishing the recording.
    detail = r.details(sid)
    assert detail["sample_count"] == len(p.requests)
    assert detail["sample_count"] > 250
    assert [c["cycle"] for c in detail["cycles"]] == ["towels"] + ["rinseandspin"] * 3
    assert all(c["status"] == "completed" for c in detail["cycles"])
    assert detail["cycles"][0]["start_known"]
    assert len({c["id"] for c in detail["cycles"]}) == 4
    assert len(r.list()) == 1
    rinse = detail["cycles"][1]
    filtered = read_samples(r, sid, rinse["id"])
    assert filtered
    assert all(rinse["first_sample_id"] <= s["id"] <= rinse["last_sample_id"] for s in filtered)
    all_samples = read_samples(r, sid)
    assert all_samples[0]["payload"]["raw"]["services"][0]["state"]["runStatus"].endswith(".idle")
    assert any(
        s["payload"]["raw"]["services"][0]["state"]["subCycle"].endswith(".fill")
        for s in all_samples
    )
    end = r.finish(sid)
    assert end["status"] == "finished"
    assert r.active is None
    assert r.finish(sid)["ended_at"] == end["ended_at"]
    count = len(p.requests)
    r.poll_once()
    assert len(p.requests) == count


def test_concurrent_start_is_idempotent(tmp_path):
    r, _, _ = selected_recorder(tmp_path)
    # Repeated or concurrent browser Start requests must share a single session.
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _: r.begin(), range(16)))
    assert len({item["id"] for item in results}) == 1
    assert len(r.list()) == 1


def test_mid_cycle_and_ambiguous_end_do_not_claim_success(tmp_path, clock):
    r, p, _ = selected_recorder(tmp_path)
    sid = r.begin()["id"]
    advance(r, p, clock, "active")
    first = r.details(sid)["cycles"][0]
    assert not first["start_known"]
    # The cycle remains active for a data gap or an out-of-order terminal response.
    timestamp = (clock[0] - timedelta(seconds=30)).isoformat()
    clock[0] += timedelta(seconds=20)
    observe(r, p, "endofcycle", timestamp=timestamp)
    assert r.details(sid)["cycles"][0]["status"] == "recording"
    advance(r, p, clock, "active")
    advance(r, p, clock, "idle")
    assert r.details(sid)["cycles"][0]["status"] in {"uncertain", "interrupted"}
    # Explicit failed cycle is not success.
    advance(r, p, clock, "active", "selfclean")
    advance(r, p, clock, "error", "selfclean")
    assert r.details(sid)["cycles"][-1]["status"] == "failed"
    # Ending the user's recording during an active machine cycle must keep the
    # cycle's incomplete outcome and must not issue a machine command.
    advance(r, p, clock, "active", "normal")
    r.finish(sid)
    result = r.details(sid)
    assert result["status"] == "finished"
    assert result["cycles"][-1]["status"] in {"uncertain", "interrupted"}
    assert len(r.list()) == 1


def test_change_of_cycle_without_completion_splits_with_uncertainty(tmp_path, clock):
    r, p, _ = selected_recorder(tmp_path)
    sid = r.begin()["id"]
    advance(r, p, clock, "idle")
    advance(r, p, clock, "active", "towels")
    advance(r, p, clock, "active", "selfclean")
    cycles = r.details(sid)["cycles"]
    assert [c["cycle"] for c in cycles] == ["towels", "selfclean"]
    assert cycles[0]["status"] in {"uncertain", "interrupted"}
    assert cycles[1]["status"] == "recording"
    assert not cycles[1]["start_known"]


def test_error_gap_and_recovery_preserve_success_timestamp_and_active_session(tmp_path, clock):
    r, p, _ = selected_recorder(tmp_path)
    sid = r.begin()["id"]
    advance(r, p, clock, "idle")
    last = r.status()["lastSuccessfulAt"]
    assert last
    p.failure = True
    advance(r, p, clock, "idle")
    assert r.active == sid
    assert r.status()["lastSuccessfulAt"] == last
    assert r.status()["lastCheckedAt"] != last
    assert any(s["kind"] == "error" for s in read_samples(r, sid))
    # Successful resumption must store data without creating another session.
    p.failure = False
    advance(r, p, clock, "active")
    assert r.status()["lastSuccessfulAt"] != last
    assert r.active == sid
    assert r.details(sid)["sample_count"] == 2
    assert r.details(sid)["error_count"] >= 1
    assert len(r.list()) == 1


def test_authorization_interruption_does_not_end_recording(tmp_path, clock):
    r, p, _ = selected_recorder(tmp_path)
    session = r.begin()
    sid = session["id"]
    advance(r, p, clock, "active")
    p.connected = False
    count = len(p.requests)
    advance(r, p, clock, "active")
    assert len(p.requests) == count
    assert r.active == sid
    p.connected = True
    r.authorization_changed()
    advance(r, p, clock, "active")
    assert len(p.requests) == count + 1
    assert r.active == sid
    assert r.details(sid)["expires_at"] == session["expires_at"]
    assert r.details(sid)["error_count"] >= 1


def test_wrong_device_identity_never_stores_other_washer_payload(tmp_path, clock):
    r, p, household = selected_recorder(tmp_path)
    session = r.begin()
    sid = session["id"]
    p.identity_override = "other-washer"
    advance(r, p, clock, "active")
    assert r.details(sid)["sample_count"] == 0
    assert r.details(sid)["cycles"] == []
    assert r.active == sid
    assert r.details(sid)["error_count"] >= 1
    # Even if another process directly modifies the shared selection, the
    # recording remains bound to the original appliance.
    household.select({**p.summary, "deviceId": "different-washer"})
    p.identity_override = None
    advance(r, p, clock, "active")
    assert "different-washer" not in p.requests
    assert r.details(sid)["sample_count"] == 0


def test_only_selected_washer_is_polled(tmp_path, clock):
    p = TraceProvider()
    household = HouseholdWasher(tmp_path, p)
    r = Recorder(tmp_path, p, household)
    p.set_state("active")
    r.poll_once()
    assert p.requests == []
    household.select({**p.summary, "deviceId": "selected-washer"})
    r.poll_once()
    assert p.requests == []
    sid = r.begin()["id"]
    advance(r, p, clock, "active")
    assert p.requests == ["selected-washer"]
    assert r.details(sid)["device_id"] == "selected-washer"


def test_restart_keeps_recording_id_options_products_notes_and_deadline(tmp_path, clock):
    r, p, household = selected_recorder(tmp_path)
    opened = r.begin()
    sid = opened["id"]
    advance(r, p, clock, "active")
    r.update(
        sid,
        "Wes' darks",
        [{"name": "Tide", "grams": "12.50"}, {"name": "FEBU", "grams": None}],
        "Note",
        opened["revision"],
    )
    r.add_note(sid, "Started additional rinse")
    r.close()
    clock[0] += timedelta(minutes=5)
    restarted = Recorder(tmp_path, p, household)
    assert restarted.active == sid
    detail = restarted.details(sid)
    assert detail["name"] == "Wes' darks"
    assert detail["products"] == [
        {"name": "Tide", "grams": "12.50"},
        {"name": "FEBU", "grams": None},
    ]
    assert detail["notes"] == "Note"
    assert detail["timestampedNotes"][0]["text"] == "Started additional rinse"
    assert detail["started_at"] == opened["started_at"]
    assert detail["expires_at"] == opened["expires_at"]
    assert detail["sample_count"] == 1
    advance(restarted, p, clock, "active", subcycle="rinse")
    assert restarted.active == sid
    assert restarted.details(sid)["sample_count"] == 2
    assert any(s["kind"] == "error" for s in read_samples(restarted, sid))
    assert len(restarted.list()) == 1


@pytest.mark.parametrize("restart", [False, True])
def test_timeout_uses_original_deadline_and_never_polls_after_expiration(tmp_path, clock, restart):
    r, p, household = selected_recorder(tmp_path)
    session = r.begin()
    sid = session["id"]
    advance(r, p, clock, "active")
    count = len(p.requests)
    clock[0] = datetime.fromisoformat(session["expires_at"]) + timedelta(minutes=1)
    if restart:
        r.close()
        r = Recorder(tmp_path, p, household)
    r.poll_once()
    final = r.details(sid)
    assert final["status"] == "timed_out"
    assert final["ended_at"] == session["expires_at"]
    assert final["sample_count"] == 1
    assert r.active is None
    assert len(p.requests) == count
    assert r.finish(sid)["status"] == "timed_out"


def test_legacy_and_automatic_records_survive_schema_migration(tmp_path):
    # Schema deployed before manual sessions had no origin field. The newer
    # feature added origin/cycle but shouldn't create new automatic records now.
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
    r, p, household = selected_recorder(tmp_path)
    old = r.details("old")
    assert old["origin"] == "legacy"
    assert old["status"] == "interrupted"
    assert read_samples(r, "old")[0]["payload"] == {"legacy": True}
    assert r.active is None
    r.close()
    with sqlite3.connect(tmp_path / "recordings.sqlite3") as db:
        db.execute("""
            INSERT INTO sessions(id, device_id, source, started_at, status, origin, cycle)
                VALUES ('auto','demo-washer','smarthq-v2','2026-01-02','recording','automatic','normal')
        """)
        db.execute("""
            INSERT INTO samples(session_id,received_at,kind,payload)
                VALUES ('auto','2026-01-02','initial','{"automatic":true}')
        """)
    r = Recorder(tmp_path, p, household)
    preserved = r.details("auto")
    assert preserved["origin"] == "automatic"
    assert preserved["status"] == "interrupted"
    assert read_samples(r, "auto")[0]["payload"] == {"automatic": True}
    assert r.active is None
    assert {s["id"] for s in r.list()} == {"old", "auto"}
    r.poll_once()
    assert p.requests == []
    r.delete("old")
    assert [s["id"] for s in r.list()] == ["auto"]


def test_active_export_is_consistent_and_redacts_identifiers_without_stopping(tmp_path, clock):
    r, p, _ = selected_recorder(tmp_path)
    sid = r.begin()["id"]
    advance(r, p, clock, "idle")
    advance(r, p, clock, "active")
    before = r.details(sid)
    # Active sessions are readable and exportable while the writer continues.
    exported = json.loads("".join(r.iter_export(sid)))
    assert exported["id"] == sid
    assert exported["status"] == "recording"
    assert exported["sample_count"] == before["sample_count"]
    assert len([s for s in exported["samples"] if "raw" in s["payload"]]) == before["sample_count"]
    assert exported["samples"][0]["payload"]["raw"]["deviceId"] == "[redacted]"
    assert r.active == sid
    advance(r, p, clock, "active", subcycle="rinse")
    assert r.details(sid)["sample_count"] == before["sample_count"] + 1


def test_background_worker_continues_without_browser_and_cannot_delete_active(tmp_path):
    r, p, _ = selected_recorder(tmp_path)
    r.interval = 0.02
    r.start()
    try:
        sid = r.begin()["id"]
        for _ in range(100):
            if r.details(sid)["sample_count"] >= 2:
                break
            time.sleep(0.02)
        assert r.details(sid)["sample_count"] >= 2
        with pytest.raises(RecordingError):
            r.delete(sid)
        r.finish(sid)
        count = len(p.requests)
        time.sleep(0.1)
        # No future polled samples after the manual recording ends.
        assert r.active is None
        assert r.details(sid)["status"] == "finished"
        assert len(p.requests) <= count + 1  # Allow in-flight request at Finish.
        count = len(p.requests)
        time.sleep(0.1)
        assert len(p.requests) == count
    finally:
        r.close()


def test_storage_guard_preserves_prior_history_and_recovers_same_session(
    tmp_path, clock, monkeypatch
):
    from collections import namedtuple

    r, p, _ = selected_recorder(tmp_path)
    previous = r.begin()["id"]
    advance(r, p, clock, "idle")
    r.finish(previous)
    previous_samples = r.details(previous)["sample_count"]
    active = r.begin()["id"]
    advance(r, p, clock, "active")
    usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr("smart_washer.recordings.shutil.disk_usage", lambda _: usage(100, 99, 1))
    advance(r, p, clock, "active")
    assert r.status()["state"] == "storage_unavailable"
    assert r.active == active
    assert r.details(previous)["sample_count"] == previous_samples
    assert r.details(active)["sample_count"] == 1
    monkeypatch.setattr(
        "smart_washer.recordings.shutil.disk_usage", lambda _: usage(10**10, 0, 10**10)
    )
    advance(r, p, clock, "active")
    assert r.active == active
    assert r.details(active)["sample_count"] == 2
    assert r.details(previous)["sample_count"] == previous_samples
    assert len(r.list()) == 2


def test_finish_and_restart_session_do_not_wait_for_blocked_upstream_or_append_late_result(
    tmp_path,
):
    import threading

    class SlowFirstRead(TraceProvider):
        def __init__(self):
            super().__init__()
            self.entered = threading.Event()
            self.release = threading.Event()
            self.calls = 0

        def device(self, device_id):
            self.calls += 1
            first = self.calls == 1
            if first:
                self.entered.set()
                if not self.release.wait(5):
                    raise ProviderError("Test read timed out")
            return {**super().device(device_id), "oldRequest": first}

    p = SlowFirstRead()
    r, _, _ = selected_recorder(tmp_path, p)
    r.interval = 0.02
    r.start()
    old = r.begin()["id"]
    try:
        assert p.entered.wait(2)
        # Finish is an independent database mutation, not an appliance operation.
        with ThreadPoolExecutor(max_workers=1) as pool:
            done = pool.submit(r.finish, old)
            try:
                assert done.result(timeout=1)["status"] == "finished"
            finally:
                if not done.done():
                    p.release.set()
        new = r.begin()["id"]
        assert new != old
        assert r.details(new)["sample_count"] == 0
        p.release.set()
        for _ in range(100):
            if r.details(new)["sample_count"] >= 1:
                break
            time.sleep(0.02)
        assert r.details(new)["sample_count"] >= 1
        assert r.details(old)["sample_count"] == 0
        assert all(
            not sample["payload"]["raw"]["oldRequest"]
            for sample in read_samples(r, new)
            if "raw" in sample["payload"]
        )
        assert r.active == new
    finally:
        p.release.set()
        r.close()


def test_live_export_pins_sample_watermark_while_writer_continues(tmp_path, clock):
    r, p, _ = selected_recorder(tmp_path)
    sid = r.begin()["id"]
    advance(r, p, clock, "idle")
    advance(r, p, clock, "active")
    stream = iter(r.iter_export(sid))
    first_chunk = next(stream)
    try:
        advance(r, p, clock, "active", subcycle="rinse")
        exported = json.loads(first_chunk + "".join(stream))
    finally:
        stream.close()
    assert exported["sample_count"] == 2
    assert len([s for s in exported["samples"] if "raw" in s["payload"]]) == 2
    assert r.details(sid)["sample_count"] == 3
    assert r.active == sid


def test_backoff_honors_rate_limit_and_recovers_normal_cadence(tmp_path, clock, monkeypatch):
    r, p, _ = selected_recorder(tmp_path)
    sid = r.begin()["id"]
    r.interval = 20
    advance(r, p, clock, "idle")
    normal_device = p.device

    def limited(_):
        raise ProviderError("SmartHQ rate limit.", status_code=429, retry_after=600)

    monkeypatch.setattr(p, "device", limited)
    clock[0] += timedelta(seconds=20)
    last_success = r.status()["lastSuccessfulAt"]
    assert r.poll_once() >= 600
    assert r.status()["lastSuccessfulAt"] == last_success
    failures = [s for s in read_samples(r, sid) if s["kind"] == "error"]
    assert failures[-1]["payload"]["statusCode"] == 429
    assert failures[-1]["payload"]["retryAfterSeconds"] == 600

    def unavailable(_):
        raise ProviderError("SmartHQ unavailable.")

    monkeypatch.setattr(p, "device", unavailable)
    first = r.poll_once()
    second = r.poll_once()
    assert second > first >= r.interval
    # An ongoing outage is one visible gap rather than unbounded duplicates.
    assert len([s for s in read_samples(r, sid) if s["kind"] == "error"]) == 2
    monkeypatch.setattr(p, "device", normal_device)
    assert r.poll_once() == r.interval
    assert r.details(sid)["sample_count"] == 2
    monkeypatch.setattr(p, "device", unavailable)
    assert r.poll_once() == r.interval
    assert r.active == sid


def test_load_fields_migrate_prior_manual_history_and_active_session(tmp_path, clock):
    r, p, household = selected_recorder(tmp_path)
    previous = r.begin()
    previous_id = previous["id"]
    advance(r, p, clock, "idle")
    advance(r, p, clock, "active")
    advance(r, p, clock, "endofcycle", remaining=10)
    r.update(
        previous_id,
        "Prior load",
        [{"name": "Tide", "grams": "29.50"}],
        "Historical assessment",
        previous["revision"],
    )
    r.finish(previous_id)
    r.add_note(previous_id, "Assessment after finishing")
    previous_before = r.details(previous_id)
    previous_samples = read_samples(r, previous_id)
    opened = r.begin()
    active_id = opened["id"]
    advance(r, p, clock, "active")
    active_before = r.details(active_id)
    active_samples = read_samples(r, active_id)
    r.close()
    fields = ("load_grams", "load_fullness", "prewash_odor", "postwash_odor")
    # Recreate the deployed pre-metrics schema without touching any session
    # rows, samples, notes or cycle segments.
    with sqlite3.connect(tmp_path / "recordings.sqlite3") as db:
        for field in fields:
            db.execute(f"ALTER TABLE sessions DROP COLUMN {field}")

    clock[0] += timedelta(seconds=20)
    restarted = Recorder(tmp_path, p, household)
    prior = restarted.details(previous_id)
    assert all(prior[field] is None for field in fields)
    assert prior["product_ratios"] == [{"name": "Tide", "grams_per_1000g": None}]
    for field in (
        "name",
        "notes",
        "products",
        "timestampedNotes",
        "cycles",
        "sample_count",
        "revision",
        "started_at",
        "ended_at",
        "status",
    ):
        assert prior[field] == previous_before[field]
    assert read_samples(restarted, previous_id) == previous_samples
    assert restarted.active == active_id
    active = restarted.details(active_id)
    assert all(active[field] is None for field in fields)
    for field in ("started_at", "expires_at", "status", "sample_count"):
        assert active[field] == active_before[field]
    # Recovery may add a gap observation but must preserve the original payload.
    assert read_samples(restarted, active_id)[: len(active_samples)] == active_samples
    advance(restarted, p, clock, "active", subcycle="rinse")
    assert restarted.details(active_id)["sample_count"] == active_before["sample_count"] + 1
    assert len(restarted.list()) == 2
    restarted.close()


def test_load_attributes_and_current_ratios_survive_recorder_restart(tmp_path, clock):
    r, p, household = selected_recorder(tmp_path)
    opened = r.begin()
    sid = opened["id"]
    advance(r, p, clock, "active")
    original_samples = read_samples(r, sid)
    products = [{"name": "Tide", "grams": "12.70"}, {"name": "FEBU", "grams": None}]
    saved = r.update(
        sid,
        "Measured load",
        products,
        "",
        opened["revision"],
        load_grams="1000.005",
        load_fullness="half",
        prewash_odor="slight",
        postwash_odor=None,
    )
    r.close()
    clock[0] += timedelta(seconds=20)
    restarted = Recorder(tmp_path, p, household)
    restored = restarted.details(sid)
    for field in (
        "load_grams",
        "load_fullness",
        "prewash_odor",
        "postwash_odor",
        "products",
        "product_ratios",
        "revision",
        "started_at",
        "expires_at",
        "sample_count",
    ):
        assert restored[field] == saved[field]
    assert restored["product_ratios"] == [
        {"name": "Tide", "grams_per_1000g": "12.70"},
        {"name": "FEBU", "grams_per_1000g": None},
    ]
    assert restarted.active == sid
    assert read_samples(restarted, sid)[: len(original_samples)] == original_samples
    advance(restarted, p, clock, "active", subcycle="rinse")
    finished = restarted.finish(sid)
    changed = restarted.update(
        sid,
        saved["name"],
        products,
        saved["notes"],
        finished["revision"],
        load_grams="5000",
        postwash_odor="none",
    )
    assert changed["product_ratios"] == [
        {"name": "Tide", "grams_per_1000g": "2.54"},
        {"name": "FEBU", "grams_per_1000g": None},
    ]
    assert changed["load_fullness"] == "half"
    assert changed["prewash_odor"] == "slight"
    assert changed["postwash_odor"] == "none"
    assert changed["status"] == "finished"
    restarted.close()
    recovered = Recorder(tmp_path, p, household)
    exported = json.loads("".join(recovered.iter_export(sid)))
    for field in (
        "load_grams",
        "load_fullness",
        "prewash_odor",
        "postwash_odor",
        "product_ratios",
        "products",
        "sample_count",
        "expires_at",
    ):
        assert exported[field] == changed[field]
    assert recovered.active is None
    recovered.close()
