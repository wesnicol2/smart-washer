# AGENTS.md — why this repo is shaped the way it is

The deep document. `README.md` covers how to use the app and `CONTRIBUTING.md`
covers process; this file holds the reasoning behind the code — the design
decisions, the constraints they answer to, and the things that were tried and
rejected. There is no length limit here. If you are about to write a paragraph
of rationale in a code comment or in the README, it probably belongs here.

## Which docs an agent may change

The documents in this repo are not equally open to edit. An assistant working
here should treat them as two tiers.

**Keep current as you go — `README.md` and `AGENTS.md`.** If a change you make
contradicts something either file says, update it in the same commit. A change
that alters how someone runs or uses the app belongs in the README; a change
that alters why the code is shaped the way it is belongs here. This is not
optional tidying: a doc that describes an app that no longer exists is exactly
how a repo rots, and the next reader has no way to tell that a stale sentence is
stale. Do not leave it for a follow-up.

**Do not touch without explicit human approval — `CONTRIBUTING.md` and
`docs/*.md`.** These are the contracts. One defines how work moves through the
repo, the others define what the system is supposed to do; the rest of the repo
is measured against them, so an agent editing them unasked is an agent quietly
moving the goalposts it is being judged by. Ask first and get a clear yes, every
time. This holds on a `dev/` branch as much as anywhere else — being unmerged is
not permission, because review is precisely where an unrequested change to a
contract is easiest to wave through. If work seems to require changing one of
them, say so, propose the specific edit and wait.

The asymmetry is deliberate. Getting a stale README fixed is cheap and the
downside of not fixing it is real; changing a contract is cheap to do and
expensive to notice.

## Local fix and verification contract

Agents are expected to have a local shell/runtime, but they do not need access
to a deployed Test environment to produce lint-clean, formatted, unit-tested
code.

After editing Python, run:

```bash
bash scripts/fix
```

Do not manually predict Ruff's formatting. The repository pins Ruff and the
script applies its safe lint fixes followed by its formatter. If an issue cannot
be auto-fixed, `bash scripts/verify` will report it for an explicit code change.

Before every push, run:

```bash
bash scripts/verify
```

This is a hard pre-push gate. It runs Ruff linting, Ruff's format check, syntax
compilation of tracked Python files, and pytest. CI invokes this exact same
script. CI is confirmation of local verification, not the first environment in
which an agent should discover formatting, lint, syntax, or unit-test failures.

A deployed Test environment has a different job: integration verification after
a `dev/*` branch is promoted to `feature/*`. Use Test for behavior that depends
on containers, networking, credentials, upstream services, persistent data, or
other runtime conditions that local unit tests do not reproduce.

---

## The core idea

The user wants maximum visibility into available settings, telemetry and API
capabilities, and then the fewest possible actions for repeated laundry. The
target is GE GFW510SCN2WW with an existing SmartHQ Wi-Fi connection. Discovery
must precede claims about specific settings or ability to remote start.

## Phased implementation

1. **Connectivity and discovery, read-only.** 1a delivers a mock-first web
   application, official v2 OAuth adapter, raw service/config/state/command
   capability explorer, and explicit snapshot recordings. Complete Phase 1
   with actual account authorization, device-selected event stream, source
   reconciliation, verified schema/labels and versioned capability report.
   Evaluate the optional independently authenticated read-only gehomesdk ERD
   comparator, without guessing registers. Live account/device support is
   not yet verified.
2. **Comprehensive controls.** Capability-derived settings editor showing all
   returned compatible options, unknowns, and advertised vs observed verified
   writes. Supervised reversible tests only; test with the owner present,
   determine physical arming and readiness, never override built-in interlocks.
3. **Application-triggered laundry.** Open a telemetry session before any
   command. Check live state, apply verified settings, confirm exact readback
   and readiness, send one start, verify observed running, record all received
   raw/decoded observations and gaps until completion. No blind command retry,
   automatic start, or command replay after restart.
4. **Personal presets.** Named recipes like Wes' lights and Wes' darks whose
   settings Wes chooses after experiments. Save, repeat, and favorites. One
   deliberate click when all settings/readiness are verified; if preparation
   or physical arming is required, report that honestly and don't auto-start.
   Preserve the advanced controls and telemetry view.
5. **Refine from use.** Improve capture coverage, reports, completion
   notifications if requested, convenience and reliability. No mandatory
   idle/unrelated-load archives, hardware modifications, or native preset
   overwrites.

## Architecture decisions

- FastAPI routes + separate provider protocol; static HTML/CSS/JS for Phase 1a
  to avoid introducing a second build pipeline before discovering device
  capabilities. React/TypeScript from the original plan is deferred, not
  necessary for this small initial explorer.
