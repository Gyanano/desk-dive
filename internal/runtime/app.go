// Package runtime orchestrates DeskDive: native hooks, capture, grounding, voice, AI loop, tray, and WebView2 UI.
package runtime

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	goruntime "runtime"
	"runtime/debug"
	"strings"
	"sync"
	"syscall"
	"time"

	"deskdive/internal/agent"
	"deskdive/internal/autostart"
	"deskdive/internal/brain"
	"deskdive/internal/config"
	"deskdive/internal/executor"
	"deskdive/internal/native"
	"deskdive/internal/paths"
	"deskdive/internal/safety"
	"deskdive/internal/server"
	"deskdive/internal/telemetry"
	"deskdive/internal/utterance"
)

// Hook event codes matching app/native/hooks.cpp Event enum.
const (
	hookReady      = 0
	hookRun        = 1
	hookQuit       = 2
	hookEscape     = 3
	hookMotion     = 4
	hookSimEscape  = 5
	hookSimMotion  = 6
	hookConfirm    = 7
	hookDrawToggle = 10
)

// Tray menu IDs matching app/native/ui_host.cpp TrayCmd enum.
const (
	trayToggleMic    = 1001
	trayOpenPrompt   = 1002
	trayToggleDraw   = 1003
	trayClearAnns    = 1004
	trayOpenSettings = 1005
	trayAutostart    = 1006
	trayExportLogs   = 1007
	trayQuit         = 1008
)

type App struct {
	mu          sync.Mutex
	cfg         config.Config
	logger      *telemetry.Logger
	dll         *native.DLL
	capture     *native.Capture
	input       *executor.InputDriver
	brainClient *brain.Client
	gate        *brain.SpeechGate
	policy      *safety.Policy
	memory      *agent.ConversationMemory
	srv         *server.Server
	coalescer   *utterance.LiveUtteranceCoalescer
	audio       *native.Audio
	asr         *native.ASR
	vad         *native.VAD

	state       string
	listening   bool
	listenGen   uint64
	drawing     bool
	onboarding  bool
	runtimeOnce sync.Once
	hookHWND    uintptr
	confirmCh   chan bool
	taskCancel  context.CancelFunc
	stopCh      chan struct{}
	stopOnce    sync.Once
}

var (
	globalApp *App
	// Keep callbacks alive in package scope so Go never GCs them.
	hookCBOnce sync.Once
	hookCBPtr  uintptr
	uiCBOnce   sync.Once
	uiCBPtr    uintptr
)

func getHookCallback() uintptr {
	hookCBOnce.Do(func() {
		hookCBPtr = syscall.NewCallback(func(hwnd uintptr, event uintptr, stampUS uintptr) uintptr {
			if globalApp != nil {
				globalApp.onHookEvent(hwnd, int(event))
			}
			return 0
		})
	})
	return hookCBPtr
}

func getUICallback() uintptr {
	uiCBOnce.Do(func() {
		uiCBPtr = syscall.NewCallback(func(eventID uintptr, _ uintptr) uintptr {
			if globalApp != nil {
				globalApp.onTrayEvent(int(eventID))
			}
			return 0
		})
	})
	return uiCBPtr
}

// desktopEnv implements agent.Env backed by desk_native.dll and executor.
type desktopEnv struct {
	app *App
}

func (e *desktopEnv) CaptureScreen(maxEdge, quality int) (agent.CaptureResult, error) {
	f, err := e.app.capture.GrabJPEG(maxEdge, quality)
	if err != nil {
		return agent.CaptureResult{}, err
	}
	return agent.CaptureResult{
		JPEG:      f.Data,
		Width:     f.ImgWidth,
		Height:    f.ImgHeight,
		ImgW:      f.ImgWidth,
		ImgH:      f.ImgHeight,
		ScreenW:   f.ScreenWidth,
		ScreenH:   f.ScreenHeight,
		HDRActive: f.HDRActive,
	}, nil
}

func (e *desktopEnv) CaptureCrop(x1, y1, x2, y2, padPX int, drawRuler bool, quality int) ([]byte, error) {
	return e.app.capture.GrabCropJPEG(x1, y1, x2, y2, padPX, drawRuler, quality)
}

func (e *desktopEnv) QueryUIA() []native.UIAElement {
	items, err := e.app.dll.QueryUIA(uint32(os.Getpid()))
	if err != nil {
		return nil
	}
	return items
}

