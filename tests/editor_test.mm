// Runs the real editor in a window, plays it with made-up input and checks what
// reaches the plugin and the host. Audio is rendered but not played.
//
//   TurnstoneEditorTest [folder for screenshots]

#include "../src/turnstone_ui.cpp"  // for access to its internals

#include <mgfx/mgfx_framecapture.h>

#import <Cocoa/Cocoa.h>

#include <cstdlib>
#include <ctime>
#include <map>
#include <tuple>

namespace
{
int failures = 0;
void check(bool condition, const std::string& what)
{
  std::printf("%s  %s\n", condition ? "ok    " : "FAILED", what.c_str());
  failures += !condition;
}

// Time that this thread has worked, without the time it waited
double cpuTime()
{
  timespec t{};
  clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
  return double(t.tv_sec) + double(t.tv_nsec) * 1e-9;
}

struct Host final : mplug::EditorHost
{
  explicit Host(Turnstone& p) : plugin(p) {}
  void beginParameterGesture(std::size_t i) override { ++begins; open[i]++; }
  void performParameterEdit(std::size_t i, double v) override
  {
    insideGesture &= open[i] == 1;
    ++edits;
    plugin.setParameterValue(i, v);
  }
  void endParameterGesture(std::size_t i) override { ++ends; open[i]--; }
  bool popParameterChange(mplug::ParameterChange&) override { return false; }
  bool consumeFullRefresh() override { return false; }

  Turnstone& plugin;
  std::map<std::size_t, int> open;
  int begins = 0, ends = 0, edits = 0;
  bool insideGesture = true;
};

struct Pointer final : PointerLock
{
  void lock() override { locked = true; }
  void unlock() override { locked = false; }
  Delta takeDelta() override { return std::exchange(delta, {}); }
  bool isButtonDown() const override { return button; }
  bool isShiftDown() const override { return shift; }
  Delta delta;
  bool locked = false, button = false, shift = false;
};

constexpr int kWidth = 1120, kHeight = 700, kFrames = 800;
struct Spot { float x, y; };

// Where the script's camera sees a point of the world, before anyone moves it
Spot project(double x, double y, double z)
{
  const double yaw = -0.3, pitch = 0.92, tanHalf = 0.24, aspect = double(kWidth) / kHeight;
  const double distance = std::max(22 / (tanHalf * aspect), 51.0);
  const double bx = std::cos(pitch) * std::sin(yaw), by = std::sin(pitch), bz = std::cos(pitch) * std::cos(yaw);
  const double dx = x - bx * distance, dy = y - 1.2 - by * distance, dz = z + 0.2 - bz * distance;
  const double rx = std::cos(yaw), rz = -std::sin(yaw);
  const double ux = -std::sin(pitch) * std::sin(yaw), uy = std::cos(pitch), uz = -std::sin(pitch) * std::cos(yaw);
  const double depth = -(dx * bx + dy * by + dz * bz);
  const double sx = (dx * rx + dz * rz) / depth / (tanHalf * aspect), sy = (dx * ux + dy * uy + dz * uz) / depth / tanHalf;
  return {float((sx + 1) / 2 * kWidth), float((1 - sy) / 2 * kHeight)};
}
Spot onPanel(double x, double y, double z)
{
  const double c = std::cos(0.16), s = std::sin(0.16);
  return project(x, 1.55 + y * c - z * s, 1.6 + y * s + z * c);
}

struct Test
{
  Turnstone plugin;
  Host host{plugin};
  Pointer pointer;
  std::unique_ptr<TurnstoneUI> ui;
  NSWindow* window = nil;
  double slowest = 0, total = 0, cpu = 0, peak = 0;
  int frames = 0;

  bool open()
  {
    const TurnstoneUI::ViewSize size{kWidth, kHeight, kWidth * 2, kHeight * 2};
    window = [[NSWindow alloc] initWithContentRect:NSMakeRect(80, 80, kWidth, kHeight) styleMask:NSWindowStyleMaskTitled
                                           backing:NSBackingStoreBuffered defer:NO];
    window.releasedWhenClosed = NO;
    [window orderFrontRegardless];
    ui = TurnstoneUI::create(plugin, &host, (__bridge void*)window.contentView, pointer, size);
    return ui != nullptr;
  }

  // Impl is private, and the only member of TurnstoneUI
  TurnstoneUI::Impl& impl() { return **reinterpret_cast<std::unique_ptr<TurnstoneUI::Impl>*>(ui.get()); }

