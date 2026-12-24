#include "turnstone_ui.h"

#include "turnstone.h"
#include "turnstone_script.h"  // generated from src/ui/turnstone.js, see CMakeLists.txt

#include <mgfx/mgfx.h>
#include <mgfx/mgfx_audio.h>
#include <mgfx/mgfx_js.h>

#include <algorithm>
#include <array>
#include <bitset>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <sstream>
#include <string>

// The script draws and handles input; this file connects it to the plugin. State
// goes to the script through an AudioDataBridge and commands come back as text.
// Both are described in turnstone.js.
//
// Everything happens on the UI thread, frames too: MGFX's JavaScript engine has to
// stay on one thread, and input should reach the synth without waiting for a frame.

namespace
{
constexpr std::size_t kWaveformSize = 2048;
constexpr int kFirstKey = 48, kKeys = 25;  // FIRST_NOTE and KEY_COUNT in the script
constexpr std::size_t kStateSize = Turnstone::parameterCount() + 3 + kKeys;

// After this long without a sound or a change, everything has come to rest and
// drawing stops. The display shows a touched knob for 2.2 seconds.
constexpr double kSecondsAwake = 3;
constexpr float kSilence = 1e-4f;

double now() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
}  // namespace

struct TurnstoneUI::Impl
{
  Impl(Turnstone& p, mplug::EditorHost* h, PointerLock& l) : plugin(p), host(h), pointerLock(l) {}

  Turnstone& plugin;
  mplug::EditorHost* host;
  PointerLock& pointerLock;

  // Destroyed in reverse order: the script before the bridge and window it uses.
  std::unique_ptr<mgfx::Context> context;
  mgfx::AudioDataBridge bridge{{.fftSize = 1, .waveformSize = kWaveformSize, .numChannels = 1, .customDataSize = kStateSize}};
  std::unique_ptr<mgfx::JsContext> script;

  mgfx::Window* window = nullptr;
  ViewSize size;
  std::array<float, kStateSize> state{};
  std::bitset<Turnstone::parameterCount()> editing;
  std::bitset<128> playing;  // notes started here
  double startTime = now(), awakeUntil = 0;
  bool failed = false, shift = false;
  WGPUFuture lastFrame{};

  // While the pointer is locked, the drag continues at this virtual position,
  // which can go beyond the view and the screen.
  bool locked = false;
  float dragX = 0.f, dragY = 0.f;

  bool loadScript()
  {
    script = std::make_unique<mgfx::JsContext>(context.get(), window);
    script->setErrorCallback([this](const std::string& message, const std::string& stack)
    {
      failed = true;
      std::fprintf(stderr, "Turnstone editor: %s\n%s\n", message.c_str(), stack.c_str());
    });
    bridge.bindToJS(*script, "pluginState");

    // In a function, so that its names can't clash with MGFX's own globals
    std::string source("(() => {");
    source.append(reinterpret_cast<const char*>(kTurnstoneScript), sizeof(kTurnstoneScript));
    source += "\n})();";
    return script->executeScript(source, "turnstone.js") && !failed;
  }

  // --- Drawing ---------------------------------------------------------------
  void drawFrame()
  {
    script->processTimers();
    script->processAnimationFrame((now() - startTime) * 1000);
  }

  // Has the GPU finished the last frame? Starting another one before that would
  // make the UI thread wait, and the host with it.
  bool isGpuReady()
  {
    if (!lastFrame.id)
      return true;
    WGPUFutureWaitInfo wait{lastFrame, false};
    if (wgpuInstanceWaitAny(context->instance(), 1, &wait, 0) == WGPUWaitStatus_TimedOut)
      return false;
    lastFrame = {};
    return true;
  }

  void markFrame()
  {
    WGPUQueueWorkDoneCallbackInfo info{};
    info.mode = WGPUCallbackMode_WaitAnyOnly;
    info.callback = [](WGPUQueueWorkDoneStatus, WGPUStringView, void*, void*) {};
    lastFrame = wgpuQueueOnSubmittedWorkDone(context->queue(), info);
  }

  // --- Plugin -> script ------------------------------------------------------
  void publishState()
  {
    std::array<float, kStateSize> next{};
    auto* out = next.data();
    for (std::size_t i = 0; i < Turnstone::parameterCount(); ++i)
    {
      const auto info = Turnstone::parameterInfo(i);
      *out++ = static_cast<float>((plugin.getParameterValue(i) - info.minValue) / (info.maxValue - info.minValue));
    }
    *out++ = static_cast<float>(plugin.currentStep());
    *out++ = static_cast<float>(plugin.stepCount() & 0xFFFF);
    *out++ = static_cast<float>(plugin.hostTempo());
    for (int i = 0; i < kKeys; ++i)
      *out++ = plugin.isNoteOn(kFirstKey + i) ? 1.f : 0.f;

    std::array<float, kWaveformSize> waveform;
    const float peak = plugin.copyScope(waveform);
    if (next != state || peak > kSilence)
      wake();
    state = next;

    bridge.writeCustom(state.data(), state.size());
    bridge.writeWaveform(waveform.data(), waveform.size());
    bridge.swapBuffers();
  }

  void wake() { awakeUntil = now() + kSecondsAwake; }

  // --- Script -> plugin ------------------------------------------------------
  void runCommands()
  {
    std::string text;
    if (failed || !script->evaluateString("takeCommands()", text) || text.empty())
      return;

    std::istringstream lines(text);
    for (std::string line; std::getline(lines, line);)
    {
      std::string command;
      std::size_t index = 0;
      double value = 0;
      std::istringstream(line) >> command >> index >> value;

      if (command == "note" && index < playing.size())
      {
        playing[index] = value > 0;
        plugin.playNote(static_cast<int>(index), value > 0);
      }
      else if (command == "lock")
        lockPointer();
      else if (command == "unlock")
        unlockPointer();
      else if (index < editing.size())
      {
        if (command == "begin")
          beginEdit(index);
        else if (command == "set")
          setParameter(index, value);
        else if (command == "end")
          endEdit(index);
      }
    }
  }

