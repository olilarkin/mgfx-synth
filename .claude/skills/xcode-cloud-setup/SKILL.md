---
name: xcode-cloud-setup
description: >-
  Guide the user through setting up Xcode Cloud CI for a repo created from this
  iPlug3/mplug plugin template — building the AUv3 host app (TurnstoneAUv3App) for
  iOS, visionOS, or macOS and shipping it to TestFlight, using ci_scripts that
  regenerate the CMake Xcode project on Apple's runner. Use this whenever the
  user wants to "set up Xcode Cloud", "build on Xcode Cloud", "ship to
  TestFlight", "enable Xcode Cloud", "get the iOS/visionOS AUv3 signed", "upload
  a beta", or mentions ci_scripts, ci_post_clone, ciWorkflow, ciProduct, or
  `asc xcode-cloud`. This is the Apple-native complement to gha-ci-setup (which
  handles desktop builds + the notarized macOS DMG but can't sign iOS/visionOS
  or reach TestFlight). Also use it to check what's still missing, or to trigger
  and monitor a build.
---

# Xcode Cloud setup orchestration

Getting the AUv3 app onto TestFlight means enabling Xcode Cloud for the app,
connecting the repo, and creating a workflow — then triggering and watching
builds. Some of that is a one-time UI handoff with **no API**; the rest is
scriptable with the `asc` CLI. This skill does the scriptable parts and hands the
user tight, ordered steps for the parts Apple only exposes through Xcode / App
Store Connect.

This complements **`gha-ci-setup`**: GitHub Actions here builds the desktop
formats and produces a Developer-ID notarized macOS DMG, but it builds
iOS/visionOS **unsigned** and never reaches TestFlight. Xcode Cloud fills that
gap with Apple-managed signing and automatic TestFlight distribution for the AUv3
host app across iOS, visionOS, and macOS.

The authoritative reference for *what* every piece is remains
`docs/XCODE_CLOUD.md`. This skill is the *doing* layer on top of it — read that
file for the env-var table, the preset/scheme map, and the full `asc` command
list.

## The shape of the problem: manual bootstrap, then automate

Two steps have **no public API** and must be done once in the UI. Everything
after is scriptable. Don't promise to automate the first two — walk the user
through them.

- **Manual (UI handoff, once):** enable Xcode Cloud for the app (creates the
  *product*), and connect the Git repo / grant access. `asc` can *read* products
  and repos but cannot *create* them.
- **Automatable (`asc`, afterwards):** trigger runs, poll status, pull artifacts
  and issues, and create/update workflows from a JSON payload.

Credential hygiene, the one rule: the private-mplug token lives as a Xcode Cloud
**secret environment variable** (`MPLUG_CI_TOKEN`), never in the repo. **Never
commit an App Store Connect `.p8` key or any token.** The `asc` CLI reads its API
key from the keychain, so you never handle key material here either.

## Optional: web control panel (`scripts/xcode-cloud-web.py`)

For a friendlier, all-in-one view, a small local web UI (the sibling of the
GitHub Actions helper) puts the whole flow on one page: a live status/scaffolding
preflight, the manual-bootstrap steps with handoff links, one-click **project
generation** (runs `make <preset>` and streams the log), and a **trigger &
monitor** panel that lists your Xcode Cloud products, workflows, and recent build
runs and can kick off a build via `asc`. Unlike the GHA helper there are no secret
values to handle here — the `MPLUG_CI_TOKEN` secret lives in Apple's workflow UI
and `asc` reads its API key from the keychain — so this panel is a control surface,
not a secret-setter. Launch it (the user runs it; it opens a local browser tab):

```sh
! python3 "${CLAUDE_PLUGIN_ROOT}/scripts/xcode-cloud-web.py" --repo-dir "$PWD"
```

It binds to loopback only, guards every request with a per-session token, and
runs one shell job at a time. It needs `asc` installed and authenticated. The
panel is a convenience over the same steps below — everything it does is also
doable with the individual commands in this skill.

## Step 0 — Preflight

Run the bundled preflight to see auth state, repo scaffolding, the bundle id, and
whether a product exists yet. Read-only — names and paths only. (The web panel
above shows the same checks with live product/build-run status if you'd rather
not read CLI output.)

```sh
bash "${CLAUDE_PLUGIN_ROOT}/scripts/check-xcode-cloud.sh"
```

