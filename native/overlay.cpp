// Native Direct2D + DirectWrite fullscreen click-through annotation overlay & Alt+D ink canvas.
#include "desk_native.h"

#include <d2d1.h>
#include <dwrite.h>
#include <wrl/client.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;

namespace {

struct AnnItem {
    std::string kind;
    int x1 = 0, y1 = 0, x2 = 0, y2 = 0;
    int radius = 36;
    std::string label;
    std::string color = "white";
    int step = 0;
    ULONGLONG expire_tick = 0;
};

struct Stroke {
    std::vector<D2D1_POINT_2F> pts;
};

struct OverlayState {
    std::mutex mu;
    HWND hwnd = nullptr;
    int width = 0;
    int height = 0;
    bool ink_mode = false;
    bool drawing = false;
    ULONGLONG last_tick = 0;

    std::vector<AnnItem> anns;
    std::vector<Stroke> strokes;

    ComPtr<ID2D1Factory> d2d;
    ComPtr<IDWriteFactory> dwrite;
    ComPtr<IDWriteTextFormat> text_fmt;
    ComPtr<IDWriteTextFormat> step_fmt;
    ComPtr<ID2D1DCRenderTarget> rt;

    HDC mem_dc = nullptr;
    HBITMAP dib = nullptr;
    HGDIOBJ old_bmp = nullptr;
};

OverlayState g_ov;
constexpr UINT kTimerId = 42;
constexpr UINT kMsgRefresh = WM_APP + 101;
constexpr UINT kMsgInkMode = WM_APP + 102;
constexpr UINT kMsgClearInk = WM_APP + 103;

std::wstring utf8_to_wide(const std::string& s) {
    if (s.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), int(s.size()), nullptr, 0);
    if (n <= 0) return {};
    std::wstring out(size_t(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), int(s.size()), out.data(), n);
    return out;
}

D2D1_COLOR_F geist_color(const std::string& name, float alpha = 1.0f) {
    if (name == "blue") return D2D1::ColorF(0x3B / 255.0f, 0x82 / 255.0f, 0xF6 / 255.0f, alpha);
    if (name == "green") return D2D1::ColorF(0x10 / 255.0f, 0xB9 / 255.0f, 0x81 / 255.0f, alpha);
    if (name == "amber") return D2D1::ColorF(0xF5 / 255.0f, 0x9E / 255.0f, 0x0B / 255.0f, alpha);
    if (name == "red") return D2D1::ColorF(0xF4 / 255.0f, 0x3F / 255.0f, 0x5E / 255.0f, alpha);
    return D2D1::ColorF(1.0f, 1.0f, 1.0f, alpha);
}

