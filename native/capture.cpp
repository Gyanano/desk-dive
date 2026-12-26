// Native Windows screen capture: DXGI Desktop Duplication + GDI BitBlt fallback,
// automatic HDR SDR-reference tone-map LUT calibration, WIC JPEG encoder, and
// ruler-annotated zoomed crop helper.
#define WIN32_LEAN_AND_MEAN
#include "desk_native.h"

#include <d3d11.h>
#include <dxgi1_2.h>
#include <wincodec.h>
#include <wrl/client.h>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <vector>

using Microsoft::WRL::ComPtr;

namespace {

std::array<uint8_t, 256> make_identity_lut() {
    std::array<uint8_t, 256> lut{};
    for (int i = 0; i < 256; ++i) lut[i] = uint8_t(i);
    return lut;
}

struct CaptureState {
    std::mutex mu;
    int default_max_edge = 1920;
    int default_quality = 88;
    int width = 0;
    int height = 0;

    bool com_init = false;
    ComPtr<IWICImagingFactory> wic;

    bool dxgi_ready = false;
    bool dxgi_failed = false;
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<IDXGIOutputDuplication> duplication;
    ComPtr<ID3D11Texture2D> staging;

    bool hdr_checked = false;
    bool hdr_active = false;
    std::array<uint8_t, 256> lut_b = make_identity_lut();
    std::array<uint8_t, 256> lut_g = make_identity_lut();
    std::array<uint8_t, 256> lut_r = make_identity_lut();

    std::vector<uint8_t> frame_bgra; // width * height * 4

    void refresh_dims() {
        width = GetSystemMetrics(SM_CXSCREEN);
        height = GetSystemMetrics(SM_CYSCREEN);
    }

    bool ensure_wic() {
        if (wic) return true;
        HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        if (SUCCEEDED(hr)) com_init = true;
        hr = CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER,
                              IID_PPV_ARGS(&wic));
        return SUCCEEDED(hr);
    }

    void reset_dxgi() {
        duplication.Reset();
        staging.Reset();
        context.Reset();
        device.Reset();
        dxgi_ready = false;
    }

    bool ensure_dxgi() {
        if (dxgi_ready) return true;
        if (dxgi_failed) return false;

        D3D_FEATURE_LEVEL levels[] = { D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0 };
        D3D_FEATURE_LEVEL out_level{};
        HRESULT hr = D3D11CreateDevice(
            nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0,
            levels, 2, D3D11_SDK_VERSION,
            &device, &out_level, &context);
        if (FAILED(hr)) {
            dxgi_failed = true;
            return false;
        }

        ComPtr<IDXGIDevice> dxgi_device;
        ComPtr<IDXGIAdapter> adapter;
        ComPtr<IDXGIOutput> output;
        ComPtr<IDXGIOutput1> output1;
        if (FAILED(device.As(&dxgi_device)) ||
            FAILED(dxgi_device->GetAdapter(&adapter)) ||
            FAILED(adapter->EnumOutputs(0, &output)) ||
            FAILED(output.As(&output1))) {
            reset_dxgi();
            dxgi_failed = true;
            return false;
        }

        DXGI_OUTPUT_DESC od{};
        output->GetDesc(&od);
        hr = output1->DuplicateOutput(device.Get(), &duplication);
        if (FAILED(hr)) {
            reset_dxgi();
            dxgi_failed = true;
            return false;
        }

        refresh_dims();
        D3D11_TEXTURE2D_DESC td{};
        td.Width = UINT(width);
        td.Height = UINT(height);
        td.MipLevels = 1;
        td.ArraySize = 1;
        td.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        td.SampleDesc.Count = 1;
        td.Usage = D3D11_USAGE_STAGING;
        td.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        if (FAILED(device->CreateTexture2D(&td, nullptr, &staging))) {
            reset_dxgi();
            dxgi_failed = true;
            return false;
        }
        dxgi_ready = true;
        return true;
    }

