#pragma once

#include "turnstone_parameters.h"
#include "turnstone_synth.h"

#include <mplug/mplug.h>
#include <mplug/mplug_editor_host.h>

#include <choc/containers/choc_SingleReaderSingleWriterFIFO.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <span>
#include <string_view>

// A four-voice synthesizer with a 16-step sequencer. The sound is made by
// TurnstoneSynth; this class connects it to the host and to the editor.
class Turnstone
{
public:
  Turnstone()
  {
    for (std::size_t i = 0; i < parameterCount(); ++i)
      mParameters[i].store(parameterInfo(i).defaultValue, std::memory_order_relaxed);
    mUiNotes.reset(256);
  }

  // --- Metadata --------------------------------------------------------------
  static constexpr std::string_view name() { return "Turnstone"; }
  static constexpr bool processesMidi() { return true; }
  static constexpr bool sampleAccurateAutomation() { return true; }

  static constexpr std::size_t inputBusCount() { return 0; }
  static constexpr std::size_t outputBusCount() { return 1; }
  static constexpr mplug::BusInfo inputBusInfo(std::size_t) { return {}; }
  static constexpr mplug::BusInfo outputBusInfo(std::size_t index)
  {
    if (index == 0) return {"Output", 2, mplug::BusType::Main};
    return {};
  }

  static constexpr std::size_t parameterCount() { return turnstone::kParameterCount; }
  static constexpr mplug::ParameterInfo parameterInfo(std::size_t index)
  {
    return index < parameterCount() ? turnstone::kParameters[index] : mplug::ParameterInfo{};
  }

  // Release, echo and reverb; or for as long as the sequence runs
  double tailSeconds() const noexcept { return isOn(turnstone::kRun) ? mplug::kInfiniteTail : 16.0; }

  // --- Editor ----------------------------------------------------------------
  // CMake defines TURNSTONE_HAS_EDITOR on the targets that compile the MGFX
  // editor. Elsewhere (CLI, Python, WCLAP, AUv3, Linux) the plugin is headless
  // and hosts show their generic parameter UI.
#if defined(TURNSTONE_HAS_EDITOR)
  static constexpr bool hasEditor() { return true; }
#else
  static constexpr bool hasEditor() { return false; }
#endif

  // The camera frames the instrument for any shape of window.
  static constexpr mplug::EditorSize defaultEditorSize() { return {1120, 700}; }
  static constexpr mplug::EditorSize editorMinSize() { return {640, 400}; }
  static constexpr mplug::EditorSize editorMaxSize() { return {2560, 1600}; }
  static constexpr bool editorResizable() { return true; }

#if defined(TURNSTONE_HAS_EDITOR)
  void* createEditor(void* parentView, mplug::WindowType windowType);
  void destroyEditor();
  void onEditorResize(int width, int height);
#endif

  // The way for the editor to record automation. Wrappers that don't support it
  // never call this, and the editor then sets the parameters directly.
  void setEditorHost(mplug::EditorHost* host) { mEditorHost = host; }

  // --- Lifecycle -------------------------------------------------------------
  void prepare(double sampleRate, int)
  {
    mSynth.prepare(sampleRate);
  }

  void reset() { mSynth.reset(); }

  // --- Audio thread ----------------------------------------------------------
  void setTransport(const mplug::TransportInfo& transport) noexcept { mTransport = transport; }

  void process(mplug::AudioInputsView inputs, mplug::AudioOutputsView outputs) noexcept { process(inputs, outputs, {}); }

  void process(mplug::AudioInputsView, mplug::AudioOutputsView outputs, mplug::MidiEventsView midi) noexcept
  {
    const auto frames = static_cast<int>(outputs.getNumFrames());
    if (outputs.getNumChannels() < 2)
    {
      outputs.clear();
      return;
    }

    // A root from a loaded session
    if (const int root = mNewRoot.exchange(-1, std::memory_order_relaxed); root >= 0)
      mSynth.setRoot(root);

    auto settings = turnstone::makeSettings([this](std::size_t i) { return getParameterValue(i); });
    const bool sync = isOn(turnstone::kSync) && mTransport.tempo && *mTransport.tempo > 0;
    if (sync)
      settings.bpm = std::clamp(*mTransport.tempo, 20.0, 400.0);
    mSynth.setHostPosition({sync && mTransport.isPlaying && mTransport.positionBeats.has_value(), mTransport.positionBeats.value_or(0)});
    mSynth.setRunning(isOn(turnstone::kRun));
    for (int i = 0; i < TurnstoneSynth::kSteps; ++i)
      mSynth.setStep(i, isOn(turnstone::kFirstStep + static_cast<std::size_t>(i)));

    UiNote note;
    while (mUiNotes.pop(note))
      note.on ? mSynth.noteOn(note.note, 1) : mSynth.noteOff(note.note);

    // Render up to each event, then apply it
    auto* left = outputs.getChannel(0).data.data;
    auto* right = outputs.getChannel(1).data.data;
    int position = 0;
    for (const auto& event : midi)
    {
      const int at = std::clamp(static_cast<int>(event.sampleOffset), position, frames);
      mSynth.render(left + position, right + position, at - position, settings);
      position = at;
      handleMidi(event);
    }
    mSynth.render(left + position, right + position, frames - position, settings);

    publish(left, right, frames, sync ? settings.bpm : 0);
  }

  // --- Parameters ------------------------------------------------------------
  double getParameterValue(std::size_t index) const
  {
    return index < parameterCount() ? mParameters[index].load(std::memory_order_relaxed) : 0.0;
  }

