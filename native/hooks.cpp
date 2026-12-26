// Windows x64. A single message thread owns the hooks, the current lease,
// and all SendInput calls. A stale worker can never act on a new lease.
#define WIN32_LEAN_AND_MEAN
#include "desk_native.h"

#include <atomic>
#include <cstdint>
#include <cstdlib>
#include <mutex>

namespace {
enum Event { Ready, Run, Quit, Escape, Motion, SimEscape, SimMotion, Confirm, PttDown, PttUp, DrawToggle };
enum Command {
    Arm = WM_APP + 1, End, Move, Click, TestEscape, TestMotion,
    TestInjected, Stop, Chord, Character, Wheel, DragDown, DragUp,
    Pause, AudioMode, Notice
};
constexpr ULONG_PTR kMarker = 0x4445534b445631ULL;

struct Request {
    int lease;
    int x;
    int y;
    HWND focus;
};

std::mutex g_submit;
std::atomic<const Request*> g_pending{};

struct Driver {
    HWND window{};
    dd_hook_notify_fn notify{};
    int runKey{}, quitKey{}, confirmKey{}, threshold{}, lease{};
    bool runHeld{}, quitting{}, paused{}, confirmHeld{}, confirmTaken{}, dragging{};
    int audioMode{};
    bool spaceTaken{}, recording{}, quitHeld{}, drawHeld{};
    POINT expected{};
    double started{};
} d;

double now_sec() {
    LARGE_INTEGER counter, frequency;
    QueryPerformanceCounter(&counter);
    QueryPerformanceFrequency(&frequency);
    return double(counter.QuadPart) / double(frequency.QuadPart);
}

bool post_event(Event event, double stamp) {
    return PostThreadMessageW(GetCurrentThreadId(), Notice, event,
                              static_cast<LPARAM>(stamp * 1000000)) != FALSE;
}

void signal_event(Event event, double stamp) {
    d.lease = 0;
    d.paused = false;
    d.started = stamp;
    if (!post_event(event, stamp)) {
        PostQuitMessage(1);
    }
}

void handle_motion(POINT point, DWORD flags, ULONG_PTR info, double stamp, Event reason = Motion) {
    if (!d.lease) return;
    if ((flags & LLMHF_INJECTED) && info == kMarker) return;
    const double dx = double(point.x) - d.expected.x;
    const double dy = double(point.y) - d.expected.y;
    if (dx * dx + dy * dy > double(d.threshold) * d.threshold) {
        signal_event(reason, stamp);
    }
}

LRESULT CALLBACK mouse_proc(int code, WPARAM msg, LPARAM data) {
    if (code == HC_ACTION && msg == WM_MOUSEMOVE && d.lease) {
        const double stamp = now_sec();
        auto& m = *reinterpret_cast<MSLLHOOKSTRUCT*>(data);
        handle_motion(m.pt, m.flags, m.dwExtraInfo, stamp);
    }
    return CallNextHookEx(nullptr, code, msg, data);
}

LRESULT CALLBACK keyboard_proc(int code, WPARAM msg, LPARAM data) {
    if (code == HC_ACTION) {
        const double stamp = now_sec();
        auto& key = *reinterpret_cast<KBDLLHOOKSTRUCT*>(data);
        const int vk = int(key.vkCode);
        const bool down = msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN;
        if (!(key.flags & LLKHF_INJECTED)) {
            const bool alt = vk == VK_MENU || vk == VK_LMENU || vk == VK_RMENU;
            if (vk == 'D' && (key.flags & LLKHF_ALTDOWN) && !d.quitting) {
                if (down && !d.drawHeld) {
                    d.drawHeld = post_event(DrawToggle, stamp);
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
                d.spaceTaken = d.recording = post_event(PttDown, stamp);
            }
            if (!down && d.recording && (alt || vk == VK_SPACE)) {
                d.recording = false;
                if (!post_event(PttUp, stamp)) PostQuitMessage(1);
            }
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
            signal_event(Escape, stamp);
        }
        if (vk == d.quitKey) {
            if (down && !d.quitHeld && !d.quitting) {
                d.quitting = d.quitHeld = true;
                d.recording = false;
                signal_event(Quit, stamp);
            }
            if (!down) d.quitHeld = false;
            return 1;
        }
        if (vk == d.runKey) {
            if (down && !d.runHeld && !d.quitting) {
                d.runHeld = true;
                if (!post_event(Run, stamp)) PostQuitMessage(1);
            }
            if (!down) d.runHeld = false;
            return 1;
        }
    }
    return CallNextHookEx(nullptr, code, msg, data);
}

INPUT make_input(DWORD flags) {
    INPUT in{};
    in.type = INPUT_MOUSE;
    in.mi.dwFlags = flags;
    in.mi.dwExtraInfo = kMarker;
    return in;
}

void release_drag() {
    if (!d.dragging) return;
    auto up = make_input(MOUSEEVENTF_LEFTUP);
    SendInput(1, &up, sizeof(INPUT));
    d.dragging = false;
}

bool send_keys(UINT value, bool unicode) {
    auto vk = WORD(value & 0xffff);
    INPUT in{};
    in.type = INPUT_KEYBOARD;
    in.ki.wVk = unicode ? 0 : vk;
    in.ki.wScan = unicode ? vk : WORD(MapVirtualKeyW(vk, MAPVK_VK_TO_VSC));
    in.ki.dwFlags = (unicode ? KEYEVENTF_UNICODE : 0) | ((value & 0x20000) ? KEYEVENTF_KEYUP : 0);
    if (!unicode && (vk == VK_LEFT || vk == VK_RIGHT || vk == VK_UP || vk == VK_DOWN ||
                     vk == VK_HOME || vk == VK_END || vk == VK_PRIOR || vk == VK_NEXT ||
                     vk == VK_INSERT || vk == VK_DELETE)) {
        in.ki.dwFlags |= KEYEVENTF_EXTENDEDKEY;
    }
    in.ki.dwExtraInfo = kMarker;
    return SendInput(1, &in, sizeof(INPUT)) == 1;
}

LRESULT CALLBACK dispatch_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg < WM_APP + 1 || msg >= Notice) {
        return DefWindowProcW(hwnd, msg, wp, lp);
    }
    auto req = g_pending.load();
    if (!req || reinterpret_cast<LPARAM>(req) != lp) return -1;
    const auto& r = *req;
    if (msg == Stop) {
        d.lease = 0;
        d.paused = false;
        release_drag();
        PostQuitMessage(0);
        return 1;
    }
    if (msg == AudioMode) {
        if (r.x < 0 || r.x > 2) return -1;
        if (r.x != 1 && d.recording) {
            d.recording = false;
            post_event(PttUp, now_sec());
        }
        d.audioMode = r.x;
        return 1;
    }
    if (msg == End) {
        if (r.lease == d.lease) {
            d.lease = 0;
            d.paused = false;
            release_drag();
        }
        return 1;
    }
    if (msg == Arm) {
        if (d.lease || d.quitting || d.recording || d.spaceTaken || r.lease <= 0 ||
            !GetCursorPos(&d.expected)) {
            return -1;
        }
        d.lease = r.lease;
        d.paused = d.confirmTaken = false;
        return 1;
    }
    if (d.quitting || r.lease != d.lease || !d.lease) return -1;
    if (msg == Pause) {
        release_drag();
        d.paused = true;
        return 1;
    }
    if (msg != TestEscape && msg != TestMotion && msg != TestInjected) {
        if (d.audioMode == 1 && (GetAsyncKeyState(VK_MENU) & 0x8000)) return -1;
        if (d.paused || (r.focus && msg != Move && msg != Click &&
                         GetForegroundWindow() != r.focus)) {
            return -1;
        }
    }
    switch (msg) {
    case Chord:
    case Character:
        return send_keys(UINT(r.x), msg == Character) ? 1 : -1;
    case Move: {
        const int w = GetSystemMetrics(SM_CXSCREEN), h = GetSystemMetrics(SM_CYSCREEN);
        if (r.x < 0 || r.x >= w || r.y < 0 || r.y >= h) return -1;
        if (r.focus && GetAncestor(WindowFromPoint({r.x, r.y}), GA_ROOT) != r.focus) {
            return -1;
        }
        auto in = make_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE);
        in.mi.dx = LONG((int64_t(r.x) * 65536 + 32768) / w);
        in.mi.dy = LONG((int64_t(r.y) * 65536 + 32768) / h);
        d.expected = {r.x, r.y};
        return SendInput(1, &in, sizeof(INPUT)) == 1 ? 1 : -1;
    }
    case Click:
    case Wheel:
    case DragDown:
    case DragUp: {
        POINT p{};
        if (!GetCursorPos(&p) || std::abs(p.x - d.expected.x) > 4 || std::abs(p.y - d.expected.y) > 4) {
            return -1;
        }
        if (r.focus) {
            HWND hit = GetAncestor(WindowFromPoint(p), GA_ROOT);
            if (hit != r.focus) return -1;
        }
        if (msg == Wheel) {
            auto wheel = make_input(MOUSEEVENTF_WHEEL);
            wheel.mi.mouseData = DWORD(r.x);
            return SendInput(1, &wheel, sizeof(INPUT)) == 1 ? 1 : -1;
        }
        if (msg == DragDown || msg == DragUp) {
            auto edge = make_input(msg == DragDown ? MOUSEEVENTF_LEFTDOWN : MOUSEEVENTF_LEFTUP);
            if (SendInput(1, &edge, sizeof(INPUT)) != 1) return -1;
            d.dragging = (msg == DragDown);
            return 1;
        }
        INPUT pair[]{
            make_input(r.x ? MOUSEEVENTF_RIGHTDOWN : MOUSEEVENTF_LEFTDOWN),
            make_input(r.x ? MOUSEEVENTF_RIGHTUP : MOUSEEVENTF_LEFTUP),
        };
        const auto sent = SendInput(2, pair, sizeof(INPUT));
        if (sent != 2) {
            if (sent == 1) SendInput(1, pair + 1, sizeof(INPUT));
            return -1;
        }
        return 1;
    }
    case TestEscape:
        signal_event(SimEscape, now_sec());
        return 1;
    case TestMotion:
    case TestInjected:
        handle_motion({d.expected.x + r.x, d.expected.y + r.y},
                      msg == TestInjected ? LLMHF_INJECTED : 0, kMarker, now_sec(), SimMotion);
        return 1;
    }
    return -1;
}
} // namespace

