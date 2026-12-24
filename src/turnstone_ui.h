#pragma once

// The plugin's GUI: src/ui/turnstone.js, run by MGFX in a native view.
// Platform-neutral. The turnstone_editor_*.{mm,cpp} files own the native view
// and call idle() from a UI-thread timer.

#include <memory>

class Turnstone;

namespace mplug
{
class EditorHost;
}

// The mouse, beyond what window events tell. It can be frozen while a knob is
// dragged, so the drag isn't stopped by the edge of the screen. Implemented by
// the platform shells. UI thread only.
class PointerLock
{
public:
  struct Delta
  {
    float x = 0.f;
    float y = 0.f;  // positive is down
  };

  virtual ~PointerLock() = default;
  virtual void lock() = 0;
  virtual void unlock() = 0;               // harmless if not locked
  virtual Delta takeDelta() = 0;           // movement since the last call, in view units
  virtual bool isButtonDown() const = 0;   // the physical state of the primary button
  virtual bool isShiftDown() const = 0;    // also when the host keeps the keyboard to itself
};

class TurnstoneUI
{
public:
  // Size of the native view: in the units its mouse events use (points on
  // macOS, pixels on Windows), and in physical pixels.
  struct ViewSize
  {
    int width = 0;
    int height = 0;
    int pixelWidth = 0;
    int pixelHeight = 0;
    bool operator==(const ViewSize&) const = default;
  };

  // nativeView is an NSView* or HWND. It and pointerLock must outlive the UI.
  // host may be null. Returns null if the GPU could not be initialised.
  static std::unique_ptr<TurnstoneUI> create(Turnstone& plugin, mplug::EditorHost* host, void* nativeView, PointerLock& pointerLock,
                                             ViewSize size);
  ~TurnstoneUI();

  // Deliver input and draw a frame if there is something to see. Call regularly
  // on the UI thread. visible is false while the view is hidden or covered.
  void idle(ViewSize size, bool visible);

  struct Impl;

private:
  TurnstoneUI();
  std::unique_ptr<Impl> mImpl;
};