    bool grab_gdi(std::vector<uint8_t>& out_bgra, int& out_w, int& out_h) {
        refresh_dims();
        out_w = width;
        out_h = height;
        if (out_w <= 0 || out_h <= 0) return false;
        out_bgra.resize(size_t(out_w) * size_t(out_h) * 4);

        HDC screen_dc = GetDC(nullptr);
        if (!screen_dc) return false;
        HDC mem_dc = CreateCompatibleDC(screen_dc);
        if (!mem_dc) { ReleaseDC(nullptr, screen_dc); return false; }

        BITMAPINFO bmi{};
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth = out_w;
        bmi.bmiHeader.biHeight = -out_h; // top-down
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        bmi.bmiHeader.biCompression = BI_RGB;

        void* bits = nullptr;
        HBITMAP dib = CreateDIBSection(mem_dc, &bmi, DIB_RGB_COLORS, &bits, nullptr, 0);
        if (!dib || !bits) {
            if (dib) DeleteObject(dib);
            DeleteDC(mem_dc);
            ReleaseDC(nullptr, screen_dc);
            return false;
        }
        HGDIOBJ old_obj = SelectObject(mem_dc, dib);
        BOOL ok = BitBlt(mem_dc, 0, 0, out_w, out_h, screen_dc, 0, 0, SRCCOPY | CAPTUREBLT);
        if (ok) {
            std::memcpy(out_bgra.data(), bits, out_bgra.size());
            // Ensure opaque alpha
            for (size_t i = 3; i < out_bgra.size(); i += 4) out_bgra[i] = 255;
        }
        SelectObject(mem_dc, old_obj);
        DeleteObject(dib);
        DeleteDC(mem_dc);
        ReleaseDC(nullptr, screen_dc);
        return ok != FALSE;
    }

    bool grab_dxgi(std::vector<uint8_t>& out_bgra, int& out_w, int& out_h) {
        if (!ensure_dxgi()) return false;

        DXGI_OUTDUPL_FRAME_INFO info{};
        ComPtr<IDXGIResource> resource;
        HRESULT hr = duplication->AcquireNextFrame(120, &info, &resource);
        if (hr == DXGI_ERROR_WAIT_TIMEOUT) {
            return !frame_bgra.empty();
        }
        if (hr == DXGI_ERROR_ACCESS_LOST || hr == DXGI_ERROR_INVALID_CALL) {
            reset_dxgi();
            return false;
        }
        if (FAILED(hr) || !resource) return false;

        ComPtr<ID3D11Texture2D> tex;
        hr = resource.As(&tex);
        if (FAILED(hr)) {
            duplication->ReleaseFrame();
            return false;
        }

        D3D11_TEXTURE2D_DESC td{};
        tex->GetDesc(&td);
        if (td.Format != DXGI_FORMAT_B8G8R8A8_UNORM || int(td.Width) != width || int(td.Height) != height) {
            duplication->ReleaseFrame();
            return false;
        }

        context->CopyResource(staging.Get(), tex.Get());
        D3D11_MAPPED_SUBRESOURCE mapped{};
        hr = context->Map(staging.Get(), 0, D3D11_MAP_READ, 0, &mapped);
        if (FAILED(hr)) {
            duplication->ReleaseFrame();
            return false;
        }

        out_w = int(td.Width);
        out_h = int(td.Height);
        out_bgra.resize(size_t(out_w) * size_t(out_h) * 4);
        const uint8_t* src = static_cast<const uint8_t*>(mapped.pData);
        const size_t row_bytes = size_t(out_w) * 4;
        for (int y = 0; y < out_h; ++y) {
            std::memcpy(out_bgra.data() + size_t(y) * row_bytes, src + size_t(y) * mapped.RowPitch, row_bytes);
        }
        context->Unmap(staging.Get(), 0);
        duplication->ReleaseFrame();
        return true;
    }

