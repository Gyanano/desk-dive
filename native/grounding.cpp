// Native Windows hybrid grounding: IUIAutomation (STA worker) + WinRT Windows.Media.Ocr (MTA worker).
#include "desk_native.h"

#include <ole2.h>
#include <UIAutomation.h>
#include <comdef.h>
#include <wrl/client.h>

#include <winrt/Windows.Foundation.Collections.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Imaging.h>
#include <winrt/Windows.Media.Ocr.h>
#include <winrt/Windows.Storage.Streams.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

using Microsoft::WRL::ComPtr;

namespace {

std::string wide_to_utf8(const wchar_t* ws, int len = -1) {
    if (!ws) return {};
    if (len == 0) return {};
    int needed = WideCharToMultiByte(CP_UTF8, 0, ws, len, nullptr, 0, nullptr, nullptr);
    if (needed <= 0) return {};
    std::string out(size_t(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, ws, len, out.data(), needed, nullptr, nullptr);
    if (len == -1 && !out.empty() && out.back() == '\0') out.pop_back();
    return out;
}

std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
        case '"': out += "\\\""; break;
        case '\\': out += "\\\\"; break;
        case '\b': out += "\\b"; break;
        case '\f': out += "\\f"; break;
        case '\n': out += "\\n"; break;
        case '\r': out += "\\r"; break;
        case '\t': out += "\\t"; break;
        default:
            if (c < 0x20) {
                char buf[8]{};
                std::snprintf(buf, sizeof(buf), "\\u%04x", int(c));
                out += buf;
            } else {
                out.push_back(char(c));
            }
            break;
        }
    }
    return out;
}

char* dup_utf8(const std::string& s) {
    char* out = new (std::nothrow) char[s.size() + 1];
    if (!out) return nullptr;
    std::memcpy(out, s.data(), s.size());
    out[s.size()] = '\0';
    return out;
}

bool is_desktop_window(HWND hwnd) {
    if (!hwnd) return false;
    wchar_t cls[64]{};
    GetClassNameW(hwnd, cls, 64);
    return wcscmp(cls, L"Progman") == 0 ||
           wcscmp(cls, L"WorkerW") == 0 ||
           wcscmp(cls, L"SHELLDLL_DefView") == 0 ||
           wcscmp(cls, L"SysListView32") == 0;
}

struct EnumCtx {
    HWND listview = nullptr;
};

BOOL CALLBACK find_desktop_lv(HWND hwnd, LPARAM lp) {
    HWND def_view = FindWindowExW(hwnd, nullptr, L"SHELLDLL_DefView", nullptr);
    if (def_view) {
        HWND lv = FindWindowExW(def_view, nullptr, L"SysListView32", nullptr);
        if (lv) {
            reinterpret_cast<EnumCtx*>(lp)->listview = lv;
            return FALSE;
        }
    }
    return TRUE;
}

HWND find_desktop_listview() {
    HWND progman = FindWindowW(L"Progman", nullptr);
    if (progman) {
        HWND def_view = FindWindowExW(progman, nullptr, L"SHELLDLL_DefView", nullptr);
        if (def_view) {
            HWND lv = FindWindowExW(def_view, nullptr, L"SysListView32", nullptr);
            if (lv) return lv;
        }
    }
    EnumCtx ctx{};
    EnumWindows(find_desktop_lv, reinterpret_cast<LPARAM>(&ctx));
    return ctx.listview;
}

struct UiaItem {
    std::string name;
    std::string source;
    int x1, y1, x2, y2;
    int control_type;
};