func (e *desktopEnv) OCRROI(x1, y1, x2, y2 int) []native.OCRBox {
	boxes, err := e.app.dll.OCRROI(e.app.capture, x1, y1, x2, y2)
	if err != nil {
		return nil
	}
	return boxes
}

func (e *desktopEnv) ForegroundTitle() string {
	return executor.ForegroundWindow().Title
}

func (e *desktopEnv) OpenWindows() []brain.WindowSummary {
	wins := executor.EnumOpenWindows(uint32(os.Getpid()))
	out := make([]brain.WindowSummary, 0, len(wins))
	for _, w := range wins {
		out = append(out, brain.WindowSummary{Title: w.Title, Process: w.Process})
	}
	return out
}

func (e *desktopEnv) ExecuteAction(act safety.Action, x1, y1, x2, y2, delta int) error {
	selfPID := uint32(os.Getpid())
	switch act.Kind {
	case "open_url":
		return executor.OpenURL(act.Target)
	case "open_app":
		return executor.OpenApp(act.Target)
	case "focus_window":
		return executor.FocusWindow(act.Target, selfPID)
	case "close_window":
		return executor.CloseWindow(act.Target, selfPID)
	case "minimize_window":
		return executor.MinimizeWindow(act.Target, selfPID)
	}
	lease, ok := e.app.input.ArmLease()
	if !ok {
		return errors.New("input_lease_busy")
	}
	defer e.app.input.EndLease(lease)
	var acted bool
	switch act.Kind {
	case "move":
		acted = e.app.input.Move(lease, x1, y1)
	case "click":
		acted = e.app.input.Click(lease, x1, y1, false)
	case "double_click":
		acted = e.app.input.DoubleClick(lease, x1, y1)
	case "right_click":
		acted = e.app.input.Click(lease, x1, y1, true)
	case "drag":
		acted = e.app.input.Drag(lease, x1, y1, x2, y2)
	case "scroll":
		acted = e.app.input.Scroll(lease, delta)
	case "hotkey":
		acted = e.app.input.Hotkey(lease, act.Keys...)
	case "type_text":
		acted = e.app.input.TypeText(lease, act.Text, act.Enter)
	default:
		return nil
	}
	if !acted {
		return errors.New("input_failed:" + act.Kind)
	}
	return nil
}

func (e *desktopEnv) GetClipboard() string          { return executor.GetClipboard() }
func (e *desktopEnv) SetClipboard(text string) error { return executor.SetClipboard(text) }

func (e *desktopEnv) SetAnnotations(anns []agent.Annotation) {
	raw, err := json.Marshal(anns)
	if err == nil {
		e.app.dll.SetAnnotationsJSON(string(raw))
	}
}

func (e *desktopEnv) ClearAnnotations() {
	e.app.dll.ClearAnnotations()
}

func (e *desktopEnv) WaitConfirmation(ctx context.Context, reason string) bool {
	select {
	case ok := <-e.app.confirmCh:
		return ok
	case <-ctx.Done():
		return false
	case <-time.After(30 * time.Second):
		return false
	}
}

func New() (*App, error) {
	cfg, err := config.LoadMerged(paths.ConfigPath())
	if err != nil {
		return nil, err
	}
	logger, _ := telemetry.NewLogger(paths.LogDir(), cfg.Logging)
	dll, err := native.Load(paths.BinDir())
	if err != nil {
		return nil, err
	}
	cap, err := dll.NewCapture(cfg.Capture.MaxEdge, cfg.Capture.JPEGQuality)
	if err != nil {
		return nil, err
	}
	bc := brain.NewClient(cfg.Brain, paths.EnvPath())
	a := &App{
		cfg:         cfg,
		logger:      logger,
		dll:         dll,
		capture:     cap,
		input:       executor.NewInputDriver(dll),
		brainClient: bc,
		gate:        &brain.SpeechGate{Client: bc},
		policy:      safety.FromConfig(cfg.Safety),
		memory:      agent.NewMemory(8),
		state:       "LOADING",
		listening:   cfg.InputMode == "live",
		confirmCh:   make(chan bool, 1),
		stopCh:      make(chan struct{}),
	}
	a.coalescer = utterance.NewCoalescer(utterance.CoalescerOptions{
		OnDispatch: func(combined string) {
			if !a.isListening() {
				return
			}
			go a.dispatchInstruction(combined)
		},
		OnPreview: func(text string, partial bool) {
			if !a.isListening() {
				return
			}
			if text == "" {
				a.dll.ClearHUD()
			} else if partial {
				a.dll.SetHUD("partial", text, 0)
			} else {
				a.dll.SetHUD("caption", text, 3500)
			}
		},
		OnClearUI: func() {
			a.dll.ClearHUD()
			a.setState("IDLE", "")
		},
		TurnHoldMS:    cfg.Audio.TurnHoldMS,
		GraceMS:       cfg.Audio.ContinuationGraceMS,
		MergeWindowMS: cfg.Audio.MergeWindowMS,
	})
	return a, nil
}

