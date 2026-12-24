#include "turnstone.h"
#include "turnstone_ui.h"

#import <Cocoa/Cocoa.h>

#include <choc/gui/choc_MessageLoop.h>

#include <cmath>
#include <utility>

namespace
{
// Detaches the pointer from the mouse, so it stays put while the mouse keeps
// reporting movement.
class MacPointerLock final : public PointerLock
{
public:
  ~MacPointerLock() override { unlock(); }

  void lock() override
  {
    if (mMonitor)
      return;
    mDelta = {};
    mMonitor = [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskLeftMouseDragged | NSEventMaskMouseMoved
                                                     handler:^NSEvent*(NSEvent* event) {
                                                       mDelta.x += static_cast<float>(event.deltaX);
                                                       mDelta.y += static_cast<float>(event.deltaY);
                                                       return event;
                                                     }];
    CGAssociateMouseAndMouseCursorPosition(false);
  }

  void unlock() override
  {
    if (!mMonitor)
      return;
    CGAssociateMouseAndMouseCursorPosition(true);
    [NSEvent removeMonitor:mMonitor];
    mMonitor = nil;
  }

  Delta takeDelta() override { return std::exchange(mDelta, {}); }
  bool isButtonDown() const override { return (NSEvent.pressedMouseButtons & 1) != 0; }
  bool isShiftDown() const override { return (NSEvent.modifierFlags & NSEventModifierFlagShift) != 0; }

private:
  id mMonitor = nil;
  Delta mDelta;
};
}  // namespace

// macOS shell: an NSView for the host, with MGFX drawing in a subview of it.
// Compiled with ARC (see CMakeLists.txt).
struct TurnstoneEditor
{
  NSView* view = nil;
  MacPointerLock pointerLock;
  std::unique_ptr<TurnstoneUI> ui;
  choc::messageloop::Timer timer;

  // Reading this on every tick, rather than relying on resize callbacks,
  // covers hosts that resize or re-parent the view themselves and moves
  // between displays with different scales.
  TurnstoneUI::ViewSize viewSize() const
  {
    const NSSize points = view.bounds.size;
    const CGFloat scale = view.window ? view.window.backingScaleFactor : NSScreen.mainScreen.backingScaleFactor;
    return {static_cast<int>(std::lround(points.width)), static_cast<int>(std::lround(points.height)),
            static_cast<int>(std::lround(points.width * scale)), static_cast<int>(std::lround(points.height * scale))};
  }

  // Drawing to a window that nobody can see could stall the host.
  bool isVisible() const
  {
    return view.window && !view.hiddenOrHasHiddenAncestor && (view.window.occlusionState & NSWindowOcclusionStateVisible);
  }
};

void* Turnstone::createEditor(void* parentView, mplug::WindowType windowType)
{
  if (windowType != mplug::WindowType::Cocoa)
    return nullptr;

  destroyEditor();

  @autoreleasepool
  {
    auto editor = std::make_unique<TurnstoneEditor>();
    const auto size = defaultEditorSize();
    editor->view = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, size.width, size.height)];
    editor->view.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;

    // AUv2 passes no parent: it adds the returned view to its own container.
    if (parentView)
      [(__bridge NSView*)parentView addSubview:editor->view];

    editor->ui = TurnstoneUI::create(*this, mEditorHost, (__bridge void*)editor->view, editor->pointerLock, editor->viewSize());
    if (!editor->ui)
    {
      [editor->view removeFromSuperview];
      return nullptr;
    }

    // MGFX's own view has to follow ours.
    editor->view.subviews.firstObject.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;

    editor->timer = choc::messageloop::Timer(16, [e = editor.get()]
    {
      e->ui->idle(e->viewSize(), e->isVisible());
      return true;
    });

    mEditorView = editor.release();
    return (__bridge void*)static_cast<TurnstoneEditor*>(mEditorView)->view;
  }
}

void Turnstone::destroyEditor()
{
  if (!mEditorView)
    return;

  @autoreleasepool
  {
    std::unique_ptr<TurnstoneEditor> editor(static_cast<TurnstoneEditor*>(mEditorView));
    mEditorView = nullptr;
    editor->timer.clear();  // no ticks during teardown
    editor->ui.reset();     // while the view still exists
    [editor->view removeFromSuperview];
  }
}

void Turnstone::onEditorResize(int width, int height)
{
  if (mEditorView)
    [static_cast<TurnstoneEditor*>(mEditorView)->view setFrameSize:NSMakeSize(width, height)];
}
