// Native Win32 WebView2 UI Host (transparent top Dynamic Island, Settings modal, System Tray).
#include "desk_native.h"

#include <dwmapi.h>
#include <objbase.h>
#include <shellapi.h>
#include <shlobj.h>
#include <wrl.h>

#include "WebView2.h"

#include <algorithm>
#include <string>

using Microsoft::WRL::Callback;
using Microsoft::WRL::ComPtr;

// Defined in overlay.cpp
HWND dd_internal_create_overlay(HINSTANCE hinst);
void dd_internal_destroy_overlay();
void dd_internal_set_island_anchor(int cx, int bottom_y);

namespace {

enum TrayCmd {
    ID_TRAY_TOGGLE_MIC = 1001,
    ID_TRAY_OPEN_PROMPT = 1002,
    ID_TRAY_TOGGLE_DRAW = 1003,
    ID_TRAY_CLEAR_ANNS = 1004,
    ID_TRAY_OPEN_SETTINGS = 1005,
    ID_TRAY_AUTOSTART = 1006,
    ID_TRAY_EXPORT_LOGS = 1007,
    ID_TRAY_QUIT = 1008,
};

constexpr UINT kMsgTrayIcon = WM_APP + 201;
constexpr UINT kMsgOpenSettings = WM_APP + 202;
constexpr UINT kMsgCloseSettings = WM_APP + 203;
constexpr UINT kMsgFocusInput = WM_APP + 204;
constexpr UINT kMsgResizeIsland = WM_APP + 205;
constexpr UINT kMsgDragIsland = WM_APP + 206;
constexpr UINT kMsgTrayState = WM_APP + 207;
constexpr UINT kMsgQuit = WM_APP + 208;
constexpr UINT kMsgShowIsland = WM_APP + 209;
constexpr UINT kMsgDragSettings = WM_APP + 210;

struct UIState {
    HWND host = nullptr;
    HWND island_hwnd = nullptr;
    HWND settings_hwnd = nullptr;
    HICON icon = nullptr;

    std::wstring island_url;
    std::wstring settings_url;
    std::wstring user_data_dir;

    ComPtr<ICoreWebView2Environment> env;
    ComPtr<ICoreWebView2Controller> island_ctrl;
    ComPtr<ICoreWebView2> island_wv;
    ComPtr<ICoreWebView2Controller> settings_ctrl;
    ComPtr<ICoreWebView2> settings_wv;

    bool island_visible = true;
    bool listening = true;
    bool autostart = false;
    bool tray_added = false;
    dd_ui_event_fn cb = nullptr;
};

UIState g_ui;

std::wstring to_wide(const char* s) {
    if (!s || !s[0]) return {};
    int n = MultiByteToWideChar(CP_UTF8, 0, s, -1, nullptr, 0);
    if (n <= 1) return {};
    std::wstring out(size_t(n - 1), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s, -1, out.data(), n);
    return out;
}

void emit_event(int event_id, const char* payload = "") {
    if (g_ui.cb) {
        g_ui.cb(event_id, payload ? payload : "");
    }
}

void set_transparent_bg(ICoreWebView2Controller* ctrl) {
    if (!ctrl) return;
    ComPtr<ICoreWebView2Controller2> c2;
    if (SUCCEEDED(ctrl->QueryInterface(IID_PPV_ARGS(&c2))) && c2) {
        COREWEBVIEW2_COLOR transparent{ 0, 0, 0, 0 };
        c2->put_DefaultBackgroundColor(transparent);
    }
}

void update_tray_tooltip() {
    if (!g_ui.tray_added || !g_ui.host) return;
    NOTIFYICONDATAW nid{};
    nid.cbSize = sizeof(nid);
    nid.hWnd = g_ui.host;
    nid.uID = 1;
    nid.uFlags = NIF_TIP;
    if (!g_ui.island_visible) {
        wcscpy_s(nid.szTip, L"DeskDive · 待完成基础配置");
    } else {
        wcscpy_s(nid.szTip, g_ui.listening
                                ? L"DeskDive · 持续语音监听中"
                                : L"DeskDive · 静默模式（画面已暂停）");
    }
    Shell_NotifyIconW(NIM_MODIFY, &nid);
}

void show_tray_menu() {
    HMENU menu = CreatePopupMenu();
    if (!menu) return;
    AppendMenuW(menu, MF_STRING, ID_TRAY_TOGGLE_MIC,
                g_ui.listening ? L"切换为静默输入框模式" : L"恢复持续语音监听");
    AppendMenuW(menu, MF_STRING, ID_TRAY_OPEN_PROMPT, L"打开文本指令 (F8)");
    AppendMenuW(menu, MF_STRING, ID_TRAY_TOGGLE_DRAW, L"屏幕标注画笔 (Alt+D)");
    AppendMenuW(menu, MF_STRING, ID_TRAY_CLEAR_ANNS, L"清除屏幕标注");
    AppendMenuW(menu, MF_SEPARATOR, 0, nullptr);
    AppendMenuW(menu, MF_STRING, ID_TRAY_OPEN_SETTINGS, L"偏好设置...");
    AppendMenuW(menu, MF_STRING | (g_ui.autostart ? MF_CHECKED : 0), ID_TRAY_AUTOSTART, L"开机自启动");
    AppendMenuW(menu, MF_STRING, ID_TRAY_EXPORT_LOGS, L"导出脱敏日志...");
    AppendMenuW(menu, MF_SEPARATOR, 0, nullptr);
    AppendMenuW(menu, MF_STRING, ID_TRAY_QUIT, L"退出 DeskDive (F9)");

    POINT pt{};
    GetCursorPos(&pt);
    SetForegroundWindow(g_ui.host);
    TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_BOTTOMALIGN, pt.x, pt.y, 0, g_ui.host, nullptr);
    DestroyMenu(menu);
}