void scan_uia_hwnd(
    IUIAutomation* uia,
    IUIAutomationCacheRequest* cache_req,
    IUIAutomationCondition* cond,
    HWND hwnd,
    const char* source,
    bool check_occlusion,
    int screen_w,
    int screen_h,
    int max_items,
    std::vector<UiaItem>& out) {
    if (!hwnd) return;
    ComPtr<IUIAutomationElement> root;
    if (FAILED(uia->ElementFromHandle(hwnd, &root)) || !root) return;

    ComPtr<IUIAutomationElementArray> found;
    if (FAILED(root->FindAllBuildCache(TreeScope_Descendants, cond, cache_req, &found)) || !found) return;

    int count = 0;
    found->get_Length(&count);
    count = std::min(count, max_items);
    const double screen_area = double(screen_w) * double(screen_h);

    for (int i = 0; i < count; ++i) {
        ComPtr<IUIAutomationElement> el;
        if (FAILED(found->GetElement(i, &el)) || !el) continue;

        BOOL offscreen = FALSE;
        if (SUCCEEDED(el->get_CachedIsOffscreen(&offscreen)) && offscreen) continue;

        RECT rc{};
        if (FAILED(el->get_CachedBoundingRectangle(&rc))) continue;
        int w = rc.right - rc.left;
        int h = rc.bottom - rc.top;
        if (w < 8 || h < 8) continue;
        if (screen_area > 0 && (double(w) * double(h)) > 0.85 * screen_area) continue;
        if (rc.right <= 0 || rc.bottom <= 0 || rc.left >= screen_w || rc.top >= screen_h) continue;

        if (check_occlusion) {
            POINT mid{ (rc.left + rc.right) / 2, (rc.top + rc.bottom) / 2 };
            HWND hit = WindowFromPoint(mid);
            if (hit && !is_desktop_window(hit)) continue;
        }

        BSTR name_bstr = nullptr;
        if (FAILED(el->get_CachedName(&name_bstr)) || !name_bstr) continue;
        std::string name = wide_to_utf8(name_bstr, int(SysStringLen(name_bstr)));
        SysFreeString(name_bstr);
        // Trim ASCII whitespace
        size_t s = name.find_first_not_of(" \t\r\n");
        if (s == std::string::npos) continue;
        size_t e = name.find_last_not_of(" \t\r\n");
        name = name.substr(s, e - s + 1);
        if (name.empty() || name.size() > 240) continue;

        CONTROLTYPEID ctype = 0;
        el->get_CachedControlType(&ctype);

        UiaItem item{};
        item.name = std::move(name);
        item.source = source;
        item.x1 = std::max(0, int(rc.left));
        item.y1 = std::max(0, int(rc.top));
        item.x2 = std::min(screen_w, int(rc.right));
        item.y2 = std::min(screen_h, int(rc.bottom));
        item.control_type = int(ctype);
        if (item.x2 > item.x1 && item.y2 > item.y1) {
            out.push_back(std::move(item));
        }
    }
}

std::string run_uia_sta(uint32_t self_pid) {
    HRESULT hr = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    const bool com_init = SUCCEEDED(hr);

    std::vector<UiaItem> items;
    ComPtr<IUIAutomation> uia;
    if (SUCCEEDED(CoCreateInstance(__uuidof(CUIAutomation), nullptr, CLSCTX_INPROC_SERVER,
                                   IID_PPV_ARGS(&uia))) && uia) {
        ComPtr<IUIAutomationCacheRequest> cache_req;
        ComPtr<IUIAutomationCondition> cond;
        if (SUCCEEDED(uia->CreateCacheRequest(&cache_req)) &&
            SUCCEEDED(uia->CreateTrueCondition(&cond))) {
            cache_req->AddProperty(UIA_NamePropertyId);
            cache_req->AddProperty(UIA_BoundingRectanglePropertyId);
            cache_req->AddProperty(UIA_ControlTypePropertyId);
            cache_req->AddProperty(UIA_IsOffscreenPropertyId);

            const int sw = GetSystemMetrics(SM_CXSCREEN);
            const int sh = GetSystemMetrics(SM_CYSCREEN);

            HWND desk_lv = find_desktop_listview();
            if (desk_lv) {
                scan_uia_hwnd(uia.Get(), cache_req.Get(), cond.Get(), desk_lv,
                              "desktop", true, sw, sh, 300, items);
            }

            HWND taskbar = FindWindowW(L"Shell_TrayWnd", nullptr);
            if (taskbar) {
                scan_uia_hwnd(uia.Get(), cache_req.Get(), cond.Get(), taskbar,
                              "taskbar", false, sw, sh, 160, items);
            }

            HWND fg = GetForegroundWindow();
            if (fg && fg != desk_lv && fg != taskbar && !is_desktop_window(fg)) {
                DWORD pid = 0;
                GetWindowThreadProcessId(fg, &pid);
                if (pid != self_pid) {
                    scan_uia_hwnd(uia.Get(), cache_req.Get(), cond.Get(), fg,
                                  "foreground", false, sw, sh, 350, items);
                }
            }
        }
    }

    if (com_init) CoUninitialize();

    std::string json;
    json.reserve(items.size() * 96 + 4);
    json.push_back('[');
    for (size_t i = 0; i < items.size(); ++i) {
        if (i) json.push_back(',');
        const auto& it = items[i];
        json += "{\"name\":\"";
        json += json_escape(it.name);
        json += "\",\"source\":\"";
        json += it.source;
        json += "\",\"x1\":";
        json += std::to_string(it.x1);
        json += ",\"y1\":";
        json += std::to_string(it.y1);
        json += ",\"x2\":";
        json += std::to_string(it.x2);
        json += ",\"y2\":";
        json += std::to_string(it.y2);
        json += ",\"control_type\":";
        json += std::to_string(it.control_type);
        json.push_back('}');
    }
    json.push_back(']');
    return json;
}

