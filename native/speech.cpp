// Thin C++ wrapper over sherpa-onnx C API (SenseVoiceSmall INT8 ASR + Silero VAD).
#define WIN32_LEAN_AND_MEAN
#include "desk_native.h"

#include "sherpa-onnx/c-api/c-api.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

namespace {

std::string clean_sensevoice_text(const char* raw) {
    if (!raw) return {};
    std::string out;
    out.reserve(std::strlen(raw));
    bool in_tag = false;
    for (const char* p = raw; *p; ++p) {
        if (*p == '<' && p[1] == '|') {
            in_tag = true;
            ++p;
            continue;
        }
        if (in_tag) {
            if (*p == '|' && p[1] == '>') {
                in_tag = false;
                ++p;
            }
            continue;
        }
        out.push_back(*p);
    }
    // Collapse whitespace and trim
    std::string norm;
    norm.reserve(out.size());
    bool prev_ws = true;
    for (unsigned char c : out) {
        if (std::isspace(c)) {
            if (!prev_ws) norm.push_back(' ');
            prev_ws = true;
        } else {
            norm.push_back(char(c));
            prev_ws = false;
        }
    }
    if (!norm.empty() && norm.back() == ' ') norm.pop_back();
    return norm;
}

char* dup_utf8(const std::string& s) {
    char* out = new (std::nothrow) char[s.size() + 1];
    if (!out) return nullptr;
    std::memcpy(out, s.data(), s.size());
    out[s.size()] = '\0';
    return out;
}

struct AsrState {
    std::mutex mu;
    const SherpaOnnxOfflineRecognizer* recognizer = nullptr;
};

struct VadState {
    std::mutex mu;
    const SherpaOnnxVoiceActivityDetector* vad = nullptr;
};

} // namespace

DD_API void* dd_asr_create(const char* model_path, const char* tokens_path, const char* language, int num_threads) {
    if (!model_path || !tokens_path) return nullptr;

    SherpaOnnxOfflineRecognizerConfig cfg{};
    cfg.feat_config.sample_rate = 16000;
    cfg.feat_config.feature_dim = 80;
    cfg.model_config.sense_voice.model = model_path;
    cfg.model_config.sense_voice.language = (language && language[0]) ? language : "auto";
    cfg.model_config.sense_voice.use_itn = 1;
    cfg.model_config.tokens = tokens_path;
    cfg.model_config.num_threads = std::max(1, num_threads);
    cfg.model_config.provider = "cpu";
    cfg.model_config.debug = 0;
    cfg.decoding_method = "greedy_search";

    const SherpaOnnxOfflineRecognizer* rec = SherpaOnnxCreateOfflineRecognizer(&cfg);
    if (!rec) return nullptr;
    auto* st = new (std::nothrow) AsrState();
    if (!st) {
        SherpaOnnxDestroyOfflineRecognizer(rec);
        return nullptr;
    }
    st->recognizer = rec;
    return st;
}

DD_API char* dd_asr_transcribe_pcm16(void* handle, const int16_t* samples, int num_samples, int sample_rate) {
    if (!handle || !samples || num_samples <= 0) return dup_utf8("");
    auto* st = static_cast<AsrState*>(handle);
    std::lock_guard<std::mutex> lock(st->mu);
    if (!st->recognizer) return dup_utf8("");

    const size_t count = static_cast<size_t>(num_samples);
    std::vector<float> f32(count, 0.0f);
    for (size_t i = 0; i < count; ++i) {
        f32[i] = float(samples[i]) / 32768.0f;
    }

    const SherpaOnnxOfflineStream* stream = SherpaOnnxCreateOfflineStream(st->recognizer);
    if (!stream) return dup_utf8("");
    SherpaOnnxAcceptWaveformOffline(stream, sample_rate > 0 ? sample_rate : 16000, f32.data(), num_samples);
    SherpaOnnxDecodeOfflineStream(st->recognizer, stream);
    const SherpaOnnxOfflineRecognizerResult* res = SherpaOnnxGetOfflineStreamResult(stream);

    std::string text;
    if (res && res->text) {
        text = clean_sensevoice_text(res->text);
    }
    if (res) SherpaOnnxDestroyOfflineRecognizerResult(res);
    SherpaOnnxDestroyOfflineStream(stream);
    return dup_utf8(text);
}

DD_API void dd_asr_destroy(void* handle) {
    if (!handle) return;
    auto* st = static_cast<AsrState*>(handle);
    {
        std::lock_guard<std::mutex> lock(st->mu);
        if (st->recognizer) {
            SherpaOnnxDestroyOfflineRecognizer(st->recognizer);
            st->recognizer = nullptr;
        }
    }
    delete st;
}

