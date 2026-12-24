---
name: gha-ci-setup
description: >-
  Guide the user through configuring GitHub Actions secrets for a repo created
  from this iPlug3/mplug plugin template — the MPLUG_CI_TOKEN that enables
  build.yml, plus the seven Developer ID + notarization secrets that release.yml
  needs for signed macOS releases. Use this whenever the user has just cloned or
  created a repo from the template and wants to "set up CI", "enable GitHub
  Actions", "get the build passing", "configure secrets", "sign and notarize
  releases", or mentions any of MPLUG_CI_TOKEN, DEVELOPER_ID_APPLICATION,
  BUILD_CERTIFICATE_BASE64, NOTARY_KEY_BASE64, or the CI being skipped/red. Also
  use it to check which secrets are still missing, or to kick off a test build.
---

# CI setup orchestration

Getting CI green on a fresh template repo means putting secrets into GitHub. Most
of it is plain `gh` CLI; the friction is minting three credentials behind
auth-gated web/native UIs. This skill automates the CLI parts and hands the user
tight, ready-to-run steps for the three that can't be scripted.

The authoritative reference for *what* each secret is remains `docs/CI_SETUP.md`.
This skill is the *doing* layer on top of it — read that file if you need detail
on a specific secret.

## The one rule: never handle secret values yourself

Secret values (tokens, passwords, base64 blobs) must not pass through you or land
in your Bash tool's history. You do the safe work — derive the repo, open URLs,
figure out what's missing, prepare exact commands. The **user** runs anything that
touches a secret value, by typing it into this session with the `!` prefix (which
executes it locally). That keeps the value between the user's terminal and GitHub.

**The `!` prefix does NOT forward an interactive prompt / TTY stdin.** So a bare
`gh secret set NAME` (which waits for "Paste your secret:") does **not** work
under `!` — with empty stdin `gh` silently sets an *empty* secret and exits 0, so
it looks like it worked (no output) but the value is blank. The preflight checks
names, not values, so it won't catch this. **Always feed the value via a pipe**,
never an interactive prompt:

- From the clipboard (the general case — user copies the value, then runs):
  `! pbpaste | gh secret set NAME`
- From a local file (certs, keys already on disk):
  `! base64 -i cert.p12 | gh secret set BUILD_CERTIFICATE_BASE64`
- A fixed/arbitrary value (e.g. the throwaway keychain password):
  `! printf 'ci-temp-keychain-pw' | gh secret set KEYCHAIN_PASSWORD`

Never hand the user a `printf '<the-actual-secret>' | …` form: the `!` command
text is echoed back into the conversation, so a literal secret on the command
line would leak to you. `pbpaste` keeps the value in the clipboard, out of the
command text.

**`pbpaste` is fragile — prefer the web UI (`set-secrets-web.py`) for anything
the user would otherwise paste.** To *run* `! pbpaste | gh secret set NAME` the
user usually copies that command line to their clipboard, which **overwrites the
value they meant to paste** — so `pbpaste` pipes the command text into the secret.
The failure is silent (`gh` stores it fine) and only surfaces later; a value that
starts with `! pb` or contains spaces/pipes is this bug. The web UI takes the
value in a text field, so nothing depends on clipboard timing — route pasted
values through it, and reserve `pbpaste` piping for cases where the value is
genuinely the last thing copied (e.g. a token straight from the browser with no
command copied in between).

So the pattern throughout is: *you* explain and prepare; *you* hand the user a
`!`-prefixed **piped** command; *they* copy the value and run it.

## Optional: web-UI helper (`scripts/set-secrets-web.py`)

For users who'd rather not run a string of `!`-prefixed commands, a local web UI
sets every secret from one page: masked fields for tokens/passwords, file pickers
for the `.p12` / `.p8` (base64-encoded in-process), a per-row status from
`gh secret list`, links to the GitHub PAT / App Store Connect pages, an "Open
Keychain" button (macOS), and an "Auto-fill from asc" button for the Issuer ID
when the `asc` CLI is present. Values are POSTed to the local process and piped to
`gh secret set` over **stdin only** — never argv, clipboard, or an assistant
transcript. Stdlib only (no pip installs); cross-platform.

The UI also **normalizes and validates before storing** — typed values are
whitespace-trimmed, surrounding quotes are peeled off non-password fields (the
classic failure: pasting `"Developer ID Application: …"` with the quotes from an
example, which CI only surfaces later as codesign "no identity found"), the cert
name / Key ID / Issuer ID must match their expected shapes, and the `.p12`/`.p8`
files are shape-checked. A **Test notarization creds** button (macOS) runs
`xcrun notarytool history` locally against the three `NOTARY_*` values set that
session — the exact call CI makes — so a 401 (wrong Key ID/Issuer pairing, or an
*Individual* API key where a *Team* key is required) fails in seconds in the UI
instead of deep into a release run. Have the user click it before quitting the
page whenever they touch a `NOTARY_*` secret.

