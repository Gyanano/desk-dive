// Package native provides a pure-Go (CGO_ENABLED=0) wrapper over desk_native.dll.
package native

import (
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"sync"
	"syscall"
	"unsafe"

	"golang.org/x/sys/windows"
)

type UIAElement struct {
	Name        string `json:"name"`
	Source      string `json:"source"`
	X1          int    `json:"x1"`
	Y1          int    `json:"y1"`
	X2          int    `json:"x2"`
	Y2          int    `json:"y2"`
	ControlType int    `json:"control_type"`
}

type OCRBox struct {
	Text string `json:"text"`
	X1   int    `json:"x1"`
	Y1   int    `json:"y1"`
	X2   int    `json:"x2"`
	Y2   int    `json:"y2"`
}

type DLL struct {
	mod *windows.LazyDLL

	freeBytes *windows.LazyProc
	freeStr   *windows.LazyProc

	capCreate    *windows.LazyProc
	capDestroy   *windows.LazyProc
	capDims      *windows.LazyProc
	capGrabJPEG  *windows.LazyProc
	capCropJPEG  *windows.LazyProc

	uiaJSON    *windows.LazyProc
	ocrROIJSON *windows.LazyProc

	audioCreate  *windows.LazyProc
	audioStart   *windows.LazyProc
	audioRead    *windows.LazyProc
	audioLevel   *windows.LazyProc
	audioStop    *windows.LazyProc
	audioDestroy *windows.LazyProc

	asrCreate     *windows.LazyProc
	asrTranscribe *windows.LazyProc
	asrDestroy    *windows.LazyProc

	vadCreate  *windows.LazyProc
	vadAccept  *windows.LazyProc
	vadPopSeg  *windows.LazyProc
	vadFlush   *windows.LazyProc
	vadReset   *windows.LazyProc
	vadDestroy *windows.LazyProc

	hooksListen  *windows.LazyProc
	hooksCommand *windows.LazyProc

	ovSetAnns  *windows.LazyProc
	ovClear    *windows.LazyProc
	ovSetInk   *windows.LazyProc
	ovClearInk *windows.LazyProc
	ovHasInk   *windows.LazyProc
	ovSetHUD   *windows.LazyProc
	ovClearHUD *windows.LazyProc

	uiRun          *windows.LazyProc
	uiOpenSettings *windows.LazyProc
	uiCloseSet     *windows.LazyProc
	uiShowIsland   *windows.LazyProc
	uiFocusInput   *windows.LazyProc
	uiResize       *windows.LazyProc
	uiDrag         *windows.LazyProc
	uiDragSettings *windows.LazyProc
	uiTrayState    *windows.LazyProc
	uiQuit         *windows.LazyProc
}

var (
	loadMu sync.Mutex
	cached *DLL
)

