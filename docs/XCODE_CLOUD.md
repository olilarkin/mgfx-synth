# Xcode Cloud setup

A recipe for building this plugin's **AUv3 host app** with
[Xcode Cloud](https://developer.apple.com/xcode-cloud/) and shipping it to
**TestFlight** for **iOS, visionOS, or macOS**. This is the Apple-native
counterpart to the GitHub Actions setup in [CI_SETUP.md](CI_SETUP.md):

| | GitHub Actions (`build.yml` / `release.yml`) | Xcode Cloud |
|---|---|---|
| Builds | VST3 / AU / CLAP / App / CLI, all desktop OSes | AUv3 host app (`TurnstoneAUv3App`) |
| Platforms | macOS, Windows, Linux, WASM | iOS, visionOS, macOS |
| Signing | Developer ID (macOS), manual secrets | Apple-managed automatic signing |
| Output | Notarized macOS DMG on a GitHub Release | Build in **TestFlight** |
| iOS/visionOS | built **unsigned** (no distribution) | **signed → TestFlight** |

Use both: GitHub Actions for desktop plugin distribution, Xcode Cloud for the
iOS/visionOS/macOS AUv3 app on TestFlight.

Every Apple Developer Program membership ($99/yr) includes 25 Xcode Cloud
compute hours/month at no extra cost.

---

## Why there's a `ci_scripts/` folder

This template is CMake-based and does **not** check in an `.xcodeproj` — the
project is generated on demand (`cmake --preset ios|visionos|xcode`). Xcode Cloud
still needs a project + scheme to archive, so it regenerates one on the runner.
Xcode Cloud automatically runs [custom build scripts](https://developer.apple.com/documentation/xcode/writing-custom-build-scripts)
placed in a `ci_scripts/` folder:

- **`ci_scripts/ci_post_clone.sh`** (shipped) — runs after clone, before the
  build. It installs CMake, authenticates the private **mplug** dependency, and
  runs the CMake preset to generate `build/<preset>/Turnstone.xcodeproj` (with a
  **shared** scheme) so `xcodebuild` has something to archive.

The script must stay executable (`chmod +x`), can't use `sudo`, and any nonzero
exit fails the build.

---

## Environment variables (set on the workflow)

In App Store Connect → your app → **Xcode Cloud** → Manage Workflows → edit the
workflow → **Environment**, add:

| Variable | Secret? | Value |
|---|---|---|
| `MPLUG_CI_TOKEN` | **Yes** | PAT with read access to the private `mplug` repo. Same token as the GitHub Actions `MPLUG_CI_TOKEN` secret — used to `FetchContent` mplug during CMake configure. |
| `MPLUG_CMAKE_PRESET` | No | Which project to generate: `ios`, `visionos`, or `xcode` (macOS, incl. AUv3). Defaults to `ios`. Match it to the platform the workflow archives. |
| `DEVELOPMENT_TEAM` | No | Your 10-character Apple Team ID. Optional — Xcode Cloud manages signing during archive; setting it just keeps the generated project consistent. |

`MPLUG_CI_TOKEN` is the only required one. It never lives in the repo — it's a
Xcode Cloud secret. **Never commit an App Store Connect `.p8` key or any token.**

### Per-platform preset / scheme map

| Platform | `MPLUG_CMAKE_PRESET` | Generated project | Scheme to archive |
|---|---|---|---|
| iOS | `ios` | `build/ios/Turnstone.xcodeproj` | `TurnstoneAUv3App` |
| visionOS | `visionos` | `build/visionos/Turnstone.xcodeproj` | `TurnstoneAUv3App` |
| macOS | `xcode` | `build/xcode/Turnstone.xcodeproj` | `TurnstoneAUv3App` |

The AUv3 **host app** (`TurnstoneAUv3App`) is the artifact TestFlight distributes;
the AudioUnit extension rides inside it. The raw VST3/AU/CLAP plugin formats are
not App-Store-eligible and aren't part of this path.

---

## Bundle identifiers

Xcode Cloud's automatic signing registers App IDs for the app and its extension,
so the bundle id must be a reverse-domain **you own** — not the template default
`com.olilarkin.turnstone`. Change it in `CMakeLists.txt` (the `IDENTIFIER` argument
to `mplug_add_auv3`, and `PLUGIN_ID` for `mplug_add_plugin`), or run
`rename_plugin.py` first. The `asc-signing-setup` skill can pre-register bundle
ids and capabilities, or you can let Xcode Cloud auto-register them on the first
archive.

---

## What's manual vs. automatable

Some steps have **no public API** and must be done once in the UI; everything
after that is scriptable with the `asc` CLI.

**Manual (one-time, in Xcode / App Store Connect):**

1. **Enable Xcode Cloud for the app** — creates the Xcode Cloud *product*.
   `asc` can read/delete products but **cannot create** one.
2. **Connect the Git repository** and grant Xcode Cloud access — no API for
   registering an SCM provider/repo either.
3. **Create the workflow** — easiest in Xcode: open the locally generated project
   (`make ios` → `open build/ios/Turnstone.xcodeproj`) and **Product → Xcode Cloud
   → Create Workflow**, selecting the `TurnstoneAUv3App` scheme. Configure an
   **Archive** action for the platform and a **TestFlight (Internal)**
   post-action, then add the environment variables above.
   - If the Xcode Cloud menu items are greyed out, do one **Product → Archive**
     first to prime them.

**Automatable with `asc` (once the product + workflow exist):**

```sh
# Trigger a build and wait for it
asc xcode-cloud run --app <APP_ID> --workflow "<WorkflowName>" --branch main --wait

# Check a build run
asc xcode-cloud status --run-id <BUILD_RUN_ID> --wait

# Inspect / retrieve
asc xcode-cloud build-runs list --workflow-id <WORKFLOW_ID>
asc xcode-cloud artifacts ...
asc xcode-cloud issues ...

# Resolve IDs
asc xcode-cloud products list
asc xcode-cloud workflows list --product-id <PRODUCT_ID>
asc xcode-cloud scm repositories list
```

`asc xcode-cloud workflows create --file workflow.json` can also create/update a
workflow from a raw `ciWorkflow` JSON payload if you'd rather not use the Xcode
UI — but the product and repo connection still have to exist first.

TestFlight tester/group management and "What to Test" notes are covered by the
`asc-testflight-orchestration` skill.

Xcode Cloud API operations need the App Store Connect API key to have a
sufficient role (**App Manager**), broader than the Developer role notarization
uses.

---

## Verify

```sh
# Local: confirm the project + shared scheme generate
make ios
ls build/ios/Turnstone.xcodeproj/xcshareddata/xcschemes/   # TurnstoneAUv3App.xcscheme

# After a push, watch the run and confirm it lands in TestFlight
asc xcode-cloud run --app <APP_ID> --workflow "<WorkflowName>" --branch main --wait
```

---

## Tooling

The `xcode-cloud-setup` skill ships two helpers:

- `scripts/check-xcode-cloud.sh` — read-only preflight (auth, scaffolding, bundle
  id, whether a product exists).
- `scripts/xcode-cloud-web.py` — a local web control panel that shows the same
  status plus live products/workflows/build runs, generates the local project,
  and triggers builds via `asc`:
  `python3 .claude/skills/xcode-cloud-setup/scripts/xcode-cloud-web.py --repo-dir "$PWD"`

## Related

- GitHub Actions CI (desktop builds + notarized macOS DMG): [CI_SETUP.md](CI_SETUP.md)
- Local builds and code signing: [README](../README.md#building)