void attach_settings_webview() {
    if (!g_ui.env || !g_ui.settings_hwnd || g_ui.settings_ctrl) return;
    g_ui.env->CreateCoreWebView2Controller(
        g_ui.settings_hwnd,
        Callback<ICoreWebView2CreateCoreWebView2ControllerCompletedHandler>(
            [](HRESULT hr, ICoreWebView2Controller* ctrl) -> HRESULT {
                if (FAILED(hr) || !ctrl || !g_ui.settings_hwnd) return S_OK;
                g_ui.settings_ctrl = ctrl;
                ctrl->get_CoreWebView2(g_ui.settings_wv.GetAddressOf());
                set_transparent_bg(ctrl);
                RECT rc{};
                GetClientRect(g_ui.settings_hwnd, &rc);
                ctrl->put_Bounds(rc);
                ctrl->put_IsVisible(TRUE);
                if (g_ui.settings_wv) {
                    ComPtr<ICoreWebView2Settings> s;
                    if (SUCCEEDED(g_ui.settings_wv->get_Settings(&s)) && s) {
                        s->put_AreDefaultContextMenusEnabled(FALSE);
                        s->put_AreDevToolsEnabled(FALSE);
                    }
                    g_ui.settings_wv->Navigate(g_ui.settings_url.c_str());
                }
                return S_OK;
            })
            .Get());
}

void open_settings_window() {
    if (!g_ui.settings_hwnd) {
        HINSTANCE hinst = GetModuleHandleW(nullptr);
        const int w = 524, h = 596;
        const int x = (GetSystemMetrics(SM_CXSCREEN) - w) / 2;
        const int y = (GetSystemMetrics(SM_CYSCREEN) - h) / 2;
        g_ui.settings_hwnd = CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_APPWINDOW,
            L"DeskDiveSettingsWnd", L"DeskDive 偏好设置",
            WS_POPUP, x, y, w, h,
            nullptr, nullptr, hinst, nullptr);
        if (g_ui.settings_hwnd) {
            MARGINS m{ -1, -1, -1, -1 };
            DwmExtendFrameIntoClientArea(g_ui.settings_hwnd, &m);
            if (g_ui.icon) {
                SendMessageW(g_ui.settings_hwnd, WM_SETICON, ICON_BIG, LPARAM(g_ui.icon));
                SendMessageW(g_ui.settings_hwnd, WM_SETICON, ICON_SMALL, LPARAM(g_ui.icon));
            }
        }
    }
    if (g_ui.settings_hwnd) {
        ShowWindow(g_ui.settings_hwnd, SW_SHOW);
        SetForegroundWindow(g_ui.settings_hwnd);
        if (g_ui.settings_ctrl) {
            g_ui.settings_ctrl->put_IsVisible(TRUE);
            if (g_ui.settings_wv) g_ui.settings_wv->Navigate(g_ui.settings_url.c_str());
        } else {
            attach_settings_webview();
        }
    }
}

void close_settings_window() {
    if (g_ui.settings_hwnd) {
        ShowWindow(g_ui.settings_hwnd, SW_HIDE);
        if (g_ui.settings_ctrl) g_ui.settings_ctrl->put_IsVisible(FALSE);
    }
}