> **Why not a Tk GUI?** An earlier version used tkinter, but Apple's system
> Tcl/Tk 8.5 renders ttk widgets as a blank window on modern macOS, and pyenv/CLT
> pythons link against it. A browser page sidesteps the whole Python-Tk mess and
> works the same on macOS/Linux/Windows. If you ever revive a Tk build, require a
> Tk 8.6+ python (e.g. Homebrew `python-tk`), not the system one.

Launch it (the user runs it; it serves on 127.0.0.1 and opens the browser, then
blocks until they click **Quit** or Ctrl-C):

```sh
! python3 "${CLAUDE_PLUGIN_ROOT}/scripts/set-secrets-web.py" --repo OWNER/NAME
```

**Always pass `--repo OWNER/NAME` explicitly.** The skill directory is frequently
its own git checkout (e.g. a clone of the template repo), so `gh`'s auto-detect —
and the page's default — will resolve to the *wrong* repo when run from inside it.
The same footgun applies to any bare `gh` command run from the skill dir; the
preflight script avoids it by not depending on cwd. Safety: the server binds to
loopback only and requires a random per-session token + JSON content-type + a
custom header on every mutating request (CSRF/DNS-rebind safe). The user still
needs to have exported the `.p12` (Step 2a) and downloaded the `.p8` (Step 2b)
first — the helper only sets secrets, it doesn't mint credentials.

## Step 0 — Preflight

Run the bundled preflight to see auth state, the repo, and exactly which secrets
already exist. Names only — it never reads values.

```sh
bash "${CLAUDE_PLUGIN_ROOT}/scripts/check-secrets.sh"
```

(If `${CLAUDE_PLUGIN_ROOT}` isn't set, the script is at
`.claude/skills/ci-setup/scripts/check-secrets.sh`.)

If it reports `gh` missing or unauthenticated, stop and have the user run
`brew install gh` and `! gh auth login` before continuing.

Use the output to skip anything already `[x]`. Then tell the user what's left and
ask whether they want just the required token (build only), or the full signed-
release setup too. Don't push the 7 signing secrets on someone who only wants the
build passing.

## Step 1 — MPLUG_CI_TOKEN (required, enables build.yml)

MPlug (`github.com/olilarkin/mplug`) is private, so CI needs a read token to clone
it. Until this secret exists every build job is skipped on purpose.