(If `${CLAUDE_PLUGIN_ROOT}` isn't set, the script is at
`.claude/skills/xcode-cloud-setup/scripts/check-xcode-cloud.sh`. Pass the repo
path as `$1` if you're not running from inside the plugin repo.)

Prerequisites it checks, and what to do about each:
- **Apple Developer Program** membership ($99/yr; includes 25 compute hrs/mo).
- **`asc` installed + authenticated** — `brew install asc`, then `asc auth login`
  with an API key that has the **App Manager** role (Xcode Cloud needs more than
  notarization's Developer role). `asc auth status` confirms it.
- The user must decide **which platform** to ship: iOS, visionOS, or macOS — the
  AUv3 host app (`TurnstoneAUv3App`) is the artifact on all three. Ask them.

Use the `[x]/[ ]` output to skip anything already done.

## Step 1 — Repo scaffolding (verify it's committed)

Three things must be in the repo for Xcode Cloud to work. They ship with the
template; a clone made before they were added may lack them. The preflight flags
any that are missing — create and commit them if so:

- **`ci_scripts/ci_post_clone.sh`** — installs CMake, authenticates mplug from
  `MPLUG_CI_TOKEN`, and runs `cmake --preset "$MPLUG_CMAKE_PRESET"` to generate
  `build/<preset>/Turnstone.xcodeproj` on the runner. Must be **executable**
  (`chmod +x`), no `sudo`, nonzero exit fails the build.
- **`CMAKE_XCODE_GENERATE_SCHEME: ON`** on the `apple-xcode-base` preset in
  `CMakePresets.json`, so the generated project carries a **shared** scheme
  (Xcode Cloud selects and archives a shared scheme).
- **`docs/XCODE_CLOUD.md`** — the reference this skill defers to.

## Step 2 — Bundle id + signing prep

Xcode Cloud's automatic signing registers App IDs, so the bundle id must be a
reverse-domain the user's team owns — not the template default
`com.olilarkin.turnstone`. If preflight still shows the default, have them change it
in `CMakeLists.txt` (`IDENTIFIER` on `mplug_add_auv3`, `PLUGIN_ID` on
`mplug_add_plugin`) or run `rename_plugin.py`.

To pre-register bundle ids and capabilities, delegate to the **`asc-signing-setup`**
skill. Or let Xcode Cloud auto-register them during the first archive — either
works.

## Step 3 — Enable Xcode Cloud + create the workflow  (handoff: Xcode / App Store Connect)

This is the manual bootstrap. First have the user generate the project locally so
Xcode can enumerate the scheme during onboarding:

```sh
make ios        # or: make visionos  /  make xcode   (macOS, incl. AUv3)
open build/ios/Turnstone.xcodeproj
```

Then guide them through Xcode's onboarding — **Product → Xcode Cloud → Create
Workflow** (if the menu is greyed out, do one **Product → Archive** first to
prime it):
- **Enable Xcode Cloud** for the app when prompted (this creates the *product*).
- **Grant access** to the Git repository / connect the SCM provider.
- Select the **`TurnstoneAUv3App`** scheme; the referenced project path is
  `build/<preset>/Turnstone.xcodeproj` (regenerated on the runner by
  `ci_post_clone.sh`).
- Add an **Archive** action for the platform and a **TestFlight (Internal)**
  post-action.
- Under the workflow's **Environment**, add the variables (details and the full
  table are in `docs/XCODE_CLOUD.md`):
  - `MPLUG_CI_TOKEN` — **mark Secret**; the private-mplug PAT (same value as the
    GitHub Actions secret of the same name).
  - `MPLUG_CMAKE_PRESET` — `ios`, `visionos`, or `xcode`, matching the platform.
  - `DEVELOPMENT_TEAM` — the 10-char Team ID (optional).

Open the app's App Store Connect page for them if useful:

```sh
open "https://appstoreconnect.apple.com/apps"
```

## Step 4 — Trigger and monitor with `asc`

Once the product + workflow exist, this part is fully scriptable. Resolve IDs,
trigger, and watch:

```sh
asc xcode-cloud products list
asc xcode-cloud workflows list --product-id <PRODUCT_ID>
asc xcode-cloud run --app <APP_ID> --workflow "<WorkflowName>" --branch main --wait
asc xcode-cloud status --run-id <BUILD_RUN_ID> --wait
```

Pull output when a run finishes: `asc xcode-cloud artifacts …`,
`asc xcode-cloud issues …`, `asc xcode-cloud test-results …`. To create or update
a workflow from a raw `ciWorkflow` payload instead of the Xcode UI:
`asc xcode-cloud workflows create --file workflow.json`.

For TestFlight testers, groups, and "What to Test" notes, hand off to the
**`asc-testflight-orchestration`** skill rather than reinventing it.

## Step 5 — Verify

Re-run the preflight, then confirm end to end: trigger a run, and check the build
appears in TestFlight.

```sh
bash "${CLAUDE_PLUGIN_ROOT}/scripts/check-xcode-cloud.sh"
asc xcode-cloud run --app <APP_ID> --workflow "<WorkflowName>" --branch main --wait
```

Locally you can confirm the scaffolding is sound without any Apple round-trip:
`make ios` should produce
`build/ios/Turnstone.xcodeproj/xcshareddata/xcschemes/TurnstoneAUv3App.xcscheme`.

## Quick reference — what's automatable

| Step | Kind | Who does it |
|---|---|---|
| Preflight, verify | `asc` / shell | You |
| Change bundle id | edit `CMakeLists.txt` | You (or `rename_plugin.py`) |
| Register bundle ids / capabilities | `asc` | You (via `asc-signing-setup`) |
| Enable Xcode Cloud (create product) | UI handoff | User (Xcode / App Store Connect) |
| Connect repo / grant access | UI handoff | User (Xcode / App Store Connect) |
| Create workflow + set env vars | UI handoff | User (Xcode) — or `asc workflows create` |
| Trigger / monitor builds | `asc` | You |
| TestFlight testers / What to Test | `asc` | You (via `asc-testflight-orchestration`) |
