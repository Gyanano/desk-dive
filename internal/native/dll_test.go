package native

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func repoRoot(t *testing.T) string {
	t.Helper()
	// tests run from internal/native
	root, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	return root
}

func TestNativeHardwareIntegration(t *testing.T) {
	root := repoRoot(t)
	binDir := filepath.Join(root, "bin")
	dll, err := Load(binDir)
	if err != nil {
		t.Fatalf("Load failed: %v", err)
	}

	// 1. Capture + JPEG + crop with ruler
	cap, err := dll.NewCapture(1920, 88)
	if err != nil {
		t.Fatalf("NewCapture failed: %v", err)
	}
	defer cap.Close()

	w, h, err := cap.Dimensions()
	if err != nil || w <= 0 || h <= 0 {
		t.Fatalf("unexpected dimensions (%d, %d): %v", w, h, err)
	}
	frame, err := cap.GrabJPEG(1920, 85)
	if err != nil {
		t.Fatalf("GrabJPEG failed: %v", err)
	}
	if len(frame.Data) < 1024 || frame.Data[0] != 0xFF || frame.Data[1] != 0xD8 ||
		frame.Data[len(frame.Data)-2] != 0xFF || frame.Data[len(frame.Data)-1] != 0xD9 {
		t.Fatalf("invalid JPEG buffer (len=%d)", len(frame.Data))
	}
	crop, err := cap.GrabCropJPEG(100, 100, 420, 300, 120, true, 85)
	if err != nil {
		t.Fatalf("GrabCropJPEG failed: %v", err)
	}
	if len(crop) < 512 || crop[0] != 0xFF || crop[1] != 0xD8 {
		t.Fatalf("invalid crop JPEG (len=%d)", len(crop))
	}
	t.Logf("Capture OK: screen=%dx%d img=%dx%d jpeg=%dB hdr=%v crop=%dB", frame.ScreenWidth, frame.ScreenHeight, frame.ImgWidth, frame.ImgHeight, len(frame.Data), frame.HDRActive, len(crop))

	// 2. Native Windows UIA
	items, err := dll.QueryUIA(uint32(os.Getpid()))
	if err != nil {
		t.Fatalf("QueryUIA failed: %v", err)
	}
	if len(items) == 0 {
		t.Fatalf("expected >0 live UIA elements")
	}
	t.Logf("UIA OK: %d elements (sample: %q @ %s)", len(items), items[0].Name, items[0].Source)

	// 3. Native WinRT OCR ROI
	ocrBoxes, err := dll.OCRROI(cap, 0, 0, w/2, h/2)
	if err != nil {
		t.Fatalf("OCRROI failed: %v", err)
	}
	t.Logf("WinRT OCR OK: %d lines in top-left quadrant", len(ocrBoxes))

	// 4. WASAPI microphone
	audio, err := dll.NewAudio()
	if err != nil {
		t.Fatalf("NewAudio failed: %v", err)
	}
	defer audio.Close()
	if err := audio.Start(); err != nil {
		t.Logf("WASAPI start skipped (no active mic?): %v", err)
	} else {
		time.Sleep(150 * time.Millisecond)
		buf := make([]int16, 4096)
		n := audio.ReadPCM16(buf)
		lvl := audio.Level()
		audio.Stop()
		t.Logf("WASAPI OK: read=%d samples level=%.4f", n, lvl)
	}

	// 5. sherpa-onnx SenseVoiceSmall INT8 + Silero VAD
	svDir := filepath.Join(root, ".runtime", "sensevoice")
	vadPath := filepath.Join(root, ".runtime", "silero_vad_16k_op15.onnx")
	if _, err := os.Stat(filepath.Join(svDir, "model.int8.onnx")); err == nil {
		asr, err := dll.NewASR(svDir, "auto", 4)
		if err != nil {
			t.Fatalf("NewASR failed: %v", err)
		}
		defer asr.Close()
		silence := make([]int16, 16000)
		text := asr.TranscribePCM16(silence, 16000)
		t.Logf("SenseVoice ASR OK: silence -> %q", text)
	} else {
		t.Logf("SenseVoice model not present at %s, skipping", svDir)
	}

	if _, err := os.Stat(vadPath); err == nil {
		vad, err := dll.NewVAD(vadPath, 0.5, 0.65, 0.25, 25.0)
		if err != nil {
			t.Fatalf("NewVAD failed: %v", err)
		}
		defer vad.Close()
		chunk := make([]int16, 512)
		detected := vad.AcceptPCM16(chunk)
		vad.Reset()
		t.Logf("Silero VAD OK: silence detected=%v", detected)
	} else {
		t.Logf("Silero VAD model not present at %s, skipping", vadPath)
	}
}
