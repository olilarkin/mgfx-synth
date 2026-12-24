#!/usr/bin/env bash
# Preflight for CI secret setup. Prints which required/optional secrets are
# already configured on the current repo so the skill knows what's left to do.
# Reads nothing sensitive — `gh secret list` only exposes names, never values.
set -euo pipefail

REQUIRED=(MPLUG_CI_TOKEN)
SIGNING=(
  DEVELOPER_ID_APPLICATION
  BUILD_CERTIFICATE_BASE64
  P12_PASSWORD
  KEYCHAIN_PASSWORD
  NOTARY_KEY_BASE64
  NOTARY_KEY_ID
  NOTARY_ISSUER_ID
)

if ! command -v gh >/dev/null 2>&1; then
  echo "gh CLI not found. Install it (brew install gh) and run 'gh auth login'."
  exit 1
fi

if ! gh auth status >/dev/null 2>&1; then
  echo "gh is not authenticated. Run 'gh auth login' first."
  exit 1
fi

REPO="$(gh repo view --json nameWithOwner -q .nameWithOwner 2>/dev/null || echo '?')"
echo "Repo: $REPO"

# One call; names only.
CONFIGURED="$(gh secret list --json name -q '.[].name' 2>/dev/null || true)"

has() { printf '%s\n' "$CONFIGURED" | grep -qx "$1"; }

echo
echo "Required (build.yml runs only once this exists):"
for s in "${REQUIRED[@]}"; do
  if has "$s"; then echo "  [x] $s"; else echo "  [ ] $s   <-- MISSING"; fi
done

echo
echo "Signing + notarization (release.yml — all 7 needed for signed releases):"
missing_signing=0
for s in "${SIGNING[@]}"; do
  if has "$s"; then echo "  [x] $s"; else echo "  [ ] $s"; missing_signing=$((missing_signing+1)); fi
done

echo
if has MPLUG_CI_TOKEN; then
  echo "build.yml: ENABLED"
else
  echo "build.yml: DISABLED (add MPLUG_CI_TOKEN to enable)"
fi
if [ "$missing_signing" -eq 0 ]; then
  echo "release.yml signing: READY"
else
  echo "release.yml signing: $missing_signing of 7 signing secrets missing"
fi