void init_webview_env() {
    CreateCoreWebView2EnvironmentWithOptions(
        nullptr,
        g_ui.user_data_dir.empty() ? nullptr : g_ui.user_data_dir.c_str(),
        nullptr,
        Callback<ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler>(
            [](HRESULT hr, ICoreWebView2Environment* env) -> HRESULT {
                if (FAILED(hr) || !env || !g_ui.island_hwnd) return S_OK;
                g_ui.env = env;
                env->CreateCoreWebView2Controller(
                    g_ui.island_hwnd,
                    Callback<ICoreWebView2CreateCoreWebView2ControllerCompletedHandler>(
                        [](HRESULT hr2, ICoreWebView2Controller* ctrl) -> HRESULT {
                            if (FAILED(hr2) || !ctrl || !g_ui.island_hwnd) return S_OK;
                            g_ui.island_ctrl = ctrl;
                            ctrl->get_CoreWebView2(g_ui.island_wv.GetAddressOf());
                            set_transparent_bg(ctrl);
                            RECT rc{};
                            GetClientRect(g_ui.island_hwnd, &rc);
                            ctrl->put_Bounds(rc);
                            ctrl->put_IsVisible(g_ui.island_visible ? TRUE : FALSE);
                            if (g_ui.island_wv) {
                                ComPtr<ICoreWebView2Settings> s;
                                if (SUCCEEDED(g_ui.island_wv->get_Settings(&s)) && s) {
                                    s->put_AreDefaultContextMenusEnabled(FALSE);
                                    s->put_AreDevToolsEnabled(FALSE);
                                    s->put_IsZoomControlEnabled(FALSE);
                                }
                                g_ui.island_wv->Navigate(g_ui.island_url.c_str());
                            }
                            return S_OK;
                        })
                        .Get());
                if (g_ui.settings_hwnd && !g_ui.settings_ctrl) {
                    attach_settings_webview();
                }
                return S_OK;
            })
            .Get());
}

void apply_island_activatable(bool activatable) {
    if (!g_ui.island_hwnd) return;
    LONG_PTR ex = GetWindowLongPtrW(g_ui.island_hwnd, GWL_EXSTYLE);
    if (activatable) {
        ex &= ~WS_EX_NOACTIVATE;
    } else {
        ex |= WS_EX_NOACTIVATE;
    }
    SetWindowLongPtrW(g_ui.island_hwnd, GWL_EXSTYLE, ex);
    SetWindowPos(g_ui.island_hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                 SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED);
}

void activate_island_for_typing() {
    if (!g_ui.island_hwnd) return;
    apply_island_activatable(true);
    HWND fg = GetForegroundWindow();
    DWORD fg_tid = fg ? GetWindowThreadProcessId(fg, nullptr) : 0;
    DWORD my_tid = GetCurrentThreadId();
    bool attached = false;
    if (fg_tid != 0 && fg_tid != my_tid) {
        attached = AttachThreadInput(fg_tid, my_tid, TRUE) != FALSE;
    }
    AllowSetForegroundWindow(ASFW_ANY);
    SetForegroundWindow(g_ui.island_hwnd);
    SetFocus(g_ui.island_hwnd);
    if (attached) {
        AttachThreadInput(fg_tid, my_tid, FALSE);
    }
    if (g_ui.island_ctrl) {
        g_ui.island_ctrl->MoveFocus(COREWEBVIEW2_MOVE_FOCUS_REASON_PROGRAMMATIC);
    }
}

void sync_island_anchor() {
    if (!g_ui.island_hwnd) return;
    RECT rc{};
    if (GetWindowRect(g_ui.island_hwnd, &rc)) {
        dd_internal_set_island_anchor((rc.left + rc.right) / 2, rc.bottom);
    }
}

LRESULT CALLBACK island_wndproc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
    case WM_MOUSEACTIVATE:
        // Allow native window activation in muted text-input mode so Chinese IME attaches cleanly.
        return g_ui.listening ? MA_NOACTIVATE : MA_ACTIVATE;
    case WM_MOVE:
        sync_island_anchor();
        return 0;
    case WM_SIZE:
        if (g_ui.island_ctrl) {
            RECT rc{};
            GetClientRect(hwnd, &rc);
            g_ui.island_ctrl->put_Bounds(rc);
        }
        sync_island_anchor();
        return 0;
    case WM_DPICHANGED:
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

LRESULT CALLBACK settings_wndproc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
    case WM_SIZE:
        if (g_ui.settings_ctrl) {
            RECT rc{};
            GetClientRect(hwnd, &rc);
            g_ui.settings_ctrl->put_Bounds(rc);
        }
        return 0;
    case WM_CLOSE:
        if (!g_ui.island_visible) {
            emit_event(ID_TRAY_QUIT);
        } else {
            close_settings_window();
        }
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

