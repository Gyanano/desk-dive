#pragma once
#include <stdint.h>

#ifdef DESK_NATIVE_EXPORTS
#define DD_API extern "C" __declspec(dllexport)
#else
#define DD_API extern "C" __declspec(dllimport)
#endif

#ifdef _WIN32
#include <windows.h>
#endif

// ---- Memory helpers ----
DD_API void dd_free_bytes(uint8_t* ptr);
DD_API void dd_free_str(char* ptr);

// ---- Hooks & SendInput (migrated from native/driver.cpp) ----
using dd_hook_notify_fn = void(__stdcall*)(HWND hwnd, int event, uint64_t stamp_us);
DD_API int dd_hooks_listen(dd_hook_notify_fn notify, int run_vk, int quit_vk, int confirm_vk, int threshold_px);
DD_API int dd_hooks_command(HWND hwnd, int op, int lease, int x, int y, HWND focus);

// ---- Screen capture (DXGI Desktop Duplication + GDI fallback + HDR LUT + WIC JPEG) ----
DD_API void* dd_capture_create(int max_edge, int jpeg_quality);
DD_API void dd_capture_destroy(void* handle);
DD_API int dd_capture_dimensions(void* handle, int* width, int* height);
DD_API int dd_capture_grab_jpeg(
    void* handle,
    int max_edge,
    int quality,
    uint8_t** out_buf,
    int* out_len,
    int* out_w,
    int* out_h,
    int* out_hdr_active);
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
    int* out_len);

// Internal C++ helper shared between capture.cpp and grounding.cpp (not exported to Go).
#ifdef DESK_NATIVE_EXPORTS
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
    uint8_t** out_bgra);
#endif

// ---- Hybrid precision grounding (Windows UIA + WinRT Windows.Media.Ocr) ----
DD_API char* dd_grounding_uia_json(uint32_t self_pid);
DD_API char* dd_grounding_ocr_roi_json(void* cap_handle, int x1, int y1, int x2, int y2);

// ---- WASAPI microphone capture (16 kHz mono PCM16) ----
DD_API void* dd_audio_create(void);
DD_API int dd_audio_start(void* handle);
DD_API int dd_audio_read_pcm16(void* handle, int16_t* dst, int max_samples);
DD_API float dd_audio_level(void* handle);
DD_API void dd_audio_stop(void* handle);
DD_API void dd_audio_destroy(void* handle);

// ---- Speech (sherpa-onnx C API wrapper: SenseVoiceSmall INT8 + Silero VAD) ----
DD_API void* dd_asr_create(const char* model_path, const char* tokens_path, const char* language, int num_threads);
DD_API char* dd_asr_transcribe_pcm16(void* handle, const int16_t* samples, int num_samples, int sample_rate);
DD_API void dd_asr_destroy(void* handle);

DD_API void* dd_vad_create(
    const char* model_path,
    float threshold,
    float min_silence_s,
    float min_speech_s,
    float max_speech_s);
DD_API int dd_vad_accept_pcm16(void* handle, const int16_t* samples, int num_samples);
DD_API int dd_vad_pop_segment_pcm16(void* handle, int16_t** out_samples, int* out_len);
DD_API void dd_vad_flush(void* handle);
DD_API void dd_vad_reset(void* handle);
DD_API void dd_vad_destroy(void* handle);

// ---- Direct2D fullscreen click-through overlay & Alt+D ink canvas ----
DD_API void dd_overlay_set_annotations_json(const char* json);
DD_API void dd_overlay_clear_annotations(void);
DD_API void dd_overlay_set_ink_mode(int enabled);
DD_API void dd_overlay_clear_ink(void);
DD_API int dd_overlay_has_ink(void);
DD_API void dd_overlay_set_hud(const char* kind, const char* text, int ttl_ms);
DD_API void dd_overlay_clear_hud(void);

// ---- Native Win32 WebView2 UI Host & System Tray ----
using dd_ui_event_fn = void(__stdcall*)(int event_id, const char* payload);
DD_API int dd_ui_run(
    const char* island_url,
    const char* settings_url,
    const char* icon_path,
    const char* user_data_dir,
    int start_in_setup,
    dd_ui_event_fn cb);
DD_API void dd_ui_open_settings(void);
DD_API void dd_ui_close_settings(void);
DD_API void dd_ui_show_island(int show);
DD_API void dd_ui_focus_island_input(int focus);
DD_API void dd_ui_resize_island(int w, int h);
DD_API void dd_ui_drag_island(void);
DD_API void dd_ui_drag_settings(void);
DD_API void dd_ui_set_tray_state(int listening, int autostart);
DD_API void dd_ui_quit(void);