DD_API void* dd_vad_create(
    const char* model_path,
    float threshold,
    float min_silence_s,
    float min_speech_s,
    float max_speech_s) {
    if (!model_path) return nullptr;

    SherpaOnnxVadModelConfig cfg{};
    cfg.silero_vad.model = model_path;
    cfg.silero_vad.threshold = (threshold > 0.0f && threshold < 1.0f) ? threshold : 0.5f;
    cfg.silero_vad.min_silence_duration = (min_silence_s > 0.0f) ? min_silence_s : 0.65f;
    cfg.silero_vad.min_speech_duration = (min_speech_s > 0.0f) ? min_speech_s : 0.25f;
    cfg.silero_vad.max_speech_duration = (max_speech_s > 0.0f) ? max_speech_s : 25.0f;
    cfg.silero_vad.window_size = 512;
    cfg.sample_rate = 16000;
    cfg.num_threads = 1;
    cfg.provider = "cpu";
    cfg.debug = 0;

    const SherpaOnnxVoiceActivityDetector* vad = SherpaOnnxCreateVoiceActivityDetector(&cfg, 30.0f);
    if (!vad) return nullptr;
    auto* st = new (std::nothrow) VadState();
    if (!st) {
        SherpaOnnxDestroyVoiceActivityDetector(vad);
        return nullptr;
    }
    st->vad = vad;
    return st;
}

DD_API int dd_vad_accept_pcm16(void* handle, const int16_t* samples, int num_samples) {
    if (!handle) return 0;
    auto* st = static_cast<VadState*>(handle);
    std::lock_guard<std::mutex> lock(st->mu);
    if (!st->vad) return 0;
    if (samples && num_samples > 0) {
        const size_t count = static_cast<size_t>(num_samples);
        std::vector<float> f32(count, 0.0f);
        for (size_t i = 0; i < count; ++i) {
            f32[i] = float(samples[i]) / 32768.0f;
        }
        SherpaOnnxVoiceActivityDetectorAcceptWaveform(st->vad, f32.data(), num_samples);
    }
    return SherpaOnnxVoiceActivityDetectorDetected(st->vad) ? 1 : 0;
}

DD_API int dd_vad_pop_segment_pcm16(void* handle, int16_t** out_samples, int* out_len) {
    if (!handle || !out_samples || !out_len) return 0;
    *out_samples = nullptr;
    *out_len = 0;
    auto* st = static_cast<VadState*>(handle);
    std::lock_guard<std::mutex> lock(st->mu);
    if (!st->vad || SherpaOnnxVoiceActivityDetectorEmpty(st->vad)) return 0;

    const SherpaOnnxSpeechSegment* seg = SherpaOnnxVoiceActivityDetectorFront(st->vad);
    if (!seg || !seg->samples || seg->n <= 0) {
        if (seg) SherpaOnnxDestroySpeechSegment(seg);
        SherpaOnnxVoiceActivityDetectorPop(st->vad);
        return 0;
    }

    int16_t* buf = new (std::nothrow) int16_t[size_t(seg->n)];
    if (!buf) {
        SherpaOnnxDestroySpeechSegment(seg);
        return 0;
    }
    for (int i = 0; i < seg->n; ++i) {
        float v = std::clamp(seg->samples[i], -1.0f, 1.0f);
        buf[i] = int16_t(std::lround(v * 32767.0f));
    }
    *out_samples = buf;
    *out_len = seg->n;
    SherpaOnnxDestroySpeechSegment(seg);
    SherpaOnnxVoiceActivityDetectorPop(st->vad);
    return 1;
}

DD_API void dd_vad_flush(void* handle) {
    if (!handle) return;
    auto* st = static_cast<VadState*>(handle);
    std::lock_guard<std::mutex> lock(st->mu);
    if (st->vad) SherpaOnnxVoiceActivityDetectorFlush(st->vad);
}

DD_API void dd_vad_reset(void* handle) {
    if (!handle) return;
    auto* st = static_cast<VadState*>(handle);
    std::lock_guard<std::mutex> lock(st->mu);
    if (st->vad) SherpaOnnxVoiceActivityDetectorReset(st->vad);
}

DD_API void dd_vad_destroy(void* handle) {
    if (!handle) return;
    auto* st = static_cast<VadState*>(handle);
    {
        std::lock_guard<std::mutex> lock(st->mu);
        if (st->vad) {
            SherpaOnnxDestroyVoiceActivityDetector(st->vad);
            st->vad = nullptr;
        }
    }
    delete st;
}
