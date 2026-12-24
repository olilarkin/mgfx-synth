cmake_minimum_required(VERSION 3.25)

project(Turnstone
  VERSION 0.0.1
  DESCRIPTION "A synthesizer you can pick up and turn"
  LANGUAGES CXX C
)

# Enable Objective-C++ on Apple platforms (needed for the macOS editor)
if(APPLE)
  enable_language(OBJCXX)
endif()

# Default macOS build architecture (desktop only — iOS/visionOS set their own):
#   * CI (the CI env var is set, e.g. on GitHub Actions) → universal arm64;x86_64
#     so released artifacts run on both Apple Silicon and Intel.
#   * Local dev → just the host arch, for faster builds and smaller binaries.
# Pass -DCMAKE_OSX_ARCHITECTURES=... explicitly to override either default.
if(APPLE AND NOT CMAKE_OSX_ARCHITECTURES
   AND NOT CMAKE_SYSTEM_NAME STREQUAL "iOS"
   AND NOT CMAKE_SYSTEM_NAME STREQUAL "visionOS")
  if(DEFINED ENV{CI})
    set(CMAKE_OSX_ARCHITECTURES "arm64;x86_64")
  else()
    set(CMAKE_OSX_ARCHITECTURES "${CMAKE_HOST_SYSTEM_PROCESSOR}")
  endif()
  message(STATUS "macOS architectures: ${CMAKE_OSX_ARCHITECTURES} "
                 "(override with -DCMAKE_OSX_ARCHITECTURES=...)")
endif()

# MPlug's minimum. Set here so MGFX is built for the same macOS version.
if(APPLE AND NOT CMAKE_OSX_DEPLOYMENT_TARGET
   AND NOT CMAKE_SYSTEM_NAME STREQUAL "iOS"
   AND NOT CMAKE_SYSTEM_NAME STREQUAL "visionOS")
  set(CMAKE_OSX_DEPLOYMENT_TARGET "15.0" CACHE STRING "Minimum macOS version" FORCE)
endif()

# The Skia libraries MGFX downloads use the static MSVC runtime, and everything
# linked into one binary has to agree.
if(MSVC AND NOT DEFINED CMAKE_MSVC_RUNTIME_LIBRARY)
  set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
endif()

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

# ----------------------------------------------------------------------------
# Fetch the MPlug framework
#
# By default this clones MPlug from GitHub. For local development against a
# checkout of MPlug, configure with:
#   cmake -B build -DFETCHCONTENT_SOURCE_DIR_MPLUG=/path/to/mplug
# ----------------------------------------------------------------------------
include(FetchContent)

FetchContent_Declare(mplug
  GIT_REPOSITORY https://github.com/olilarkin/mplug.git
  GIT_TAG        main
  GIT_SHALLOW    TRUE
)

# Don't build MPlug's own examples/tests when consumed as a dependency
set(MPLUG_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(MPLUG_BUILD_TESTS OFF CACHE BOOL "" FORCE)

FetchContent_MakeAvailable(mplug)

# ----------------------------------------------------------------------------
# Fetch MGFX, which draws the editor
#
# The editor is built for macOS and Windows x64. On other targets the plugin is
# headless, MGFX is not fetched and hosts show their generic parameter UI:
#   * Linux: the editor needs an X11 shell driven by the host's run loop
#   * Windows ARM64/ARM64EC: MGFX has no prebuilt Skia for them
#   * iOS/visionOS, WCLAP: MPlug builds these formats without an editor
#
# For local development against a checkout of MGFX (with its submodules):
#   cmake -B build -DFETCHCONTENT_SOURCE_DIR_MGFX=/path/to/mgfx
# ----------------------------------------------------------------------------
set(TURNSTONE_EDITOR_SUPPORTED OFF)
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
  set(TURNSTONE_EDITOR_SUPPORTED ON)
elseif(WIN32 AND NOT "${CMAKE_GENERATOR_PLATFORM};${CMAKE_SYSTEM_PROCESSOR};${CMAKE_CXX_COMPILER_ARCHITECTURE_ID}" MATCHES "ARM|aarch64")
  set(TURNSTONE_EDITOR_SUPPORTED ON)
endif()
option(TURNSTONE_EDITOR "Build the MGFX editor" ${TURNSTONE_EDITOR_SUPPORTED})

if(TURNSTONE_EDITOR)
  FetchContent_Declare(mgfx
    GIT_REPOSITORY https://github.com/olilarkin/mgfx-dev.git
    GIT_TAG        main
    GIT_SHALLOW    TRUE
  )

  # Static, so each plugin is one self-contained binary and can share a host
  # process with other MGFX plugins.
  set(MGFX_STATIC ON CACHE BOOL "" FORCE)
  set(MGFX_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)

  # The editor is a script, src/ui/turnstone.js
  set(MGFX_ENABLE_JS ON CACHE BOOL "" FORCE)
  # Only for fetch(), which the script doesn't use
  set(CMAKE_DISABLE_FIND_PACKAGE_CURL ON)

  # Features this editor doesn't use.
  foreach(feature IMGUI WEBVIEW PLAYER MARKDOWN)
    set(MGFX_ENABLE_${feature} OFF CACHE BOOL "" FORCE)
  endforeach()
  # Unused too, but MGFX's resource loader doesn't link without its audio
  # decoder, which is only built when SFX or PLAYER is on.
  set(MGFX_ENABLE_SFX ON CACHE BOOL "" FORCE)

  FetchContent_MakeAvailable(mgfx)

  # MGFX and MPlug each have a copy of CHOC, and they differ. Everything that is
  # linked into one binary has to use the same one.
  target_include_directories(mgfx BEFORE PRIVATE "$<TARGET_PROPERTY:choc,INTERFACE_INCLUDE_DIRECTORIES>")

  # Embed the script in the plugin, as bytes: MSVC limits the length of strings
  set(TURNSTONE_SCRIPT "${CMAKE_CURRENT_SOURCE_DIR}/src/ui/turnstone.js")
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${TURNSTONE_SCRIPT}")
  file(READ "${TURNSTONE_SCRIPT}" TURNSTONE_SCRIPT_BYTES HEX)
  string(REGEX REPLACE "(..)" "0x\\1," TURNSTONE_SCRIPT_BYTES "${TURNSTONE_SCRIPT_BYTES}")
  file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/generated/turnstone_script.h"
       CONTENT "#pragma once\ninline constexpr unsigned char kTurnstoneScript[] = {@TURNSTONE_SCRIPT_BYTES@};\n" @ONLY)