// Minimal JSON parser tailored to flat []Annotation objects emitted by Go.
std::vector<AnnItem> parse_annotations_json(const char* raw) {
    std::vector<AnnItem> items;
    if (!raw || !raw[0]) return items;
    const std::string s(raw);
    const ULONGLONG now = GetTickCount64();

    auto skip_ws = [&](size_t& i) {
        while (i < s.size() && (s[i] == ' ' || s[i] == '\t' || s[i] == '\r' || s[i] == '\n')) ++i;
    };
    auto parse_str = [&](size_t& i) -> std::string {
        std::string out;
        if (i >= s.size() || s[i] != '"') return out;
        ++i;
        while (i < s.size() && s[i] != '"') {
            if (s[i] == '\\' && i + 1 < s.size()) {
                ++i;
                switch (s[i]) {
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u':
                    if (i + 4 < s.size()) {
                        unsigned code = 0;
                        for (int k = 0; k < 4; ++k) {
                            char c = s[i + 1 + k];
                            code <<= 4;
                            if (c >= '0' && c <= '9') code |= unsigned(c - '0');
                            else if (c >= 'a' && c <= 'f') code |= unsigned(c - 'a' + 10);
                            else if (c >= 'A' && c <= 'F') code |= unsigned(c - 'A' + 10);
                        }
                        if (code < 0x80) out.push_back(char(code));
                        else if (code < 0x800) {
                            out.push_back(char(0xC0 | (code >> 6)));
                            out.push_back(char(0x80 | (code & 0x3F)));
                        } else {
                            out.push_back(char(0xE0 | (code >> 12)));
                            out.push_back(char(0x80 | ((code >> 6) & 0x3F)));
                            out.push_back(char(0x80 | (code & 0x3F)));
                        }
                        i += 4;
                    }
                    break;
                default: out.push_back(s[i]); break;
                }
            } else {
                out.push_back(s[i]);
            }
            ++i;
        }
        if (i < s.size() && s[i] == '"') ++i;
        return out;
    };
    auto parse_int = [&](size_t& i) -> int {
        skip_ws(i);
        bool neg = false;
        if (i < s.size() && s[i] == '-') { neg = true; ++i; }
        long val = 0;
        while (i < s.size() && s[i] >= '0' && s[i] <= '9') {
            val = val * 10 + (s[i] - '0');
            ++i;
        }
        if (i < s.size() && s[i] == '.') {
            ++i;
            while (i < s.size() && s[i] >= '0' && s[i] <= '9') ++i;
        }
        return int(neg ? -val : val);
    };

    size_t i = 0;
    while (i < s.size()) {
        if (s[i] != '{') { ++i; continue; }
        ++i;
        AnnItem item{};
        int ttl_ms = 10000;
        while (i < s.size()) {
            skip_ws(i);
            if (i < s.size() && s[i] == '}') { ++i; break; }
            if (i < s.size() && s[i] == ',') { ++i; continue; }
            if (s[i] != '"') { ++i; continue; }
            std::string key = parse_str(i);
            skip_ws(i);
            if (i < s.size() && s[i] == ':') ++i;
            skip_ws(i);
            if (key == "kind") item.kind = parse_str(i);
            else if (key == "label") item.label = parse_str(i);
            else if (key == "color") item.color = parse_str(i);
            else if (key == "x1") item.x1 = parse_int(i);
            else if (key == "y1") item.y1 = parse_int(i);
            else if (key == "x2") item.x2 = parse_int(i);
            else if (key == "y2") item.y2 = parse_int(i);
            else if (key == "radius") item.radius = parse_int(i);
            else if (key == "step") item.step = parse_int(i);
            else if (key == "ttl_ms") ttl_ms = parse_int(i);
            else {
                if (i < s.size() && s[i] == '"') (void)parse_str(i);
                else {
                    while (i < s.size() && s[i] != ',' && s[i] != '}') ++i;
                }
            }
        }
        if (ttl_ms <= 0) ttl_ms = 10000;
        item.expire_tick = now + ULONGLONG(ttl_ms);
        if (!item.kind.empty()) items.push_back(std::move(item));
    }
    return items;
}

