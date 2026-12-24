#!/bin/bash
# Checks the C++ synth against the AudioWorklet that it was ported from: renders the
# same notes with both at 48 kHz and compares the samples.
#
#   tests/compare_with_worklet.sh path/to/mgfx-examples/turnstone.js
#
# Needs Node and a C++20 compiler.
set -euo pipefail
original=${1:?usage: $0 path/to/the/original/turnstone.js}
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

"${CXX:-c++}" -std=c++20 -O2 -Wall -Wextra -o "$work/render" "$here/render.cpp"
"$work/render" "$work/port.f32"
node "$here/compare.mjs" "$original" "$work/port.f32"