  void setParameterValue(std::size_t index, double value)
  {
    if (index < parameterCount())
      mParameters[index].store(value, std::memory_order_relaxed);
  }

  // --- State -----------------------------------------------------------------
  // The parameters are saved by MPlug. The note that the sequence was transposed
  // to is set by playing, so it isn't one of them.
  choc::value::Value saveCustomState() const
  {
    auto state = choc::value::createObject("TurnstoneState");
    const int pending = mNewRoot.load(std::memory_order_relaxed);
    state.addMember("root", static_cast<std::int32_t>(pending >= 0 ? pending : mView.root.load(std::memory_order_relaxed)));
    return state;
  }

  void loadCustomState(const choc::value::ValueView& state)
  {
    if (state.isObject() && state.hasObjectMember("root"))
      mNewRoot.store(std::clamp(state["root"].getWithDefault<std::int32_t>(TurnstoneSynth::kDefaultRoot), 0, 127), std::memory_order_relaxed);
  }

  // --- For the editor (UI thread) --------------------------------------------
  void playNote(int note, bool on) { mUiNotes.push({static_cast<std::uint8_t>(note & 127), on}); }

  int currentStep() const { return mView.step.load(std::memory_order_relaxed); }
  std::uint32_t stepCount() const { return mView.stepCount.load(std::memory_order_relaxed); }
  double hostTempo() const { return mView.hostTempo.load(std::memory_order_relaxed); }  // 0 if not following it
  bool isNoteOn(int note) const
  {
    const auto n = static_cast<std::size_t>(note);
    return (mView.notes[n / 32].load(std::memory_order_relaxed) >> (n % 32)) & 1;
  }

  // The most recent output, mixed to mono. Returns its peak. A frame torn by the
  // audio thread is only a glitch in the picture.
  float copyScope(std::span<float> out) const
  {
    const auto end = mView.scopeAt.load(std::memory_order_acquire);
    float peak = 0;
    for (std::size_t i = 0; i < out.size(); ++i)
    {
      out[i] = mView.scope[(end - out.size() + i) % kScopeSize].load(std::memory_order_relaxed);
      peak = std::max(peak, std::abs(out[i]));
    }
    return peak;
  }

private:
  static constexpr std::size_t kScopeSize = 8192;
  static constexpr double kBendRange = 2;  // semitones

  struct UiNote
  {
    std::uint8_t note = 0;
    bool on = false;
  };

  bool isOn(std::size_t index) const noexcept { return getParameterValue(index) >= 0.5; }

  void handleMidi(const mplug::MidiEvent& event) noexcept
  {
    using Type = mplug::MidiEvent::Type;
    switch (event.type)
    {
      case Type::NoteOn: mSynth.noteOn(event.note.note, event.note.velocity); break;
      case Type::NoteOff: mSynth.noteOff(event.note.note); break;
      case Type::PitchBend: mSynth.setPitchBend(event.pitchBend.value * kBendRange); break;
      case Type::ControlChange:
        if (event.control.controller == 64) mSynth.setSustain(event.control.value >= 0.5f);
        else if (event.control.controller == 120) mSynth.allSoundOff();
        else if (event.control.controller == 123) mSynth.allNotesOff();
        break;
      default: break;
    }
  }

  // Leave a picture of this block for the editor
  void publish(const float* left, const float* right, int frames, double hostTempo) noexcept
  {
    auto at = mView.scopeAt.load(std::memory_order_relaxed);
    for (int i = 0; i < frames; ++i)
      mView.scope[at++ % kScopeSize].store(0.5f * (left[i] + right[i]), std::memory_order_relaxed);
    mView.scopeAt.store(at, std::memory_order_release);

    for (int word = 0; word < 4; ++word)
    {
      std::uint32_t bits = 0;
      for (int bit = 0; bit < 32; ++bit)
        bits |= static_cast<std::uint32_t>(mSynth.isNoteOn(word * 32 + bit)) << bit;
      mView.notes[static_cast<std::size_t>(word)].store(bits, std::memory_order_relaxed);
    }
    mView.step.store(mSynth.step(), std::memory_order_relaxed);
    mView.stepCount.store(mSynth.stepCount(), std::memory_order_relaxed);
    mView.root.store(mSynth.root(), std::memory_order_relaxed);
    mView.hostTempo.store(hostTempo, std::memory_order_relaxed);
  }

  TurnstoneSynth mSynth;
  mplug::TransportInfo mTransport;

  std::array<std::atomic<double>, turnstone::kParameterCount> mParameters;
  std::atomic<int> mNewRoot{-1};  // from a loaded state, on its way to the synth
  choc::fifo::SingleReaderSingleWriterFIFO<UiNote> mUiNotes;

  // Written by the audio thread, read by the editor
  struct
  {
    std::array<std::atomic<float>, kScopeSize> scope{};
    std::atomic<std::size_t> scopeAt{0};
    std::array<std::atomic<std::uint32_t>, 4> notes{};
    std::atomic<int> step{-1}, root{TurnstoneSynth::kDefaultRoot};
    std::atomic<std::uint32_t> stepCount{0};
    std::atomic<double> hostTempo{0};
  } mView;

  // Opaque, platform-specific editor handle (managed in the editor sources).
  void* mEditorView = nullptr;

  // Upward channel to the host, supplied by the wrapper via setEditorHost().
  mplug::EditorHost* mEditorHost = nullptr;
};

// Verify the plugin satisfies the MPlug Plugin concept at compile time.
static_assert(mplug::Plugin<Turnstone>);
static_assert(mplug::hasMidiProcess<Turnstone>());
