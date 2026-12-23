// DXCam owns AcquireNextFrame/ReleaseFrame. Retain independent, CPU-readable
// D3D11 staging textures instead of copying every frame into another array.
#define WIN32_LEAN_AND_MEAN
#include <d3d11.h>
#include <wrl/client.h>
#include <new>

using Microsoft::WRL::ComPtr;

struct Surface {
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<ID3D11Texture2D> texture;
    bool mapped = false;

    void unmap() {
        if (mapped) context->Unmap(texture.Get(), 0);
        mapped = false;
    }
    ~Surface() { unmap(); }
};

extern "C" __declspec(dllexport) HRESULT map_frame(
    Surface** slot, ID3D11Texture2D* source, UINT width, UINT height,
    void** data, UINT* pitch) {
    if (!source || !slot || !data || !pitch) return E_POINTER;
    D3D11_TEXTURE2D_DESC desc{};
    source->GetDesc(&desc);
    if (desc.Width != width || desc.Height != height ||
        desc.Format != DXGI_FORMAT_B8G8R8A8_UNORM) return E_INVALIDARG;
    if (!*slot) {
        *slot = new (std::nothrow) Surface();
        if (!*slot) return E_OUTOFMEMORY;
    }
    Surface& dst = **slot;
    dst.unmap();
    ComPtr<ID3D11Device> device;
    source->GetDevice(&device);
    if (dst.texture) {
        D3D11_TEXTURE2D_DESC old{};
        dst.texture->GetDesc(&old);
        ComPtr<ID3D11Device> previous;
        dst.texture->GetDevice(&previous);
        if (device.Get() != previous.Get() || old.Width != width || old.Height != height)
            dst.texture.Reset();
    }
    if (!dst.texture) {
        desc.Usage = D3D11_USAGE_STAGING;
        desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        desc.BindFlags = desc.MiscFlags = 0;
        device->GetImmediateContext(dst.context.ReleaseAndGetAddressOf());
        HRESULT hr = device->CreateTexture2D(&desc, nullptr, &dst.texture);
        if (FAILED(hr)) return hr;
    }
    dst.context->CopyResource(dst.texture.Get(), source);
    D3D11_MAPPED_SUBRESOURCE mapped{};
    HRESULT hr = dst.context->Map(dst.texture.Get(), 0, D3D11_MAP_READ, 0, &mapped);
    if (FAILED(hr)) return hr;
    dst.mapped = true;
    *pitch = mapped.RowPitch;
    *data = mapped.pData;
    return S_OK;
}

extern "C" __declspec(dllexport) void free_frame(Surface* slot) {
    delete slot;
}