    static void calibrate_channel_lut(
        const std::vector<uint8_t>& dx,
        const std::vector<uint8_t>& sdr,
        int w,
        int h,
        int channel_offset,
        std::array<uint8_t, 256>& out_lut) {
        std::array<uint64_t, 256> hist_dx{};
        std::array<uint64_t, 256> hist_sdr{};
        const int step_x = std::max(1, w / 160);
        const int step_y = std::max(1, h / 90);
        uint64_t total = 0;
        for (int y = 0; y < h; y += step_y) {
            for (int x = 0; x < w; x += step_x) {
                size_t idx = (size_t(y) * size_t(w) + size_t(x)) * 4 + size_t(channel_offset);
                hist_dx[dx[idx]]++;
                hist_sdr[sdr[idx]]++;
                total++;
            }
        }
        if (total == 0) { out_lut = make_identity_lut(); return; }

        auto quantile = [&](const std::array<uint64_t, 256>& hist, double q) -> double {
            double target = q * double(total - 1);
            uint64_t acc = 0;
            for (int v = 0; v < 256; ++v) {
                acc += hist[v];
                if (double(acc) > target) return double(v);
            }
            return 255.0;
        };

        constexpr int kKnots = 33;
        std::vector<double> xp;
        std::vector<double> fp;
        xp.reserve(kKnots + 2);
        fp.reserve(kKnots + 2);
        xp.push_back(0.0);
        fp.push_back(0.0);
        for (int i = 0; i < kKnots; ++i) {
            double q = double(i) / double(kKnots - 1);
            double xv = quantile(hist_dx, q);
            double fv = quantile(hist_sdr, q);
            if (!xp.empty() && std::abs(xv - xp.back()) < 1e-6) {
                fp.back() = 0.5 * (fp.back() + fv);
            } else {
                xp.push_back(xv);
                fp.push_back(fv);
            }
        }
        if (xp.back() < 255.0) {
            xp.push_back(255.0);
            fp.push_back(255.0);
        }

        uint8_t prev = 0;
        size_t seg = 0;
        for (int v = 0; v < 256; ++v) {
            double dv = double(v);
            while (seg + 1 < xp.size() && dv > xp[seg + 1]) ++seg;
            double out = 0.0;
            if (seg + 1 >= xp.size()) {
                out = fp.back();
            } else {
                double span = xp[seg + 1] - xp[seg];
                double t = (span > 1e-6) ? (dv - xp[seg]) / span : 0.0;
                out = fp[seg] + t * (fp[seg + 1] - fp[seg]);
            }
            int iv = std::clamp(int(std::lround(out)), 0, 255);
            if (iv < prev) iv = prev;
            prev = uint8_t(iv);
            out_lut[v] = prev;
        }
    }

    void maybe_calibrate_hdr(const std::vector<uint8_t>& dx_bgra, int w, int h) {
        if (hdr_checked) return;
        hdr_checked = true;
        std::vector<uint8_t> gdi_bgra;
        int gw = 0, gh = 0;
        if (!grab_gdi(gdi_bgra, gw, gh) || gw != w || gh != h) return;

        const int step_x = std::max(1, w / 160);
        const int step_y = std::max(1, h / 90);
        double dx_sum = 0.0, gdi_sum = 0.0;
        uint64_t n = 0;
        for (int y = 0; y < h; y += step_y) {
            for (int x = 0; x < w; x += step_x) {
                size_t i = (size_t(y) * size_t(w) + size_t(x)) * 4;
                dx_sum += 0.114 * dx_bgra[i] + 0.587 * dx_bgra[i + 1] + 0.299 * dx_bgra[i + 2];
                gdi_sum += 0.114 * gdi_bgra[i] + 0.587 * gdi_bgra[i + 1] + 0.299 * gdi_bgra[i + 2];
                ++n;
            }
        }
        if (n == 0 || (dx_sum / double(n) - gdi_sum / double(n)) < 18.0) {
            hdr_active = false;
            return;
        }
        calibrate_channel_lut(dx_bgra, gdi_bgra, w, h, 0, lut_b);
        calibrate_channel_lut(dx_bgra, gdi_bgra, w, h, 1, lut_g);
        calibrate_channel_lut(dx_bgra, gdi_bgra, w, h, 2, lut_r);
        hdr_active = true;
    }