LRESULT CALLBACK host_wndproc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
    case kMsgTrayIcon:
        if (lp == WM_RBUTTONUP || lp == WM_CONTEXTMENU) {
            show_tray_menu();
        } else if (lp == WM_LBUTTONDBLCLK) {
            emit_event(ID_TRAY_OPEN_PROMPT);
        }
        return 0;
    case WM_COMMAND: {
        int id = int(LOWORD(wp));
        if (id >= ID_TRAY_TOGGLE_MIC && id <= ID_TRAY_QUIT) {
            emit_event(id);
            return 0;
        }
        break;
    }
    case kMsgOpenSettings:
        open_settings_window();
        return 0;
    case kMsgCloseSettings:
        close_settings_window();
        return 0;
    case kMsgFocusInput:
        if (g_ui.island_hwnd) {
            if (wp) {
                activate_island_for_typing();
            } else if (g_ui.listening) {
                apply_island_activatable(false);
            }
        }
        return 0;
    case kMsgResizeIsland:
        if (g_ui.island_hwnd) {
            int new_w = std::clamp(int(wp), 240, 480);
            int new_h = std::clamp(int(lp), 56, 64);
            RECT cur{};
            GetWindowRect(g_ui.island_hwnd, &cur);
            int cx = (cur.left + cur.right) / 2;
            int nx = std::clamp(cx - new_w / 2, 0, std::max(0, GetSystemMetrics(SM_CXSCREEN) - new_w));
            SetWindowPos(g_ui.island_hwnd, HWND_TOPMOST, nx, cur.top, new_w, new_h,
                         SWP_NOACTIVATE | (g_ui.island_visible ? SWP_SHOWWINDOW : SWP_HIDEWINDOW));
            sync_island_anchor();
        }
        return 0;
    case kMsgShowIsland:
        g_ui.island_visible = (wp != 0);
        if (g_ui.island_hwnd) {
            ShowWindow(g_ui.island_hwnd, g_ui.island_visible ? SW_SHOWNOACTIVATE : SW_HIDE);
        }
        if (g_ui.island_ctrl) {
            g_ui.island_ctrl->put_IsVisible(g_ui.island_visible ? TRUE : FALSE);
        }
        update_tray_tooltip();
        return 0;
    case kMsgDragIsland:
        if (g_ui.island_hwnd) {
            ReleaseCapture();
            SendMessageW(g_ui.island_hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0);
        }
        return 0;
    case kMsgDragSettings:
        if (g_ui.settings_hwnd) {
            ReleaseCapture();
            SendMessageW(g_ui.settings_hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0);
        }
        return 0;
    case kMsgTrayState:
        g_ui.listening = wp != 0;
        g_ui.autostart = lp != 0;
        apply_island_activatable(!g_ui.listening);
        update_tray_tooltip();
        return 0;
    case kMsgQuit:
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

} // namespace

