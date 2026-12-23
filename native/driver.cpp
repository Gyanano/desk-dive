// Windows x64. A single message thread owns the hooks, the current lease
// and all SendInput calls. A stale worker can never act on a new lease.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <cstdint>
#include <atomic>
#include <cstdlib>
#include <mutex>

namespace {
using Notify = void(__stdcall *)(HWND, int, double);
enum Event { Ready, Run, Quit, Escape, Motion, SimEscape, SimMotion, Confirm, PttDown, PttUp, DrawToggle };
enum Command { Arm = WM_APP + 1, End, Move, Click, TestEscape, TestMotion,
               TestInjected, Stop, Chord, Character, Wheel, DragDown, DragUp,
               Pause, AudioMode, Notice };
constexpr ULONG_PTR marker = 0x4445534b445631ULL;
struct Request { int lease, x, y; HWND focus; };
std::mutex submit;
std::atomic<const Request*> pending{};
struct Driver {
    HWND window{};
    Notify notify{};
    int runKey{}, quitKey{}, confirmKey{}, threshold{}, lease{};
    bool runHeld{}, quitting{}, paused{}, confirmHeld{}, confirmTaken{}, dragging{};
    int audioMode{};
    bool spaceTaken{}, recording{}, quitHeld{}, drawHeld{};
    POINT expected{};
    double started{};
} d;

double now() {
    LARGE_INTEGER counter, frequency;
    QueryPerformanceCounter(&counter);
    QueryPerformanceFrequency(&frequency);
    return double(counter.QuadPart) / double(frequency.QuadPart);
}

bool post(Event event, double stamp) {
    // Preserve each edge's QPC time even when several arrive in one pump cycle.
    return PostThreadMessageW(GetCurrentThreadId(), Notice, event,
                              static_cast<LPARAM>(stamp * 1000000)) != FALSE;
}

void signal(Event event, double stamp) {
    // Revoke before returning from the low level hook, even if Qt is busy.
    d.lease = 0;
    d.paused = false;
    d.started = stamp;
    if (!post(event, stamp))
        PostQuitMessage(1);
}

void motion(POINT point, DWORD flags, ULONG_PTR info, double stamp, Event reason = Motion) {
    if (!d.lease) return;
    if ((flags & LLMHF_INJECTED) && info == marker) return;
    const double dx = double(point.x) - d.expected.x;
    const double dy = double(point.y) - d.expected.y;
    if (dx*dx + dy*dy > double(d.threshold)*d.threshold)
        signal(reason, stamp);
}

LRESULT CALLBACK mouse(int code, WPARAM msg, LPARAM data) {
    if (code == HC_ACTION && msg == WM_MOUSEMOVE && d.lease) {
        const double stamp = now();
        auto& m = *reinterpret_cast<MSLLHOOKSTRUCT*>(data);
        motion(m.pt, m.flags, m.dwExtraInfo, stamp);
    }
    return CallNextHookEx(nullptr, code, msg, data);
}

LRESULT CALLBACK keyboard(int code, WPARAM msg, LPARAM data) {
    if (code == HC_ACTION) {
        const double stamp = now();
        auto& key = *reinterpret_cast<KBDLLHOOKSTRUCT*>(data);
        const int vk = int(key.vkCode);
        const bool down = msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN;
        if (!(key.flags & LLKHF_INJECTED)) {
            const bool alt = vk == VK_MENU || vk == VK_LMENU || vk == VK_RMENU;
            if (vk == 'D' && (key.flags & LLKHF_ALTDOWN) && !d.quitting) {
                if (down && !d.drawHeld) {
                    d.drawHeld = post(DrawToggle, stamp);
                }
                if (!down) d.drawHeld = false;
                return 1;
            }
            if (vk == 'D' && d.drawHeld && !down) {
                d.drawHeld = false;
                return 1;
            }
            if (vk == VK_SPACE && down && !d.spaceTaken && d.audioMode == 1 &&
                (key.flags & LLKHF_ALTDOWN) && !d.lease && !d.quitting) {
                d.spaceTaken = d.recording = post(PttDown, stamp);
            }
            if (!down && d.recording && (alt || vk == VK_SPACE)) {
                d.recording = false;
                if (!post(PttUp, stamp)) PostQuitMessage(1);
            }
            // Swallow repeats and the matching release, including Alt-first release.
            if (vk == VK_SPACE && d.spaceTaken) {
                if (!down) d.spaceTaken = false;
                return 1;
            }
        }
        if (vk == d.confirmKey && !(key.flags & LLKHF_INJECTED)) {
            if (down && !d.confirmHeld && d.lease && d.paused) {
                if (PostThreadMessageW(GetCurrentThreadId(), Notice, Confirm, 0)) {
                    d.paused = false;
                    d.confirmTaken = true;
                }
            }
            d.confirmHeld = down;
            if (d.confirmTaken || d.lease) {
                if (!down) d.confirmTaken = false;
                return 1;
            }
        }
        if (vk == VK_ESCAPE && down && (d.lease || d.audioMode)) {
            d.recording = false;
            signal(Escape, stamp);
        }
        if (vk == d.quitKey && !(key.flags & LLKHF_INJECTED)) {
            // Only a new, physical, unmodified press may close the agent.
            // Keep the latch until key-up even if a modifier is released first.
            if (down && !d.quitHeld && !d.quitting && !(key.flags & LLKHF_ALTDOWN) &&
                !((GetAsyncKeyState(VK_MENU) | GetAsyncKeyState(VK_CONTROL) |
                   GetAsyncKeyState(VK_SHIFT) | GetAsyncKeyState(VK_LWIN) |
                   GetAsyncKeyState(VK_RWIN)) & 0x8000)) {
                d.quitting = true;
                signal(Quit, stamp);
            }
            d.quitHeld = down;
        }
        if (vk == d.runKey) {
            if (down && !d.runHeld && !d.lease && !d.quitting)
                PostThreadMessageW(GetCurrentThreadId(), Notice, Run, 0);
            d.runHeld = down;
        }
    }
    return CallNextHookEx(nullptr, code, msg, data);
}

INPUT input(DWORD flags) {
    INPUT in{};
    in.type = INPUT_MOUSE;
    in.mi.dwFlags = flags;
    in.mi.dwExtraInfo = marker;
    return in;
}

void releaseDrag() {
    if (!d.dragging) return;
    auto up = input(MOUSEEVENTF_LEFTUP);
    if (SendInput(1, &up, sizeof(INPUT)) == 1) d.dragging = false;
}

bool keys(UINT packed, bool unicode) {
    INPUT batch[8]{};
    UINT count = 0;
    while (packed && count < 4) {
        auto& k = batch[count++];
        k.type = INPUT_KEYBOARD;
        k.ki.dwExtraInfo = marker;
        if (unicode) {
            k.ki.wScan = WORD(packed);
            k.ki.dwFlags = KEYEVENTF_UNICODE;
            break;
        }
        const WORD vk = WORD(packed & 255);
        if (!vk || vk == VK_ESCAPE || vk == d.runKey || vk == d.quitKey || vk == d.confirmKey)
            return false;
        k.ki.wVk = vk;
        if ((vk >= VK_PRIOR && vk <= VK_DOWN) || vk == VK_DELETE || vk == VK_INSERT || vk == VK_LWIN)
            k.ki.dwFlags = KEYEVENTF_EXTENDEDKEY;
        packed >>= 8;
    }
    if (!count) return false;
    for (UINT i = 0; i < count; ++i) {
        batch[count+i] = batch[count-i-1];
        batch[count+i].ki.dwFlags |= KEYEVENTF_KEYUP;
    }
    const UINT sent = SendInput(count*2, batch, sizeof(INPUT));
    if (sent == count*2) return true;
    if (sent) SendInput(count, batch+count, sizeof(INPUT));
    return false;
}

LRESULT CALLBACK dispatch(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg == Stop || msg == WM_CLOSE) {
        d.quitting = true;
        d.lease = 0;
        PostQuitMessage(0);
        return 1;
    }
    if (msg < Arm || msg > AudioMode)
        return DefWindowProcW(hwnd, msg, wp, lp);
    // Never dereference pointers from arbitrary window messages.
    const auto* request = pending.load();
    if (!request || reinterpret_cast<LPARAM>(request) != lp) return -1;
    const auto& r = *request;
    if (msg == AudioMode) {
        d.audioMode = r.x;
        d.recording = false;
        return 1;
    }
    if (msg == Arm) {
        if (d.lease || d.dragging || r.lease <= 0 || d.quitting ||
            (GetAsyncKeyState(VK_ESCAPE) & 0x8000) || !GetCursorPos(&d.expected))
            return -1;
        d.lease = r.lease;
        return 1;
    }
    if (!d.lease || d.lease != r.lease) return 0;
    if (msg == End) {
        d.lease = 0;
        d.paused = false;
        releaseDrag();
        return d.dragging ? -1 : 1;
    }
    if (msg == Pause) {
        d.paused = true;
        return 1;
    }
    if (msg != TestEscape && msg != TestMotion && msg != TestInjected) {
        // Releasing Space can finish PTT before the user releases Alt.
        // Never turn a planned click or key into an unintended Alt shortcut.
        if (d.audioMode == 1 && (GetAsyncKeyState(VK_MENU) & 0x8000)) return -1;
        // A focus-scoped click may activate the test window. Check the
        // actual hit below. Keyboard input always requires foreground.
        if (d.paused || (r.focus && msg != Move && msg != Click &&
                         GetForegroundWindow() != r.focus)) return -1;
    }
    switch (msg) {
    case Chord:
    case Character:
        return keys(UINT(r.x), msg == Character) ? 1 : -1;
    case Move: {
        const int w = GetSystemMetrics(SM_CXSCREEN), h = GetSystemMetrics(SM_CYSCREEN);
        if (r.x < 0 || r.x >= w || r.y < 0 || r.y >= h) return -1;
        if (r.focus && GetAncestor(WindowFromPoint({r.x, r.y}), GA_ROOT) != r.focus)
            return -1;
        auto in = input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE);
        // Aim at the center of each physical pixel's 16-bit interval.
        in.mi.dx = LONG((int64_t(r.x)*65536 + 32768) / w);
        in.mi.dy = LONG((int64_t(r.y)*65536 + 32768) / h);
        d.expected = {r.x, r.y};
        if (SendInput(1, &in, sizeof(INPUT)) != 1) {
            return -1;
        }
        return 1;
    }
    case Click:
    case Wheel:
    case DragDown:
    case DragUp: {
        POINT p{};
        if (!GetCursorPos(&p) || std::abs(p.x - d.expected.x) > 4 || std::abs(p.y - d.expected.y) > 4)
            return -1;
        if (r.focus) {
            HWND hit = GetAncestor(WindowFromPoint(p), GA_ROOT);
            if (hit != r.focus) return -1;
        }
        if (msg == Wheel) {
            auto wheel = input(MOUSEEVENTF_WHEEL);
            wheel.mi.mouseData = DWORD(r.x);
            return SendInput(1, &wheel, sizeof(INPUT)) == 1 ? 1 : -1;
        }
        if (msg == DragDown || msg == DragUp) {
            auto edge = input(msg == DragDown ? MOUSEEVENTF_LEFTDOWN : MOUSEEVENTF_LEFTUP);
            if (SendInput(1, &edge, sizeof(INPUT)) != 1) return -1;
            d.dragging = (msg == DragDown);
            return 1;
        }
        INPUT pair[]{input(r.x ? MOUSEEVENTF_RIGHTDOWN : MOUSEEVENTF_LEFTDOWN),
                     input(r.x ? MOUSEEVENTF_RIGHTUP : MOUSEEVENTF_LEFTUP)};
        const auto sent = SendInput(2, pair, sizeof(INPUT));
        if (sent != 2) {
            if (sent == 1) SendInput(1, pair+1, sizeof(INPUT));
            return -1;
        }
        return 1;
    }
    case TestEscape:
        signal(SimEscape, now());
        return 1;
    case TestMotion:
    case TestInjected:
        motion({d.expected.x + r.x, d.expected.y + r.y},
               msg == TestInjected ? LLMHF_INJECTED : 0, marker, now(), SimMotion);
        return 1;
    }
    return -1;
}
} // namespace