func (a *App) logInfo(ev string, fields map[string]any) {
	if a.logger != nil {
		a.logger.Info(ev, fields)
	}
}

func (a *App) recoverAndLog(where string) {
	if r := recover(); r != nil {
		if a.logger != nil {
			a.logger.Error("panic_recovered", map[string]any{
				"where":     where,
				"error":     fmt.Sprintf("%v", r),
				"traceback": string(debug.Stack()),
			})
		}
	}
}

func (a *App) setState(state, caption string) {
	a.mu.Lock()
	a.state = state
	a.mu.Unlock()
	if a.srv != nil {
		a.srv.Broadcast(map[string]any{"type": "state", "state": state})
	}
	if caption != "" {
		a.dll.SetHUD("notice", caption, 3500)
	}
}

func (a *App) isListening() bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.listening
}

func (a *App) currentListenGen() (bool, uint64) {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.listening, a.listenGen
}

func (a *App) isListeningGen(gen uint64) bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.listening && a.listenGen == gen
}

func (a *App) setListening(active bool) {
	a.mu.Lock()
	a.listening = active
	a.listenGen++
	resetIdle := false
	if !active && a.state == "LISTENING" {
		a.state = "IDLE"
		resetIdle = true
	}
	curState := a.state
	a.mu.Unlock()
	if !active && a.coalescer != nil {
		a.coalescer.Clear(false)
	}
	if !active {
		a.dll.ClearHUD()
	}
	if a.srv != nil {
		if !active {
			a.srv.Broadcast(map[string]any{"type": "transcript", "text": "", "partial": false})
			a.srv.Broadcast(map[string]any{"type": "level", "level": 0})
			if resetIdle {
				a.srv.Broadcast(map[string]any{"type": "state", "state": curState, "caption": ""})
			}
		}
		a.srv.Broadcast(map[string]any{"type": "listening", "active": active})
	}
	a.logInfo("live_listening", map[string]any{"active": active})
	a.syncTray()
}

func (a *App) toggleDrawing() {
	a.mu.Lock()
	a.drawing = !a.drawing
	cur := a.drawing
	a.mu.Unlock()
	a.dll.SetInkMode(cur)
	if a.srv != nil {
		a.srv.Broadcast(map[string]any{"type": "drawing", "active": cur})
	}
}

func (a *App) clearAllAnnotations() {
	a.dll.ClearAnnotations()
	a.dll.ClearInk()
	a.dll.ClearHUD()
	a.mu.Lock()
	wasDraw := a.drawing
	a.drawing = false
	a.mu.Unlock()
	if wasDraw {
		a.dll.SetInkMode(false)
		if a.srv != nil {
			a.srv.Broadcast(map[string]any{"type": "drawing", "active": false})
		}
	}
}

func (a *App) syncTray() {
	a.mu.Lock()
	listening := a.listening
	a.mu.Unlock()
	auto, _ := autostart.IsEnabled(nil, "")
	a.dll.SetTrayState(listening, auto)
}

func (a *App) cancelActive() {
	a.mu.Lock()
	cancel := a.taskCancel
	a.mu.Unlock()
	if cancel != nil {
		cancel()
	}
	select {
	case a.confirmCh <- false:
	default:
	}
	a.clearAllAnnotations()
}

func (a *App) confirmActive() {
	select {
	case a.confirmCh <- true:
	default:
	}
}

