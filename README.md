# smart-washer

A private, Wi-Fi-first control and telemetry application for GE SmartHQ washers.
Initial target: GFW510SCN2WW. The app is read-only and automatically records
observed washer cycles. Real access requires SmartHQ authorization.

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

History is the default screen. Once the household washer is selected, the
server checks its SmartHQ state every 20 seconds (configurable), even with
both phones closed. Idle and delayed observations are not saved.

- A fresh active or paused state automatically opens a machine-cycle record.
  A pause remains part of that record. Explicit end-of-cycle finalizes it;
  an unexpected idle, cycle change or incomplete observation is not treated
  as success. A countdown of zero is not a completion signal.
- Records retain all captured snapshots and gaps, the observed cycle name,
  start/end times, and outcome. A run first discovered in progress is marked
  as having an unknown start. Source timestamps and polling gaps are visible;
  exact transitions can be missed. The API does not provide an event stream yet.
- History persists across restarts. An in-progress automatic record can resume
  for the selected washer with a restart gap. Older manually recorded sessions
  remain available as legacy discovery recordings, not verified wash outcomes.
- There is no fixed duration or sample count limit. Capture pauses when
  storage is unavailable or free space is below the protective reserve
  (100 MiB); historical records are never automatically deleted.
- Inspect, export or delete completed records. Manual start/stop recording
  controls and unverified draft recipes have been removed.
- Settings is the only other tab and contains shared washer connection
  controls. No diagnostics page or manual snapshot explorer remains.
  Historical raw observations and the read-only snapshot API remain available.
  No appliance commands are sent. Mock mode uses a synthetic idle washer.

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
Automatic monitoring still requires a real Test wash before promotion. OAuth tokens are kept locally in a restricted file, not encrypted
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
Exercise a real Test session before promotion to production.

## API and project structure

- `GET /health` — liveness, no upstream calls.
- `GET /api/status`, `/api/devices`, `/api/devices/{id}`, `/api/devices/{id}/export` — connection, discovery and snapshot reads.
- `PUT /api/washer` — explicitly select the shared household washer returned by discovery; status reports the saved choice. Snapshot reads reject any other ID; the monitor uses only that selected washer.
- `/api/auth/*` and `/auth/callback` — OAuth authorization/disconnect.
- `/api/recordings` — list, details, export and delete at session routes; the server starts and ends recordings automatically.
- `smart_washer/api.py` — FastAPI entrypoint and application security.
- `smart_washer/providers.py` — mock and official read-only SmartHQ adapters.
- `smart_washer/household.py` — persistent, provider-scoped household washer selection.
- `smart_washer/recordings.py` — persistent, state-driven SQLite machine-cycle history and monitoring.
- `smart_washer/web/` — bundled responsive history and connection-only settings.
- `tests/`, `scripts/` — tests and repo-owned verification commands.
- `data/` — persistent private state, git-ignored.

See [AGENTS.md](AGENTS.md) for implementation rationale, phase progression and
limitations; [CONTRIBUTING.md](CONTRIBUTING.md) for deployment and branching.