    void apply_hdr_lut(std::vector<uint8_t>& bgra) const {
        if (!hdr_active) return;
        for (size_t i = 0; i + 3 < bgra.size(); i += 4) {
            bgra[i] = lut_b[bgra[i]];
            bgra[i + 1] = lut_g[bgra[i + 1]];
            bgra[i + 2] = lut_r[bgra[i + 2]];
        }
    }

    bool grab_frame_locked() {
        int w = 0, h = 0;
        std::vector<uint8_t> tmp;
        bool used_dxgi = grab_dxgi(tmp, w, h);
        if (used_dxgi && !tmp.empty()) {
            maybe_calibrate_hdr(tmp, w, h);
            apply_hdr_lut(tmp);
            frame_bgra.swap(tmp);
            width = w;
            height = h;
            return true;
        }
        if (used_dxgi && !frame_bgra.empty()) {
            return true; // Timeout reuse last frame
        }
        if (grab_gdi(tmp, w, h)) {
            frame_bgra.swap(tmp);
            width = w;
            height = h;
            return true;
        }
        return false;
    }

    bool encode_jpeg_wic(
        const uint8_t* bgra,
        int src_w,
        int src_h,
        int dst_w,
        int dst_h,
        int quality,
        uint8_t** out_buf,
        int* out_len) {
        if (!ensure_wic() || !bgra || src_w <= 0 || src_h <= 0 || !out_buf || !out_len) return false;
        *out_buf = nullptr;
        *out_len = 0;

        ComPtr<IWICBitmap> bmp;
        HRESULT hr = wic->CreateBitmapFromMemory(
            UINT(src_w), UINT(src_h), GUID_WICPixelFormat32bppBGRA,
            UINT(src_w * 4), UINT(src_w * src_h * 4),
            const_cast<BYTE*>(bgra), &bmp);
        if (FAILED(hr)) return false;

        ComPtr<IWICBitmapSource> source = bmp;
        if (dst_w != src_w || dst_h != src_h) {
            ComPtr<IWICBitmapScaler> scaler;
            if (SUCCEEDED(wic->CreateBitmapScaler(&scaler)) &&
                SUCCEEDED(scaler->Initialize(bmp.Get(), UINT(dst_w), UINT(dst_h), WICBitmapInterpolationModeFant))) {
                source = scaler;
            }
        }

        ComPtr<IStream> stream;
        if (FAILED(CreateStreamOnHGlobal(nullptr, TRUE, &stream))) return false;

        ComPtr<IWICBitmapEncoder> encoder;
        if (FAILED(wic->CreateEncoder(GUID_ContainerFormatJpeg, nullptr, &encoder))) return false;
        if (FAILED(encoder->Initialize(stream.Get(), WICBitmapEncoderNoCache))) return false;

        ComPtr<IWICBitmapFrameEncode> frame;
        ComPtr<IPropertyBag2> props;
        if (FAILED(encoder->CreateNewFrame(&frame, &props))) return false;
        if (props) {
            PROPBAG2 opt{};
            opt.pstrName = const_cast<LPOLESTR>(L"ImageQuality");
            VARIANT var{};
            var.vt = VT_R4;
            var.fltVal = std::clamp(float(quality) / 100.0f, 0.05f, 1.0f);
            props->Write(1, &opt, &var);
        }
        if (FAILED(frame->Initialize(props.Get()))) return false;
        if (FAILED(frame->SetSize(UINT(dst_w), UINT(dst_h)))) return false;

        WICPixelFormatGUID fmt = GUID_WICPixelFormat24bppBGR;
        frame->SetPixelFormat(&fmt);

        if (FAILED(frame->WriteSource(source.Get(), nullptr))) return false;
        if (FAILED(frame->Commit())) return false;
        if (FAILED(encoder->Commit())) return false;

        STATSTG stg{};
        if (FAILED(stream->Stat(&stg, STATFLAG_NONAME))) return false;
        const ULONG size = ULONG(stg.cbSize.QuadPart);
        if (size == 0) return false;

        LARGE_INTEGER zero{};
        stream->Seek(zero, STREAM_SEEK_SET, nullptr);
        uint8_t* buf = new (std::nothrow) uint8_t[size];
        if (!buf) return false;
        ULONG read_bytes = 0;
        hr = stream->Read(buf, size, &read_bytes);
        if (FAILED(hr) || read_bytes != size) {
            delete[] buf;
            return false;
        }
        *out_buf = buf;
        *out_len = int(size);
        return true;
    }

