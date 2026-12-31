# smart-washer

A private, Wi-Fi-first control and telemetry application for GE SmartHQ washers.
Initial target: GFW510SCN2WW. The app is read-only and records manually initiated
laundry sessions, including multi-cycle routines. Real access requires SmartHQ authorization.

## Run it

Use the existing Unraid Test container tracking
`ghcr.io/wesnicol2/smart-washer:test`, or the existing Compose services:

```bash
cp .env.example .env   # choose unused host ports
docker compose up -d smart-washer-test
```

Open the configured Test URL (default `http://<host>:8081/`). Production
tracks `:latest` and is not updated until a reviewed merge to main. See
[CONTRIBUTING.md](CONTRIBUTING.md) for the promotion process.
Persistent state belongs in the mounted `/srv/data` directory; keep Test
and production mounts separate.

### History

History is the default screen. Select **Record laundry session** to start an
independent server-side recording immediately, then add a session name, dry
laundry weight in grams, drum fullness, pre-wash odor, products and quantities
in grams, optional notes and timestamped observations. After the last wash or
rinse, record the post-wash odor before drying. All these inputs are optional
(except the session name); an unanswered odor is not the same as "None."
You can close the browser or use a different household phone without stopping
capture.

- During a manual session, the server polls the selected washer every 20
  seconds by default, preserving successful device snapshots even while idle,
  offline, delayed or reporting unrecognized states. Request failures and
  recording gaps are documented. No background polling occurs between sessions.
- Observed machine cycles appear within the session; the raw data is preserved
  even when cycle recognition is uncertain. No separate automatic recordings
  are created. Machine timestamps and reported remaining time are not exact
  elapsed time or proof of successful completion.
- Inspect active and finished sessions using the same detail screen. View
  individual cycles, raw telemetry and field changes; export a point-in-time
  JSON while recording continues. Edit names, products, load weight, fullness,
  odor assessments and notes on active or finished manual sessions. Set the dry
  weight once for the whole load, even when multiple cycles are recorded.
  Product quantities per 1,000 g of laundry are calculated when both measured
  amounts are known; unknown quantities remain unknown. These descriptive
  ratios are not dosing recommendations. The new fields and ratios are included
  in JSON exports; earlier records have no assessment unless explicitly entered.
  Finishing a session stops recording, not the physical washer.
- **Finish session** stops capture. An unexpired session resumes after a
  container restart or image update using its original start time and 24-hour
  deadline. A session crossing the deadline during downtime is finalized as
  timed out on recovery. Previously captured data remains available; missing
  observations during outages cannot be recovered.
- Historical discovery and automatic records from older builds are preserved;
  unfinished records from those obsolete modes are marked interrupted. Capture
  pauses on storage trouble, with a protective 100 MiB free-space reserve. No
  historical observations are automatically deleted.
- Settings is the only other tab, containing household connection and recovery
  controls. Finish any active recording before changing washers or disconnecting.
  Reauthorization can recover the same selected washer without stopping a
  session. No appliance commands are sent. Mock data is explicitly simulated.

### Connect the actual washer

