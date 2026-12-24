# CI setup

A linear, copy-pasteable recipe for enabling GitHub Actions on a repo created
from this template. Two workflows ship with the template:

- **`.github/workflows/build.yml`** — builds all formats on macOS, Windows, and
  Linux on every push / pull request, and runs validation (pluginval, auval,
  clap-validator, CLI smoke test).
- **`.github/workflows/release.yml`** — runs on a version tag (`v*`), builds the
  macOS plugins + app, Developer ID codesigns them with a hardened runtime,
  notarizes + staples a DMG, and attaches it to the GitHub Release.

You need **one secret to make CI run at all**, and **seven more** only if you
want signed + notarized releases.

The `gh secret set` commands below read the value from your clipboard/stdin so
secrets never land in your shell history. Run them from inside the repo, or add
`--repo OWNER/REPO`. Install/authenticate the CLI first with `gh auth login`.

---

## 1. Enable CI — `MPLUG_CI_TOKEN` (required)

MPlug is a private repository, so CI needs a token to fetch it. Until this
secret exists, **every build job is skipped on purpose** — a fresh template repo
does no work until you add it. Fork pull requests never receive the secret, so
their CI fails explicitly (they can't validate against the private dependency).

Create a **fine-grained Personal Access Token** (or a GitHub App installation
token) with **read access to the MPlug repository's contents**, then:

```sh
# paste the token when prompted (no echo)
gh secret set MPLUG_CI_TOKEN
```

The workflow rewrites git URLs to use this token when cloning dependencies.

> If MPlug is public for you, the secret can be empty and CI will fetch it
> without auth — but the secret must still exist for the build guard to pass:
> `printf '' | gh secret set MPLUG_CI_TOKEN`.

That's everything `build.yml` needs. Push a commit and the build jobs run.

---

## 2. Enable signed + notarized releases (optional — 7 secrets)

`release.yml` needs the seven secrets below **in addition to** `MPLUG_CI_TOKEN`.
The release job has a "Check signing secrets" step that fails fast and lists any
that are missing, so you'll know immediately if one is absent.

| Secret | What it is |
|---|---|
| `DEVELOPER_ID_APPLICATION` | `Developer ID Application: NAME (TEAMID)` |
| `BUILD_CERTIFICATE_BASE64` | base64 of your Developer ID Application `.p12` |
| `P12_PASSWORD` | password for that `.p12` |
| `KEYCHAIN_PASSWORD` | any string (temporary CI keychain password) |
| `NOTARY_KEY_BASE64` | base64 of an App Store Connect API key (`.p8`) |
| `NOTARY_KEY_ID` | the API key's Key ID |
| `NOTARY_ISSUER_ID` | the API key's Issuer ID |

### 2a. Export the signing certificate

In **Keychain Access**, find your **Developer ID Application** certificate,
export it as a `.p12` (you'll set a password — that's `P12_PASSWORD`), then:

```sh
# the certificate common name, e.g. "Developer ID Application: Jane Doe (AB12CD34EF)"
gh secret set DEVELOPER_ID_APPLICATION

# base64 of the exported .p12
base64 -i cert.p12 | gh secret set BUILD_CERTIFICATE_BASE64

# the password you set when exporting the .p12
gh secret set P12_PASSWORD

# any string — CI creates a throwaway keychain and locks it with this
printf 'ci-temp-keychain-pw' | gh secret set KEYCHAIN_PASSWORD
```

### 2b. Create the App Store Connect API key (for notarization)

At **App Store Connect → Users and Access → Integrations → App Store Connect
API**, create a key with the **Developer** role. Download the `AuthKey_XXXX.p8`
(one-time download) and note its **Key ID** and the team's **Issuer ID**.

```sh
# base64 of the downloaded .p8
base64 -i AuthKey_XXXX.p8 | gh secret set NOTARY_KEY_BASE64

# the Key ID shown next to the key
gh secret set NOTARY_KEY_ID

# the Issuer ID shown at the top of the Integrations page
gh secret set NOTARY_ISSUER_ID
```

> `notarytool` also supports an Apple ID + app-specific password instead of an
> API key (`--apple-id` / `--password` / `--team-id`), but Apple recommends the
> API key. See the `release.yml` header for that alternative.

The app's hardened-runtime entitlements live in
`resources/entitlements.mac.plist`.

---

## 3. Verify

List what's configured:

```sh
gh secret list
```

Run a release:

```sh
git tag v1.0.0
git push --tags
```

Or trigger `release.yml` manually (`workflow_dispatch`) to sign + notarize and
upload the DMG as a build artifact **without** creating a release:

```sh
gh workflow run release.yml
```

Watch progress:

```sh
gh run list
gh run watch
```

---

## Related

- Local (non-CI) code signing for development — including the default ad-hoc
  signing that requires no certificate — is covered in the main
  [README](../README.md#code-signing-macos).