    ~CaptureState() {
        reset_dxgi();
        wic.Reset();
        if (com_init) CoUninitialize();
    }
};

void draw_ruler_canvas(
    const std::vector<uint8_t>& full_bgra,
    int full_w,
    int /*full_h*/,
    int rx1,
    int ry1,
    int rx2,
    int ry2,
    std::vector<uint8_t>& out_canvas,
    int& out_cw,
    int& out_ch) {
    constexpr int kTopStrip = 26;
    constexpr int kLeftStrip = 48;
    const int rw = rx2 - rx1;
    const int rh = ry2 - ry1;
    out_cw = kLeftStrip + rw;
    out_ch = kTopStrip + rh;
    out_canvas.assign(size_t(out_cw) * size_t(out_ch) * 4, 24);

    // Paint ruler strip backgrounds dark obsidian
    for (int y = 0; y < out_ch; ++y) {
        for (int x = 0; x < out_cw; ++x) {
            size_t idx = (size_t(y) * size_t(out_cw) + size_t(x)) * 4;
            out_canvas[idx + 0] = 16;
            out_canvas[idx + 1] = 16;
            out_canvas[idx + 2] = 16;
            out_canvas[idx + 3] = 255;
        }
    }

    // Copy ROI pixels into bottom-right quadrant
    for (int y = 0; y < rh; ++y) {
        const uint8_t* src = full_bgra.data() + (size_t(ry1 + y) * size_t(full_w) + size_t(rx1)) * 4;
        uint8_t* dst = out_canvas.data() + (size_t(kTopStrip + y) * size_t(out_cw) + size_t(kLeftStrip)) * 4;
        std::memcpy(dst, src, size_t(rw) * 4);
    }

    // Draw crisp X/Y ticks and numeric labels using GDI on a DIB section
    HDC mem_dc = CreateCompatibleDC(nullptr);
    if (!mem_dc) return;
    BITMAPINFO bmi{};
    bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bmi.bmiHeader.biWidth = out_cw;
    bmi.bmiHeader.biHeight = -out_ch;
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 32;
    bmi.bmiHeader.biCompression = BI_RGB;
    void* bits = nullptr;
    HBITMAP dib = CreateDIBSection(mem_dc, &bmi, DIB_RGB_COLORS, &bits, nullptr, 0);
    if (!dib || !bits) {
        if (dib) DeleteObject(dib);
        DeleteDC(mem_dc);
        return;
    }
    std::memcpy(bits, out_canvas.data(), out_canvas.size());
    HGDIOBJ old_bmp = SelectObject(mem_dc, dib);

    HFONT font = CreateFontW(-11, 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE,
                             DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                             CLEARTYPE_QUALITY, DEFAULT_PITCH, L"Consolas");
    HGDIOBJ old_font = SelectObject(mem_dc, font);
    SetBkMode(mem_dc, TRANSPARENT);
    SetTextColor(mem_dc, RGB(212, 212, 212));

    HPEN tick_pen = CreatePen(PS_SOLID, 1, RGB(140, 140, 140));
    HGDIOBJ old_pen = SelectObject(mem_dc, tick_pen);

    const int step = (std::max(rw, rh) <= 500) ? 50 : 100;
    const int x_start = ((rx1 + step - 1) / step) * step;
    for (int gx = x_start; gx < rx2; gx += step) {
        int lx = kLeftStrip + (gx - rx1);
        MoveToEx(mem_dc, lx, kTopStrip - 6, nullptr);
        LineTo(mem_dc, lx, kTopStrip);
        wchar_t label[16]{};
        wsprintfW(label, L"%d", gx);
        RECT rc{ lx + 2, 4, lx + 46, kTopStrip - 2 };
        DrawTextW(mem_dc, label, -1, &rc, DT_LEFT | DT_SINGLELINE | DT_TOP);
    }

    const int y_start = ((ry1 + step - 1) / step) * step;
    for (int gy = y_start; gy < ry2; gy += step) {
        int ly = kTopStrip + (gy - ry1);
        MoveToEx(mem_dc, kLeftStrip - 6, ly, nullptr);
        LineTo(mem_dc, kLeftStrip, ly);
        wchar_t label[16]{};
        wsprintfW(label, L"%d", gy);
        RECT rc{ 2, ly - 6, kLeftStrip - 8, ly + 10 };
        DrawTextW(mem_dc, label, -1, &rc, DT_RIGHT | DT_SINGLELINE | DT_VCENTER);
    }

    SelectObject(mem_dc, old_pen);
    DeleteObject(tick_pen);
    SelectObject(mem_dc, old_font);
    DeleteObject(font);
    GdiFlush();
    std::memcpy(out_canvas.data(), bits, out_canvas.size());
    SelectObject(mem_dc, old_bmp);
    DeleteObject(dib);
    DeleteDC(mem_dc);
}

} // namespace