DD_API int dd_ui_run(
    const char* island_url,
    const char* settings_url,
    const char* icon_path,
    const char* user_data_dir,
    int start_in_setup,
    dd_ui_event_fn cb) {
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    HRESULT com_hr = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);

    g_ui.island_url = to_wide(island_url);
    g_ui.settings_url = to_wide(settings_url);
    g_ui.user_data_dir = to_wide(user_data_dir);
    g_ui.island_visible = (start_in_setup == 0);
    g_ui.cb = cb;

    HINSTANCE hinst = GetModuleHandleW(nullptr);
    std::wstring icon_w = to_wide(icon_path);
    if (!icon_w.empty()) {
        g_ui.icon = reinterpret_cast<HICON>(LoadImageW(
            nullptr, icon_w.c_str(), IMAGE_ICON, 32, 32, LR_LOADFROMFILE));
    }
    if (!g_ui.icon) {
        g_ui.icon = LoadIconW(nullptr, reinterpret_cast<LPCWSTR>(IDI_APPLICATION));
    }

    WNDCLASSW hc{};
    hc.hInstance = hinst;
    hc.lpszClassName = L"DeskDiveHostMsg";
    hc.lpfnWndProc = host_wndproc;
    RegisterClassW(&hc);

    WNDCLASSW ic{};
    ic.hInstance = hinst;
    ic.lpszClassName = L"DeskDiveIslandWnd";
    ic.lpfnWndProc = island_wndproc;
    RegisterClassW(&ic);

    WNDCLASSW sc{};
    sc.hInstance = hinst;
    sc.lpszClassName = L"DeskDiveSettingsWnd";
    sc.lpfnWndProc = settings_wndproc;
    RegisterClassW(&sc);

    g_ui.host = CreateWindowW(L"DeskDiveHostMsg", L"", 0, 0, 0, 0, 0,
                              HWND_MESSAGE, nullptr, hinst, nullptr);
    if (!g_ui.host) return -1;

    // System tray icon
    NOTIFYICONDATAW nid{};
    nid.cbSize = sizeof(nid);
    nid.hWnd = g_ui.host;
    nid.uID = 1;
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP;
    nid.uCallbackMessage = kMsgTrayIcon;
    nid.hIcon = g_ui.icon;
    wcscpy_s(nid.szTip, g_ui.island_visible
                            ? L"DeskDive · 持续语音监听中"
                            : L"DeskDive · 待完成基础配置");
    g_ui.tray_added = Shell_NotifyIconW(NIM_ADD, &nid) != FALSE;

    // Top-center floating transparent Dynamic Island window
    const int init_w = 280;
    const int init_h = 58;
    const int start_x = (GetSystemMetrics(SM_CXSCREEN) - init_w) / 2;
    g_ui.island_hwnd = CreateWindowExW(
        WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
        L"DeskDiveIslandWnd", L"DeskDive",
        WS_POPUP, start_x, 12, init_w, init_h,
        nullptr, nullptr, hinst, nullptr);
    if (g_ui.island_hwnd) {
        MARGINS m{ -1, -1, -1, -1 };
        DwmExtendFrameIntoClientArea(g_ui.island_hwnd, &m);
        if (!g_ui.listening) {
            apply_island_activatable(true);
        }
        if (g_ui.island_visible) {
            ShowWindow(g_ui.island_hwnd, SW_SHOWNOACTIVATE);
        }
    }

    // Create Direct2D fullscreen click-through overlay on the same UI thread
    dd_internal_create_overlay(hinst);
    sync_island_anchor();

    if (!g_ui.island_visible) {
        open_settings_window();
    }

    // Initialize WebView2 asynchronously
    init_webview_env();

    MSG msg{};
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    dd_internal_destroy_overlay();
    if (g_ui.settings_ctrl) g_ui.settings_ctrl->Close();
    if (g_ui.island_ctrl) g_ui.island_ctrl->Close();
    g_ui.settings_wv.Reset();
    g_ui.settings_ctrl.Reset();
    g_ui.island_wv.Reset();
    g_ui.island_ctrl.Reset();
    g_ui.env.Reset();
    if (g_ui.settings_hwnd) { DestroyWindow(g_ui.settings_hwnd); g_ui.settings_hwnd = nullptr; }
    if (g_ui.island_hwnd) { DestroyWindow(g_ui.island_hwnd); g_ui.island_hwnd = nullptr; }
    if (g_ui.tray_added) {
        NOTIFYICONDATAW del{};
        del.cbSize = sizeof(del);
        del.hWnd = g_ui.host;
        del.uID = 1;
        Shell_NotifyIconW(NIM_DELETE, &del);
        g_ui.tray_added = false;
    }
    if (g_ui.host) { DestroyWindow(g_ui.host); g_ui.host = nullptr; }
    if (SUCCEEDED(com_hr)) CoUninitialize();
    return 0;
}

DD_API void dd_ui_open_settings(void) {
    if (g_ui.host) PostMessageW(g_ui.host, kMsgOpenSettings, 0, 0);
}

DD_API void dd_ui_close_settings(void) {
    if (g_ui.host) PostMessageW(g_ui.host, kMsgCloseSettings, 0, 0);
}

DD_API void dd_ui_show_island(int show) {
    if (g_ui.host) PostMessageW(g_ui.host, kMsgShowIsland, show ? 1 : 0, 0);
}

DD_API void dd_ui_focus_island_input(int focus) {
    if (g_ui.host) PostMessageW(g_ui.host, kMsgFocusInput, focus ? 1 : 0, 0);
}

DD_API void dd_ui_resize_island(int w, int h) {
    if (g_ui.host) PostMessageW(g_ui.host, kMsgResizeIsland, WPARAM(w), LPARAM(h));
}

DD_API void dd_ui_drag_island(void) {
    if (g_ui.host) PostMessageW(g_ui.host, kMsgDragIsland, 0, 0);
}

DD_API void dd_ui_drag_settings(void) {
    if (g_ui.host) PostMessageW(g_ui.host, kMsgDragSettings, 0, 0);
}

DD_API void dd_ui_set_tray_state(int listening, int autostart) {
    if (g_ui.host) PostMessageW(g_ui.host, kMsgTrayState, listening ? 1 : 0, autostart ? 1 : 0);
}

DD_API void dd_ui_quit(void) {
    if (g_ui.host) PostMessageW(g_ui.host, kMsgQuit, 0, 0);
}