extern "C" __declspec(dllexport) int command(HWND hwnd, int op, int lease, int x, int y, HWND focus) {
    if (op < 1 || op > int(AudioMode-WM_APP)) return -1;
    std::lock_guard<std::mutex> lock(submit);
    Request req{lease, x, y, focus};
    pending.store(&req);
    auto result = SendMessageW(hwnd, WM_APP + UINT(op), 0, reinterpret_cast<LPARAM>(&req));
    pending.store(nullptr);
    return int(result);
}

extern "C" __declspec(dllexport) int listen(Notify notify, int run, int quit, int confirm, int threshold) {
    d = {};
    d.notify = notify;
    d.runKey = run;
    d.quitKey = quit;
    d.confirmKey = confirm;
    d.threshold = threshold;
    SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    HINSTANCE module = GetModuleHandleW(nullptr);
    WNDCLASSW wc{};
    wc.hInstance = module;
    wc.lpszClassName = L"DeskDiveInput";
    wc.lpfnWndProc = dispatch;
    if (!RegisterClassW(&wc)) return int(GetLastError());
    d.window = CreateWindowW(wc.lpszClassName, L"", 0, 0, 0, 0, 0,
                             HWND_MESSAGE, nullptr, module, nullptr);
    int error = d.window ? 0 : int(GetLastError());
    HHOOK keys = nullptr, moves = nullptr;
    if (!error && !(keys = SetWindowsHookExW(WH_KEYBOARD_LL, keyboard, module, 0)))
        error = int(GetLastError());
    if (!error && !(moves = SetWindowsHookExW(WH_MOUSE_LL, mouse, module, 0)))
        error = int(GetLastError());
    if (!error) {
        notify(d.window, Ready, now());
        MSG msg{};
        int result;
        while ((result = GetMessageW(&msg, nullptr, 0, 0)) > 0) {
            if (!msg.hwnd && msg.message == Notice && msg.wParam >= Run && msg.wParam <= DrawToggle) {
                if (!d.lease) releaseDrag();
                notify(d.window, int(msg.wParam), msg.lParam ? double(msg.lParam)/1000000 : d.started);
            } else
                DispatchMessageW(&msg);
        }
        if (result < 0 || msg.wParam != 0) error = ERROR_OPERATION_ABORTED;
    }
    d.lease = 0;
    releaseDrag();
    if (moves) UnhookWindowsHookEx(moves);
    if (keys) UnhookWindowsHookEx(keys);
    if (d.window) DestroyWindow(d.window);
    UnregisterClassW(wc.lpszClassName, module);
    return error;
}