endif()

# ----------------------------------------------------------------------------
# Native plugin formats (skipped when building WebAssembly/WCLAP via Emscripten).
# Produces: TurnstoneClap, TurnstoneVST3, TurnstoneAUv2 (macOS), TurnstoneApp,
#           TurnstoneCli, TurnstonePython
#
# The GUI is drawn by MGFX. src/turnstone_ui.cpp holds the cross-platform UI and
# src/turnstone_editor_{mac.mm,win.cpp} embed it in the host's window.
# ----------------------------------------------------------------------------
# iOS / visionOS (and their simulators) only support the AUv3 app-extension
# format; the desktop formats (App/VST3/CLI/...) can't configure there.
if(CMAKE_SYSTEM_NAME STREQUAL "iOS" OR CMAKE_SYSTEM_NAME STREQUAL "visionOS")
  set(TURNSTONE_APPLE_EMBEDDED TRUE)
endif()

if(TURNSTONE_APPLE_EMBEDDED)
  # ---- iOS / visionOS: AUv3 app extension only (requires -G Xcode) ----
  include(MPlugAUv3)

  mplug_add_auv3(TurnstoneAUv3
    PLUGIN_CLASS Turnstone
    PLUGIN_HEADER src/turnstone.h
    IDENTIFIER "com.olilarkin.turnstone"
    SUBTYPE "Turn"
    MANUFACTURER "MPlg"
    TYPE "aumu"
    VERSION "${PROJECT_VERSION}"
    DESCRIPTION "A four-voice synthesizer with a 16-step sequencer"
    SOURCES src/turnstone.cpp
  )

