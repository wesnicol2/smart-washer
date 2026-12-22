from fastapi.testclient import TestClient

from smart_washer.api import create_app
from smart_washer.providers import MockProvider

ACTION = {"X-Washer-Action": "1"}
FIRST = "demo-washer"
SECOND = "other-washer"


class SeveralAppliances(MockProvider):
    def devices(self):
        return [
            *super().devices(),
            {**self.summary, "deviceId": SECOND, "deviceName": "Another washer"},
            {
                "deviceId": "dryer",
                "deviceName": "Dryer",
                "deviceType": "cloud.smarthq.device.dryer",
            },
        ]

    def device(self, device_id):
        value = super().device(FIRST)
        return {**value, "deviceId": device_id}


def choose(client, device_id=FIRST):
    return client.put("/api/washer", headers=ACTION, json={"device_id": device_id})


def test_shared_selection_persists_and_requires_explicit_setup(tmp_path):
    app = create_app(tmp_path, provider=SeveralAppliances(), password="")
    with TestClient(app) as owner, TestClient(app) as partner:
        assert owner.get("/api/status").json()["washer"] is None
        assert owner.get(f"/api/devices/{FIRST}").status_code == 409
        ids = [d["deviceId"] for d in owner.get("/api/devices").json()["devices"]]
        assert ids == [FIRST, SECOND]
        assert choose(owner, "dryer").status_code == 404
        assert choose(owner, "missing").status_code == 404
        assert choose(owner).status_code == 200
        assert partner.get("/api/status").json()["washer"]["deviceId"] == FIRST
        assert partner.get(f"/api/devices/{FIRST}").status_code == 200
        assert partner.get(f"/api/devices/{SECOND}").status_code == 409
        assert partner.get(f"/api/devices/{SECOND}/export").status_code == 409

    with TestClient(create_app(tmp_path, provider=SeveralAppliances(), password="")) as new_client:
        assert new_client.get("/api/status").json()["washer"]["deviceId"] == FIRST
        assert new_client.get(f"/api/devices/{FIRST}").status_code == 200
        assert choose(new_client, SECOND).status_code == 200
        assert new_client.get(f"/api/devices/{FIRST}").status_code == 409
        assert new_client.get(f"/api/devices/{SECOND}").status_code == 200


def test_recording_is_bound_to_authoritative_selection(tmp_path):
    with TestClient(create_app(tmp_path, provider=SeveralAppliances(), password="")) as client:
        assert (
            client.post("/api/recordings", headers=ACTION, json={"device_id": FIRST}).status_code
            == 409
        )
        assert choose(client).status_code == 200
        assert (
            client.post("/api/recordings", headers=ACTION, json={"device_id": SECOND}).status_code
            == 409
        )
        started = client.post("/api/recordings", headers=ACTION, json={"device_id": FIRST})
        assert started.status_code == 201
        assert choose(client, SECOND).status_code == 409
        assert client.get("/api/status").json()["washer"]["deviceId"] == FIRST
        client.post(f"/api/recordings/{started.json()['id']}/stop", headers=ACTION)


def test_selection_isolated_by_provider_and_mutation_protected(tmp_path):
    with TestClient(create_app(tmp_path, provider=SeveralAppliances(), password="")) as client:
        assert client.put("/api/washer", json={"device_id": FIRST}).status_code == 403
        assert choose(client).status_code == 200
    live = SeveralAppliances()
    live.source = "smarthq-v2"
    with TestClient(create_app(tmp_path, provider=live, password="pass")) as client:
        assert client.get("/api/status").status_code == 401
        assert (
            client.put("/api/washer", headers=ACTION, json={"device_id": FIRST}).status_code == 401
        )
        assert client.get("/api/status", auth=("washer", "pass")).json()["washer"] is None
        response = client.put(
            "/api/washer", headers=ACTION, json={"device_id": SECOND}, auth=("washer", "pass")
        )
        assert response.status_code == 200
    with TestClient(create_app(tmp_path, provider=SeveralAppliances(), password="")) as client:
        assert client.get("/api/status").json()["washer"]["deviceId"] == FIRST