DD_API void* dd_capture_create(int max_edge, int jpeg_quality) {
    auto* st = new (std::nothrow) CaptureState();
    if (!st) return nullptr;
    st->default_max_edge = std::clamp(max_edge, 320, 4096);
    st->default_quality = std::clamp(jpeg_quality, 10, 100);
    st->refresh_dims();
    return st;
}

DD_API void dd_capture_destroy(void* handle) {
    delete static_cast<CaptureState*>(handle);
}

DD_API int dd_capture_dimensions(void* handle, int* width, int* height) {
    if (!handle || !width || !height) return -1;
    auto* st = static_cast<CaptureState*>(handle);
    std::lock_guard<std::mutex> lock(st->mu);
    st->refresh_dims();
    *width = st->width;
    *height = st->height;
    return 0;
}

DD_API int dd_capture_grab_jpeg(
    void* handle,
    int max_edge,
    int quality,
    uint8_t** out_buf,
    int* out_len,
    int* out_w,
    int* out_h,
    int* out_hdr_active) {
    if (!handle || !out_buf || !out_len) return -1;
    auto* st = static_cast<CaptureState*>(handle);
    std::lock_guard<std::mutex> lock(st->mu);
    if (!st->grab_frame_locked()) return -2;

    const int edge = (max_edge > 0) ? max_edge : st->default_max_edge;
    const int q = (quality > 0) ? quality : st->default_quality;
    int dst_w = st->width;
    int dst_h = st->height;
    int max_dim = std::max(dst_w, dst_h);
    if (edge > 0 && max_dim > edge) {
        double scale = double(edge) / double(max_dim);
        dst_w = std::max(1, int(std::lround(dst_w * scale)));
        dst_h = std::max(1, int(std::lround(dst_h * scale)));
    }

    if (!st->encode_jpeg_wic(st->frame_bgra.data(), st->width, st->height, dst_w, dst_h, q, out_buf, out_len)) {
        return -3;
    }
    if (out_w) *out_w = dst_w;
    if (out_h) *out_h = dst_h;
    if (out_hdr_active) *out_hdr_active = st->hdr_active ? 1 : 0;
    return 0;
}