// Load loads desk_native.dll from binDir (adding binDir to the DLL search path for sherpa/onnxruntime).
func Load(binDir string) (*DLL, error) {
	loadMu.Lock()
	defer loadMu.Unlock()
	if cached != nil {
		return cached, nil
	}
	absDir, err := filepath.Abs(binDir)
	if err != nil {
		return nil, err
	}
	dllPath := filepath.Join(absDir, "desk_native.dll")
	if _, err := os.Stat(dllPath); err != nil {
		return nil, fmt.Errorf("desk_native.dll not found at %s: %w", dllPath, err)
	}
	if err := windows.SetDllDirectory(absDir); err != nil {
		return nil, fmt.Errorf("SetDllDirectory(%s): %w", absDir, err)
	}
	mod := windows.NewLazyDLL(dllPath)
	if err := mod.Load(); err != nil {
		return nil, fmt.Errorf("load desk_native.dll: %w", err)
	}
	d := &DLL{
		mod:           mod,
		freeBytes:     mod.NewProc("dd_free_bytes"),
		freeStr:       mod.NewProc("dd_free_str"),
		capCreate:     mod.NewProc("dd_capture_create"),
		capDestroy:    mod.NewProc("dd_capture_destroy"),
		capDims:       mod.NewProc("dd_capture_dimensions"),
		capGrabJPEG:   mod.NewProc("dd_capture_grab_jpeg"),
		capCropJPEG:   mod.NewProc("dd_capture_grab_crop_jpeg"),
		uiaJSON:       mod.NewProc("dd_grounding_uia_json"),
		ocrROIJSON:    mod.NewProc("dd_grounding_ocr_roi_json"),
		audioCreate:   mod.NewProc("dd_audio_create"),
		audioStart:    mod.NewProc("dd_audio_start"),
		audioRead:     mod.NewProc("dd_audio_read_pcm16"),
		audioLevel:    mod.NewProc("dd_audio_level"),
		audioStop:     mod.NewProc("dd_audio_stop"),
		audioDestroy:  mod.NewProc("dd_audio_destroy"),
		asrCreate:     mod.NewProc("dd_asr_create"),
		asrTranscribe: mod.NewProc("dd_asr_transcribe_pcm16"),
		asrDestroy:    mod.NewProc("dd_asr_destroy"),
		vadCreate:     mod.NewProc("dd_vad_create"),
		vadAccept:     mod.NewProc("dd_vad_accept_pcm16"),
		vadPopSeg:     mod.NewProc("dd_vad_pop_segment_pcm16"),
		vadFlush:      mod.NewProc("dd_vad_flush"),
		vadReset:      mod.NewProc("dd_vad_reset"),
		vadDestroy:    mod.NewProc("dd_vad_destroy"),
		hooksListen:    mod.NewProc("dd_hooks_listen"),
		hooksCommand:   mod.NewProc("dd_hooks_command"),
		ovSetAnns:      mod.NewProc("dd_overlay_set_annotations_json"),
		ovClear:        mod.NewProc("dd_overlay_clear_annotations"),
		ovSetInk:       mod.NewProc("dd_overlay_set_ink_mode"),
		ovClearInk:     mod.NewProc("dd_overlay_clear_ink"),
		ovHasInk:       mod.NewProc("dd_overlay_has_ink"),
		ovSetHUD:       mod.NewProc("dd_overlay_set_hud"),
		ovClearHUD:     mod.NewProc("dd_overlay_clear_hud"),
		uiRun:          mod.NewProc("dd_ui_run"),
		uiOpenSettings: mod.NewProc("dd_ui_open_settings"),
		uiCloseSet:     mod.NewProc("dd_ui_close_settings"),
		uiShowIsland:   mod.NewProc("dd_ui_show_island"),
		uiFocusInput:   mod.NewProc("dd_ui_focus_island_input"),
		uiResize:       mod.NewProc("dd_ui_resize_island"),
		uiDrag:         mod.NewProc("dd_ui_drag_island"),
		uiDragSettings: mod.NewProc("dd_ui_drag_settings"),
		uiTrayState:    mod.NewProc("dd_ui_set_tray_state"),
		uiQuit:         mod.NewProc("dd_ui_quit"),
	}
	cached = d
	return d, nil
}

func (d *DLL) takeCStr(ptr uintptr) string {
	if ptr == 0 {
		return ""
	}
	defer d.freeStr.Call(ptr)
	// Read null-terminated UTF-8 string safely.
	var length int
	for {
		b := *(*byte)(unsafe.Pointer(ptr + uintptr(length)))
		if b == 0 {
			break
		}
		length++
		if length > 16*1024*1024 {
			break
		}
	}
	if length == 0 {
		return ""
	}
	return string(unsafe.Slice((*byte)(unsafe.Pointer(ptr)), length))
}

func (d *DLL) takeBytes(ptr uintptr, length int) []byte {
	if ptr == 0 || length <= 0 {
		if ptr != 0 {
			d.freeBytes.Call(ptr)
		}
		return nil
	}
	defer d.freeBytes.Call(ptr)
	out := make([]byte, length)
	copy(out, unsafe.Slice((*byte)(unsafe.Pointer(ptr)), length))
	return out
}

func cstr(s string) (*byte, error) {
	return syscall.BytePtrFromString(s)
}

// ---- Screen Capture ----

type Capture struct {
	dll    *DLL
	handle uintptr
}

func (d *DLL) NewCapture(maxEdge, quality int) (*Capture, error) {
	h, _, _ := d.capCreate.Call(uintptr(int32(maxEdge)), uintptr(int32(quality)))
	if h == 0 {
		return nil, errors.New("dd_capture_create failed")
	}
	return &Capture{dll: d, handle: h}, nil
}

func (c *Capture) Close() {
	if c != nil && c.handle != 0 {
		c.dll.capDestroy.Call(c.handle)
		c.handle = 0
	}
}

func (c *Capture) Dimensions() (int, int, error) {
	var w, h int32
	rc, _, _ := c.dll.capDims.Call(c.handle, uintptr(unsafe.Pointer(&w)), uintptr(unsafe.Pointer(&h)))
	if int32(rc) != 0 {
		return 0, 0, fmt.Errorf("dd_capture_dimensions failed: %d", int32(rc))
	}
	return int(w), int(h), nil
}