  // One tick of the editor, with the audio that would go with it
  void tick(int count = 1, const mplug::TransportInfo& transport = {}, mplug::MidiEventsView midi = {})
  {
    for (int i = 0; i < count; ++i)
    {
      @autoreleasepool
      {
        std::array<float, kFrames> left, right;
        float* channels[] = {left.data(), right.data()};
        plugin.setTransport(transport);
        plugin.process({}, choc::buffer::createChannelArrayView(channels, 2u, static_cast<unsigned>(kFrames)), i ? mplug::MidiEventsView{} : midi);
        for (const float x : left) peak = std::max(peak, double(std::abs(x)));

        const double start = now(), startCpu = cpuTime();
        ui->idle({kWidth, kHeight, kWidth * 2, kHeight * 2}, true);
        const double time = (now() - start) * 1000;
        slowest = std::max(slowest, time);
        total += time;
        cpu += (cpuTime() - startCpu) * 1000;
        ++frames;
        [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:std::max(0.001, 0.016 - time / 1000)]];
      }
    }
  }
};
}  // namespace

int main(int argc, char** argv)
{
  using namespace turnstone;
  using Type = mgfx::Event::Type;
  [NSApplication sharedApplication];
  [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];

  Test t;
  t.plugin.prepare(48000, kFrames);
  if (!t.open())
  {
    std::puts("FAILED  the editor does not open");
    return 1;
  }
  auto& ui = t.impl();

  const auto mouse = [&](Type type, Spot p)
  {
    mgfx::Event e{};
    e.type = type;
    if (type == Type::MouseMotion) { e.motion.x = p.x; e.motion.y = p.y; }
    else { e.button.button = 1; e.button.x = p.x; e.button.y = p.y; t.pointer.button = type == Type::MouseButtonDown; }
    ui.handleEvent(e);
  };
  const auto down = [&](Spot p) { mouse(Type::MouseMotion, p); mouse(Type::MouseButtonDown, p); };
  const auto up = [&](Spot p) { mouse(Type::MouseButtonUp, p); };
  const auto screenshot = [&](const char* name)
  {
    if (argc < 2) return;
    ui.wake();
    const auto before = std::tuple(t.total, t.cpu, t.slowest, t.frames);  // captures don't count
    mgfx::FrameCapture capture(ui.window);
    capture.captureToFile(std::string(argv[1]) + "/" + name + ".png");
    t.tick(10);
    std::tie(t.total, t.cpu, t.slowest, t.frames) = before;
  };
  const auto value = [&](std::size_t i) { return t.plugin.getParameterValue(i); };

  t.tick(40);
  t.total = t.cpu = t.slowest = t.frames = 0;  // leave out the start
  check(!ui.failed, "the script runs");
  check(t.peak < 1e-6, "silent until played");
  screenshot("rest");

  // A knob: drag, fine drag, double-click
  const Spot cutoff = onPanel(-3.8, 1.35, -8.85);
  down(cutoff);
  check(t.pointer.locked && t.host.open[kCutoff] == 1, "pressing CUTOFF locks the pointer and begins a gesture");
  t.pointer.delta = {0, -52};
  t.tick(3);
  check(std::abs(value(kCutoff) - 62) < 0.1, "dragging up 52 points turns it up by a fifth");
  t.pointer.shift = true;
  t.pointer.delta = {0, 160};
  t.tick(3);
  check(std::abs(value(kCutoff) - 52) < 0.1, "Shift drags finely");
  t.pointer.shift = false;
  screenshot("cutoff");
  up(cutoff);
  check(!t.pointer.locked && t.host.open[kCutoff] == 0, "letting go unlocks and ends the gesture");
  t.tick(30);
  down(cutoff); up(cutoff); t.tick(3); down(cutoff); up(cutoff); t.tick(3);
  check(std::abs(value(kCutoff) - 42) < 0.1, "double-click restores the default");

  // A release that never arrives
  down(cutoff);
  t.pointer.button = false;
  t.tick(2);
  check(!t.pointer.locked && t.host.open[kCutoff] == 0, "a lost release still ends the drag");

  // The wheel, on a stepped knob
  mgfx::Event wheel{};
  wheel.type = Type::MouseWheel;
  const Spot octave = onPanel(-11.3, 1, -8.9);
  wheel.wheel.mouseX = octave.x; wheel.wheel.mouseY = octave.y; wheel.wheel.y = 1;
  for (int i = 0; i < 13; ++i) { ui.handleEvent(wheel); t.tick(); }
  check(value(kOctave) == 1, "scrolling on OCTAVE collects up to a step");
  t.plugin.setParameterValue(kOctave, 0);

  // Automation moves the knobs
  t.plugin.setParameterValue(kShape, 90);
  t.tick(3);
  check(std::abs(ui.state[kShape] - 0.9) < 1e-6, "the script gets the host's changes");
  t.plugin.setParameterValue(kShape, 50);

  // Keys, by mouse and from the host
  t.peak = 0;
  const Spot key = project(-16 + 7.5 * 32 / 15, 1.7, 7);  // the C above the first
  down(key);
  t.tick(8);
  check(t.plugin.isNoteOn(60) && t.peak > 0.01, "clicking a key plays C4");
  screenshot("key");
  up(key);
  t.tick(2);
  check(!t.plugin.isNoteOn(60), "and stops");
  const mplug::MidiEvent chord[] = {mplug::MidiEvent::noteOn(0, 48, 0.8f, 10), mplug::MidiEvent::noteOn(0, 55, 0.8f, 10), mplug::MidiEvent::noteOn(0, 64, 0.8f, 700)};
  t.tick(8, {}, chord);
  check(ui.state[kParameterCount + 3] == 1 && ui.state[kParameterCount + 3 + 16] == 1, "MIDI notes press the keys on screen");
  const mplug::MidiEvent off[] = {mplug::MidiEvent::noteOff(0, 48), mplug::MidiEvent::noteOff(0, 55), mplug::MidiEvent::noteOff(0, 64)};
  t.tick(2, {}, off);

  // Typing, as AppKit delivers it
  NSView* view = t.window.contentView.subviews.firstObject;
  const auto type = [&](NSEventType kind)
  {
    NSEvent* event = [NSEvent keyEventWithType:kind location:NSZeroPoint modifierFlags:0 timestamp:NSProcessInfo.processInfo.systemUptime
                                  windowNumber:t.window.windowNumber context:nil characters:@"a" charactersIgnoringModifiers:@"a" isARepeat:NO keyCode:0];
    kind == NSEventTypeKeyDown ? [view keyDown:event] : [view keyUp:event];
  };
  type(NSEventTypeKeyDown);
  t.tick(3);
  check(t.plugin.isNoteOn(48), "typing A plays the first key");
  type(NSEventTypeKeyUp);
  t.tick(3);
  check(!t.plugin.isNoteOn(48), "and stops");

  // The sequence
  const Spot pad = onPanel(-10.2 + 1.26, 0.2, -1.95), run = onPanel(-12, 0.2, -1.95);
  down(pad); up(pad);
  check(value(kFirstStep + 1) == 1, "clicking pad 2 switches it on");
  down(run); up(run);
  check(value(kRun) == 1, "RUN starts the sequence");
  t.peak = 0;
  t.tick(60);
  check(t.plugin.stepCount() >= 6 && t.peak > 0.01, "it plays");
  screenshot("sequence");

  // Following the host
  mplug::TransportInfo transport;
  transport.isPlaying = true;
  transport.tempo = 140;
  transport.positionBeats = 0;
  for (int i = 0; i < 20; ++i)
  {
    t.tick(1, transport);
    *transport.positionBeats += kFrames * 140 / (60 * 48000.0);
  }
  check(t.plugin.currentStep() == int((*transport.positionBeats - 1e-6) * 4) % 16 && ui.state[kParameterCount + 2] == 140, "it follows the host");
  t.plugin.setParameterValue(kRun, 0);

  check(t.host.begins == t.host.ends && t.host.insideGesture, "every edit is inside one gesture");

  std::printf("        editor tick: %.1f ms on average (%.1f ms of work), %.1f ms at most\n", t.total / t.frames, t.cpu / t.frames, t.slowest);

  // At rest
  t.plugin.setParameterValue(kRelease, 0);
  t.plugin.setParameterValue(kEcho, 0);
  t.tick(420);
  check(now() > ui.awakeUntil, "drawing stops when nothing moves");

  // Closing in the middle of things, and opening again
  down(key);
  t.ui.reset();
  [t.window close];
  std::array<float, kFrames> left, right;
  float* channels[] = {left.data(), right.data()};
  t.plugin.process({}, choc::buffer::createChannelArrayView(channels, 2u, static_cast<unsigned>(kFrames)));
  check(!t.plugin.isNoteOn(60), "closing the editor releases its notes");
  check(t.open(), "it opens again");
  t.tick(5);
  check(!t.impl().failed, "and runs");
  t.ui.reset();
  [t.window close];

  std::printf("%s\n", failures ? "FAILED" : "All passed");
  return failures ? 1 : 0;
}
