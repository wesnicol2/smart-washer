import json
import time

import httpx
import pytest

from smart_washer.providers import ProviderError, SmartHQProvider, redact


def test_redaction_preserves_unknowns():
    raw = {
        "some": [None, False, 0, {"unknown": 7, "access_token": "x"}],
        "deviceId": "device",
        "extraRinse": False,
        "clientSecret": "secret",
    }
    assert redact(raw)["some"] == [None, False, 0, {"unknown": 7, "access_token": "[redacted]"}]
    assert redact(raw, export=True)["deviceId"] == "[redacted]"
    assert redact(raw)["clientSecret"] == "[redacted]"


def test_oauth_and_get_only(tmp_path):
    seen = []

    def request(req):
        seen.append((req.method, req.url.path))
        if req.url.path == "/oauth2/token":
            assert req.method == "POST"
            assert "client_secret=secret" in req.content.decode()
            return httpx.Response(
                200,
                json={"access_token": "1/example", "refresh_token": "refresh", "expires_in": 3600},
            )
        assert req.headers["Authorization"] == "Bearer 1/example"
        if req.url.path == "/v2/device":
            return httpx.Response(200, json={"devices": [{"deviceId": "demo"}], "total": 1})
        return httpx.Response(200, json={"deviceId": "demo", "services": [{"unknown": 5}]})

    client = httpx.Client(transport=httpx.MockTransport(request))
    p = SmartHQProvider(tmp_path, "id", "secret", "https://localhost/auth/callback", client)
    assert "access_type=offline" in p.auth_url("state")
    p.authorize("code")
    assert p.path.stat().st_mode & 0o777 == 0o600
    assert p.devices() == [{"deviceId": "demo"}]
    assert p.device("demo")["services"] == [{"unknown": 5}]
    assert seen == [("POST", "/oauth2/token"), ("GET", "/v2/device"), ("GET", "/v2/device/demo")]
    p.disconnect()
    assert not p.path.exists()


def test_refresh_rotates_and_ambiguous_failure_not_retried(tmp_path):
    requests = []
    fail = False

    def request(req):
        requests.append(req)
        if fail:
            raise httpx.ReadTimeout("secret", request=req)
        return httpx.Response(
            200, json={"access_token": "new", "refresh_token": "new-refresh", "expires_in": 3600}
        )

    p = SmartHQProvider(
        tmp_path,
        "id",
        "secret",
        "https://localhost/auth/callback",
        httpx.Client(transport=httpx.MockTransport(request)),
    )
    p.path.write_text(
        json.dumps(
            {"access_token": "old", "refresh_token": "old-refresh", "expires_at": time.time() - 1}
        )
    )
    assert p._token() == "new"
    assert "refresh_token=old-refresh" in requests[0].content.decode()
    assert json.loads(p.path.read_text())["refresh_token"] == "new-refresh"
    p.path.write_text(
        json.dumps(
            {"access_token": "new", "refresh_token": "new-refresh", "expires_at": time.time() - 1}
        )
    )
    fail = True
    with pytest.raises(ProviderError, match="Reauthorize"):
        p._token()
    with pytest.raises(ProviderError, match="Authorize"):
        p._token()
    assert len(requests) == 2


def test_error_body_never_leaks(tmp_path):
    p = SmartHQProvider(
        tmp_path,
        "id",
        "secret",
        "https://localhost/auth/callback",
        httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(400, text="secret-token"))
        ),
    )
    with pytest.raises(ProviderError, match="HTTP 400") as exc:
        p.authorize("code")
    assert "secret-token" not in str(exc.value)


def test_retry_after_is_safe_and_exposes_rate_limit_to_recorder(tmp_path):
    def request(req):
        if req.url.path == "/oauth2/token":
            return httpx.Response(
                200, json={"access_token": "token", "refresh_token": "refresh", "expires_in": 3600}
            )
        return httpx.Response(429, headers={"Retry-After": "90"}, content=b"private body")

    p = SmartHQProvider(
        tmp_path,
        "id",
        "secret",
        "https://localhost/auth/callback",
        httpx.Client(transport=httpx.MockTransport(request)),
    )
    p.authorize("code")
    with pytest.raises(ProviderError) as error:
        p.device("demo")
    assert error.value.status_code == 429
    assert error.value.retry_after == 90
    assert "private body" not in str(error.value)


def test_explicit_401_refreshes_once_then_requires_reauthorization(tmp_path):
    exchanges = []
    reads = []

    def request(req):
        if req.url.path == "/oauth2/token":
            exchanges.append(req.content)
            return httpx.Response(
                200, json={"access_token": "new", "refresh_token": "refresh", "expires_in": 3600}
            )
        reads.append(req)
        return httpx.Response(401)

    p = SmartHQProvider(
        tmp_path,
        "id",
        "secret",
        "https://localhost/auth/callback",
        httpx.Client(transport=httpx.MockTransport(request)),
    )
    p.authorize("code")
    with pytest.raises(ProviderError, match="Reauthorize"):
        p.device("demo")
    assert len(exchanges) == 2 and len(reads) == 2
    assert not p.path.exists()