  void beginEdit(std::size_t index)
  {
    editing[index] = true;
    if (host)
      host->beginParameterGesture(index);
  }

  void setParameter(std::size_t index, double normalized)
  {
    const auto info = Turnstone::parameterInfo(index);
    double value = info.minValue + std::clamp(normalized, 0.0, 1.0) * (info.maxValue - info.minValue);
    if (info.isStepped())
      value = std::round(value);
    // The host path also updates the plugin. The standalone app has no host.
    if (host)
      host->performParameterEdit(index, value);
    else
      plugin.setParameterValue(index, value);
  }

  void endEdit(std::size_t index)
  {
    editing[index] = false;
    if (host)
      host->endParameterGesture(index);
  }

  // --- Input -----------------------------------------------------------------
  void handleEvent(const mgfx::Event& event)
  {
    using Type = mgfx::Event::Type;
    if (failed)
      return;
    if (event.type == Type::MouseMotion)
    {
      if (locked)
        return;  // see updateLockedDrag()
      dragX = event.motion.x;
      dragY = event.motion.y;
    }
    else if (event.type == Type::MouseButtonDown)
    {
      dragX = event.button.x;
      dragY = event.button.y;
    }
    dispatch(event);
  }

  void dispatch(const mgfx::Event& event)
  {
    wake();
    script->dispatchEvent(event);
    runCommands();
  }

  void updateShift()
  {
    if (const bool down = pointerLock.isShiftDown(); down != shift)
    {
      shift = down;
      script->executeScript(down ? "setShift(true)" : "setShift(false)");
    }
  }

  void lockPointer()
  {
    if (locked)
      return;
    locked = true;
    window->setCursor(mgfx::CursorType::Hidden);
    pointerLock.lock();
  }

  void unlockPointer()
  {
    if (!locked)
      return;
    locked = false;
    pointerLock.unlock();
    window->setCursor(mgfx::CursorType::ResizeV);
  }

  void updateLockedDrag()
  {
    if (!locked)
      return;
    if (const auto delta = pointerLock.takeDelta(); delta.x != 0.f || delta.y != 0.f)
    {
      dragX += delta.x;
      dragY += delta.y;
      mgfx::Event event{};
      event.type = mgfx::Event::Type::MouseMotion;
      event.motion.x = dragX;
      event.motion.y = dragY;
      dispatch(event);
    }

    // The release can go missing, e.g. when another app takes over mid-drag.
    // Never leave the user with a frozen pointer.
    if (!pointerLock.isButtonDown())
    {
      mgfx::Event event{};
      event.type = mgfx::Event::Type::MouseButtonUp;
      event.button.button = 1;
      event.button.x = dragX;
      event.button.y = dragY;
      dispatch(event);
    }
  }

  // Leave nothing hanging when the editor closes or the script fails mid-gesture
  void release()
  {
    unlockPointer();
    for (std::size_t i = 0; i < editing.size(); ++i)
      if (editing[i])
        endEdit(i);
    for (std::size_t i = 0; i < playing.size(); ++i)
      if (playing[i])
        plugin.playNote(static_cast<int>(i), false);
    playing.reset();
  }

  void applySize(ViewSize newSize)
  {
    if (newSize == size || newSize.width <= 0 || newSize.height <= 0)
      return;
    size = newSize;
    window->setSizePixels(size.width, size.height, size.pixelWidth, size.pixelHeight);
    wake();
  }
};

TurnstoneUI::TurnstoneUI() = default;

TurnstoneUI::~TurnstoneUI()
{
  if (mImpl && mImpl->window)
    mImpl->release();
}

std::unique_ptr<TurnstoneUI> TurnstoneUI::create(Turnstone& plugin, mplug::EditorHost* host, void* nativeView, PointerLock& pointerLock,
                                                 ViewSize size)
{
  std::unique_ptr<TurnstoneUI> ui(new TurnstoneUI());
  ui->mImpl = std::make_unique<Impl>(plugin, host, pointerLock);
  auto* impl = ui->mImpl.get();

  // Setting nativeView also puts SDL in its plugin-safe mode.
  mgfx::Config config;
  config.nativeView = nativeView;
  config.width = size.width;
  config.height = size.height;
  // The timer paces the frames. Waiting for the display would hold up the host.
  config.vsync = false;
  impl->context = mgfx::Context::Create(config);
  if (!impl->context || impl->context->windowCount() == 0)
    return nullptr;

  impl->window = impl->context->windows().front();
  impl->applySize(size);
  if (!impl->loadScript())
    return nullptr;

  // Not a Skia callback: MGFX waits for the GPU after those, in windows on macOS.
  impl->window->setRawWgpuRenderCallback([impl](WGPUTextureView, WGPUCommandEncoder) { if (!impl->failed) impl->drawFrame(); });
  impl->window->setEventCallback([impl](const mgfx::Event& event) { impl->handleEvent(event); });
  return ui;
}

void TurnstoneUI::idle(ViewSize size, bool visible)
{
  auto& ui = *mImpl;
  ui.applySize(size);
  if (!ui.failed)
  {
    ui.updateShift();
    ui.updateLockedDrag();  // before a queued release ends the drag
  }
  ui.context->pollEvents();
  if (ui.failed)
    return ui.release();
  if (!visible)
    return;

  ui.publishState();
  if (now() < ui.awakeUntil && ui.isGpuReady())
  {
    ui.window->invalidate();
    ui.context->runFrame();
    ui.markFrame();
  }
}