DD_API void dd_free_bytes(uint8_t* ptr) {
    delete[] ptr;
}

DD_API void dd_free_str(char* ptr) {
    delete[] ptr;
}

DD_API int dd_hooks_command(HWND hwnd, int op, int lease, int x, int y, HWND focus) {
    if (op < 1 || op > int(AudioMode - WM_APP)) return -1;
    std::lock_guard<std::mutex> lock(g_submit);
    Request req{lease, x, y, focus};
    g_pending.store(&req);
    auto result = SendMessageW(hwnd, WM_APP + UINT(op), 0, reinterpret_cast<LPARAM>(&req));
    g_pending.store(nullptr);
    return int(result);
}

DD_API int dd_hooks_listen(dd_hook_notify_fn notify, int run_vk, int quit_vk, int confirm_vk, int threshold_px) {
    d = {};
    d.notify = notify;
    d.runKey = run_vk;
    d.quitKey = quit_vk;
    d.confirmKey = confirm_vk;
    d.threshold = threshold_px;
    SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    HINSTANCE module = GetModuleHandleW(nullptr);
    WNDCLASSW wc{};
    wc.hInstance = module;
    wc.lpszClassName = L"DeskDiveInput";
    wc.lpfnWndProc = dispatch_proc;
    if (!RegisterClassW(&wc) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) {
        return int(GetLastError());
    }
    d.window = CreateWindowW(wc.lpszClassName, L"", 0, 0, 0, 0, 0,
                             HWND_MESSAGE, nullptr, module, nullptr);
    int error = d.window ? 0 : int(GetLastError());
    HHOOK keys = nullptr;
    HHOOK moves = nullptr;
    if (!error && !(keys = SetWindowsHookExW(WH_KEYBOARD_LL, keyboard_proc, module, 0))) {
        error = int(GetLastError());
    }
    if (!error && !(moves = SetWindowsHookExW(WH_MOUSE_LL, mouse_proc, module, 0))) {
        error = int(GetLastError());
    }
    if (!error) {
        notify(d.window, Ready, uint64_t(now_sec() * 1000000.0));
        MSG msg{};
        int result = 0;
        while ((result = GetMessageW(&msg, nullptr, 0, 0)) > 0) {
            if (!msg.hwnd && msg.message == Notice && msg.wParam >= Run && msg.wParam <= DrawToggle) {
                if (!d.lease) release_drag();
                uint64_t stamp_us = msg.lParam ? uint64_t(msg.lParam) : uint64_t(d.started * 1000000.0);
                notify(d.window, int(msg.wParam), stamp_us);
            } else {
                DispatchMessageW(&msg);
            }
        }
        if (result < 0 || msg.wParam != 0) error = ERROR_OPERATION_ABORTED;
    }
    d.lease = 0;
    release_drag();
    if (moves) UnhookWindowsHookEx(moves);
    if (keys) UnhookWindowsHookEx(keys);
    if (d.window) DestroyWindow(d.window);
    return error;
}
