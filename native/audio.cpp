// Native Windows WASAPI shared-mode default microphone capture outputting 16 kHz mono PCM16.
#define WIN32_LEAN_AND_MEAN
#include "desk_native.h"

#include <audioclient.h>
#include <mmdeviceapi.h>
#include <wrl/client.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <mutex>
#include <thread>
#include <vector>

using Microsoft::WRL::ComPtr;

namespace {
constexpr uint32_t kSampleRate = 16000;
constexpr size_t kRingCapacity = kSampleRate * 10; // 10s ring buffer

struct AudioState {
    std::atomic<bool> running{false};
    std::atomic<float> level{0.0f};
    std::thread worker;

    std::mutex mu;
    std::vector<int16_t> ring;
    size_t read_pos = 0;
    size_t write_pos = 0;
    size_t count = 0;

    AudioState() : ring(kRingCapacity, 0) {}

    void push(const int16_t* samples, size_t n) {
        if (n == 0) return;
        double sum_sq = 0.0;
        for (size_t i = 0; i < n; ++i) {
            double v = double(samples[i]) / 32768.0;
            sum_sq += v * v;
        }
        float rms = float(std::sqrt(sum_sq / double(n)));
        float norm = std::min(1.0f, rms * 5.0f);
        level.store(norm, std::memory_order_relaxed);

        std::lock_guard<std::mutex> lock(mu);
        for (size_t i = 0; i < n; ++i) {
            ring[write_pos] = samples[i];
            write_pos = (write_pos + 1) % kRingCapacity;
            if (count == kRingCapacity) {
                read_pos = (read_pos + 1) % kRingCapacity;
            } else {
                ++count;
            }
        }
    }

    int pop(int16_t* dst, int max_samples) {
        if (!dst || max_samples <= 0) return 0;
        std::lock_guard<std::mutex> lock(mu);
        int take = int(std::min<size_t>(size_t(max_samples), count));
        for (int i = 0; i < take; ++i) {
            dst[i] = ring[read_pos];
            read_pos = (read_pos + 1) % kRingCapacity;
        }
        count -= size_t(take);
        return take;
    }

    void clear() {
        std::lock_guard<std::mutex> lock(mu);
        read_pos = write_pos = count = 0;
        level.store(0.0f, std::memory_order_relaxed);
    }
};

void capture_loop(AudioState* st, HANDLE ready_evt, std::atomic<int>* init_result) {
    HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    const bool com_init = SUCCEEDED(hr);

    ComPtr<IMMDeviceEnumerator> enumerator;
    ComPtr<IMMDevice> device;
    ComPtr<IAudioClient> client;
    ComPtr<IAudioCaptureClient> capture;
    HANDLE sample_evt = nullptr;

    auto fail = [&](HRESULT code) {
        init_result->store(FAILED(code) ? int(code) : -1);
        SetEvent(ready_evt);
        if (sample_evt) CloseHandle(sample_evt);
        if (com_init) CoUninitialize();
    };

    hr = CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                          IID_PPV_ARGS(&enumerator));
    if (FAILED(hr)) { fail(hr); return; }

    hr = enumerator->GetDefaultAudioEndpoint(eCapture, eConsole, &device);
    if (FAILED(hr)) { fail(hr); return; }

    hr = device->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr,
                          reinterpret_cast<void**>(client.GetAddressOf()));
    if (FAILED(hr)) { fail(hr); return; }

    WAVEFORMATEX wf{};
    wf.wFormatTag = WAVE_FORMAT_PCM;
    wf.nChannels = 1;
    wf.nSamplesPerSec = kSampleRate;
    wf.wBitsPerSample = 16;
    wf.nBlockAlign = (wf.nChannels * wf.wBitsPerSample) / 8;
    wf.nAvgBytesPerSec = wf.nSamplesPerSec * wf.nBlockAlign;

    constexpr REFERENCE_TIME hns_buf = 10000000; // 1 second ring in WASAPI
    constexpr DWORD flags =
        AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM |
        AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY |
        AUDCLNT_STREAMFLAGS_EVENTCALLBACK;

    hr = client->Initialize(AUDCLNT_SHAREMODE_SHARED, flags, hns_buf, 0, &wf, nullptr);
    if (FAILED(hr)) { fail(hr); return; }

    sample_evt = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    if (!sample_evt) { fail(HRESULT_FROM_WIN32(GetLastError())); return; }

    hr = client->SetEventHandle(sample_evt);
    if (FAILED(hr)) { fail(hr); return; }

    hr = client->GetService(IID_PPV_ARGS(&capture));
    if (FAILED(hr)) { fail(hr); return; }

    hr = client->Start();
    if (FAILED(hr)) { fail(hr); return; }

    init_result->store(0);
    SetEvent(ready_evt);

    std::vector<int16_t> silence;
    while (st->running.load(std::memory_order_acquire)) {
        DWORD wait = WaitForSingleObject(sample_evt, 50);
        if (!st->running.load(std::memory_order_acquire)) break;
        if (wait != WAIT_OBJECT_0 && wait != WAIT_TIMEOUT) break;

        UINT32 packet_frames = 0;
        while (SUCCEEDED(capture->GetNextPacketSize(&packet_frames)) && packet_frames > 0) {
            BYTE* data = nullptr;
            UINT32 frames = 0;
            DWORD buf_flags = 0;
            hr = capture->GetBuffer(&data, &frames, &buf_flags, nullptr, nullptr);
            if (FAILED(hr)) break;
            if (frames > 0) {
                if ((buf_flags & AUDCLNT_BUFFERFLAGS_SILENT) || !data) {
                    if (silence.size() < frames) silence.assign(frames, 0);
                    st->push(silence.data(), frames);
                } else {
                    st->push(reinterpret_cast<const int16_t*>(data), frames);
                }
            }
            capture->ReleaseBuffer(frames);
        }
    }

    client->Stop();
    CloseHandle(sample_evt);
    if (com_init) CoUninitialize();
}
} // namespace

DD_API void* dd_audio_create(void) {
    return new (std::nothrow) AudioState();
}

DD_API int dd_audio_start(void* handle) {
    if (!handle) return -1;
    auto* st = static_cast<AudioState*>(handle);
    if (st->running.load()) return 0;
    st->clear();
    HANDLE ready_evt = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    if (!ready_evt) return -2;
    std::atomic<int> init_result{-1};
    st->running.store(true, std::memory_order_release);
    st->worker = std::thread(capture_loop, st, ready_evt, &init_result);
    WaitForSingleObject(ready_evt, 5000);
    CloseHandle(ready_evt);
    int res = init_result.load();
    if (res != 0) {
        st->running.store(false, std::memory_order_release);
        if (st->worker.joinable()) st->worker.join();
    }
    return res;
}

DD_API int dd_audio_read_pcm16(void* handle, int16_t* dst, int max_samples) {
    if (!handle) return 0;
    return static_cast<AudioState*>(handle)->pop(dst, max_samples);
}

DD_API float dd_audio_level(void* handle) {
    if (!handle) return 0.0f;
    return static_cast<AudioState*>(handle)->level.load(std::memory_order_relaxed);
}

DD_API void dd_audio_stop(void* handle) {
    if (!handle) return;
    auto* st = static_cast<AudioState*>(handle);
    st->running.store(false, std::memory_order_release);
    if (st->worker.joinable()) st->worker.join();
    st->level.store(0.0f, std::memory_order_relaxed);
}

DD_API void dd_audio_destroy(void* handle) {
    if (!handle) return;
    dd_audio_stop(handle);
    delete static_cast<AudioState*>(handle);
}
