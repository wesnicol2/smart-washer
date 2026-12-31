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


def test_manual_history_starts_immediately_and_captures_without_http_polling(tmp_path, monkeypatch):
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
        provider.set_state("active")
        time.sleep(0.1)
        assert client.get("/api/recordings").json() == {"recordings": []}
        assert provider.requests == []
        opened = client.post("/api/recordings", headers=ACTION)
        assert opened.status_code == 200
        sid = opened.json()["id"]
        assert opened.json()["origin"] == "manual"
        assert opened.json()["status"] == "recording"
        assert client.post("/api/recordings", headers=ACTION).json()["id"] == sid
        # No browser/API access needed between these calls.
        time.sleep(0.12)
        session = client.get(f"/api/recordings/{sid}").json()
        assert session["sample_count"] >= 2
        monitor = client.get("/api/status").json()["monitor"]
        assert monitor["activeRecordingId"] == sid
        assert monitor["lastCheckedAt"]
        assert monitor["lastSuccessfulAt"]
        assert monitor["message"]
        assert "samples" not in session
        page = client.get(f"/api/recordings/{sid}/samples", params={"limit": 1}).json()
        assert len(page["samples"]) == 1
        assert page["hasMore"]
        page2 = client.get(
            f"/api/recordings/{sid}/samples",
            params={"after": page["nextCursor"], "limit": 1},
        ).json()
        assert len(page2["samples"]) == 1
        assert page2["samples"][0]["id"] > page["samples"][0]["id"]
        assert client.delete(f"/api/recordings/{sid}", headers=ACTION).status_code == 409

        exported = client.get(f"/api/recordings/{sid}/export")
        assert exported.status_code == 200
        assert exported.headers["content-disposition"].startswith("attachment;")
        assert exported.json()["status"] == "recording"
        assert exported.json()["samples"][0]["payload"]["raw"]["deviceId"] == "[redacted]"
        assert client.get(f"/api/recordings/{sid}").json()["status"] == "recording"

        provider.set_state("endofcycle", remaining=35)
        for _ in range(100):
            session = client.get(f"/api/recordings/{sid}").json()
            if session["cycles"] and session["cycles"][0]["status"] == "completed":
                break
            time.sleep(0.02)
        assert session["cycles"][0]["status"] == "completed"
        assert session["status"] == "recording"
        finish = client.post(f"/api/recordings/{sid}/finish", headers=ACTION)
        assert finish.status_code == 200
        assert finish.json()["status"] == "finished"
        assert (
            client.post(f"/api/recordings/{sid}/finish", headers=ACTION).json()["ended_at"]
            == finish.json()["ended_at"]
        )
        assert client.delete(f"/api/recordings/{sid}").status_code == 403
        assert client.delete(f"/api/recordings/{sid}", headers=ACTION).status_code == 200
        assert client.get("/api/recordings").json() == {"recordings": []}


def test_start_requires_selected_washer_and_old_stop_route_removed(client):
    assert client.post("/api/recordings", headers=ACTION).status_code == 409
    assert client.get("/api/recordings").json() == {"recordings": []}
    assert client.post("/api/recordings/unknown/stop", headers=ACTION).status_code == 404


def test_session_metadata_optimistic_revision_and_timestamp_notes(client):
    assert (
        client.put("/api/washer", headers=ACTION, json={"device_id": "demo-washer"}).status_code
        == 200
    )
    opening = client.post("/api/recordings", headers=ACTION).json()
    sid = opening["id"]
    payload = {
        "revision": opening["revision"],
        "name": "Wes' darks",
        "products": [
            {"name": "Tide", "grams": "12.50"},
            {"name": "FEBU", "grams": None},
            {"name": "Zero", "grams": 0},
        ],
        "notes": "Example notes",
    }
    result = client.put(f"/api/recordings/{sid}", headers=ACTION, json=payload)
    assert result.status_code == 200
    saved = result.json()
    assert saved["revision"] == opening["revision"] + 1
    assert saved["name"] == payload["name"]
    assert saved["notes"] == payload["notes"]
    assert saved["products"][0]["grams"] == "12.50"
    assert saved["products"][1]["grams"] is None
    assert saved["products"][2]["grams"] == "0"
    assert client.put(f"/api/recordings/{sid}", headers=ACTION, json=payload).status_code == 409
    note = client.post(
        f"/api/recordings/{sid}/notes", headers=ACTION, json={"text": "Started rinse"}
    )
    assert note.status_code == 200
    assert note.json()["timestampedNotes"][0]["text"] == "Started rinse"
    assert note.json()["timestampedNotes"][0]["created_at"]
    assert (
        client.post(f"/api/recordings/{sid}/finish", headers=ACTION).json()["status"] == "finished"
    )
    final = client.get(f"/api/recordings/{sid}").json()
    assert final["timestampedNotes"][0]["text"] == "Started rinse"
    # Historical metadata remains editable after recording ends.
    payload["revision"] = final["revision"]
    payload["name"] = "Corrected name"
    update = client.put(f"/api/recordings/{sid}", headers=ACTION, json=payload)
    assert update.status_code == 200
    assert update.json()["name"] == "Corrected name"
    assert update.json()["status"] == "finished"