type FrameJPEG struct {
	Data         []byte
	ImgWidth     int
	ImgHeight    int
	ScreenWidth  int
	ScreenHeight int
	HDRActive    bool
}

func (c *Capture) GrabJPEG(maxEdge, quality int) (FrameJPEG, error) {
	var buf uintptr
	var length, w, h, hdr int32
	rc, _, _ := c.dll.capGrabJPEG.Call(
		c.handle,
		uintptr(int32(maxEdge)),
		uintptr(int32(quality)),
		uintptr(unsafe.Pointer(&buf)),
		uintptr(unsafe.Pointer(&length)),
		uintptr(unsafe.Pointer(&w)),
		uintptr(unsafe.Pointer(&h)),
		uintptr(unsafe.Pointer(&hdr)),
	)
	if int32(rc) != 0 {
		return FrameJPEG{}, fmt.Errorf("dd_capture_grab_jpeg failed: %d", int32(rc))
	}
	data := c.dll.takeBytes(buf, int(length))
	sw, sh, err := c.Dimensions()
	if err != nil || sw <= 0 || sh <= 0 {
		sw, sh = int(w), int(h)
	}
	return FrameJPEG{
		Data:         data,
		ImgWidth:     int(w),
		ImgHeight:    int(h),
		ScreenWidth:  sw,
		ScreenHeight: sh,
		HDRActive:    hdr != 0,
	}, nil
}

func (c *Capture) GrabCropJPEG(x1, y1, x2, y2, padPX int, drawRuler bool, quality int) ([]byte, error) {
	var buf uintptr
	var length int32
	ruler := uintptr(0)
	if drawRuler {
		ruler = 1
	}
	rc, _, _ := c.dll.capCropJPEG.Call(
		c.handle,
		uintptr(int32(x1)),
		uintptr(int32(y1)),
		uintptr(int32(x2)),
		uintptr(int32(y2)),
		uintptr(int32(padPX)),
		ruler,
		uintptr(int32(quality)),
		uintptr(unsafe.Pointer(&buf)),
		uintptr(unsafe.Pointer(&length)),
	)
	if int32(rc) != 0 {
		return nil, fmt.Errorf("dd_capture_grab_crop_jpeg failed: %d", int32(rc))
	}
	return c.dll.takeBytes(buf, int(length)), nil
}

// ---- Grounding (UIA + WinRT OCR) ----

func (d *DLL) QueryUIA(selfPID uint32) ([]UIAElement, error) {
	ptr, _, _ := d.uiaJSON.Call(uintptr(selfPID))
	raw := d.takeCStr(ptr)
	if raw == "" {
		return nil, nil
	}
	var items []UIAElement
	if err := json.Unmarshal([]byte(raw), &items); err != nil {
		return nil, fmt.Errorf("parse UIA JSON: %w", err)
	}
	return items, nil
}

func (d *DLL) OCRROI(cap *Capture, x1, y1, x2, y2 int) ([]OCRBox, error) {
	if cap == nil || cap.handle == 0 {
		return nil, errors.New("capture handle is closed")
	}
	ptr, _, _ := d.ocrROIJSON.Call(
		cap.handle,
		uintptr(int32(x1)),
		uintptr(int32(y1)),
		uintptr(int32(x2)),
		uintptr(int32(y2)),
	)
	raw := d.takeCStr(ptr)
	if raw == "" {
		return nil, nil
	}
	var boxes []OCRBox
	if err := json.Unmarshal([]byte(raw), &boxes); err != nil {
		return nil, fmt.Errorf("parse OCR JSON: %w", err)
	}
	return boxes, nil
}

// ---- WASAPI Audio ----

type Audio struct {
	dll    *DLL
	handle uintptr
}

func (d *DLL) NewAudio() (*Audio, error) {
	h, _, _ := d.audioCreate.Call()
	if h == 0 {
		return nil, errors.New("dd_audio_create failed")
	}
	return &Audio{dll: d, handle: h}, nil
}

func (a *Audio) Start() error {
	rc, _, _ := a.dll.audioStart.Call(a.handle)
	if int32(rc) != 0 {
		return fmt.Errorf("dd_audio_start failed: 0x%x", uint32(rc))
	}
	return nil
}

func (a *Audio) ReadPCM16(dst []int16) int {
	if len(dst) == 0 || a.handle == 0 {
		return 0
	}
	n, _, _ := a.dll.audioRead.Call(a.handle, uintptr(unsafe.Pointer(&dst[0])), uintptr(int32(len(dst))))
	return int(int32(n))
}

