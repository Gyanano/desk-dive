// DeskDive — Go + TypeScript/WebView2 + Native C++20 Direct2D/DXGI/UIA/WASAPI/Sherpa.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"deskdive/internal/autostart"
	"deskdive/internal/config"
	"deskdive/internal/native"
	"deskdive/internal/paths"
	"deskdive/internal/runtime"
	"deskdive/internal/telemetry"
)

func runSelfCheck() int {
	t0 := time.Now()
	report := map[string]any{
		"app_root": paths.AppRoot(),
		"bin_dir":  paths.BinDir(),
	}
	cfg, err := config.LoadMerged(paths.ConfigPath())
	if err != nil {
		report["config_error"] = err.Error()
		printJSON(report)
		return 1
	}
	report["input_mode"] = cfg.InputMode
	report["model"] = cfg.Brain.Model

	logger, _ := telemetry.NewLogger(paths.LogDir(), cfg.Logging)
	if logger != nil {
		defer logger.Close()
	}

	dll, err := native.Load(paths.BinDir())
	if err != nil {
		report["dll_error"] = err.Error()
		printJSON(report)
		return 1
	}

	capStart := time.Now()
	cap, err := dll.NewCapture(cfg.Capture.MaxEdge, cfg.Capture.JPEGQuality)
	if err != nil {
		report["capture_error"] = err.Error()
		printJSON(report)
		return 1
	}
	defer cap.Close()
	frame, err := cap.GrabJPEG(cfg.Capture.MaxEdge, cfg.Capture.JPEGQuality)
	if err != nil {
		report["capture_error"] = err.Error()
		printJSON(report)
		return 1
	}
	report["capture"] = map[string]any{
		"img_width":     frame.ImgWidth,
		"img_height":    frame.ImgHeight,
		"screen_width":  frame.ScreenWidth,
		"screen_height": frame.ScreenHeight,
		"jpeg_bytes":    len(frame.Data),
		"hdr_active":    frame.HDRActive,
		"ms":            time.Since(capStart).Milliseconds(),
	}

	uiaStart := time.Now()
	items, err := dll.QueryUIA(uint32(os.Getpid()))
	report["uia"] = map[string]any{"count": len(items), "error": errStr(err), "ms": time.Since(uiaStart).Milliseconds()}

	ocrStart := time.Now()
	boxes, err := dll.OCRROI(cap, 0, 0, frame.ScreenWidth/2, frame.ScreenHeight/2)
	report["ocr"] = map[string]any{"count": len(boxes), "error": errStr(err), "ms": time.Since(ocrStart).Milliseconds()}

	aud, err := dll.NewAudio()
	if err == nil {
		defer aud.Close()
		if startErr := aud.Start(); startErr == nil {
			time.Sleep(100 * time.Millisecond)
			buf := make([]int16, 2048)
			n := aud.ReadPCM16(buf)
			lvl := aud.Level()
			aud.Stop()
			report["audio"] = map[string]any{"ok": true, "samples": n, "level": lvl}
		} else {
			report["audio"] = map[string]any{"ok": false, "error": startErr.Error()}
		}
	}

	svDir := cfg.ASR.ModelDir
	if !filepath.IsAbs(svDir) {
		svDir = filepath.Join(paths.AppRoot(), svDir)
	}
	if _, err := os.Stat(filepath.Join(svDir, "model.int8.onnx")); err == nil {
		asrStart := time.Now()
		asr, err := dll.NewASR(svDir, cfg.ASR.Language, cfg.ASR.Threads)
		if err != nil {
			report["asr"] = map[string]any{"ok": false, "error": err.Error()}
		} else {
			defer asr.Close()
			_ = asr.TranscribePCM16(make([]int16, 16000), 16000)
			report["asr"] = map[string]any{"ok": true, "ms": time.Since(asrStart).Milliseconds()}
		}
	} else {
		report["asr"] = map[string]any{"ok": false, "error": "model_missing"}
	}

	vadPath := filepath.Join(paths.RuntimeDir(), "silero_vad_16k_op15.onnx")
	if _, err := os.Stat(vadPath); err == nil {
		vadStart := time.Now()
		vad, err := dll.NewVAD(vadPath, float32(cfg.Audio.Threshold), float32(cfg.Audio.SilenceMS)/1000.0, 0.25, float32(cfg.Audio.MaxSeconds))
		if err != nil {
			report["vad"] = map[string]any{"ok": false, "error": err.Error()}
		} else {
			defer vad.Close()
			_ = vad.AcceptPCM16(make([]int16, 512))
			report["vad"] = map[string]any{"ok": true, "ms": time.Since(vadStart).Milliseconds()}
		}
	} else {
		report["vad"] = map[string]any{"ok": false, "error": "model_missing"}
	}

	report["total_ms"] = time.Since(t0).Milliseconds()
	printJSON(report)
	if logger != nil {
		logger.Info("self_check", map[string]any{"total_ms": report["total_ms"]})
	}
	return 0
}

func errStr(err error) string {
	if err == nil {
		return ""
	}
	return err.Error()
}

func printJSON(v any) {
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	_ = enc.Encode(v)
}

func main() {
	selfCheck := flag.Bool("self-check", false, "Run native hardware & model self-check")
	task := flag.String("task", "", "Execute a single text instruction headlessly")
	flag.Parse()

	if *selfCheck {
		os.Exit(runSelfCheck())
	}

	h, err := autostart.AcquireSingleInstance(autostart.DefaultMutexName)
	if err != nil {
		fmt.Fprintf(os.Stderr, "single-instance mutex error: %v\n", err)
		os.Exit(1)
	}
	if h == 0 {
		// Already running — exit cleanly so repeated double-clicks do not spawn duplicates.
		os.Exit(0)
	}
	defer autostart.ReleaseSingleInstance(h)

	app, err := runtime.New()
	if err != nil {
		fmt.Fprintf(os.Stderr, "DeskDive startup failed: %v\n", err)
		os.Exit(1)
	}
	if *task != "" {
		os.Exit(app.RunTask(*task))
	}
	os.Exit(app.RunGUI())
}
