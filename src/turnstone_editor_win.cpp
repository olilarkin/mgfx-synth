#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include "turnstone.h"
#include "turnstone_ui.h"

#include <choc/gui/choc_MessageLoop.h>

// Windows shell: a child HWND that MGFX draws into.
namespace
{
constexpr const wchar_t* kWindowClass = L"TurnstoneEditorView";

// The module this code is in: the plugin DLL, not the host's executable.
HINSTANCE thisModule()
{
  HMODULE module = nullptr;
  GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                     reinterpret_cast<LPCWSTR>(&thisModule), &module);
  return module;
}

// Puts the pointer back where it was each time its movement is read.
class WinPointerLock final : public PointerLock
{
public:
  void lock() override { GetCursorPos(&mAnchor); }
  void unlock() override {}

  Delta takeDelta() override
  {
    POINT p{};
    if (!GetCursorPos(&p) || (p.x == mAnchor.x && p.y == mAnchor.y))
      return {};
    SetCursorPos(mAnchor.x, mAnchor.y);
    return {static_cast<float>(p.x - mAnchor.x), static_cast<float>(p.y - mAnchor.y)};
  }

  bool isButtonDown() const override
  {
    const int button = GetSystemMetrics(SM_SWAPBUTTON) ? VK_RBUTTON : VK_LBUTTON;
    return (GetAsyncKeyState(button) & 0x8000) != 0;
  }

  bool isShiftDown() const override { return (GetAsyncKeyState(VK_SHIFT) & 0x8000) != 0; }

private:
  POINT mAnchor{};
};
}  // namespace

struct TurnstoneEditor
{
  HWND view = nullptr;
  WinPointerLock pointerLock;
  std::unique_ptr<TurnstoneUI> ui;
  choc::messageloop::Timer timer;

  // Embedded windows get mouse events in physical pixels, so both sizes match.
  TurnstoneUI::ViewSize viewSize() const
  {
    RECT r{};
    GetClientRect(view, &r);
    return {static_cast<int>(r.right), static_cast<int>(r.bottom), static_cast<int>(r.right), static_cast<int>(r.bottom)};
  }
};

void* Turnstone::createEditor(void* parentView, mplug::WindowType windowType)
{
  if (windowType != mplug::WindowType::Win32 || !parentView)
    return nullptr;

  destroyEditor();

  WNDCLASSEXW wc{};
  wc.cbSize = sizeof(wc);
  wc.lpfnWndProc = DefWindowProcW;
  wc.hInstance = thisModule();
  wc.hCursor = LoadCursor(nullptr, IDC_ARROW);
  wc.lpszClassName = kWindowClass;
  RegisterClassExW(&wc);  // fails harmlessly if already registered

  auto editor = std::make_unique<TurnstoneEditor>();
  const auto size = defaultEditorSize();
  editor->view = CreateWindowExW(0, kWindowClass, L"", WS_CHILD | WS_VISIBLE, 0, 0, size.width, size.height,
                                 static_cast<HWND>(parentView), nullptr, thisModule(), nullptr);
  if (!editor->view)
    return nullptr;

  editor->ui = TurnstoneUI::create(*this, mEditorHost, editor->view, editor->pointerLock, editor->viewSize());
  if (!editor->ui)
  {
    DestroyWindow(editor->view);
    return nullptr;
  }

  editor->timer = choc::messageloop::Timer(16, [e = editor.get()]
  {
    e->ui->idle(e->viewSize(), IsWindowVisible(e->view) != FALSE);
    return true;
  });

  mEditorView = editor.release();
  return static_cast<TurnstoneEditor*>(mEditorView)->view;
}

void Turnstone::destroyEditor()
{
  if (!mEditorView)
    return;

  std::unique_ptr<TurnstoneEditor> editor(static_cast<TurnstoneEditor*>(mEditorView));
  mEditorView = nullptr;
  editor->timer.clear();  // no ticks during teardown
  editor->ui.reset();     // while the window still exists
  DestroyWindow(editor->view);
}

void Turnstone::onEditorResize(int width, int height)
{
  // Physical pixels. MPlug has already applied the host's DPI scale.
  if (mEditorView)
    SetWindowPos(static_cast<TurnstoneEditor*>(mEditorView)->view, nullptr, 0, 0, width, height,
                 SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
}
