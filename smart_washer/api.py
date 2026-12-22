"""Phase 1: authenticated, read-only Smart Washer web application."""

from __future__ import annotations

import argparse
import base64
import binascii
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from smart_washer.household import HouseholdWasher, washer_candidate
from smart_washer.providers import (
    MockProvider,
    Provider,
    ProviderError,
    SmartHQProvider,
    capability_summary,
    redact,
    snapshot,
)
from smart_washer.recordings import Recorder, RecordingError

STATIC = Path(__file__).with_name("web")


class DeviceSelection(BaseModel):
    device_id: str = Field(min_length=1, max_length=256)


def create_app(
    directory: Path | None = None,
    provider: Provider | None = None,
    password: str | None = None,
    interval: int | None = None,
):
    mode = os.getenv("SMART_WASHER_MODE", "mock").lower()
    if mode not in {"mock", "live"}:
        raise RuntimeError("SMART_WASHER_MODE must be mock or live.")
    data = directory or Path(os.getenv("SMART_WASHER_DATA", "data"))
    password = password if password is not None else os.getenv("SMART_WASHER_APP_PASSWORD", "")
    interval = (
        interval if interval is not None else int(os.getenv("SMART_WASHER_POLL_SECONDS", "20"))
    )
    if not 5 <= interval <= 300:
        raise RuntimeError("SMART_WASHER_POLL_SECONDS must be between 5 and 300.")
    if (mode == "live" or (provider and provider.source != "mock")) and not password:
        raise RuntimeError("Live mode requires SMART_WASHER_APP_PASSWORD.")
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    if provider is None:
        if mode == "mock":
            provider = MockProvider()
        else:
            redirect = os.getenv("SMART_WASHER_REDIRECT_URI", "")
            if redirect:
                parsed = urlsplit(redirect)
                if (
                    parsed.scheme != "https"
                    or not parsed.hostname
                    or parsed.username
                    or parsed.query
                    or parsed.fragment
                    or parsed.path != "/auth/callback"
                ):
                    raise RuntimeError("Use the exact private HTTPS /auth/callback URL.")
            provider = SmartHQProvider(
                data,
                os.getenv("SMART_WASHER_CLIENT_ID", ""),
                os.getenv("SMART_WASHER_CLIENT_SECRET", ""),
                redirect,
            )
    recorder = Recorder(data, provider, interval)
    household = HouseholdWasher(data, provider)
    states: dict[str, float] = {}
    state_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(_app):
        yield
        recorder.close()

    app = FastAPI(
        title="Smart Washer",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def security(request: Request, call_next):
        if request.url.path != "/health":
            if password:
                try:
                    header = request.headers.get("authorization", "")
                    scheme, encoded = header.split(" ", 1)
                    supplied = base64.b64decode(encoded, validate=True).decode("utf-8")
                    expected = f"washer:{password}"
                    valid = scheme.lower() == "basic" and secrets.compare_digest(
                        supplied.encode(), expected.encode()
                    )
                except (ValueError, UnicodeError, binascii.Error):
                    valid = False
                if not valid:
                    return JSONResponse(
                        {"error": "Application authentication required."},
                        401,
                        headers={
                            "WWW-Authenticate": 'Basic realm="Smart Washer", charset="UTF-8"',
                            "Cache-Control": "no-store",
                        },
                    )
            # A custom header is not sendable by a cross-origin form; CORS is disabled.
            # Sec-Fetch-Site also blocks requests from other sites when sent by browsers.
            if request.method not in {"GET", "HEAD", "OPTIONS"} and (
                request.headers.get("x-washer-action") != "1"
                or request.headers.get("sec-fetch-site") == "cross-site"
            ):
                return JSONResponse({"error": "Missing same-origin action header."}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    @app.exception_handler(ProviderError)
    def provider_error(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=502)

    @app.exception_handler(RecordingError)
    def recording_error(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=409)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/")
    def home():
        return FileResponse(STATIC / "index.html")

    @app.get("/app.js")
    def javascript():
        return FileResponse(STATIC / "app.js", media_type="application/javascript")

    @app.get("/style.css")
    def css():
        return FileResponse(STATIC / "style.css", media_type="text/css")

    @app.get("/api/status")
    def status():
        return {
            "phase": 1,
            "source": provider.source,
            "readOnly": True,
            "connected": provider.status(),
            "captureMethod": "polling",
            "pollSeconds": interval,
            "targetModel": "GFW510SCN2WW",
            "washer": household.get(),
        }

    @app.post("/api/auth/begin")
    def auth_begin():
        if not isinstance(provider, SmartHQProvider):
            raise HTTPException(409, "Live mode only.")
        if recorder.active:
            raise HTTPException(409, "Stop discovery before reauthorizing.")
        state = secrets.token_urlsafe(32)
        url = provider.auth_url(state)
        with state_lock:
            # One user; previous unfinished authorizations are invalidated.
            states.clear()
            states[state] = time.monotonic() + 600
        response = JSONResponse({"url": url})
        response.set_cookie(
            "washer_oauth_state",
            state,
            max_age=600,
            httponly=True,
            samesite="lax",
            secure=True,
            path="/auth/callback",
        )
        return response

    @app.get("/auth/callback")
    def auth_callback(request: Request):
        state = request.query_params.get("state", "")
        cookie = request.cookies.get("washer_oauth_state", "")
        with state_lock:
            expiry = (
                states.pop(state, 0)
                if state and secrets.compare_digest(state.encode(), cookie.encode())
                else 0
            )
        ok = False
        if isinstance(provider, SmartHQProvider) and expiry > time.monotonic():
            code = request.query_params.get("code")
            if code and not request.query_params.get("error"):
                with recorder.lock:
                    if not recorder.active:
                        try:
                            provider.authorize(code)
                            ok = True
                        except ProviderError:
                            pass
        response = RedirectResponse("/?auth=" + ("success" if ok else "failed"), status_code=303)
        response.delete_cookie(
            "washer_oauth_state", path="/auth/callback", secure=True, httponly=True, samesite="lax"
        )
        return response

    @app.post("/api/auth/disconnect")
    def disconnect():
        if not isinstance(provider, SmartHQProvider):
            raise HTTPException(409, "Live mode only.")
        with recorder.lock:
            if recorder.active:
                raise HTTPException(409, "Stop discovery before disconnecting.")
            with state_lock:
                states.clear()
            provider.disconnect()
            household.clear()
        return {"connected": False}

    @app.get("/api/devices")
    def devices():
        return {
            "source": provider.source,
            "devices": [device for device in provider.devices() if washer_candidate(device)],
            "washer": household.get(),
        }

    @app.put("/api/washer")
    def select_washer(selection: DeviceSelection):
        # The shared selection is intentional and must belong to the active
        # SmartHQ account. Never replace it automatically with another device.
        with recorder.lock:
            current = household.get()
            if recorder.active and (not current or current["deviceId"] != selection.device_id):
                raise HTTPException(409, "Stop discovery before changing the household washer.")
            candidates = provider.devices()
            for candidate in candidates:
                if candidate.get("deviceId") == selection.device_id and washer_candidate(candidate):
                    return {"washer": household.select(candidate)}
            raise HTTPException(404, "Washer not found in the connected account.")

    def require_selected(device_id: str):
        selected = household.get()
        if not selected or selected["deviceId"] != device_id:
            raise HTTPException(
                409, "Household washer changed or is not configured. Refresh the app."
            )

    @app.get("/api/devices/{device_id}")
    def device(device_id: str):
        with recorder.lock:
            require_selected(device_id)
            value = snapshot(provider, device_id)
        return {**value, "capabilities": capability_summary(value["raw"])}

    @app.get("/api/devices/{device_id}/export")
    def device_export(device_id: str):
        with recorder.lock:
            require_selected(device_id)
            value = snapshot(provider, device_id)
        return JSONResponse(
            redact(value, export=True),
            headers={"Content-Disposition": 'attachment; filename="washer-snapshot.json"'},
        )

    @app.get("/api/recordings")
    def recordings():
        return {"recordings": recorder.list()}

    @app.post("/api/recordings", status_code=201)
    def start_recording(selection: DeviceSelection):
        with recorder.lock:
            require_selected(selection.device_id)
            return {"id": recorder.start(selection.device_id), "status": "recording"}

    @app.get("/api/recordings/{session_id}")
    def recording(session_id: str):
        return recorder.details(session_id)

    @app.get("/api/recordings/{session_id}/export")
    def export_recording(session_id: str):
        value = redact(recorder.details(session_id), export=True)
        return JSONResponse(
            value, headers={"Content-Disposition": 'attachment; filename="washer-discovery.json"'}
        )

    @app.post("/api/recordings/{session_id}/stop")
    def stop_recording(session_id: str):
        return recorder.stop(session_id)

    @app.delete("/api/recordings/{session_id}")
    def delete_recording(session_id: str):
        recorder.delete(session_id)
        return {"deleted": True}

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Smart Washer.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    # SQLite sidecars and OAuth temporary files are private by default.
    os.umask(0o077)
    # OAuth callback query strings contain sensitive codes. Never log access URLs.
    uvicorn.run(create_app(), host=args.host, port=args.port, access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