func (a *Audio) Level() float32 {
	if a.handle == 0 {
		return 0
	}
	r, _, _ := a.dll.audioLevel.Call(a.handle)
	return math.Float32frombits(uint32(r))
}

func (a *Audio) Stop() {
	if a != nil && a.handle != 0 {
		a.dll.audioStop.Call(a.handle)
	}
}

func (a *Audio) Close() {
	if a != nil && a.handle != 0 {
		a.dll.audioDestroy.Call(a.handle)
		a.handle = 0
	}
}

// ---- SenseVoiceSmall INT8 ASR ----

type ASR struct {
	dll    *DLL
	handle uintptr
}

func (d *DLL) NewASR(modelDir, language string, threads int) (*ASR, error) {
	modelPath, err := cstr(filepath.Join(modelDir, "model.int8.onnx"))
	if err != nil {
		return nil, err
	}
	tokensPath, err := cstr(filepath.Join(modelDir, "tokens.txt"))
	if err != nil {
		return nil, err
	}
	if language == "" {
		language = "auto"
	}
	langPtr, err := cstr(language)
	if err != nil {
		return nil, err
	}
	if threads < 1 {
		threads = 4
	}
	h, _, _ := d.asrCreate.Call(
		uintptr(unsafe.Pointer(modelPath)),
		uintptr(unsafe.Pointer(tokensPath)),
		uintptr(unsafe.Pointer(langPtr)),
		uintptr(int32(threads)),
	)
	if h == 0 {
		return nil, fmt.Errorf("dd_asr_create failed for %s", modelDir)
	}
	return &ASR{dll: d, handle: h}, nil
}

func (a *ASR) TranscribePCM16(samples []int16, sampleRate int) string {
	if a == nil || a.handle == 0 || len(samples) == 0 {
		return ""
	}
	if sampleRate <= 0 {
		sampleRate = 16000
	}
	ptr, _, _ := a.dll.asrTranscribe.Call(
		a.handle,
		uintptr(unsafe.Pointer(&samples[0])),
		uintptr(int32(len(samples))),
		uintptr(int32(sampleRate)),
	)
	return a.dll.takeCStr(ptr)
}

func (a *ASR) Close() {
	if a != nil && a.handle != 0 {
		a.dll.asrDestroy.Call(a.handle)
		a.handle = 0
	}
}

// ---- Silero VAD ----

type VAD struct {
	dll    *DLL
	handle uintptr
}

func (d *DLL) NewVAD(modelPath string, threshold, minSilenceS, minSpeechS, maxSpeechS float32) (*VAD, error) {
	mp, err := cstr(modelPath)
	if err != nil {
		return nil, err
	}
	h, _, _ := d.vadCreate.Call(
		uintptr(unsafe.Pointer(mp)),
		uintptr(math.Float32bits(threshold)),
		uintptr(math.Float32bits(minSilenceS)),
		uintptr(math.Float32bits(minSpeechS)),
		uintptr(math.Float32bits(maxSpeechS)),
	)
	if h == 0 {
		return nil, fmt.Errorf("dd_vad_create failed for %s", modelPath)
	}
	return &VAD{dll: d, handle: h}, nil
}

func (v *VAD) AcceptPCM16(samples []int16) bool {
	if v == nil || v.handle == 0 {
		return false
	}
	var ptr uintptr
	if len(samples) > 0 {
		ptr = uintptr(unsafe.Pointer(&samples[0]))
	}
	rc, _, _ := v.dll.vadAccept.Call(v.handle, ptr, uintptr(int32(len(samples))))
	return int32(rc) != 0
}

func (v *VAD) PopSegment() []int16 {
	if v == nil || v.handle == 0 {
		return nil
	}
	var outPtr uintptr
	var outLen int32
	rc, _, _ := v.dll.vadPopSeg.Call(v.handle, uintptr(unsafe.Pointer(&outPtr)), uintptr(unsafe.Pointer(&outLen)))
	if int32(rc) == 0 || outPtr == 0 || outLen <= 0 {
		if outPtr != 0 {
			v.dll.freeBytes.Call(outPtr)
		}
		return nil
	}
	defer v.dll.freeBytes.Call(outPtr)
	n := int(outLen)
	res := make([]int16, n)
	copy(res, unsafe.Slice((*int16)(unsafe.Pointer(outPtr)), n))
	return res
}