elseif(NOT EMSCRIPTEN)
  # ---- Native desktop formats (macOS / Windows / Linux) ----
  # MPlug plugin macros (provides mplug_add_plugin). Included here so the native
  # VST3 SDK target isn't created for Emscripten/WCLAP builds.
  include(MPlugPlugin)

  set(TURNSTONE_EDITOR_SOURCES)
  if(TURNSTONE_EDITOR)
    set(TURNSTONE_EDITOR_SOURCES
      src/turnstone_ui.h
      src/turnstone_ui.cpp)
    if(APPLE)
      list(APPEND TURNSTONE_EDITOR_SOURCES src/turnstone_editor_mac.mm)
      set_source_files_properties(src/turnstone_editor_mac.mm PROPERTIES COMPILE_OPTIONS "-fobjc-arc")
    elseif(WIN32)
      list(APPEND TURNSTONE_EDITOR_SOURCES src/turnstone_editor_win.cpp)
    else()
      message(FATAL_ERROR "TURNSTONE_EDITOR: there is no editor shell for ${CMAKE_SYSTEM_NAME} yet")
    endif()
  endif()

  mplug_add_plugin(Turnstone
    PLUGIN_CLASS Turnstone
    PLUGIN_HEADER src/turnstone.h
    PLUGIN_ID "com.olilarkin.turnstone"
    VERSION "${PROJECT_VERSION}"
    AU_SUBTYPE "Turn"
    AU_TYPE "aumu"
    CLAP_DESCRIPTION "A four-voice synthesizer with a 16-step sequencer"
    CLAP_FEATURES "instrument" "synthesizer" "stereo"
    VST3_CATEGORY "Instrument|Synth"
    APP_NAME "Turnstone"
    SOURCES
      src/turnstone.h
      src/turnstone_parameters.h
      src/turnstone_synth.h
      src/turnstone.cpp
    EDITOR_SOURCES
      ${TURNSTONE_EDITOR_SOURCES}
  )

  # Link MGFX to the formats that compile the editor, and tell the plugin class
  # it has one. (mplug_add_plugin's LINK_LIBRARIES would also link it into the
  # headless CLI and Python targets.)
  if(TURNSTONE_EDITOR)
    foreach(_fmt VST3 AUv2 Clap VST2 AAX App)
      if(TARGET Turnstone${_fmt})
        target_link_libraries(Turnstone${_fmt} PRIVATE mgfx)
        target_compile_definitions(Turnstone${_fmt} PRIVATE TURNSTONE_HAS_EDITOR=1)
        target_include_directories(Turnstone${_fmt} PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/generated")
      endif()
    endforeach()
  endif()

  # Runs the editor with made-up input and checks what it does to the plugin
  option(TURNSTONE_TESTS "Build the editor test (macOS)" OFF)
  if(TURNSTONE_TESTS AND TURNSTONE_EDITOR AND APPLE)
    add_executable(TurnstoneEditorTest tests/editor_test.mm)
    set_source_files_properties(tests/editor_test.mm PROPERTIES COMPILE_OPTIONS "-fobjc-arc")
    target_link_libraries(TurnstoneEditorTest PRIVATE mplug_static mgfx "-framework Cocoa")
    target_compile_definitions(TurnstoneEditorTest PRIVATE TURNSTONE_HAS_EDITOR=1)
    target_include_directories(TurnstoneEditorTest PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/generated")
  endif()

  # --------------------------------------------------------------------------
  # Ad-hoc code signing (macOS)
  #
  # Some hosts — notably Ableton Live — refuse to load unsigned VST3/CLAP/AU
  # plugins on macOS. We ad-hoc sign every built bundle by default so freshly
  # built plugins load without a manual `codesign` step.
  #
  #   * The default identity "-" is ad-hoc: no certificate required, no
  #     Gatekeeper/notarization guarantees — enough for local development and
  #     the host's load-time signature check.
  #   * For distribution, the release workflow re-signs these bundles with a
  #     Developer ID + hardened runtime (see .github/workflows/release.yml),
  #     so this step is harmless there.
  #
  # Override the identity for real signing, or turn signing off entirely:
  #   cmake -B build -DTURNSTONE_CODESIGN_IDENTITY="Developer ID Application: ..."
  #   cmake -B build -DTURNSTONE_CODESIGN=OFF
  # --------------------------------------------------------------------------
  if(APPLE)
    option(TURNSTONE_CODESIGN "Code sign macOS bundles after build" ON)
    set(TURNSTONE_CODESIGN_IDENTITY "-" CACHE STRING
        "codesign identity for the post-build signing step (\"-\" = ad-hoc)")

    if(TURNSTONE_CODESIGN)
      foreach(_fmt VST3 AUv2 Clap App)
        set(_tgt Turnstone${_fmt})
        if(TARGET ${_tgt})
          add_custom_command(TARGET ${_tgt} POST_BUILD
            COMMAND codesign --force --sign "${TURNSTONE_CODESIGN_IDENTITY}"
                    --timestamp=none "$<TARGET_BUNDLE_DIR:${_tgt}>"
            COMMENT "Code signing ${_tgt} with identity '${TURNSTONE_CODESIGN_IDENTITY}'"
            VERBATIM)
        endif()
      endforeach()
    endif()
  endif()
endif()

# ----------------------------------------------------------------------------
# WebAssembly CLAP (WCLAP) — the plugin compiled to run in the browser.
# Enable with -DMPLUG_BUILD_WCLAP=ON via the Emscripten toolchain (emcmake).
# Headless: no editor sources.
# ----------------------------------------------------------------------------
if(MPLUG_BUILD_WCLAP)
  include(MPlugWClap)

  mplug_add_wclap(TurnstoneWClap
    PLUGIN_CLASS Turnstone
    PLUGIN_HEADER src/turnstone.h
    PLUGIN_ID "com.olilarkin.turnstone"
    VENDOR "MPlug"
    VERSION "${PROJECT_VERSION}"
    DESCRIPTION "A four-voice synthesizer with a 16-step sequencer"
    FEATURES "instrument" "synthesizer" "stereo"
    SOURCES
      src/turnstone.h
      src/turnstone_parameters.h
      src/turnstone_synth.h
      src/turnstone.cpp
  )
endif()