@pytest.mark.parametrize("grams", [-1, "-0.01", "NaN", "Infinity", True, "abc", "0.1234567"])
def test_invalid_grams_rejected_without_revision_change(client, grams):
    assert (
        client.put("/api/washer", headers=ACTION, json={"device_id": "demo-washer"}).status_code
        == 200
    )
    opened = client.post("/api/recordings", headers=ACTION).json()
    response = client.put(
        f"/api/recordings/{opened['id']}",
        headers=ACTION,
        json={
            "name": "Test",
            "products": [{"name": "Tide", "grams": grams}],
            "notes": "",
            "revision": opened["revision"],
        },
    )
    assert response.status_code == 422
    assert client.get(f"/api/recordings/{opened['id']}").json()["revision"] == opened["revision"]


def test_sample_pagination_validates_parameters(client):
    assert (
        client.put("/api/washer", headers=ACTION, json={"device_id": "demo-washer"}).status_code
        == 200
    )
    sid = client.post("/api/recordings", headers=ACTION).json()["id"]
    for params in ({"after": -1}, {"limit": 0}, {"limit": 201}):
        assert client.get(f"/api/recordings/{sid}/samples", params=params).status_code == 422


def test_csrf_header_required(client):
    assert client.delete("/api/recordings/unknown").status_code == 403
    assert client.post("/api/recordings").status_code == 403
    assert client.put("/api/recordings/unknown", json={}).status_code == 403
    assert client.post("/api/recordings/unknown/finish").status_code == 403
    assert client.post("/api/recordings/unknown/notes", json={"text": "note"}).status_code == 403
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
    assert "start-session" in layout.elements
    assert "metadata-form" in layout.elements
    assert "record-finish" in layout.elements
    assert "cycle-filter" in layout.elements
    assert "load-more-samples" in layout.elements
    assert "start-record" not in layout.elements
    assert "cycles-view" not in layout.elements
    assert "home-cards" not in layout.elements


def test_active_session_blocks_disconnect_but_allows_reauthorization(tmp_path):
    from urllib.parse import parse_qs, urlparse

    import httpx

    from smart_washer.providers import SmartHQProvider

    selected = TraceProvider()
    token_exchange_count = 0

    def respond(req):
        nonlocal token_exchange_count
        if req.url.path == "/oauth2/token":
            token_exchange_count += 1
            return httpx.Response(
                200, json={"access_token": "test-token", "refresh_token": "test-refresh"}
            )
        if req.url.path == "/v2/device/demo-washer":
            return httpx.Response(200, json=selected.device("demo-washer"))
        return httpx.Response(404)

    provider = SmartHQProvider(
        tmp_path,
        "id",
        "secret",
        "https://testserver/auth/callback",
        httpx.Client(transport=httpx.MockTransport(respond)),
    )
    provider.authorize("test-code")
    household = HouseholdWasher(tmp_path, provider)
    household.select(selected.summary)
    with TestClient(
        create_app(tmp_path, provider=provider, password="pass"),
        base_url="https://testserver",
        headers={"Authorization": "Basic " + base64.b64encode(b"washer:pass").decode()},
    ) as client:
        sid = client.post("/api/recordings", headers=ACTION).json()["id"]
        assert client.post("/api/auth/disconnect", headers=ACTION).status_code == 409
        assert provider.path.exists()
        begin = client.post("/api/auth/begin", headers=ACTION)
        state = parse_qs(urlparse(begin.json()["url"]).query)["state"][0]
        completed = client.get(
            "/auth/callback", params={"state": state, "code": "new-code"}, follow_redirects=False
        )
        assert completed.headers["location"] == "/?auth=success"
        assert token_exchange_count == 2
        assert client.get("/api/recordings/" + sid).json()["status"] == "recording"
        assert client.get("/api/status").json()["monitor"]["activeRecordingId"] == sid
        assert client.post(f"/api/recordings/{sid}/finish", headers=ACTION).status_code == 200
        assert client.post("/api/auth/disconnect", headers=ACTION).status_code == 200
        assert not provider.path.exists()
        assert client.get("/api/status").json()["washer"] is None