bool ensure_d2d_surface(OverlayState& ov) {
    if (!ov.d2d) {
        if (FAILED(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, ov.d2d.GetAddressOf()))) {
            return false;
        }
    }
    if (!ov.dwrite) {
        if (FAILED(DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED, __uuidof(IDWriteFactory),
                                       reinterpret_cast<IUnknown**>(ov.dwrite.GetAddressOf())))) {
            return false;
        }
        ov.dwrite->CreateTextFormat(L"Microsoft YaHei UI", nullptr, DWRITE_FONT_WEIGHT_SEMI_BOLD,
                                    DWRITE_FONT_STYLE_NORMAL, DWRITE_FONT_STRETCH_NORMAL,
                                    12.5f, L"zh-CN", ov.text_fmt.GetAddressOf());
        if (ov.text_fmt) {
            ov.text_fmt->SetWordWrapping(DWRITE_WORD_WRAPPING_NO_WRAP);
        }
        ov.dwrite->CreateTextFormat(L"Microsoft YaHei UI", nullptr, DWRITE_FONT_WEIGHT_BOLD,
                                    DWRITE_FONT_STYLE_NORMAL, DWRITE_FONT_STRETCH_NORMAL,
                                    11.0f, L"zh-CN", ov.step_fmt.GetAddressOf());
    }
    if (!ov.rt) {
        D2D1_RENDER_TARGET_PROPERTIES props = D2D1::RenderTargetProperties(
            D2D1_RENDER_TARGET_TYPE_DEFAULT,
            D2D1::PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM, D2D1_ALPHA_MODE_PREMULTIPLIED));
        if (FAILED(ov.d2d->CreateDCRenderTarget(&props, ov.rt.GetAddressOf()))) {
            return false;
        }
        ov.rt->SetAntialiasMode(D2D1_ANTIALIAS_MODE_PER_PRIMITIVE);
        ov.rt->SetTextAntialiasMode(D2D1_TEXT_ANTIALIAS_MODE_GRAYSCALE);
    }

    int w = GetSystemMetrics(SM_CXSCREEN);
    int h = GetSystemMetrics(SM_CYSCREEN);
    if (!ov.mem_dc || ov.width != w || ov.height != h) {
        if (ov.mem_dc) {
            SelectObject(ov.mem_dc, ov.old_bmp);
            DeleteObject(ov.dib);
            DeleteDC(ov.mem_dc);
        }
        ov.width = w;
        ov.height = h;
        HDC screen_dc = GetDC(nullptr);
        ov.mem_dc = CreateCompatibleDC(screen_dc);
        BITMAPINFO bmi{};
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth = w;
        bmi.bmiHeader.biHeight = -h;
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        bmi.bmiHeader.biCompression = BI_RGB;
        void* bits = nullptr;
        ov.dib = CreateDIBSection(ov.mem_dc, &bmi, DIB_RGB_COLORS, &bits, nullptr, 0);
        ov.old_bmp = SelectObject(ov.mem_dc, ov.dib);
        ReleaseDC(nullptr, screen_dc);
    }
    return ov.mem_dc && ov.dib && ov.rt;
}

void draw_callout_pill(
    OverlayState& ov,
    float anchor_x,
    float anchor_y,
    const std::string& label,
    const std::string& color_name,
    int step,
    std::vector<D2D1_RECT_F>& occupied) {
    if ((label.empty() && step <= 0) || !ov.text_fmt) return;
    std::wstring wlabel = utf8_to_wide(label);
    ComPtr<IDWriteTextLayout> layout;
    float text_w = 0.0f;
    if (!wlabel.empty()) {
        ov.dwrite->CreateTextLayout(wlabel.c_str(), UINT32(wlabel.size()),
                                    ov.text_fmt.Get(), 420.0f, 32.0f, layout.GetAddressOf());
        if (layout) {
            DWRITE_TEXT_METRICS m{};
            layout->GetMetrics(&m);
            text_w = m.widthIncludingTrailingWhitespace;
        }
    }
    const float pill_h = 24.0f;
    const float badge_w = (step > 0) ? 20.0f : 10.0f;
    const float pill_w = std::min(360.0f, badge_w + 10.0f + text_w + 12.0f);

    float px = std::clamp(anchor_x - pill_w * 0.5f, 8.0f, float(ov.width) - pill_w - 8.0f);
    float py = anchor_y - pill_h - 10.0f;
    if (py < 8.0f) py = anchor_y + 10.0f;

    auto overlaps = [&](const D2D1_RECT_F& r) {
        for (const auto& o : occupied) {
            if (r.left < o.right + 4 && r.right > o.left - 4 && r.top < o.bottom + 4 && r.bottom > o.top - 4) {
                return true;
            }
        }
        return false;
    };

    D2D1_RECT_F rc = D2D1::RectF(px, py, px + pill_w, py + pill_h);
    if (overlaps(rc)) {
        const float dy[] = { 28.0f, -28.0f, 56.0f, -56.0f };
        for (float d : dy) {
            D2D1_RECT_F alt = D2D1::RectF(px, std::clamp(py + d, 8.0f, float(ov.height) - pill_h - 8.0f),
                                          px + pill_w, 0.0f);
            alt.bottom = alt.top + pill_h;
            if (!overlaps(alt)) { rc = alt; break; }
        }
    }
    occupied.push_back(rc);

    ComPtr<ID2D1SolidColorBrush> bg, border, accent, fg;
    ov.rt->CreateSolidColorBrush(D2D1::ColorF(0.04f, 0.04f, 0.05f, 0.90f), bg.GetAddressOf());
    ov.rt->CreateSolidColorBrush(D2D1::ColorF(1.0f, 1.0f, 1.0f, 0.18f), border.GetAddressOf());
    ov.rt->CreateSolidColorBrush(geist_color(color_name, 0.95f), accent.GetAddressOf());
    ov.rt->CreateSolidColorBrush(D2D1::ColorF(0.98f, 0.98f, 0.98f, 0.98f), fg.GetAddressOf());

    D2D1_ROUNDED_RECT rr = D2D1::RoundedRect(rc, 12.0f, 12.0f);
    ov.rt->FillRoundedRectangle(rr, bg.Get());
    ov.rt->DrawRoundedRectangle(rr, border.Get(), 1.0f);

    float tx = rc.left + 10.0f;
    if (step > 0 && ov.step_fmt) {
        D2D1_ELLIPSE dot = D2D1::Ellipse(D2D1::Point2F(rc.left + 12.0f, rc.top + pill_h * 0.5f), 8.0f, 8.0f);
        ov.rt->FillEllipse(dot, accent.Get());
        ComPtr<ID2D1SolidColorBrush> dark;
        ov.rt->CreateSolidColorBrush(D2D1::ColorF(0.04f, 0.04f, 0.05f, 1.0f), dark.GetAddressOf());
        std::wstring snum = std::to_wstring(step);
        D2D1_RECT_F srect = D2D1::RectF(rc.left + 4.0f, rc.top + 3.0f, rc.left + 20.0f, rc.bottom - 2.0f);
        ov.step_fmt->SetTextAlignment(DWRITE_TEXT_ALIGNMENT_CENTER);
        ov.rt->DrawText(snum.c_str(), UINT32(snum.size()), ov.step_fmt.Get(), srect, dark.Get());
        tx = rc.left + 26.0f;
    } else {
        D2D1_ELLIPSE dot = D2D1::Ellipse(D2D1::Point2F(rc.left + 10.0f, rc.top + pill_h * 0.5f), 3.0f, 3.0f);
        ov.rt->FillEllipse(dot, accent.Get());
        tx = rc.left + 18.0f;
    }
    if (layout) {
        ov.rt->DrawTextLayout(D2D1::Point2F(tx, rc.top + 4.0f), layout.Get(), fg.Get());
    }
}

