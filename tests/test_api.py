import base64
import time

import pytest
from fastapi.testclient import TestClient
from test_recordings import TraceProvider

from smart_washer.api import create_app
from smart_washer.household import HouseholdWasher
from smart_washer.recordings import Recorder

ACTION = {"X-Washer-Action": "1"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path, password="")) as client:
        yield client


def test_health_is_ok(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_unknown_path(client):
    assert client.get("/nope").status_code == 404


def test_no_appliance_writes(client):
    assert client.post("/health", headers=ACTION).status_code == 405
    assert client.post("/api/command", headers=ACTION, json={}).status_code == 404
    assert client.post("/api/devices/demo-washer", headers=ACTION, json={}).status_code == 405


def test_fixture_explorer_preserves_raw_and_uncertainty(client):
    assert client.get("/").status_code == 200
    assert client.get("/app.js").status_code == 200
    assert client.get("/api/status").json()["readOnly"]
    listing = client.get("/api/devices").json()
    assert listing["source"] == "mock"
    selected = listing["devices"][0]["deviceId"]
    assert (
        client.put("/api/washer", headers=ACTION, json={"device_id": selected}).status_code == 200
    )
    snap = client.get(f"/api/devices/{selected}").json()
    assert snap["capabilities"]["verifiedWritable"] == 0
    assert snap["raw"]["services"][2]["state"]["unmapped"][:3] == [0, False, None]
    assert snap["capabilities"]["commandAdvertisements"][1]["verified"] is False
    assert client.get("/api/recordings").json() == {"recordings": []}
    assert client.get(f"/api/devices/{selected}/export").json()["deviceId"] == "[redacted]"


def test_automatic_history_records_and_exports_without_http_trigger(tmp_path, monkeypatch):
    provider = TraceProvider()
    household = HouseholdWasher(tmp_path, provider)
    household.select(provider.summary)
    original_start = Recorder.start

    def fast_start(recorder):
        recorder.interval = 0.02
        return original_start(recorder)

    monkeypatch.setattr(Recorder, "start", fast_start)
    with TestClient(
        create_app(tmp_path, provider=provider, password="pass"),
        headers={"Authorization": "Basic " + base64.b64encode(b"washer:pass").decode()},
    ) as client:
        assert client.get("/api/recordings").json() == {"recordings": []}
        provider.set_state("active")
        for _ in range(100):
            records = client.get("/api/recordings").json()["recordings"]
            if records:
                break
            time.sleep(0.02)
        assert len(records) == 1
        sid = records[0]["id"]
        monitor = client.get("/api/status").json()["monitor"]
        assert monitor["activeRecordingId"] == sid
        assert monitor["lastCheckedAt"]
        assert monitor["message"]
        assert monitor["runStatus"]
        assert client.delete(f"/api/recordings/{sid}", headers=ACTION).status_code == 409

        provider.set_state("endofcycle", remaining=35)
        for _ in range(100):
            session = client.get(f"/api/recordings/{sid}").json()
            if session["status"] != "recording":
                break
            time.sleep(0.02)
        assert session["status"] == "completed"
        assert session["origin"] == "automatic"
        assert session["cycle"] == "towels"
        assert session["source"] == "smarthq-v2"
        exported = client.get(f"/api/recordings/{sid}/export").json()
        assert exported["samples"][0]["payload"]["raw"]["deviceId"] == "[redacted]"
        assert client.delete(f"/api/recordings/{sid}").status_code == 403
        assert client.delete(f"/api/recordings/{sid}", headers=ACTION).status_code == 200
        assert client.get("/api/recordings").json() == {"recordings": []}


def test_manual_recording_routes_removed(client):
    assert (
        client.post(
            "/api/recordings", headers=ACTION, json={"device_id": "demo-washer"}
        ).status_code
        == 405
    )
    assert client.post("/api/recordings/unknown/stop", headers=ACTION).status_code == 404


def test_csrf_header_required(client):
    assert client.delete("/api/recordings/unknown").status_code == 403
    assert (
        client.delete(
            "/api/recordings/unknown",
            headers={**ACTION, "Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 403
    )


def test_private_application_auth(tmp_path):
    with TestClient(create_app(tmp_path, password="test-pass")) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/devices").status_code == 401
        auth = "Basic " + base64.b64encode(b"washer:test-pass").decode()
        assert client.get("/api/devices", headers={"Authorization": auth}).status_code == 200


def test_live_mode_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART_WASHER_MODE", "live")
    with pytest.raises(RuntimeError, match="requires SMART_WASHER_APP_PASSWORD"):
        create_app(tmp_path, password="")


def test_oauth_state_bound_and_single_use(tmp_path):
    from urllib.parse import parse_qs, urlparse

    import httpx

    from smart_washer.providers import SmartHQProvider

    calls = []

    def respond(req):
        calls.append(req)
        return httpx.Response(200, json={"access_token": "1/access", "refresh_token": "refresh"})

    provider = SmartHQProvider(
        tmp_path,
        "id",
        "secret",
        "https://testserver/auth/callback",
        httpx.Client(transport=httpx.MockTransport(respond)),
    )
    with TestClient(
        create_app(tmp_path, provider=provider, password="pass"),
        base_url="https://testserver",
        headers={"Authorization": "Basic " + base64.b64encode(b"washer:pass").decode()},
    ) as client:
        begin = client.post("/api/auth/begin", headers=ACTION)
        assert begin.status_code == 200
        state = parse_qs(urlparse(begin.json()["url"]).query)["state"][0]
        bad = client.get(
            "/auth/callback", params={"state": "wrong", "code": "code"}, follow_redirects=False
        )
        assert bad.headers["location"] == "/?auth=failed"
        assert calls == []
        begin = client.post("/api/auth/begin", headers=ACTION)
        state = parse_qs(urlparse(begin.json()["url"]).query)["state"][0]
        good = client.get(
            "/auth/callback", params={"state": state, "code": "code"}, follow_redirects=False
        )
        assert good.headers["location"] == "/?auth=success"
        assert len(calls) == 1
        replay = client.get(
            "/auth/callback", params={"state": state, "code": "code"}, follow_redirects=False
        )
        assert replay.headers["location"] == "/?auth=failed"
        assert len(calls) == 1
        assert "access_token" not in client.get("/api/status").text
        assert client.post("/api/auth/disconnect", headers=ACTION).status_code == 200
        assert not provider.path.exists()


def test_home_is_history_and_connection_only_settings(client):
    from html.parser import HTMLParser

    class Layout(HTMLParser):
        def __init__(self):
            super().__init__()
            self.elements = {}
            self.nav = {}

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if "id" in attrs:
                self.elements[attrs["id"]] = attrs
            if tag == "button" and "data-view" in attrs:
                self.nav[attrs["data-view"]] = attrs

    layout = Layout()
    layout.feed(client.get("/").text)
    assert "hidden" not in layout.elements["recordings"]
    assert "diagnostics-view" not in layout.elements
    assert "explorer" not in layout.elements
    assert "snapshot-export" not in layout.elements
    assert "refresh" not in layout.elements
    assert set(layout.nav) == {"history", "settings"}
    assert layout.nav["history"]["aria-current"] == "page"
    assert "hidden" in layout.elements["settings-view"]
    assert "hidden" in layout.elements["history-settings"]
    assert "authorize" in layout.elements
    assert "disconnect" in layout.elements
    assert "device" in layout.elements
    assert "devices" in layout.elements
    assert "record-export" in layout.elements
    assert "record-detail" in layout.elements
    assert "start-record" not in layout.elements
    assert "cycles-view" not in layout.elements
    assert "home-cards" not in layout.elements
