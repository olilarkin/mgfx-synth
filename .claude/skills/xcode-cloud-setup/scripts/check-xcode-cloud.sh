#!/usr/bin/env bash
# Preflight for Xcode Cloud setup. Reports what's ready and what's left so the
# skill knows the next step. Read-only: it lists names/paths and auth state, and
# never reads or prints key material.
#
# Usage: check-xcode-cloud.sh [REPO_DIR]
#   REPO_DIR defaults to the git top-level of the current directory (the plugin
#   repo you're setting up), falling back to $PWD.
set -euo pipefail

REPO_DIR="${1:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
cd "$REPO_DIR"
echo "Repo: $REPO_DIR"
echo

ok=0
todo=0
mark() { if [ "$1" = "y" ]; then echo "  [x] $2"; else echo "  [ ] $2"; todo=$((todo+1)); fi; }

# --- asc CLI + auth -------------------------------------------------------
echo "App Store Connect CLI (asc):"
if command -v asc >/dev/null 2>&1; then
  mark y "asc installed ($(asc --version 2>/dev/null | head -1))"
  if asc auth status >/dev/null 2>&1; then
    mark y "asc authenticated (App Store Connect API key)"
    ASC_AUTHED=1
  else
    mark n "asc authenticated  <-- run 'asc auth login' (App Manager role for Xcode Cloud)"
    ASC_AUTHED=0
  fi
else
  mark n "asc installed  <-- brew install asc"
  ASC_AUTHED=0
fi

# --- repo scaffolding -----------------------------------------------------
echo
echo "Repo scaffolding:"
if [ -f ci_scripts/ci_post_clone.sh ]; then
  if [ -x ci_scripts/ci_post_clone.sh ]; then
    mark y "ci_scripts/ci_post_clone.sh present and executable"
  else
    mark n "ci_scripts/ci_post_clone.sh present but NOT executable  <-- chmod +x ci_scripts/ci_post_clone.sh"
  fi
else
  mark n "ci_scripts/ci_post_clone.sh  <-- missing (ships with the template)"
fi

if grep -q '"CMAKE_XCODE_GENERATE_SCHEME"' CMakePresets.json 2>/dev/null; then
  mark y "CMakePresets.json generates shared schemes (CMAKE_XCODE_GENERATE_SCHEME)"
else
  mark n "CMakePresets.json shared-scheme flag  <-- add CMAKE_XCODE_GENERATE_SCHEME: ON to apple-xcode-base"
fi

# --- bundle identifier ----------------------------------------------------
echo
echo "Signing prerequisites:"
if grep -q 'com\.example\.myplugin' CMakeLists.txt 2>/dev/null; then
  mark n "bundle id set to your own reverse-domain  <-- still com.example.myplugin in CMakeLists.txt"
else
  mark y "bundle id changed from the template default"
fi

# --- local generated project (to onboard the workflow from Xcode) ---------
echo
echo "Local project to onboard from (Product → Xcode Cloud → Create Workflow):"
found_proj=""
for p in ios visionos xcode; do
  if [ -d "build/$p/Turnstone.xcodeproj" ]; then
    found_proj="build/$p/Turnstone.xcodeproj"
    break
  fi
done
if [ -n "$found_proj" ]; then
  mark y "generated project present: $found_proj"
else
  mark n "generated project  <-- run 'make ios' (or make visionos / make xcode) to create one"
fi

# --- Xcode Cloud product (manual bootstrap, read via asc) -----------------
echo
echo "Xcode Cloud product (created once in Xcode / App Store Connect — not via API):"
if [ "${ASC_AUTHED:-0}" = "1" ]; then
  if asc xcode-cloud products list >/dev/null 2>&1; then
    count="$(asc xcode-cloud products list --output json 2>/dev/null | grep -c '"id"' || true)"
    if [ "${count:-0}" -gt 0 ]; then
      mark y "Xcode Cloud product(s) found ($count) — bootstrap done; workflows can be managed via asc"
    else
      mark n "Xcode Cloud product  <-- enable Xcode Cloud for the app in Xcode first"
    fi
  else
    mark n "Xcode Cloud product  <-- could not list products (check key role / App access)"
  fi
else
  echo "  [ ] (skipped — asc not authenticated)"
  todo=$((todo+1))
fi

# --- summary --------------------------------------------------------------
echo
if [ "$todo" -eq 0 ]; then
  echo "All preflight checks passed. Trigger a run: asc xcode-cloud run --app <APP_ID> --workflow <NAME> --branch main --wait"
else
  echo "$todo item(s) still to do — see the [ ] lines above and docs/XCODE_CLOUD.md."
fi
