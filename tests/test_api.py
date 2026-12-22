import base64
import time

import pytest
from fastapi.testclient import TestClient

from smart_washer.api import create_app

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


def test_explicit_recording_and_export(client):
    assert (
        client.put("/api/washer", headers=ACTION, json={"device_id": "demo-washer"}).status_code
        == 200
    )
    start = client.post("/api/recordings", json={"device_id": "demo-washer"}, headers=ACTION)
    assert start.status_code == 201
    sid = start.json()["id"]
    assert (
        client.post(
            "/api/recordings", json={"device_id": "demo-washer"}, headers=ACTION
        ).status_code
        == 409
    )
    assert client.delete(f"/api/recordings/{sid}", headers=ACTION).status_code == 409
    assert client.post(f"/api/recordings/{sid}/stop", headers=ACTION).status_code == 200
    for _ in range(100):
        session = client.get(f"/api/recordings/{sid}").json()
        if session["status"] != "recording":
            break
        time.sleep(0.02)
    assert session["status"] == "completed"
    assert [sample["kind"] for sample in session["samples"]] == ["initial", "final"]
    assert session["source"] == "mock"
    exported = client.get(f"/api/recordings/{sid}/export").json()
    assert exported["samples"][0]["payload"]["raw"]["deviceId"] == "[redacted]"
    assert client.delete(f"/api/recordings/{sid}", headers=ACTION).status_code == 200
    assert client.get("/api/recordings").json() == {"recordings": []}


def test_csrf_header_required(client):
    assert client.post("/api/recordings", json={"device_id": "demo-washer"}).status_code == 403
    assert (
        client.post(
            "/api/recordings",
            headers={**ACTION, "Sec-Fetch-Site": "cross-site"},
            json={"device_id": "demo-washer"},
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


def test_home_defaults_to_simple_dashboard_with_advanced_views_hidden(client):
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
    assert "hidden" not in layout.elements["home-view"]
    for view in ("cycles-view", "recordings", "diagnostics-view"):
        assert "hidden" in layout.elements[view]
    assert set(layout.nav) == {"home", "cycles", "history", "diagnostics"}
    assert layout.nav["home"]["aria-current"] == "page"
    assert "home-cards" in layout.elements
    assert "disabled" in layout.elements["start-record"]