1. Register a developer application in the
   [SmartHQ developer portal](https://developer.smarthq.com/).
2. Choose a private HTTPS URL for this app reachable by your browser
   (e.g. private reverse proxy over Tailscale). Register that exact URL with
   `/auth/callback` appended as the callback. Disable URL/query logging on
   the proxy, especially for the OAuth callback. Do not expose the service
   to the public internet.
3. Set the following environment variables in the Test container and recreate it.
   Enter credentials locally, never in an issue or source control.
4. Open the same HTTPS origin, log into Smart Washer as `washer` with your
   application password, and open **Settings**.
   Click **Authorize SmartHQ** and sign in on GE's own page. Choose your actual
   household washer from discovery. Every browser
   uses that server-persisted selection and authorization; your household
   does not need to sign in to SmartHQ individually. Live app access still
   requires the shared application login. Changing the washer or disconnecting
   in Settings affects everyone. Test and Production each have separate
   configuration and authorization.
5. If authorization fails, verify the callback and developer API access.
   Disconnect removes local authorization, not GE's cloud token grant.
   Reauthorization may reuse the browser's SmartHQ login.

| Variable | Default / purpose |
|---|---|
| `SMART_WASHER_MODE` | `mock`; set `live` explicitly |
| `SMART_WASHER_APP_PASSWORD` | Required in live mode; strongly recommended everywhere |
| `SMART_WASHER_CLIENT_ID` | Developer portal client ID |
| `SMART_WASHER_CLIENT_SECRET` | Developer portal client secret |
| `SMART_WASHER_REDIRECT_URI` | Exact private HTTPS callback URL |
| `SMART_WASHER_POLL_SECONDS` | 20; permitted 5–300 |
| `SMART_WASHER_DATA` | `data` relative to working directory (container `/srv/data`) |
| `PROD_PORT`, `TEST_PORT`, `TZ` | Existing Compose deployment settings |

Authorization and discovery were confirmed by the owner on the real washer.
Manual recording still requires a real Test session before promotion. OAuth tokens are kept locally in a restricted file, not encrypted
at rest; protect the data mount and backups. Exports redact recognized
credential and identifier keys; inspect before sharing because unknown fields
could still contain identifying information.

## Run from source

```bash
pip install -r requirements.txt
python -m smart_washer.api --host 127.0.0.1 --port 8000
```

## Test it

```bash
pip install -e ".[dev]"
bash scripts/fix
bash scripts/verify
```

The gate checks Ruff lint/format, Python compilation, and unit tests.
`node --check smart_washer/web/app.js` additionally verifies JS syntax.
Exercise a real Test session before promotion to production. Confirm storage
mounts, start a short recording, close the browser, check increasing saved
snapshot counts, inspect/export while active, then finish. Exercise restart
recovery before starting the laundry you want to capture.

## API and project structure

- `GET /health` — liveness, no upstream calls.
- `GET /api/status` — local connection and recording health; no cloud read.
- `GET /api/devices`, `/api/devices/{id}`, `/api/devices/{id}/export` — explicit discovery and snapshot reads. The History UI does not call these endpoints to refresh telemetry.
- `PUT /api/washer` — explicitly select the shared household washer returned by discovery; status reports the saved choice. Changing washers or disconnecting during a manual recording is blocked.
- `/api/auth/*` and `/auth/callback` — OAuth authorization/disconnect.
- `GET /api/recordings`, `POST /api/recordings` — list or begin a manual session; repeated starts return the existing active session.
- `GET /api/recordings/{id}`, `PUT /api/recordings/{id}` — details or revision-checked metadata update (products are decimal quantities in grams or null).
- `POST /api/recordings/{id}/notes`, `POST /api/recordings/{id}/finish` — timestamped note and end capture.
- `GET /api/recordings/{id}/samples?after=0&limit=100` — cursor-paged observations, optionally filtered by machine cycle.
- `GET /api/recordings/{id}/export`, `DELETE /api/recordings/{id}` — consistent redacted export (also while active) or delete finished recording.
- `smart_washer/api.py` — FastAPI entrypoint and application security.
- `smart_washer/providers.py` — mock and official read-only SmartHQ adapters.
- `smart_washer/household.py` — persistent, provider-scoped household washer selection.
- `smart_washer/recordings.py` — persistent manual SQLite session capture, derived machine-cycle segmentation, history and export.
- `smart_washer/web/` — bundled responsive history and connection-only settings.
- `tests/`, `scripts/` — tests and repo-owned verification commands.
- `data/` — persistent private state, git-ignored.

See [AGENTS.md](AGENTS.md) for implementation rationale, phase progression and
limitations; [CONTRIBUTING.md](CONTRIBUTING.md) for deployment and branching.
