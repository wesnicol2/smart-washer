import sqlite3
import time

from smart_washer.providers import MockProvider
from smart_washer.recordings import Recorder


def test_restart_marks_interrupted(tmp_path):
    r = Recorder(tmp_path, MockProvider())
    with sqlite3.connect(r.path) as db:
        db.execute(
            "INSERT INTO sessions VALUES ('old','demo-washer','mock','2026-01-01',NULL,'recording')"
        )
    restarted = Recorder(tmp_path, MockProvider())
    assert restarted.details("old")["status"] == "interrupted"


def test_capture_continues_without_client(tmp_path):
    r = Recorder(tmp_path, MockProvider())
    r.interval = 0.02
    sid = r.start("demo-washer")
    try:
        for _ in range(100):
            if len(r.details(sid)["samples"]) >= 3:
                break
            time.sleep(0.02)
        assert len(r.details(sid)["samples"]) >= 3
    finally:
        r.close()
    assert r.details(sid)["samples"][-1]["kind"] == "final"