func (v *VAD) Flush() {
	if v != nil && v.handle != 0 {
		v.dll.vadFlush.Call(v.handle)
	}
}

func (v *VAD) Reset() {
	if v != nil && v.handle != 0 {
		v.dll.vadReset.Call(v.handle)
	}
}

func (v *VAD) Close() {
	if v != nil && v.handle != 0 {
		v.dll.vadDestroy.Call(v.handle)
		v.handle = 0
	}
}

// ---- Hooks pass-through ----

func (d *DLL) ListenHooks(cb uintptr, runVK, quitVK, confirmVK, thresholdPX int) int {
	rc, _, _ := d.hooksListen.Call(
		cb,
		uintptr(int32(runVK)),
		uintptr(int32(quitVK)),
		uintptr(int32(confirmVK)),
		uintptr(int32(thresholdPX)),
	)
	return int(int32(rc))
}

func (d *DLL) HookCommand(hwnd uintptr, op, lease, x, y int, focus uintptr) int {
	rc, _, _ := d.hooksCommand.Call(
		hwnd,
		uintptr(int32(op)),
		uintptr(int32(lease)),
		uintptr(int32(x)),
		uintptr(int32(y)),
		focus,
	)
	return int(int32(rc))
}

// ---- Direct2D Overlay & Ink Canvas ----

func (d *DLL) SetAnnotationsJSON(rawJSON string) {
	if p, err := cstr(rawJSON); err == nil {
		d.ovSetAnns.Call(uintptr(unsafe.Pointer(p)))
	}
}

func (d *DLL) ClearAnnotations() {
	d.ovClear.Call()
}

func (d *DLL) SetInkMode(enabled bool) {
	v := uintptr(0)
	if enabled {
		v = 1
	}
	d.ovSetInk.Call(v)
}

func (d *DLL) ClearInk() {
	d.ovClearInk.Call()
}

func (d *DLL) HasInk() bool {
	r, _, _ := d.ovHasInk.Call()
	return int32(r) != 0
}

func (d *DLL) SetHUD(kind, text string, ttlMS int) {
	if d == nil || d.ovSetHUD == nil {
		return
	}
	k, err1 := cstr(kind)
	t, err2 := cstr(text)
	if err1 == nil && err2 == nil {
		d.ovSetHUD.Call(uintptr(unsafe.Pointer(k)), uintptr(unsafe.Pointer(t)), uintptr(int32(ttlMS)))
	}
}

func (d *DLL) ClearHUD() {
	if d == nil || d.ovClearHUD == nil {
		return
	}
	d.ovClearHUD.Call()
}

// ---- Native Win32 WebView2 UI Host & System Tray ----

func (d *DLL) RunUI(islandURL, settingsURL, iconPath, userDataDir string, startInSetup bool, cb uintptr) int {
	iURL, _ := cstr(islandURL)
	sURL, _ := cstr(settingsURL)
	icP, _ := cstr(iconPath)
	udP, _ := cstr(userDataDir)
	setup := uintptr(0)
	if startInSetup {
		setup = 1
	}
	r, _, _ := d.uiRun.Call(
		uintptr(unsafe.Pointer(iURL)),
		uintptr(unsafe.Pointer(sURL)),
		uintptr(unsafe.Pointer(icP)),
		uintptr(unsafe.Pointer(udP)),
		setup,
		cb,
	)
	return int(int32(r))
}

func (d *DLL) OpenSettings()  { d.uiOpenSettings.Call() }
func (d *DLL) CloseSettings() { d.uiCloseSet.Call() }
func (d *DLL) QuitUI()        { d.uiQuit.Call() }
func (d *DLL) DragIsland()    { d.uiDrag.Call() }
func (d *DLL) DragSettings()  { d.uiDragSettings.Call() }

func (d *DLL) ShowIsland(show bool) {
	v := uintptr(0)
	if show {
		v = 1
	}
	d.uiShowIsland.Call(v)
}

func (d *DLL) FocusIslandInput(focus bool) {
	v := uintptr(0)
	if focus {
		v = 1
	}
	d.uiFocusInput.Call(v)
}

func (d *DLL) ResizeIsland(w, h int) {
	d.uiResize.Call(uintptr(int32(w)), uintptr(int32(h)))
}

func (d *DLL) SetTrayState(listening, autostart bool) {
	l, a := uintptr(0), uintptr(0)
	if listening {
		l = 1
	}
	if autostart {
		a = 1
	}
	d.uiTrayState.Call(l, a)
}
