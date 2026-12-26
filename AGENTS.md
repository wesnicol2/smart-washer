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

The owner approved one feature at a time and requested the simplest possible
interface. Do not add features without discussing and receiving approval.

1. **Connected, read-only automatic history (current).** SmartHQ OAuth and
   shared household washer selection already work. The first complete feature
   is automatic recording of all observed machine cycles, whether started at
   the panel or in SmartHQ. Idle monitoring is not persisted. Legacy manual
   recordings are preserved but not classified as completed washes.
2. **Next, subject to separate approval:** discover the actual control and
   event capabilities, including optional read-only gehomesdk comparison.
   The owner-provided GFW510SCN2WW snapshots advertise start/stop/delay, but
   no writable cycle, soil, temperature or spin services. Do not infer writes.
3. **Later, subject to approval:** supervised verified commands, recipe
   execution (including multiple sequential cycles only when supported),
   immutable historical recipes, create recipe from history, preparation
   instructions, phone installability, historical aggregates, and LIFX rules.
   Never override physical arming or safety interlocks. No blind start retry
   or command replay. Keep complete recipe timing distinct from individual
   machine-cycle timing.

## Architecture decisions

- FastAPI routes + separate provider protocol; static HTML/CSS/JS for Phase 1a
  to avoid introducing a second build pipeline before discovering device
  capabilities. React/TypeScript from the original plan is deferred, not
  necessary for this small initial explorer.
- History is the default screen with only one other tab, Settings. At the
  owner's request the Diagnostics page and raw snapshot explorer UI are
  removed, not hidden behind another page. Settings contains only essential
  shared connection setup and recovery; History provides a link when setup
  is needed. Existing raw historical observations, exports and read-only
  snapshot endpoints are unchanged; normal browsing makes no standalone
  device snapshot requests.
  The old browser-only draft recipes, disabled Start buttons and manual
  recording controls remain removed. No placeholder functionality. Future
  recipe UI needs separate owner approval.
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
  requires a known washer in the authorized account; changing it or disconnecting
  finalizes the current capture as interrupted. Reauthorization records a gap
  and does not silently select a different device; disconnect clears the selection. All holders
  of the existing app password have the same privileges, so share it only with
  trusted household users. No per-person SmartHQ accounts.
- One monitor thread is started by the application lifespan. It polls only the
  configured, selected washer while authorized; browser status reads are local.
  Serialize polling with changes to the shared selection and credentials.
  Interpret the actual laundry.state.v1 tuple and its runStatus rather than
  remaining time: active/paused starts or continues a record, endofcycle
  explicitly completes it (the observed towels cycle still had 35 seconds),
  delayed is not a start, idle/standby without terminal evidence is uncertain,
  and a different cycle cannot silently merge with the prior one. Unavailable,
  future/out-of-order or ambiguous data never establishes a new run. A fresh
  active state first seen mid-cycle (without a preceding timely nonrunning
  observation) has an unknown start. Source timestamps are retained alongside
  receipt times. Repeated identical state timestamps during a long fill are
  normal; active polling still preserves each observation. Polling can miss
  transitions entirely.
- SQLite migration keeps old sessions/samples and labels legacy manual history
  separately. Atomic insert of initial record and sample, atomic terminal
  update and sample; active records persist through shutdown and may resume
  with an explicit restart gap. No idle snapshots, arbitrary duration/sample
  limit, or automatic deletion. Pause capture on storage trouble, protect
  100 MiB free disk, and suppress new records for the remainder of an affected
  cycle rather than creating fragments every poll. Users may delete finished
  records. Disk usage and the polling rate should be reviewed with actual use.
- The owner supplied two towels discovery exports that had a 6m24s gap due
  to the old one-hour cutoff. They contained fill/wash/spin/rinse/spin and
  explicit completion at 92m44s, despite a nonzero remaining-time value.
  The second export also captured a separate self-clean cycle. This evidence
  motivates state segmentation and preserving gaps; no data is committed to
  the repository.
- Live API request/response and OAuth details need integration testing; docs
  differ on refresh and event-stream endpoint details. The provider's OAuth token exchange uses form encoding at /oauth2/token.
  Owner confirmed authorization and exported live state from the target washer;
  token renewal and automatic recording still need live verification.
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
- No appliance writes, verified cycle presets or enabled start controls until real capabilities and safety constraints are understood.
- No idle archival, new recipe UI, LIFX integration or aggregate analytics in this feature.

<!-- Add your own. This section is most useful when it records the obvious
     thing you chose not to build, and why. -->