func (a *App) dispatchInstruction(text string) {
	defer a.recoverAndLog("dispatchInstruction")
	a.mu.Lock()
	if a.taskCancel != nil {
		a.taskCancel()
	}
	ctx, cancel := context.WithCancel(context.Background())
	a.taskCancel = cancel
	sm := &agent.StateMachine{
		Brain:      a.brainClient,
		Env:        &desktopEnv{app: a},
		Safety:     a.policy,
		Memory:     a.memory,
		MaxReplans: a.cfg.Brain.MaxReplans,
		MaxEdge:    a.cfg.Capture.MaxEdge,
		Quality:    a.cfg.Capture.JPEGQuality,
		Callbacks: agent.Callbacks{
			OnState: a.setState,
			OnReply: func(msg string) {
				a.dll.SetHUD("reply", msg, 9000)
			},
			OnNotice: func(msg string) {
				a.dll.SetHUD("notice", msg, 4000)
			},
			OnLog: a.logInfo,
		},
	}
	a.mu.Unlock()

	defer func() {
		cancel()
		a.mu.Lock()
		a.taskCancel = nil
		a.mu.Unlock()
	}()
	sm.Run(ctx, text)
}

func (a *App) onHookEvent(hwnd uintptr, event int) {
	defer a.recoverAndLog("onHookEvent")
	switch event {
	case hookReady:
		a.mu.Lock()
		a.hookHWND = hwnd
		a.mu.Unlock()
		a.input.SetHWND(hwnd)
		a.logInfo("hooks_ready", map[string]any{"threshold_px": a.cfg.Safety.TakeoverPX})
	case hookRun:
		if a.isListening() {
			a.setListening(false)
		}
		if a.srv != nil {
			a.srv.Broadcast(map[string]any{"type": "focus_prompt"})
		}
		a.dll.FocusIslandInput(true)
	case hookConfirm:
		a.confirmActive()
	case hookEscape, hookMotion, hookSimEscape, hookSimMotion:
		a.cancelActive()
		a.logInfo("takeover", map[string]any{"hook_event": event})
	case hookDrawToggle:
		a.toggleDrawing()
	case hookQuit:
		a.Shutdown()
	}
}

func (a *App) isOnboarding() bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.onboarding
}

func (a *App) startIslandRuntime() {
	a.runtimeOnce.Do(func() {
		runVK, _ := executor.ResolveVK(a.cfg.Hotkeys.Run)
		quitVK, _ := executor.ResolveVK(a.cfg.Hotkeys.Quit)
		confirmVK, _ := executor.ResolveVK(a.cfg.Hotkeys.Confirm)
		go func() {
			goruntime.LockOSThread()
			defer goruntime.UnlockOSThread()
			defer a.recoverAndLog("ListenHooks")
			a.dll.ListenHooks(getHookCallback(), runVK, quitVK, confirmVK, a.cfg.Safety.TakeoverPX)
		}()
		go a.voiceLoop()
		a.syncTray()
	})
}

func (a *App) onTrayEvent(id int) {
	defer a.recoverAndLog("onTrayEvent")
	switch id {
	case trayToggleMic, trayOpenPrompt, trayToggleDraw:
		if a.isOnboarding() {
			a.dll.OpenSettings()
			return
		}
	}
	switch id {
	case trayToggleMic:
		a.mu.Lock()
		next := !a.listening
		a.mu.Unlock()
		a.setListening(next)
	case trayOpenPrompt:
		if a.isListening() {
			a.setListening(false)
		}
		if a.srv != nil {
			a.srv.Broadcast(map[string]any{"type": "focus_prompt"})
		}
		a.dll.FocusIslandInput(true)
	case trayToggleDraw:
		a.toggleDrawing()
	case trayClearAnns:
		a.clearAllAnnotations()
	case trayOpenSettings:
		a.dll.OpenSettings()
	case trayAutostart:
		cur, _ := autostart.IsEnabled(nil, "")
		actual, err := autostart.SetEnabled(nil, "", !cur, "")
		if err == nil {
			a.logInfo("autostart_toggled", map[string]any{"enabled": actual})
			msg := "已关闭开机自启动"
			if actual {
				msg = "已开启开机自启动"
			}
			a.dll.SetHUD("notice", msg, 3500)
		}
		a.syncTray()
	case trayExportLogs:
		if zipPath, err := telemetry.ExportDiagnosticsZip(paths.LogDir(), paths.AppRoot(), a.cfg); err == nil {
			_ = executor.ShellExecute("open", "explorer.exe")
			_ = zipPath
			a.dll.SetHUD("notice", "已导出脱敏诊断日志", 3500)
		}
	case trayQuit:
		a.Shutdown()
	}
}