std::string run_ocr_mta(
    const uint8_t* bgra,
    int roi_x1,
    int roi_y1,
    int w,
    int h) {
    winrt::init_apartment(winrt::apartment_type::multi_threaded);
    std::string json = "[]";
    try {
        using namespace winrt::Windows::Graphics::Imaging;
        using namespace winrt::Windows::Media::Ocr;
        using namespace winrt::Windows::Storage::Streams;

        auto engine = OcrEngine::TryCreateFromUserProfileLanguages();
        if (!engine) {
            winrt::uninit_apartment();
            return json;
        }

        const uint32_t byte_len = uint32_t(w) * uint32_t(h) * 4u;
        DataWriter writer;
        writer.WriteBytes(winrt::array_view<const uint8_t>(bgra, bgra + byte_len));
        IBuffer buffer = writer.DetachBuffer();

        SoftwareBitmap bmp(BitmapPixelFormat::Bgra8, w, h, BitmapAlphaMode::Premultiplied);
        bmp.CopyFromBuffer(buffer);

        auto result = engine.RecognizeAsync(bmp).get();
        json.clear();
        json.push_back('[');
        bool first = true;
        for (auto const& line : result.Lines()) {
            auto words = line.Words();
            if (words.Size() == 0) continue;
            float min_x = 1e9f, min_y = 1e9f, max_x = -1e9f, max_y = -1e9f;
            for (auto const& wd : words) {
                auto r = wd.BoundingRect();
                min_x = std::min(min_x, r.X);
                min_y = std::min(min_y, r.Y);
                max_x = std::max(max_x, r.X + r.Width);
                max_y = std::max(max_y, r.Y + r.Height);
            }
            std::string text = winrt::to_string(line.Text());
            if (text.empty()) continue;
            if (!first) json.push_back(',');
            first = false;
            json += "{\"text\":\"";
            json += json_escape(text);
            json += "\",\"x1\":";
            json += std::to_string(roi_x1 + int(std::floor(min_x)));
            json += ",\"y1\":";
            json += std::to_string(roi_y1 + int(std::floor(min_y)));
            json += ",\"x2\":";
            json += std::to_string(roi_x1 + int(std::ceil(max_x)));
            json += ",\"y2\":";
            json += std::to_string(roi_y1 + int(std::ceil(max_y)));
            json.push_back('}');
        }
        json.push_back(']');
    } catch (...) {
        json = "[]";
    }
    winrt::uninit_apartment();
    return json;
}

} // namespace

DD_API char* dd_grounding_uia_json(uint32_t self_pid) {
    std::string json;
    // Always execute IUIAutomation on a dedicated STA thread to avoid apartment conflicts.
    std::thread worker([&]() {
        json = run_uia_sta(self_pid);
    });
    worker.join();
    return dup_utf8(json);
}

DD_API char* dd_grounding_ocr_roi_json(void* cap_handle, int x1, int y1, int x2, int y2) {
    int rx1 = 0, ry1 = 0, w = 0, h = 0;
    uint8_t* bgra = nullptr;
    if (!dd_capture_grab_roi_bgra(cap_handle, x1, y1, x2, y2, &rx1, &ry1, &w, &h, &bgra)) {
        return dup_utf8("[]");
    }
    std::string json;
    // Always execute WinRT OCR on a dedicated MTA thread.
    std::thread worker([&]() {
        json = run_ocr_mta(bgra, rx1, ry1, w, h);
    });
    worker.join();
    delete[] bgra;
    return dup_utf8(json);
}
