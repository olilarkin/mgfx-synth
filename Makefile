# Convenience wrapper around the CMake presets (see CMakePresets.json).
#   make release      - configure + build all desktop formats -> build/release/out/
#   make debug        - same, Debug config -> build/debug/out/
#   make xcode        - generate the Xcode project (AUv3) -> build/xcode/
#   make ios          - generate the iOS Xcode project -> build/ios/
#   make visionos     - generate the visionOS Xcode project -> build/visionos/
#   make wasm         - WCLAP (WebAssembly) build via emcmake -> build/wasm/
#   make validate     - run pluginval / auval / clap-validator / CLI smoke test
#   make install      - copy release VST3 / AU / CLAP into ~/Library/Audio/Plug-Ins
#   make clean        - remove the build directory
#
# Plugin name and AU codes are read straight out of CMakeLists.txt, so this
# Makefile keeps working after rename_plugin.py (which can't rewrite an
# extensionless Makefile). Override any of them on the command line if needed,
# e.g.  make validate AU_MFR=Acme
#
# Building against a local MPlug checkout instead of cloning it every time:
# point MPLUG_DIR at your checkout, as a command-line arg or an environment
# variable. It maps to CMake's FETCHCONTENT_SOURCE_DIR_MPLUG (see CMakeLists.txt),
# so the sources are reused instead of re-fetched.
#   make release MPLUG_DIR=/path/to/mplug
#   export MPLUG_DIR=/path/to/mplug   # then plain `make release`

# MGFX_DIR does the same for MGFX (a checkout with its submodules).

# When MPLUG_DIR or MGFX_DIR is set (CLI or environment), tell FetchContent to
# use it rather than cloning. Empty otherwise, so the default clone stands.
MPLUG_DIR ?=
MGFX_DIR ?=
CMAKE_ARGS := $(if $(strip $(MPLUG_DIR)),-DFETCHCONTENT_SOURCE_DIR_MPLUG=$(abspath $(MPLUG_DIR)),) \
              $(if $(strip $(MGFX_DIR)),-DFETCHCONTENT_SOURCE_DIR_MGFX=$(abspath $(MGFX_DIR)),)

# Derived from CMakeLists.txt: project(<name> ...) and the mplug_add_plugin call.
PLUGIN     ?= $(shell sed -n 's/^project.\([A-Za-z0-9_]*\).*/\1/p' CMakeLists.txt | head -1)
AU_TYPE    ?= $(shell sed -n 's/.*AU_TYPE[[:space:]]*"\([a-zA-Z]*\)".*/\1/p' CMakeLists.txt | head -1)
AU_SUBTYPE ?= $(shell sed -n 's/.*AU_SUBTYPE[[:space:]]*"\([a-zA-Z]*\)".*/\1/p' CMakeLists.txt | head -1)
# 4-char AudioUnit manufacturer code. Not expressed in CMakeLists, so it defaults
# to the template's vendor code; override if your manufacturer code differs.
AU_MFR     ?= MPlg

PLUGINVAL ?= /Applications/pluginval.app/Contents/MacOS/pluginval
OUT := build/release/out

.PHONY: release debug xcode ios visionos wasm validate install clean

release:
	cmake --preset release $(CMAKE_ARGS)
	cmake --build --preset release

debug:
	cmake --preset debug $(CMAKE_ARGS)
	cmake --build --preset debug

xcode:
	cmake --preset xcode $(CMAKE_ARGS)

ios:
	cmake --preset ios $(CMAKE_ARGS)

visionos:
	cmake --preset visionos $(CMAKE_ARGS)

wasm:
	emcmake cmake -B build/wasm -G Ninja -DCMAKE_BUILD_TYPE=Release -DMPLUG_BUILD_WCLAP=ON $(CMAKE_ARGS)
	cmake --build build/wasm

# auval loads the component from ~/Library, so install first.
validate: release install
	$(PLUGINVAL) --strictness-level 5 --skip-gui-tests --validate $(OUT)/$(PLUGIN).vst3
	killall -9 AudioComponentRegistrar 2>/dev/null || true
	auval -v $(AU_TYPE) $(AU_SUBTYPE) $(AU_MFR)
	clap-validator validate $(OUT)/$(PLUGIN).clap
	$(OUT)/$(PLUGIN)Cli --info
	$(OUT)/$(PLUGIN)Cli --benchmark --iterations 1000 --warmup 100

install: release
	mkdir -p ~/Library/Audio/Plug-Ins/VST3 ~/Library/Audio/Plug-Ins/Components ~/Library/Audio/Plug-Ins/CLAP
	rm -rf ~/Library/Audio/Plug-Ins/VST3/$(PLUGIN).vst3 \
	       ~/Library/Audio/Plug-Ins/Components/$(PLUGIN).component \
	       ~/Library/Audio/Plug-Ins/CLAP/$(PLUGIN).clap
	cp -R $(OUT)/$(PLUGIN).vst3 ~/Library/Audio/Plug-Ins/VST3/
	cp -R $(OUT)/$(PLUGIN).component ~/Library/Audio/Plug-Ins/Components/
	cp -R $(OUT)/$(PLUGIN).clap ~/Library/Audio/Plug-Ins/CLAP/

clean:
	rm -rf build
