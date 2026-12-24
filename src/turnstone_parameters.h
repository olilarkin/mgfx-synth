#pragma once

// The parameters, in the order that hosts and saved sessions know them by. New ones
// go at the end. src/ui/turnstone.js relies on this order too: knobs, run, sync, steps.

#include "turnstone_synth.h"

#include <mplug/mplug_types.h>

#include <array>
#include <cmath>
#include <cstddef>

namespace turnstone
{
enum Parameter : std::size_t
{
  kShape, kOctave, kDetune, kSub, kNoise, kGlide,
  kCutoff, kReso, kAmount,
  kAttack, kDecay, kSustain, kRelease,
  kRate, kDepth, kEcho, kSpace, kDrive, kVolume, kTempo,
  kRun, kSync, kFirstStep,
  kParameterCount = kFirstStep + TurnstoneSynth::kSteps
};

inline constexpr std::array<std::string_view, 2> kOffOn{"Off", "On"};
inline constexpr std::array<std::string_view, 5> kOctaves{"-2", "-1", "0", "+1", "+2"};

// Knobs whose real range isn't linear are automated as the position of the knob
constexpr mplug::ParameterInfo knob(std::string_view name, double defaultPercent)
{
  return {.name = name, .shortName = name, .minValue = 0, .maxValue = 100, .defaultValue = defaultPercent,
          .flags = mplug::ParameterFlags::Automatable, .unit = mplug::ParameterUnit::Percent};
}

constexpr mplug::ParameterInfo onOff(std::string_view name, bool on)
{
  return {.name = name, .shortName = name, .minValue = 0, .maxValue = 1, .defaultValue = on ? 1.0 : 0.0,
          .flags = mplug::ParameterFlags::Automatable | mplug::ParameterFlags::Stepped,
          .valueStrings = kOffOn.data(), .valueStringCount = kOffOn.size()};
}

inline constexpr std::array<mplug::ParameterInfo, kParameterCount> kParameters{{
  knob("Shape", 50),
  {.name = "Octave", .shortName = "Octave", .minValue = -2, .maxValue = 2, .defaultValue = 0,
   .flags = mplug::ParameterFlags::Automatable | mplug::ParameterFlags::Stepped,
   .valueStrings = kOctaves.data(), .valueStringCount = kOctaves.size()},
  knob("Detune", 30), knob("Sub", 45), knob("Noise", 4), knob("Glide", 12),
  knob("Cutoff", 42), knob("Reso", 50), knob("Amount", 48),
  knob("Attack", 8), knob("Decay", 62), knob("Sustain", 30), knob("Release", 66),
  knob("Rate", 15), knob("Depth", 30), knob("Echo", 35), knob("Space", 35), knob("Drive", 25), knob("Volume", 60),
  {.name = "Tempo", .shortName = "Tempo", .minValue = 60, .maxValue = 180, .defaultValue = 110.4,
   .flags = mplug::ParameterFlags::Automatable},
  onOff("Run", false), onOff("Host Sync", true),
  onOff("Step 1", true), onOff("Step 2", false), onOff("Step 3", true), onOff("Step 4", true),
  onOff("Step 5", false), onOff("Step 6", true), onOff("Step 7", true), onOff("Step 8", false),
  onOff("Step 9", true), onOff("Step 10", true), onOff("Step 11", false), onOff("Step 12", true),
  onOff("Step 13", true), onOff("Step 14", false), onOff("Step 15", true), onOff("Step 16", true),
}};

// Knob positions to real units, as in turnstone.js. value(i) is parameter i's plain value.
template <typename Value>
TurnstoneSynth::Settings makeSettings(Value&& value)
{
  const auto v = [&](Parameter p) { return value(p) * 0.01; };
  const auto square = [](double x) { return x * x; };
  const auto seconds = [](double x) { return 0.002 * std::exp2(x * 11); };
  return {
    .shape = v(kShape), .pitch = std::exp2(std::round(value(kOctave))), .spread = std::exp2(square(v(kDetune)) * 50 / 2400),
    .sub = v(kSub), .noise = square(v(kNoise)), .glide = square(v(kGlide)) * 0.6,
    .cutoff = 40 * std::exp2(v(kCutoff) * 8.8), .reso = v(kReso), .amount = v(kAmount),
    .attack = seconds(v(kAttack)), .decay = seconds(v(kDecay)), .sustain = v(kSustain), .release = seconds(v(kRelease)),
    .lfo = 0.1 * std::exp2(v(kRate) * 8), .depth = v(kDepth), .echo = v(kEcho), .space = v(kSpace),
    .drive = v(kDrive), .volume = v(kVolume), .bpm = value(kTempo),
  };
}
}  // namespace turnstone