DD_API int dd_capture_grab_crop_jpeg(
    void* handle,
    int x1,
    int y1,
    int x2,
    int y2,
    int pad_px,
    int draw_ruler,
    int quality,
    uint8_t** out_buf,
    int* out_len) {
    if (!handle || !out_buf || !out_len) return -1;
    auto* st = static_cast<CaptureState*>(handle);
    std::lock_guard<std::mutex> lock(st->mu);
    if (!st->grab_frame_locked()) return -2;

    const int w = st->width;
    const int h = st->height;
    if (x1 > x2) std::swap(x1, x2);
    if (y1 > y2) std::swap(y1, y2);
    const int pad = std::max(0, pad_px);
    const int rx1 = std::clamp(x1 - pad, 0, std::max(0, w - 1));
    const int ry1 = std::clamp(y1 - pad, 0, std::max(0, h - 1));
    const int rx2 = std::clamp(x2 + pad, rx1 + 1, w);
    const int ry2 = std::clamp(y2 + pad, ry1 + 1, h);
    const int q = (quality > 0) ? quality : st->default_quality;

    if (draw_ruler) {
        std::vector<uint8_t> canvas;
        int cw = 0, ch = 0;
        draw_ruler_canvas(st->frame_bgra, w, h, rx1, ry1, rx2, ry2, canvas, cw, ch);
        return st->encode_jpeg_wic(canvas.data(), cw, ch, cw, ch, q, out_buf, out_len) ? 0 : -3;
    }

    const int rw = rx2 - rx1;
    const int rh = ry2 - ry1;
    std::vector<uint8_t> crop(size_t(rw) * size_t(rh) * 4);
    for (int y = 0; y < rh; ++y) {
        const uint8_t* src = st->frame_bgra.data() + (size_t(ry1 + y) * size_t(w) + size_t(rx1)) * 4;
        std::memcpy(crop.data() + size_t(y) * size_t(rw) * 4, src, size_t(rw) * 4);
    }
    return st->encode_jpeg_wic(crop.data(), rw, rh, rw, rh, q, out_buf, out_len) ? 0 : -3;
}

bool dd_capture_grab_roi_bgra(
    void* handle,
    int req_x1,
    int req_y1,
    int req_x2,
    int req_y2,
    int* out_x1,
    int* out_y1,
    int* out_w,
    int* out_h,
    uint8_t** out_bgra) {
    if (!handle || !out_x1 || !out_y1 || !out_w || !out_h || !out_bgra) return false;
    auto* st = static_cast<CaptureState*>(handle);
    std::lock_guard<std::mutex> lock(st->mu);
    if (!st->grab_frame_locked()) return false;

    const int w = st->width;
    const int h = st->height;
    int x1 = req_x1, y1 = req_y1, x2 = req_x2, y2 = req_y2;
    if (x2 <= x1 || y2 <= y1) {
        x1 = 0; y1 = 0; x2 = w; y2 = h;
    }
    x1 = std::clamp(x1, 0, std::max(0, w - 1));
    y1 = std::clamp(y1, 0, std::max(0, h - 1));
    x2 = std::clamp(x2, x1 + 1, w);
    y2 = std::clamp(y2, y1 + 1, h);

    const int rw = x2 - x1;
    const int rh = y2 - y1;
    uint8_t* buf = new (std::nothrow) uint8_t[size_t(rw) * size_t(rh) * 4];
    if (!buf) return false;
    for (int y = 0; y < rh; ++y) {
        const uint8_t* src = st->frame_bgra.data() + (size_t(y1 + y) * size_t(w) + size_t(x1)) * 4;
        std::memcpy(buf + size_t(y) * size_t(rw) * 4, src, size_t(rw) * 4);
    }
    *out_x1 = x1;
    *out_y1 = y1;
    *out_w = rw;
    *out_h = rh;
    *out_bgra = buf;
    return true;
}