func (a *App) applySettings(u server.SettingsUpdate) error {
	if u.APIKey == "" && !a.brainClient.Configured() {
		return errors.New("请先填写 API Key")
	}
	if u.APIKey != "" {
		if err := config.WriteEnvValue(paths.EnvPath(), a.cfg.Brain.APIKeyEnv, u.APIKey); err != nil {
			return err
		}
	}
	updates := map[string]any{
		"input_mode": u.InputMode,
		"brain": map[string]any{
			"url":      u.Brain.URL,
			"model":    u.Brain.Model,
			"thinking": u.Brain.Thinking,
		},
		"logging": map[string]any{
			"enabled": u.Logging.Enabled,
		},
		"safety": map[string]any{
			"whitelist": map[string]any{
				"auto_approve_safe_open_app": u.Safety.Whitelist.AutoApproveSafeOpenApp,
				"keywords":                   u.Safety.Whitelist.Keywords,
				"hotkeys":                    u.Safety.Whitelist.Hotkeys,
				"apps":                       u.Safety.Whitelist.Apps,
				"windows":                    u.Safety.Whitelist.Windows,
			},
		},
	}
	updated, err := config.SaveMinimal(paths.ConfigPath(), updates)
	if err != nil {
		return err
	}
	_, _ = autostart.SetEnabled(nil, "", u.Autostart, "")
	a.mu.Lock()
	wasOnboarding := a.onboarding
	a.cfg = updated
	a.policy = safety.FromConfig(updated.Safety)
	a.mu.Unlock()
	a.brainClient.UpdateConfig(updated.Brain)
	if wasOnboarding && a.brainClient.Configured() {
		live := updated.InputMode == "live"
		a.mu.Lock()
		a.onboarding = false
		a.listening = live
		a.listenGen++
		a.mu.Unlock()
		a.dll.CloseSettings()
		a.dll.ShowIsland(true)
		a.startIslandRuntime()
		a.logInfo("onboarding_completed", map[string]any{"model": updated.Brain.Model, "autostart": u.Autostart})
		if a.srv != nil {
			a.srv.Broadcast(map[string]any{"type": "listening", "active": live})
		}
		a.dll.SetHUD("notice", "基础配置已完成，DeskDive 灵动岛已启动", 3500)
		return nil
	}
	a.syncTray()
	a.logInfo("settings_saved", map[string]any{"model": updated.Brain.Model, "autostart": u.Autostart})
	a.dll.SetHUD("notice", "设置已保存并生效", 3500)
	return nil
}