def test_load_metadata_ratio_edits_and_export(client):
    assert (
        client.put("/api/washer", headers=ACTION, json={"device_id": "demo-washer"}).status_code
        == 200
    )
    opened = client.post("/api/recordings", headers=ACTION).json()
    sid = opened["id"]
    url = f"/api/recordings/{sid}"
    fields = ("load_grams", "load_fullness", "prewash_odor", "postwash_odor")
    assert all(opened[field] is None for field in fields)
    assert opened["product_ratios"] == []
    payload = {
        "revision": opened["revision"],
        "name": "Measured load",
        "products": [
            {"name": "Tide", "grams": "10.03"},
            {"name": "Unknown quantity", "grams": None},
            {"name": "Zero quantity", "grams": "0"},
        ],
        "notes": "Mixed load",
        "load_grams": "3333.25",
        "load_fullness": "threequarters",
        "prewash_odor": "moderate",
        "postwash_odor": None,
    }
    response = client.put(url, headers=ACTION, json=payload)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert all(saved[field] == payload[field] for field in fields)
    assert saved["products"] == payload["products"]
    assert saved["product_ratios"] == [
        {"name": "Tide", "grams_per_1000g": "3.01"},
        {"name": "Unknown quantity", "grams_per_1000g": None},
        {"name": "Zero quantity", "grams_per_1000g": "0.00"},
    ]
    assert saved["revision"] == opened["revision"] + 1
    assert saved["status"] == "recording"
    assert saved["started_at"] == opened["started_at"]
    assert saved["expires_at"] == opened["expires_at"]
    assert client.put(url, headers=ACTION, json=payload).status_code == 409
    assert client.get(url).json()["load_grams"] == "3333.25"
    assert client.get("/api/recordings").json()["recordings"][0]["load_grams"] == "3333.25"

    # Older clients omit the added fields. Updating names or products must
    # never clear already recorded attributes.
    old_payload = {key: value for key, value in payload.items() if key not in fields}
    old_payload["revision"] = saved["revision"]
    old_payload["name"] = "Updated name"
    revised = client.put(url, headers=ACTION, json=old_payload).json()
    assert all(revised[field] == saved[field] for field in fields)
    assert revised["product_ratios"] == saved["product_ratios"]

    # The outcome may be provided only after the final cycle has completed.
    finished = client.post(url + "/finish", headers=ACTION).json()
    postwash_payload = {
        **old_payload,
        "revision": finished["revision"],
        "postwash_odor": "none",
    }
    outcome = client.put(url, headers=ACTION, json=postwash_payload).json()
    assert outcome["status"] == "finished"
    assert outcome["ended_at"] == finished["ended_at"]
    assert outcome["postwash_odor"] == "none"
    assert outcome["prewash_odor"] == "moderate"
    assert outcome["sample_count"] == finished["sample_count"]
    assert outcome["products"] == payload["products"]
    exported = client.get(url + "/export").json()
    for field in (*fields, "products", "product_ratios"):
        assert exported[field] == outcome[field]

    # An explicit null means clear the observation, not a zero load or "none"
    # odor. Unknown weights must produce unknown ratios even for 0 g products.
    clear = {
        **old_payload,
        "revision": outcome["revision"],
        **dict.fromkeys(fields),
    }
    cleared = client.put(url, headers=ACTION, json=clear).json()
    assert all(cleared[field] is None for field in fields)
    assert cleared["product_ratios"] == [
        {"name": row["name"], "grams_per_1000g": None} for row in payload["products"]
    ]
    assert cleared["products"] == payload["products"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("load_grams", True),
        ("load_grams", False),
        ("load_grams", 0),
        ("load_grams", "-0.1"),
        ("load_grams", "NaN"),
        ("load_grams", "Infinity"),
        ("load_grams", "0.1234567"),
        ("load_grams", "1234567890123"),
        ("load_grams", "a lot"),
        ("load_fullness", "unknown"),
        ("load_fullness", 1),
        ("prewash_odor", "bad"),
        ("postwash_odor", "not recorded"),
        ("postwash_odor", False),
    ],
)
def test_invalid_load_metadata_rejected_without_changing_revision(client, field, value):
    response = client.put("/api/washer", headers=ACTION, json={"device_id": "demo-washer"})
    assert response.status_code == 200
    opened = client.post("/api/recordings", headers=ACTION).json()
    url = f"/api/recordings/{opened['id']}"
    payload = {
        "name": "Measured load",
        "products": [],
        "notes": "",
        "revision": opened["revision"],
        field: value,
    }
    result = client.put(url, headers=ACTION, json=payload)
    assert result.status_code == 422, result.text
    after = client.get(url).json()
    assert after["revision"] == opened["revision"]
    assert after[field] is None