void render_overlay(OverlayState& ov) {
    if (!ov.hwnd || !ensure_d2d_surface(ov)) return;

    std::vector<AnnItem> anns;
    std::vector<Stroke> strokes;
    bool ink_mode = false;
    const ULONGLONG now = GetTickCount64();
    {
        std::lock_guard<std::mutex> lock(ov.mu);
        ov.anns.erase(std::remove_if(ov.anns.begin(), ov.anns.end(),
                                     [now](const AnnItem& a) { return a.expire_tick <= now; }),
                      ov.anns.end());
        anns = ov.anns;
        strokes = ov.strokes;
        ink_mode = ov.ink_mode;
    }

    RECT rc_bind{ 0, 0, ov.width, ov.height };
    ov.rt->BindDC(ov.mem_dc, &rc_bind);
    ov.rt->BeginDraw();
    ov.rt->Clear(D2D1::ColorF(0, 0, 0, 0));

    // Faint edge border when Alt+D ink drawing mode is active.
    if (ink_mode) {
        ComPtr<ID2D1SolidColorBrush> ink_border;
        ov.rt->CreateSolidColorBrush(D2D1::ColorF(1.0f, 1.0f, 1.0f, 0.35f), ink_border.GetAddressOf());
        ov.rt->DrawRectangle(D2D1::RectF(1.5f, 1.5f, float(ov.width) - 1.5f, float(ov.height) - 1.5f),
                             ink_border.Get(), 3.0f);
    }

    // Spotlights first so dim mask sits behind boxes/arrows.
    for (const auto& a : anns) {
        if (a.kind != "spotlight") continue;
        ComPtr<ID2D1RectangleGeometry> full;
        ComPtr<ID2D1RoundedRectangleGeometry> hole;
        ComPtr<ID2D1PathGeometry> mask;
        ov.d2d->CreateRectangleGeometry(D2D1::RectF(0, 0, float(ov.width), float(ov.height)), full.GetAddressOf());
        ov.d2d->CreateRoundedRectangleGeometry(
            D2D1::RoundedRect(D2D1::RectF(float(a.x1 - 4), float(a.y1 - 4), float(a.x2 + 4), float(a.y2 + 4)), 10.0f, 10.0f),
            hole.GetAddressOf());
        ov.d2d->CreatePathGeometry(mask.GetAddressOf());
        if (full && hole && mask) {
            ComPtr<ID2D1GeometrySink> sink;
            if (SUCCEEDED(mask->Open(sink.GetAddressOf()))) {
                full->CombineWithGeometry(hole.Get(), D2D1_COMBINE_MODE_EXCLUDE, nullptr, sink.Get());
                sink->Close();
                ComPtr<ID2D1SolidColorBrush> dim;
                ov.rt->CreateSolidColorBrush(D2D1::ColorF(0, 0, 0, 0.42f), dim.GetAddressOf());
                ov.rt->FillGeometry(mask.Get(), dim.Get());
            }
        }
    }

    std::vector<D2D1_RECT_F> occupied;
    for (const auto& a : anns) {
        ComPtr<ID2D1SolidColorBrush> glow, dark, stroke;
        ov.rt->CreateSolidColorBrush(geist_color(a.color, 0.24f), glow.GetAddressOf());
        ov.rt->CreateSolidColorBrush(D2D1::ColorF(0, 0, 0, 0.65f), dark.GetAddressOf());
        ov.rt->CreateSolidColorBrush(geist_color(a.color, 0.96f), stroke.GetAddressOf());

        if (a.kind == "box" || a.kind == "spotlight") {
            D2D1_RECT_F r = D2D1::RectF(float(a.x1 - 3), float(a.y1 - 2), float(a.x2 + 3), float(a.y2 + 2));
            D2D1_ROUNDED_RECT rr_out = D2D1::RoundedRect(D2D1::RectF(r.left - 3, r.top - 3, r.right + 3, r.bottom + 3), 11.0f, 11.0f);
            D2D1_ROUNDED_RECT rr_mid = D2D1::RoundedRect(r, 8.0f, 8.0f);
            ov.rt->DrawRoundedRectangle(rr_out, glow.Get(), 5.0f);
            ov.rt->DrawRoundedRectangle(rr_mid, dark.Get(), 4.0f);
            ov.rt->DrawRoundedRectangle(rr_mid, stroke.Get(), 2.0f);
            draw_callout_pill(ov, (r.left + r.right) * 0.5f, r.top, a.label, a.color, a.step, occupied);
        } else if (a.kind == "circle") {
            float rad = float(std::max(14, a.radius));
            D2D1_ELLIPSE el = D2D1::Ellipse(D2D1::Point2F(float(a.x1), float(a.y1)), rad, rad);
            ov.rt->DrawEllipse(D2D1::Ellipse(el.point, rad + 3, rad + 3), glow.Get(), 5.0f);
            ov.rt->DrawEllipse(el, dark.Get(), 4.0f);
            ov.rt->DrawEllipse(el, stroke.Get(), 2.0f);
            draw_callout_pill(ov, float(a.x1), float(a.y1) - rad, a.label, a.color, a.step, occupied);
        } else if (a.kind == "arrow") {
            D2D1_POINT_2F p1 = D2D1::Point2F(float(a.x1), float(a.y1));
            D2D1_POINT_2F p2 = D2D1::Point2F(float(a.x2), float(a.y2));
            float dx = p2.x - p1.x;
            float dy = p2.y - p1.y;
            float len = std::hypot(dx, dy);
            if (len > 8.0f) {
                float ux = dx / len, uy = dy / len;
                ov.rt->DrawLine(p1, p2, glow.Get(), 7.0f);
                ov.rt->DrawLine(p1, p2, dark.Get(), 4.5f);
                ov.rt->DrawLine(p1, p2, stroke.Get(), 2.2f);
                // Notched chevron arrowhead
                float head = 14.0f;
                float wing = 7.0f;
                D2D1_POINT_2F left = D2D1::Point2F(p2.x - ux * head - uy * wing, p2.y - uy * head + ux * wing);
                D2D1_POINT_2F right = D2D1::Point2F(p2.x - ux * head + uy * wing, p2.y - uy * head - ux * wing);
                ov.rt->DrawLine(p2, left, stroke.Get(), 2.4f);
                ov.rt->DrawLine(p2, right, stroke.Get(), 2.4f);
                ov.rt->FillEllipse(D2D1::Ellipse(p1, 3.5f, 3.5f), stroke.Get());
                draw_callout_pill(ov, p1.x, p1.y, a.label, a.color, a.step, occupied);
            }
        } else if (a.kind == "label") {
            draw_callout_pill(ov, float(a.x1), float(a.y1), a.label, a.color, a.step, occupied);
        }
    }

    // Freehand Alt+D ink strokes
    if (!strokes.empty()) {
        ComPtr<ID2D1SolidColorBrush> ink_brush, ink_glow;
        ov.rt->CreateSolidColorBrush(D2D1::ColorF(0xF4 / 255.0f, 0x3F / 255.0f, 0x5E / 255.0f, 0.28f), ink_glow.GetAddressOf());
        ov.rt->CreateSolidColorBrush(D2D1::ColorF(0xF4 / 255.0f, 0x3F / 255.0f, 0x5E / 255.0f, 0.96f), ink_brush.GetAddressOf());
        for (const auto& st : strokes) {
            if (st.pts.size() < 2) continue;
            for (size_t i = 1; i < st.pts.size(); ++i) {
                ov.rt->DrawLine(st.pts[i - 1], st.pts[i], ink_glow.Get(), 8.0f);
                ov.rt->DrawLine(st.pts[i - 1], st.pts[i], ink_brush.Get(), 3.0f);
            }
        }
    }

    ov.rt->EndDraw();

    POINT pt_src{ 0, 0 };
    POINT pt_dst{ 0, 0 };
    SIZE sz{ ov.width, ov.height };
    BLENDFUNCTION bf{};
    bf.BlendOp = AC_SRC_OVER;
    bf.SourceConstantAlpha = 255;
    bf.AlphaFormat = AC_SRC_ALPHA;
    HDC screen_dc = GetDC(nullptr);
    UpdateLayeredWindow(ov.hwnd, screen_dc, &pt_dst, &sz, ov.mem_dc, &pt_src, 0, &bf, ULW_ALPHA);
    ReleaseDC(nullptr, screen_dc);
}