- Home follows the owner's two-column preset-card concept, with the detailed
  capability explorer and connection tools under Diagnostics, and recordings
  under History. The app uses the full viewport rather than an enclosing card;
  the fixed navigation dock remains reachable on short and long views, with
  safe-area and bottom content space reserved. The example cycle settings are editable browser-local drafts:
  they are not verified compatibility, server-synced presets, or appliance
  writes. The home badge reports connection mode/selection, never unverified
  remote-start readiness. Start buttons remain disabled until Phase 3 safety
  checks and actual control have been implemented.
- Official SmartHQ documented v2 Digital Twin first. Fixed HTTPS API and
  authorization origins, no generic HTTP proxy or command API. Unknown fields
  are preserved, fixture values synthetic. Service tuple, config, state and
  supportedCommands are not interchangeable; advertised commands are never
  counted as verified. Snapshot receipt time is not sensor freshness.
- Auth code/state with single-use, short-lived server state and Secure cookie
  bound to the initiating browser; offline refresh token stored server-side as
  0600 via atomic replace. Refresh is serialized; ambiguous failures require
  reauthorization (no repeated rotation). Basic app authentication in live
  mode, private HTTPS, no CORS, mutation header, no request URL access log.
  Data mounts and reverse proxy logs must be protected. Disconnect is local.
- One shared household connection and explicitly selected washer per provider
  and per deployment. Selection is persisted in a private SQLite database in
  the data mount, independent of browser state. Status returns that selection;
  all snapshot/recording operations reject IDs that differ from it. Selection
  requires a known washer in the authorized account and cannot switch to
  another device during a recording. Reauthorization does not silently select
  a different device; local disconnect clears the shared selection. All holders
  of the existing app password have the same privileges, so share it only with
  trusted household users. No per-person SmartHQ accounts; draft cycle
  preferences remain browser-local until preset persistence is implemented.
- Explicit polling sessions only, one at a time. Initial/poll/final snapshots
  and safe errors in SQLite WAL, no dashboard archival. Record received time
  and preserve source timestamps. Limited duration/observation count/retained
  payload bytes/session count; delete old sessions to free logical capacity.
  Abandoned sessions marked interrupted after restart. A snapshot sequence
  is not an event stream; short transitions may be missed. Stream reconnect,
  deduplication and optional ERD collection are next Phase 1 work.
- Live API request/response and OAuth details need integration testing; docs
  differ on refresh and event-stream endpoint details. Do not assume an
  approved developer client is already available. The provider's OAuth
  token exchange uses form encoding at /oauth2/token. No live call has been
  made in development.
- Keep deployment conventions unchanged: separate test and production state,
  template image/port/entrypoint. The existing image uses the template default
  container UID; non-root mount compatibility must be verified on the server
  before changing that. No privileged devices or hardware access.

Primary references:
[SmartHQ authorization](https://docs.smarthq.com/device-control-and-monitoring/authorization/),
[Digital Twin tutorial](https://docs.smarthq.com/device-control-and-monitoring/tutorial/),
[event stream](https://docs.smarthq.com/device-control-and-monitoring/real-time-device-updates/),
[washer model](https://docs.smarthq.com/data-model/devices/washer/),
[optional GEHome SDK](https://github.com/simbaja/gehome).

## Deployment shape

Two environments — Test (`:test`) and Production (`:latest`) — each pinned to its
own GHCR tag, with Watchtower on the home server polling and recreating
containers. CI never reaches into the server. The full model is in
`CONTRIBUTING.md`; the reasoning for it is just that a pull-based deploy needs no
inbound access to a home network and no credentials stored in GitHub beyond what
the Actions token already provides.

There is deliberately no per-`dev/*` environment. One shared tag across every dev
branch means concurrent branches clobber each other's deploy, which makes the
environment untrustworthy exactly when more than one thing is in flight. Dev
branches still get full CI; they just don't deploy. Verification against a
running app happens on Test.

Registry auth uses the built-in `GITHUB_TOKEN` rather than a personal access
token. A PAT would let one credential own packages across every repo, but it has
to be added by hand before the first push to `main` can succeed — which is one
more thing standing between a new repo and green CI. The tradeoff is that the
published package is private to the repo by default, so the server needs its own
pull credential; it needed one anyway.

## Repo history worth not relearning

Phase 1a replaces the day-one WSGI health skeleton. /health remains stable.

## Things deliberately not done

- **No mypy, no ESLint.** Ruff only. See `CONTRIBUTING.md`.
- No appliance writes, verified cycle presets or enabled start controls until real capabilities and safety constraints are understood. Browser-local draft editing is presentation-only.
- No continuous recording; only explicit discovery sessions today, application-triggered wash sessions later.

<!-- Add your own. This section is most useful when it records the obvious
     thing you chose not to build, and why. -->
