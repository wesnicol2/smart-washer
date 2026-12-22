# smart-washer

A private, Wi-Fi-first control and telemetry application for GE SmartHQ washers.
Initial target: GFW510SCN2WW. Phase 1a is read-only capability exploration and
explicit discovery recording. Real access requires SmartHQ authorization.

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

### First launch: mock

- **Home** is a full-screen cycle dashboard with a persistent bottom navigation
  dock and example tiles for Wes' lights,
  Wes' darks and Towels. Tap a card's name/settings or **Cycles** to edit
  its draft, and **Create cycle** to add another. Drafts are browser-local
  preferences, not verified appliance presets; Start is disabled until real
  capabilities and commands are understood.
- In **Diagnostics**, discover devices, select the example washer, then inspect and filter every
  field in its synthetic snapshot: metadata, service state, config, command
  advertisements, unknown values and timestamps. No fixture represents a
  confirmed capability of your real washer.
- Refresh or export a new redacted snapshot at any time; idle reads are not archived.
- In **History**, start an explicit discovery session, manipulate the
  physical washer only in live mode, inspect observation history and stop.
  While active the backend polls independently of the browser, retaining
  initial, periodic and final snapshots (or errors), and permits JSON export
  and deletion. Recording is limited to one hour, 250 observations, 10 MiB
  per session, 100 MiB retained payloads, and 200 sessions. The first limit
  reached stops the recording. A restart marks unfinished sessions interrupted.
- The first build is polling only: it may miss short transitions and does not
  receive push events. No washer commands, settings changes or starts are sent.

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
   application password, open **Diagnostics**, click **Authorize SmartHQ**, and sign in on GE's
   own page. Discover and explicitly choose your actual household washer. Every browser
   uses that server-persisted selection and authorization; your household
   does not need to sign in to SmartHQ individually. Live app access still
   requires the shared application login. Changing the washer or disconnecting
   in Diagnostics affects everyone. Test and Production each have separate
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

Authorization and discovery against a real SmartHQ account are not yet
verified. OAuth tokens are kept locally in a restricted file, not encrypted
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
- `PUT /api/washer` — explicitly select the shared household washer returned by discovery; status reports the saved choice. Reads/recordings reject any other ID.
- `/api/auth/*` and `/auth/callback` — OAuth authorization/disconnect.
- `/api/recordings` — list/start, details, stop, export and delete at session routes.
- `smart_washer/api.py` — FastAPI entrypoint and application security.
- `smart_washer/providers.py` — mock and official read-only SmartHQ adapters.
- `smart_washer/household.py` — persistent, provider-scoped household washer selection.
- `smart_washer/recordings.py` — bounded SQLite discovery sessions.
- `smart_washer/web/` — bundled responsive dashboard, browser-local draft cycles, history, and capability explorer.
- `tests/`, `scripts/` — tests and repo-owned verification commands.
- `data/` — persistent private state, git-ignored.

See [AGENTS.md](AGENTS.md) for implementation rationale, phase progression and
limitations; [CONTRIBUTING.md](CONTRIBUTING.md) for deployment and branching.
