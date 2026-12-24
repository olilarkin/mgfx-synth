# Turnstone

A synthesizer you can pick up and turn: four voices and a 16-step sequencer, in a
3D instrument drawn on the GPU. VST3, AUv2, CLAP and a standalone app, built with
[MPlug](https://github.com/olilarkin/mplug) and
[MGFX](https://github.com/olilarkin/mgfx-dev).

![The editor](docs/images/editor.png)

It began as an MGFX script, `turnstone.js`, with its sound in an AudioWorklet. Here
the script is the editor and the sound is C++.

## Playing

| | |
|---|---|
| Drag a knob | Turn it. Shift for fine control, double-click for the default |
| Scroll on a knob | Turn it a little |
| Click the keys, or type A W S E D … | Play. Z and X change the octave |
| Click a pad | Switch a step on or off |
| RUN, or Space | Start and stop the sequence |
| Drag the table, scroll, R | Orbit, zoom, reset the view |

While the sequence runs, notes transpose it instead of sounding. It follows the
host's tempo, and its position while the song plays. Turn off the *Host Sync*
parameter (it isn't on the panel) to use the TEMPO knob instead. MIDI velocity,
pitch bend (2 semitones) and the sustain pedal work too.

All the knobs, RUN and the pads can be automated and are saved with the session.

## Building

The quickest way is the `Makefile`, a thin convenience wrapper over the CMake
presets:

```bash
make release      # configure + build all desktop formats -> build/release/out/
make debug        # Debug config
make xcode        # generate the Xcode project (AUv3)
make ios          # generate the iOS Xcode project
make visionos     # generate the visionOS Xcode project
make wasm         # WCLAP (WebAssembly) build via emcmake
make validate     # pluginval / auval / clap-validator / CLI smoke test
make install      # copy release VST3 / AU / CLAP into ~/Library/Audio/Plug-Ins
make clean        # remove the build directory
```

The plugin name and AU codes are read out of `CMakeLists.txt`, so the targets
keep working after `rename_plugin.py`. Prefer to drive CMake directly? The
presets underneath are:

```bash
# Configure + build (Release, Ninja)
cmake --preset release
cmake --build --preset release

# Windows (Visual Studio 2022)
cmake --preset windows-x64-release
cmake --build --preset windows-x64-release
```

Plain CMake without presets also works:

```bash
cmake -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build
```

MPlug and MGFX are pulled automatically via CMake `FetchContent`, and MGFX
downloads a prebuilt Skia, so the first configure takes a few minutes. Some
submodules use `git@github.com:` URLs, so you need a GitHub SSH key (or a git
`insteadOf` rule, as in the CI workflows).

To build against local checkouts instead of cloning, point
`FETCHCONTENT_SOURCE_DIR_MPLUG` and/or `FETCHCONTENT_SOURCE_DIR_MGFX` at them:

```bash
cmake --preset release -DFETCHCONTENT_SOURCE_DIR_MPLUG=/path/to/mplug
```

With the Makefile, set `MPLUG_DIR` and/or `MGFX_DIR` (as arguments or environment
variables) and it forwards the same flags to every build target:

```bash
make release MPLUG_DIR=/path/to/mplug
export MPLUG_DIR=/path/to/mplug   # then plain `make release`, `make xcode`, …
```

### AUv3 (macOS / iOS / visionOS)

The AudioUnit v3 app extension must be built with Xcode, so it uses CMake's
Xcode generator. There's no checked-in `.xcodeproj` — CMake generates one. Open
it in Xcode to develop, sign, and run the AUv3 on a device or simulator:

```bash
cmake --preset xcode      # macOS  -> build/xcode/Turnstone.xcodeproj (AUv3 + desktop)
cmake --preset ios        # iOS    -> build/ios/Turnstone.xcodeproj
cmake --preset visionos   # visionOS -> build/visionos/Turnstone.xcodeproj
open build/ios/Turnstone.xcodeproj
```

The generated project has `…AUv3Framework`, `…AUv3Extension`, and `…AUv3App`
(host) targets. Select the host-app scheme, set your Team in Signing &
Capabilities, and Run. On iOS/visionOS only the AUv3 is built (the desktop
formats don't apply there). CI builds these unsigned on every push.

### Code signing (macOS)

Some hosts — notably **Ableton Live** — refuse to load unsigned VST3/CLAP/AU
plugins on macOS. So every built bundle (VST3, AUv2, CLAP, App) is **ad-hoc
code signed** after build by default, which is enough for hosts to load them
locally. No certificate or Apple Developer account is required.

To sign with a real identity, or to turn signing off:

```bash
# Developer ID (or any keychain identity) instead of ad-hoc
cmake --preset release -DTURNSTONE_CODESIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)"

# Disable post-build signing entirely
cmake --preset release -DTURNSTONE_CODESIGN=OFF
```

For distributed releases, the release workflow re-signs the bundles with a
Developer ID + hardened runtime and notarizes them (see below), so this
ad-hoc step is harmless there.

### Requirements

- CMake 3.25+, a C++20 compiler, Git, Python 3.7+
- **macOS**: 15 or later, Xcode / Command Line Tools
- **Windows**: Visual Studio 2022 with *C++ Clang tools*. MGFX doesn't build with
  Microsoft's compiler: one of its strings is too long
- **Linux**: `ninja-build libasound2-dev libgtk-3-dev libwebkit2gtk-4.1-dev`

## The code

| File | Role |
|------|------|
| `src/turnstone_synth.h` | The sound and the sequencer. No dependencies |
| `src/turnstone_parameters.h` | The parameters, and what their values mean |
| `src/turnstone.h` | The plugin: connects the synth to the host and the editor |
| `src/ui/turnstone.js` | The editor: everything you see, and its input |
| `src/turnstone_ui.cpp` | Runs the script and connects it to the plugin |
| `src/turnstone_editor_{mac.mm,win.cpp}` | The native view, a timer and the mouse |

- **State goes to the script** through an MGFX `AudioDataBridge` before each frame:
  parameters, step, sounding keys and waveform. **Commands come back** as lines of
  text after each event. `turnstone.js` describes both.
- **One thread.** The script, its events and its frames all run on the UI thread,
  as MGFX's JavaScript engine needs. Nothing is drawn in a Skia callback, because
  MGFX waits for the GPU after those, and a frame is skipped if the GPU is busy.
- **It rests.** Three seconds after the last sound or change, drawing stops.
- The script is embedded in the binary. To work on its looks without the plugin
  (silently): `mgfx run src/ui/turnstone.js`.

The editor is for macOS and Windows x64 (**CI builds it on Windows, but nobody has
used it there yet**).
Elsewhere, and in AUv3 and WCLAP, hosts show their generic parameter UI. Configure
with `-DTURNSTONE_EDITOR=OFF` to leave it out.

## Tests

```bash
make validate                                                 # pluginval, auval, clap-validator (installs the plugin)
tests/compare_with_worklet.sh ../mgfx-examples/turnstone.js   # C++ synth against the original worklet; sequencer timing
cmake --preset release -DTURNSTONE_TESTS=ON                   # the editor, with made-up input (macOS)
cmake --build --preset release --target TurnstoneEditorTest
build/release/TurnstoneEditorTest [folder for screenshots]
```

## Continuous integration

There are two complementary CI paths — use either or both:

**GitHub Actions** — desktop builds and direct distribution.
`.github/workflows/build.yml` builds all formats on **macOS, Windows, and Linux**
on every push / pull request, and runs validation: **pluginval** (VST3/AU),
**auval** (AU), **clap-validator** (CLAP), and a CLI smoke test.
`.github/workflows/release.yml` produces a signed + notarized macOS DMG on a
version tag. Builds need no secrets; signed releases take
seven. **[docs/CI_SETUP.md](docs/CI_SETUP.md) is the full step-by-step
recipe**, with copy-pasteable `gh secret set` commands.

**Xcode Cloud** — the AUv3 app on TestFlight. Builds the AUv3 host app
(`TurnstoneAUv3App`) for **iOS, visionOS, or macOS** with Apple-managed signing and
distributes it to **TestFlight** — the piece GitHub Actions can't do (it builds
iOS/visionOS unsigned). `ci_scripts/ci_post_clone.sh` regenerates the CMake Xcode
project on Apple's runner. **[docs/XCODE_CLOUD.md](docs/XCODE_CLOUD.md) is the
full recipe.**

## License

[BSD 2-Clause](LICENSE). MPlug, MGFX and the libraries they use have their own licenses.