void apply_click_through(HWND hwnd, bool ink_mode) {
    LONG_PTR ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
    if (ink_mode) {
        ex &= ~WS_EX_TRANSPARENT;
        ex &= ~WS_EX_NOACTIVATE;
    } else {
        ex |= WS_EX_TRANSPARENT;
        ex |= WS_EX_NOACTIVATE;
    }
    SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex);
    SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                 SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED);
}

LRESULT CALLBACK overlay_wndproc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
    case kMsgRefresh:
        render_overlay(g_ov);
        return 0;
    case kMsgInkMode: {
        bool enable = wp != 0;
        {
            std::lock_guard<std::mutex> lock(g_ov.mu);
            g_ov.ink_mode = enable;
            g_ov.drawing = false;
        }
        apply_click_through(hwnd, enable);
        SetCursor(LoadCursorW(nullptr, enable ? reinterpret_cast<LPCWSTR>(IDC_CROSS) : reinterpret_cast<LPCWSTR>(IDC_ARROW)));
        render_overlay(g_ov);
        return 0;
    }
    case kMsgClearInk: {
        {
            std::lock_guard<std::mutex> lock(g_ov.mu);
            g_ov.strokes.clear();
            g_ov.drawing = false;
        }
        render_overlay(g_ov);
        return 0;
    }
    case WM_TIMER:
        if (wp == kTimerId) {
            bool has_anns = false;
            {
                std::lock_guard<std::mutex> lock(g_ov.mu);
                has_anns = !g_ov.anns.empty();
            }
            if (has_anns) render_overlay(g_ov);
        }
        return 0;
    case WM_LBUTTONDOWN: {
        bool started = false;
        {
            std::lock_guard<std::mutex> lock(g_ov.mu);
            if (!g_ov.ink_mode) break;
            g_ov.drawing = true;
            Stroke st;
            st.pts.push_back(D2D1::Point2F(float(short(LOWORD(lp))), float(short(HIWORD(lp)))));
            g_ov.strokes.push_back(std::move(st));
            started = true;
        }
        if (started) SetCapture(hwnd);
        return 0;
    }
    case WM_MOUSEMOVE: {
        bool should_draw = false;
        {
            std::lock_guard<std::mutex> lock(g_ov.mu);
            if (g_ov.ink_mode && g_ov.drawing && !g_ov.strokes.empty()) {
                g_ov.strokes.back().pts.push_back(
                    D2D1::Point2F(float(short(LOWORD(lp))), float(short(HIWORD(lp)))));
                should_draw = true;
            }
        }
        if (should_draw) render_overlay(g_ov);
        return 0;
    }
    case WM_LBUTTONUP: {
        bool ended = false;
        {
            std::lock_guard<std::mutex> lock(g_ov.mu);
            if (g_ov.drawing) {
                g_ov.drawing = false;
                ended = true;
            }
        }
        if (ended) ReleaseCapture();
        return 0;
    }
    case WM_DESTROY:
        KillTimer(hwnd, kTimerId);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

} // namespace

