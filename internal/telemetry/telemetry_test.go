package telemetry

import (
	"archive/zip"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"deskdive/internal/config"
)

func TestPIIRedactionAndRotation(t *testing.T) {
	dir := t.TempDir()
	cfg := config.LoggingConfig{Enabled: true, Level: "INFO", MaxMB: 0.001, Backups: 2}
	logger, err := NewLogger(dir, cfg)
	if err != nil {
		t.Fatal(err)
	}
	defer logger.Close()
	logger.SetMaxBytes(400)

	logger.Info("privacy_check", map[string]any{
		"text":         "SHOULD_BE_DROPPED",
		"window_title": "Secret Bank Tab",
		"note":         `key=sk-1234567890abcdef email=alice@example.com ip=10.20.30.40 local=127.0.0.1 path=C:\Users\Alice\secret.txt url=https://example.com/a?token=1`,
		"auth":         "Bearer abcdef.123456",
	})
	raw, err := os.ReadFile(filepath.Join(dir, "usage.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	s := string(raw)
	for _, forbidden := range []string{"SHOULD_BE_DROPPED", "Secret Bank Tab", "sk-1234567890abcdef", "alice@example.com", "10.20.30.40", "Alice", "example.com/a", "abcdef.123456"} {
		if strings.Contains(s, forbidden) {
			t.Fatalf("leaked %q in log: %s", forbidden, s)
		}
	}
	for _, expected := range []string{"[REDACTED]", "[EMAIL]", "[IP]", "127.0.0.1", `C:\\Users\\<USER>`, "[URL]"} {
		if !strings.Contains(s, expected) {
			t.Fatalf("missing expected redaction marker %q in log: %s", expected, s)
		}
	}

	// Force rotation
	for i := 0; i < 12; i++ {
		logger.Info("rot_test", map[string]any{"padding": strings.Repeat("x", 90), "i": i})
	}
	logger.Close()

	if _, err := os.Stat(filepath.Join(dir, "usage.jsonl.1")); err != nil {
		t.Fatalf("expected rotated usage.jsonl.1: %v", err)
	}
	if _, err := os.Stat(filepath.Join(dir, "usage.jsonl.3")); err == nil {
		t.Fatalf("backup count exceeded: usage.jsonl.3 should not exist")
	}

	outDir := filepath.Join(dir, "out")
	zipPath, err := ExportDiagnosticsZip(dir, outDir, config.Defaults())
	if err != nil {
		t.Fatal(err)
	}
	zr, err := zip.OpenReader(zipPath)
	if err != nil {
		t.Fatal(err)
	}
	defer zr.Close()
	hasMeta := false
	hasLog := false
	for _, f := range zr.File {
		if f.Name == "meta.json" {
			hasMeta = true
		}
		if f.Name == "usage.jsonl" {
			hasLog = true
		}
	}
	if !hasMeta || !hasLog {
		t.Fatalf("zip missing expected entries: meta=%v log=%v", hasMeta, hasLog)
	}
}
