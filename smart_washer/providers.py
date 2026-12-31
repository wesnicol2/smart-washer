"""Read-only provider boundary. No appliance command API exists here."""

from __future__ import annotations

import copy
import json
import os
import re
import secrets
import threading
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import ClassVar, Protocol
from urllib.parse import quote, urlencode

import httpx

AUTH_ORIGIN = "https://accounts.brillion.geappliances.com"
API_ORIGIN = "https://client.mysmarthq.com"
MAX_RESPONSE = 2 * 1024 * 1024
SOURCE_VERSION = 1


class ProviderError(Exception):
    """A safe, deliberately sanitized integration failure."""

    def __init__(
        self, message: str, *, status_code: int | None = None, retry_after: int | None = None
    ):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


def retry_after_seconds(value: str | None) -> int | None:
    if not value:
        return None
    try:
        if value.isascii() and value.isdigit() and len(value) <= 10:
            return int(value)
        when = parsedate_to_datetime(value)
        if when.tzinfo is not None:
            return max(0, int((when - datetime.now(UTC)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def now() -> str:
    return datetime.now(UTC).isoformat()


def redact(value, *, export=False):
    """Preserve structure and unknown fields; remove credential-shaped keys."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", key.lower())
            sensitive = any(
                word in normalized
                for word in (
                    "password",
                    "passphrase",
                    "accesstoken",
                    "refreshtoken",
                    "clientsecret",
                    "authorization",
                    "apikey",
                    "credential",
                    "privatekey",
                    "wifipassword",
                    "idtoken",
                    "sessiontoken",
                )
            ) or normalized in {"token", "secret", "cookie", "setcookie", "authcode"}
            identifying = normalized in {
                "userid",
                "deviceid",
                "serialnumber",
                "serial",
                "macaddress",
                "mac",
                "email",
                "username",
                "ssid",
                "wifissid",
                "accountid",
                "updid",
                "adapterid",
                "gatewayid",
                "serviceid",
            }
            result[key] = (
                "[redacted]"
                if sensitive or (export and identifying)
                else redact(item, export=export)
            )
        return result
    if isinstance(value, list):
        return [redact(item, export=export) for item in value]
    return value


class Provider(Protocol):
    source: str

    def status(self) -> dict: ...
    def devices(self) -> list[dict]: ...
    def device(self, device_id: str) -> dict: ...


class MockProvider:
    """Synthetic example only, not assertions about the real model."""

    source = "mock"
    device_id = "demo-washer"
    summary: ClassVar = {
        "deviceId": device_id,
        "deviceType": "cloud.smarthq.device.washer",
        "modelNumber": "GFW510SCN2WW",
        "deviceName": "Example washer (simulated)",
    }

    def __init__(self):
        self._reads = 0
        self._lock = threading.Lock()

    def status(self):
        return {
            "connected": True,
            "configured": True,
            "message": "Synthetic fixture; no washer connected.",
        }

    def devices(self):
        return [copy.deepcopy(self.summary)]

    def device(self, device_id):
        if device_id != self.device_id:
            raise ProviderError("Device not found.")
        with self._lock:
            self._reads += 1
            reads = self._reads
        return {
            **self.summary,
            "presence": "online",
            "firmware": {"version": "fixture-1"},
            "alertTypes": ["example.alert.water"],
            "services": [
                {
                    "serviceType": "cloud.smarthq.service.laundry.state.v1",
                    "serviceDeviceType": "cloud.smarthq.device.washer",
                    "domainType": "cloud.smarthq.domain.laundry",
                    "serviceId": "demo-state",
                    "lastSyncTime": now(),
                    "lastStateTime": now(),
                    "state": {
                        "cycle": "cloud.smarthq.type.laundry.cycle.normal",
                        "runStatus": "cloud.smarthq.type.runstatus.idle",
                        "timeRemaining": 0,
                    },
                    "config": {"sampleModes": ["normal", "delicates"]},
                    "supportedCommands": [],
                },
                {
                    "serviceType": "example.setting",
                    "serviceId": "demo-settings",
                    "state": {"temperature": "cold", "extraRinse": False, "soil": None},
                    "config": {"sampleTemperatures": ["cold", "warm", "hot"]},
                    "supportedCommands": ["exampleCommand"],
                },
                {
                    "serviceType": "example.unknown",
                    "serviceId": "demo-unknown",
                    "state": {"unmapped": [0, False, None, {"sampleReadCount": reads}]},
                },
            ],
        }


class SmartHQProvider:
    source = "smarthq-v2"

    def __init__(
        self,
        directory: Path,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        http: httpx.Client | None = None,
    ):
        self.path = directory / "smarthq-token.json"
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.http = http or httpx.Client(timeout=12, follow_redirects=False, trust_env=False)
        self.lock = threading.RLock()
        self.configured = bool(client_id and client_secret and redirect_uri)

    def status(self):
        return {
            "configured": self.configured,
            "connected": self.configured and self.path.exists(),
            "message": "Authorization stored; refresh device list to verify connection."
            if self.path.exists()
            else "Authorize SmartHQ to discover devices.",
        }

    def auth_url(self, state: str) -> str:
        if not self.configured:
            raise ProviderError("Configure the SmartHQ OAuth client and callback first.")
        return (
            AUTH_ORIGIN
            + "/oauth2/auth?"
            + urlencode(
                {
                    "response_type": "code",
                    "client_id": self.client_id,
                    "redirect_uri": self.redirect_uri,
                    "access_type": "offline",
                    "state": state,
                }
            )
        )

    def _read_json(self, method, url, **kwargs):
        # Never include upstream response bodies or exception strings in errors.
        try:
            with self.http.stream(method, url, **kwargs) as response:
                if not response.is_success:
                    raise ProviderError(
                        f"SmartHQ returned HTTP {response.status_code}.",
                        status_code=response.status_code,
                        retry_after=retry_after_seconds(response.headers.get("Retry-After")),
                    )
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_RESPONSE:
                        raise ProviderError("SmartHQ response exceeded the size limit.")
            value = json.loads(raw)
        except (httpx.HTTPError, ValueError, UnicodeError, RecursionError):
            raise ProviderError("SmartHQ connection or response failed.") from None
        if not isinstance(value, dict):
            raise ProviderError("Unexpected SmartHQ response shape.")
        return value

    def _exchange(self, fields: dict):
        payload = self._read_json(
            "POST",
            AUTH_ORIGIN + "/oauth2/token",
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                **fields,
            },
        )
        try:
            if not isinstance(payload["access_token"], str) or not payload["access_token"]:
                raise ValueError
            if not isinstance(payload["refresh_token"], str) or not payload["refresh_token"]:
                raise ValueError
            expires = int(payload.get("expires_in", 3600))
            if expires <= 0:
                raise ValueError
            token = {
                "access_token": payload["access_token"],
                "refresh_token": payload["refresh_token"],
                "expires_at": time.time() + expires,
            }
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ProviderError("SmartHQ did not return a usable offline token.") from None
        tmp = self.path.with_name(".oauth-" + secrets.token_hex(12))
        try:
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                json.dump(token, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError:
            raise ProviderError("Unable to save authorization securely.") from None
        finally:
            tmp.unlink(missing_ok=True)
        return token

    def authorize(self, code: str):
        if not self.configured:
            raise ProviderError("SmartHQ client is not configured.")
        with self.lock:
            self._exchange(
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.redirect_uri,
                }
            )

    def disconnect(self):
        with self.lock:
            self.path.unlink(missing_ok=True)

    def _token(self, *, force: bool = False):
        if not self.configured:
            raise ProviderError("SmartHQ client is not configured.")
        with self.lock:
            try:
                token = json.loads(self.path.read_text())
                if not force and token["expires_at"] > time.time() + 60:
                    return token["access_token"]
                refresh = token["refresh_token"]
            except (OSError, KeyError, ValueError, TypeError):
                raise ProviderError("Authorize SmartHQ first.") from None
            # Rotation makes a timeout ambiguous. Remove the old token BEFORE exchange:
            # it cannot be silently retried; explicitly reauthorize after a failed refresh.
            self.path.unlink(missing_ok=True)
            try:
                return self._exchange({"grant_type": "refresh_token", "refresh_token": refresh})[
                    "access_token"
                ]
            except ProviderError:
                raise ProviderError("SmartHQ refresh failed. Reauthorize the account.") from None

    def _get(self, path, **kwargs):
        with self.lock:
            token = self._token()
            try:
                return self._read_json(
                    "GET", API_ORIGIN + path, headers={"Authorization": f"Bearer {token}"}, **kwargs
                )
            except ProviderError as error:
                if error.status_code != 401:
                    raise
                # Only retry an idempotent read once after an explicit invalid-token
                # response. Ambiguous refresh failures still require reauthorization.
                token = self._token(force=True)
                try:
                    return self._read_json(
                        "GET",
                        API_ORIGIN + path,
                        headers={"Authorization": f"Bearer {token}"},
                        **kwargs,
                    )
                except ProviderError as retry_error:
                    if retry_error.status_code == 401:
                        self.path.unlink(missing_ok=True)
                        raise ProviderError(
                            "SmartHQ authorization rejected. Reauthorize the account."
                        ) from None
                    raise

    def devices(self):
        # List pagination is bounded; fail explicitly rather than implying completeness.
        results = []
        seen_ids = set()
        page = None
        for _ in range(100):
            payload = self._get(
                "/v2/device", **({"params": {"page": page}} if page is not None else {})
            )
            entries = payload.get("devices")
            if not isinstance(entries, list) or not all(
                isinstance(entry, dict) for entry in entries
            ):
                raise ProviderError("Unexpected SmartHQ device list.")
            for entry in entries:
                identity = entry.get("deviceId")
                if not isinstance(identity, str) or identity in seen_ids:
                    raise ProviderError("SmartHQ device pagination incomplete.")
                seen_ids.add(identity)
                results.append(entry)
            total = payload.get("total")
            if not isinstance(total, int) or len(results) >= total:
                return redact(results)
            current_page = payload.get("page")
            if not entries or not isinstance(current_page, int):
                break
            page = current_page + 1
        raise ProviderError("SmartHQ device pagination incomplete.")

    def device(self, device_id):
        if not 0 < len(device_id) <= 256 or not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9_.:-]*", device_id
        ):
            raise ProviderError("Invalid device identifier.")
        payload = self._get("/v2/device/" + quote(device_id, safe=""))
        if payload.get("deviceId") != device_id:
            raise ProviderError("Unexpected SmartHQ device identity.")
        return redact(payload)


def snapshot(provider: Provider, device_id: str) -> dict:
    response = provider.device(device_id)
    if not isinstance(response, dict) or response.get("deviceId") != device_id:
        raise ProviderError("Unexpected device response or identity.")
    raw = redact(response)
    return {
        "schemaVersion": SOURCE_VERSION,
        "source": provider.source,
        "receivedAt": now(),
        "deviceId": device_id,
        "raw": raw,
    }


def capability_summary(raw: dict):
    """Count explicit service advertisements, never infer verified writability."""
    services = raw.get("services", [])
    if not isinstance(services, list):
        services = []
    commands = [
        {
            "serviceId": service.get("serviceId"),
            "serviceType": service.get("serviceType"),
            "advertised": service["supportedCommands"],
            "verified": False,
        }
        for service in services
        if isinstance(service, dict) and "supportedCommands" in service
    ]
    return {"serviceCount": len(services), "commandAdvertisements": commands, "verifiedWritable": 0}