func (a *App) voiceLoop() {
	defer a.recoverAndLog("voiceLoop")
	svDir := a.cfg.ASR.ModelDir
	if !filepath.IsAbs(svDir) {
		svDir = filepath.Join(paths.AppRoot(), svDir)
	}
	vadPath := filepath.Join(paths.RuntimeDir(), "silero_vad_16k_op15.onnx")

	if _, err := os.Stat(filepath.Join(svDir, "model.int8.onnx")); err == nil {
		if asr, err := a.dll.NewASR(svDir, a.cfg.ASR.Language, a.cfg.ASR.Threads); err == nil {
			a.asr = asr
			a.logInfo("asr_ready", map[string]any{"engine": "sensevoice", "threads": a.cfg.ASR.Threads})
			defer asr.Close()
		}
	}
	if _, err := os.Stat(vadPath); err == nil {
		if vad, err := a.dll.NewVAD(vadPath, float32(a.cfg.Audio.Threshold), float32(a.cfg.Audio.SilenceMS)/1000.0, 0.25, float32(a.cfg.Audio.MaxSeconds)); err == nil {
			a.vad = vad
			a.logInfo("vad_ready", map[string]any{"engine": "silero"})
			defer vad.Close()
		}
	}
	aud, err := a.dll.NewAudio()
	if err != nil {
		a.setState("IDLE", "")
		return
	}
	defer aud.Close()
	micRunning := false
	defer func() {
		if micRunning {
			aud.Stop()
		}
	}()
	if a.isListening() {
		if err := aud.Start(); err == nil {
			micRunning = true
			if a.vad != nil {
				a.vad.Reset()
			}
			a.logInfo("microphone_ready", map[string]any{"rate": 16000, "channels": 1})
		}
	}
	a.setState("IDLE", "")

	a.logInfo("command_ready", map[string]any{
		"run":   a.cfg.Hotkeys.Run,
		"quit":  a.cfg.Hotkeys.Quit,
		"mode":  a.cfg.InputMode,
		"asr":   a.asr != nil,
		"cloud": a.brainClient.Configured(),
	})

	pcm := make([]int16, 1024)
	ticker := time.NewTicker(40 * time.Millisecond)
	defer ticker.Stop()
	sysDictating := false
	dictCheckTick := 0

	for {
		select {
		case <-a.stopCh:
			return
		case <-ticker.C:
			listening, gen := a.currentListenGen()
			if listening {
				dictCheckTick++
				if dictCheckTick >= 6 {
					dictCheckTick = 0
					active := executor.IsSystemVoiceTypingActive()
					if active != sysDictating {
						sysDictating = active
						a.logInfo("system_voice_typing", map[string]any{"active": active})
						if active {
							if a.coalescer != nil {
								a.coalescer.Clear(false)
							}
							if a.srv != nil {
								a.srv.Broadcast(map[string]any{"type": "level", "level": 0})
							}
						}
					}
				}
			} else if sysDictating {
				sysDictating = false
				dictCheckTick = 0
			}
			wantMic := listening && !sysDictating
			if !wantMic {
				if micRunning {
					aud.Stop()
					micRunning = false
					if a.vad != nil {
						a.vad.Reset()
					}
					if a.srv != nil {
						a.srv.Broadcast(map[string]any{"type": "level", "level": 0})
					}
					a.logInfo("microphone_stopped", nil)
				}
				continue
			}
			if !micRunning {
				if err := aud.Start(); err != nil {
					continue
				}
				micRunning = true
				if a.vad != nil {
					a.vad.Reset()
				}
				a.logInfo("microphone_ready", map[string]any{"rate": 16000, "channels": 1})
			}
			n := aud.ReadPCM16(pcm)
			if n == 0 || !a.isListeningGen(gen) {
				continue
			}
			if a.srv != nil {
				a.srv.Broadcast(map[string]any{"type": "level", "level": aud.Level()})
			}
			if a.vad == nil || a.asr == nil {
				continue
			}
			speaking := a.vad.AcceptPCM16(pcm[:n])
			a.coalescer.OnSpeechState(speaking)
			for {
				seg := a.vad.PopSegment()
				if len(seg) == 0 {
					break
				}
				if !a.isListeningGen(gen) {
					break
				}
				a.coalescer.NoteClipQueued()
				go func(samples []int16, g uint64) {
					defer a.coalescer.NoteClipDone()
					if !a.isListeningGen(g) {
						return
					}
					text := a.asr.TranscribePCM16(samples, 16000)
					if text == "" || !a.isListeningGen(g) {
						return
					}
					a.handleTranscript(text, g)
				}(seg, gen)
			}
		}
	}
}

func (a *App) handleTranscript(text string, gen uint64) {
	defer a.recoverAndLog("handleTranscript")
	if !a.isListeningGen(gen) {
		return
	}
	a.mu.Lock()
	st := a.state
	a.mu.Unlock()
	pending := a.coalescer.PendingText()
	fg := executor.ForegroundWindow()
	fgDesc := strings.TrimSpace(fg.Title)
	if fg.Process != "" {
		if fgDesc != "" {
			fgDesc = fmt.Sprintf("%s (%s)", fgDesc, fg.Process)
		} else {
			fgDesc = fg.Process
		}
	}
	decision, src := a.gate.Classify(context.Background(), brain.GateInput{
		Text:          text,
		State:         st,
		Context:       a.memory.FormatContext(2),
		LastOutcome:   a.memory.LastOutcome(),
		Pending:       pending,
		ForegroundApp: fgDesc,
	})
	if !a.isListeningGen(gen) {
		return
	}
	a.logInfo("speech_gate", map[string]any{"decision": decision, "source": src, "state": st})
	switch decision {
	case "ignore":
		return
	case "mute":
		a.cancelActive()
		a.setListening(false)
		a.dll.SetHUD("notice", "已退出语音监听，画面监控已暂停", 3500)
	case "cancel":
		a.coalescer.Clear(true)
		a.cancelActive()
	case "confirm":
		a.coalescer.Clear(false)
		a.confirmActive()
	case "incomplete":
		a.coalescer.HoldIncomplete(text, false)
	default:
		a.coalescer.SubmitComplete(text, st == "THINKING" || st == "ACTING", false)
	}
}