This is a **browser handoff** — there is no CLI to mint a Personal Access Token
(you'd need a token to make a token). Open the creation page for the user:

```sh
open "https://github.com/settings/personal-access-tokens/new"
```

Then tell them precisely what to select — a **fine-grained** PAT with:
- **Resource owner**: the account/org that owns the `mplug` repo (`olilarkin`, or
  their fork's owner if they forked it).
- **Repository access**: Only select repositories → **mplug**.
- **Permissions**: Repository permissions → **Contents** → **Read-only**. Nothing
  else is needed.
- A short expiry is fine; they can rotate later.

They click **Generate token** and copy it. Now hand off the set command — have the
user run it so the token doesn't pass through you:

> With the token still on your clipboard, run:
> `! pbpaste | gh secret set MPLUG_CI_TOKEN`

**Public-mplug / no-token case:** if the user tells you their `mplug` is public,
the token isn't needed but the secret must still *exist* for the build guard to
pass. Have them run: `! printf '' | gh secret set MPLUG_CI_TOKEN`

After it's set, that's everything `build.yml` needs. Offer to push a trivial
commit or trigger a run (Step 3) to confirm the build goes green.

## Step 1b — Platform gating (optional, controls build cost)

`build.yml` fans out across eight job groups, and the four macOS runners
(`macos-15`: main desktop build, AUv3, iOS, visionOS) bill at **10×** minutes on
private repos; Windows is 2×, Linux/WASM 1×. Users watching cost usually don't
need every platform on every push.

Each job is guarded by a **repository variable**, so platforms toggle without
editing YAML:

```yaml
jobs:
  macos:
    if: vars.CI_MACOS != 'false'      # default ON; skipped only when set to 'false'
```

The variables, one per job: `CI_MACOS`, `CI_LINUX`, `CI_WINDOWS`,
`CI_WINDOWS_ARM`, `CI_AUV3`, `CI_IOS`, `CI_VISIONOS`, `CI_WASM`. Semantics are
**default-on** — an unset variable runs (keeps fresh template clones building
everything); only `--body false` skips a job, and a skipped job consumes zero
runner minutes.

These are plain config values, **not secrets**, so *you* can run the commands
directly (no `!` handoff needed). To disable a platform:

```sh
gh variable set CI_IOS --body false
```

Re-enable by setting it back to `true` or deleting it:

```sh
gh variable set CI_IOS --body true      # or: gh variable delete CI_IOS
```

Ask which platforms the user wants; set the unwanted ones to `false` and leave
the rest unset. Confirm the current state with `gh variable list`.

If a fresh template clone still has ungated jobs (no `if:` lines in `build.yml`),
add the `if: vars.CI_<JOB> != 'false'` guard to each job first — the variable
names above map one-to-one to the job ids.

## Step 2 — Signing + notarization (optional, 7 secrets for release.yml)

Only do this if the user wants signed, notarized macOS releases. `release.yml`
needs all seven **in addition to** `MPLUG_CI_TOKEN`, and fails fast listing any
that are missing. Walk them in this order; skip any already `[x]` in preflight.

Three of these come from a native UI or web UI (marked **handoff**); the rest are
pure CLI the user runs once they hold the value.

### 2a — Export the Developer ID certificate → `.p12`  (handoff: Keychain Access)

This can't be scripted reliably — exporting a private key from the login keychain
triggers an OS allow/password dialog. Open Keychain Access for them:

```sh
open -a "Keychain Access"
```

Guide them: find the **Developer ID Application: NAME (TEAMID)** certificate
(expand it to confirm it has a private key), right-click → **Export**, save as
`cert.p12`, and set an export password when prompted — **that password is
`P12_PASSWORD`**. Note the full certificate name (e.g.
`Developer ID Application: Jane Doe (AB12CD34EF)`) — that string is
`DEVELOPER_ID_APPLICATION`.

Then hand off the four commands (they run each; base64 of the local file is fine
to pipe, the password/name they type themselves):

```
# copy the certificate common name, then:
! pbpaste | gh secret set DEVELOPER_ID_APPLICATION
! base64 -i cert.p12 | gh secret set BUILD_CERTIFICATE_BASE64
# copy the export password, then:
! pbpaste | gh secret set P12_PASSWORD
! printf 'ci-temp-keychain-pw' | gh secret set KEYCHAIN_PASSWORD
```

`KEYCHAIN_PASSWORD` is arbitrary — any string; CI uses it for a throwaway
keychain. Remind them to delete `cert.p12` afterward (`rm cert.p12`).

### 2b — App Store Connect API key → `.p8`  (handoff: App Store Connect)

For notarization. Open the Integrations page:

```sh
open "https://appstoreconnect.apple.com/access/integrations/api"
```

Guide them: **App Store Connect API** tab → generate a key with the **Developer**
role. **Download `AuthKey_XXXX.p8` — it's a one-time download**, so make sure it
saved before leaving the page. Note the **Key ID** (next to the key) and the
**Issuer ID** (top of the page).

> **Use a dedicated key for CI — don't reuse a personal/admin key.** CI secrets
> leak in ways a laptop key can't (a compromised third-party Action, a PR that
> exfiltrates `secrets`, a logging slip). Scope the CI key to the **Developer**
> role (the minimum notarization needs) so a leak means "someone can notarize,"
> not "someone can edit your store listings / pull sales / manage testers." A
> dedicated key is also independently revocable without breaking anything else.
> This matters double in a template many people clone — teach least privilege.
>
> **API keys can't be created via the API** (Apple restricts Team-key creation to
> the web UI), so this one-time web visit is unavoidable — that's fine.
>
> If the user has the `asc` CLI configured, `asc auth issuer-id` prints the
> **Issuer ID** — it's account-wide (identical for every key, not secret), so it's
> safe to reuse even with a brand-new dedicated key. The GUI helper exposes this
> as an "Auto-fill Issuer ID (asc)" button. Don't pull the private key or Key ID
> from an existing broad-scope `asc` profile into CI — mint the dedicated key
> instead.

Then hand off the three commands:

```
! base64 -i AuthKey_XXXX.p8 | gh secret set NOTARY_KEY_BASE64   # fix the filename
# copy the Key ID, then:
! pbpaste | gh secret set NOTARY_KEY_ID
# copy the Issuer ID, then:
! pbpaste | gh secret set NOTARY_ISSUER_ID
```

`notarytool` also supports an Apple ID + app-specific password instead of an API
key; the `release.yml` header documents that alternative if the user prefers it.

## Step 3 — Verify and test

Re-run the preflight to confirm everything is `[x]`:

```sh
bash "${CLAUDE_PLUGIN_ROOT}/scripts/check-secrets.sh"
```

Then offer to exercise CI. **Before spending real minutes, run the dry run** — a
`workflow_dispatch` input on `build.yml` that runs a single 1× Linux job to prove
`MPLUG_CI_TOKEN` can read the private MPlug repo (the thing most likely to be
wrong) and skips every compile job. It also prints which platforms a real run
would build, per the `CI_*` gating variables:

```sh
gh workflow run build.yml -f dry_run=true
gh run watch
```

Once that's green, a real build is just a push (any commit; nudge one with an
empty commit if needed). For a signed release without cutting an actual release,
trigger the workflow manually — it signs, notarizes, and uploads the DMG as an
artifact:

```sh
gh workflow run release.yml
gh run watch
```

A real release runs on a version tag:

```sh
git tag v1.0.0 && git push --tags
```

When modifying anything under `.github/workflows/`, report CI status with
`gh run list` after pushing.

## Quick reference — what's automatable

| Step | Kind | Who does it |
|---|---|---|
| Preflight, verify, test run | CLI | You |
| Open every minting page | CLI (`open`) | You |
| Mint GitHub PAT | Browser handoff | User (in browser) |
| Export Developer ID cert | Native-UI handoff | User (Keychain) |
| Create ASC API key | Browser handoff | User (App Store Connect) |
| Every `gh secret set` | CLI touching a secret | **User**, via `!` prefix |