// Called on the UI message thread by ui_host.cpp.
HWND dd_internal_create_overlay(HINSTANCE hinst) {
    WNDCLASSW wc{};
    wc.hInstance = hinst;
    wc.lpszClassName = L"DeskDiveD2DOverlay";
    wc.lpfnWndProc = overlay_wndproc;
    RegisterClassW(&wc);

    int w = GetSystemMetrics(SM_CXSCREEN);
    int h = GetSystemMetrics(SM_CYSCREEN);
    HWND hwnd = CreateWindowExW(
        WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE,
        wc.lpszClassName, L"DeskDive Overlay",
        WS_POPUP, 0, 0, w, h,
        nullptr, nullptr, hinst, nullptr);
    if (hwnd) {
        g_ov.hwnd = hwnd;
        ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        SetTimer(hwnd, kTimerId, 250, nullptr);
        render_overlay(g_ov);
    }
    return hwnd;
}

void dd_internal_destroy_overlay() {
    if (g_ov.hwnd) {
        DestroyWindow(g_ov.hwnd);
        g_ov.hwnd = nullptr;
    }
    g_ov.rt.Reset();
    g_ov.text_fmt.Reset();
    g_ov.step_fmt.Reset();
    g_ov.dwrite.Reset();
    g_ov.d2d.Reset();
    if (g_ov.mem_dc) {
        SelectObject(g_ov.mem_dc, g_ov.old_bmp);
        DeleteObject(g_ov.dib);
        DeleteDC(g_ov.mem_dc);
        g_ov.mem_dc = nullptr;
        g_ov.dib = nullptr;
    }
}

DD_API void dd_overlay_set_annotations_json(const char* json) {
    {
        std::lock_guard<std::mutex> lock(g_ov.mu);
        g_ov.anns = parse_annotations_json(json);
    }
    if (g_ov.hwnd) PostMessageW(g_ov.hwnd, kMsgRefresh, 0, 0);
}

DD_API void dd_overlay_clear_annotations(void) {
    {
        std::lock_guard<std::mutex> lock(g_ov.mu);
        g_ov.anns.clear();
    }
    if (g_ov.hwnd) PostMessageW(g_ov.hwnd, kMsgRefresh, 0, 0);
}

DD_API void dd_overlay_set_ink_mode(int enabled) {
    if (g_ov.hwnd) PostMessageW(g_ov.hwnd, kMsgInkMode, enabled ? 1 : 0, 0);
}

DD_API void dd_overlay_clear_ink(void) {
    if (g_ov.hwnd) PostMessageW(g_ov.hwnd, kMsgClearInk, 0, 0);
}

DD_API int dd_overlay_has_ink(void) {
    std::lock_guard<std::mutex> lock(g_ov.mu);
    return g_ov.strokes.empty() ? 0 : 1;
}