func (a *App) RunGUI() int {
	goruntime.LockOSThread()
	defer goruntime.UnlockOSThread()
	globalApp = a
	needsSetup := !a.brainClient.Configured()
	a.mu.Lock()
	a.onboarding = needsSetup
	if needsSetup {
		a.listening = false
		a.state = "LOADING"
	}
	a.mu.Unlock()

	srv, err := server.Start(server.Handlers{
		GetState: func() server.StateSnapshot {
			a.mu.Lock()
			defer a.mu.Unlock()
			auto, _ := autostart.IsEnabled(nil, "")
			return server.StateSnapshot{
				State:      a.state,
				Listening:  a.listening,
				Autostart:  auto,
				Drawing:    a.drawing,
				Onboarding: a.onboarding,
				HasAPIKey:  a.brainClient.Configured(),
				Config:     a.cfg,
			}
		},
		ApplySettings: a.applySettings,
		OnAction: func(act server.ActionRequest) {
			switch act.Type {
			case "toggle_mic":
				a.mu.Lock()
				next := !a.listening
				a.mu.Unlock()
				a.setListening(next)
			case "submit_text":
				if act.Text != "" {
					go a.dispatchInstruction(act.Text)
				}
			case "cancel":
				a.cancelActive()
			case "confirm":
				a.confirmActive()
			case "toggle_draw":
				a.toggleDrawing()
			case "clear_annotations":
				a.clearAllAnnotations()
			case "open_settings":
				a.dll.OpenSettings()
			case "close_settings":
				if a.isOnboarding() {
					a.Shutdown()
				} else {
					a.dll.CloseSettings()
				}
			case "focus_input":
				a.dll.FocusIslandInput(act.Focus)
			case "resize_island":
				a.dll.ResizeIsland(act.W, act.H)
			case "drag_start":
				a.dll.DragIsland()
			case "drag_settings":
				a.dll.DragSettings()
			case "quit":
				a.Shutdown()
			}
		},
	})
	if err != nil {
		return 1
	}
	a.srv = srv
	defer srv.Close()

	a.logInfo("startup", map[string]any{"version": "1.0.0", "mode": a.cfg.InputMode})
	if needsSetup {
		a.logInfo("onboarding_started", map[string]any{"env": a.cfg.Brain.APIKeyEnv})
	} else {
		a.startIslandRuntime()
	}

	iconPath := filepath.Join(paths.BinDir(), "desk_dive.ico")
	if _, err := os.Stat(iconPath); err != nil {
		iconPath = filepath.Join(paths.AppRoot(), "assets", "desk_dive.ico")
	}
	localAppData := os.Getenv("LOCALAPPDATA")
	if localAppData == "" {
		localAppData = os.TempDir()
	}
	userDataDir := filepath.Join(localAppData, "DeskDive", "WebView2")
	_ = os.MkdirAll(userDataDir, 0o755)

	// Block on native Win32 UI message loop (Dynamic Island + Settings + Direct2D Overlay + Tray).
	rc := a.dll.RunUI(srv.IslandURL(), srv.SettingsURL(), iconPath, userDataDir, needsSetup, getUICallback())
	a.Shutdown()
	return rc
}

func (a *App) RunTask(task string) int {
	sm := &agent.StateMachine{
		Brain:      a.brainClient,
		Env:        &desktopEnv{app: a},
		Safety:     a.policy,
		Memory:     a.memory,
		MaxReplans: a.cfg.Brain.MaxReplans,
		MaxEdge:    a.cfg.Capture.MaxEdge,
		Quality:    a.cfg.Capture.JPEGQuality,
		Callbacks:  agent.Callbacks{OnLog: a.logInfo},
	}
	out := sm.Run(context.Background(), task)
	a.Shutdown()
	if out == "done" || out == "reply" {
		return 0
	}
	return 1
}

func (a *App) Shutdown() {
	a.stopOnce.Do(func() {
		close(a.stopCh)
		a.cancelActive()
		a.mu.Lock()
		hwnd := a.hookHWND
		a.mu.Unlock()
		if hwnd != 0 {
			a.dll.HookCommand(hwnd, executor.OpStop, 0, 0, 0, 0)
		}
		a.dll.QuitUI()
		if a.capture != nil {
			a.capture.Close()
		}
		a.logInfo("shutdown", map[string]any{"reason": "completed"})
		if a.logger != nil {
			a.logger.Close()
		}
	})
}
