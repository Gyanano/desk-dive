package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestLoadMergedMissingAndMinimal(t *testing.T) {
	dir := t.TempDir()
	cfg, err := LoadMerged(filepath.Join(dir, "missing.yaml"))
	if err != nil {
		t.Fatalf("missing yaml returned error: %v", err)
	}
	if cfg.InputMode != "live" || cfg.Hotkeys.Confirm != "F7" || cfg.Brain.Thinking != "disabled" {
		t.Fatalf("unexpected defaults: %+v", cfg)
	}

	minimal := filepath.Join(dir, "config.yaml")
	if err := os.WriteFile(minimal, []byte("input_mode: ptt\nbrain:\n  model: gpt-5\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	merged, err := LoadMerged(minimal)
	if err != nil {
		t.Fatal(err)
	}
	if merged.InputMode != "ptt" || merged.Brain.Model != "gpt-5" || merged.Hotkeys.Quit != "F9" {
		t.Fatalf("unexpected merged config: %+v", merged)
	}
}

func TestSaveMinimalAndEnvRoundtrip(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	if err := os.WriteFile(cfgPath, []byte("input_mode: live\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	updated, err := SaveMinimal(cfgPath, map[string]any{
		"brain": map[string]any{"model": "gemini-2.5-flash"},
		"safety": map[string]any{
			"whitelist": map[string]any{"keywords": []string{"删除临时文件"}},
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	if updated.Brain.Model != "gemini-2.5-flash" {
		t.Fatalf("model mismatch: %s", updated.Brain.Model)
	}
	raw, _ := os.ReadFile(cfgPath)
	text := string(raw)
	if !strings.Contains(text, "删除临时文件") {
		t.Fatalf("expected keyword in yaml: %s", text)
	}
	if strings.Contains(text, "pre_roll_ms") {
		t.Fatalf("hidden defaults should not be dumped: %s", text)
	}

	envPath := filepath.Join(dir, ".env")
	if err := os.WriteFile(envPath, []byte("# comment\nOTHER_KEY=keep\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := WriteEnvValue(envPath, "DEEPSEEK_API_KEY", "sk-test-123"); err != nil {
		t.Fatal(err)
	}
	if got := ReadEnvValue(envPath, "DEEPSEEK_API_KEY"); got != "sk-test-123" {
		t.Fatalf("got %q, want sk-test-123", got)
	}
	if got := ReadEnvValue(envPath, "OTHER_KEY"); got != "keep" {
		t.Fatalf("got %q, want keep", got)
	}
	if err := WriteEnvValue(envPath, "DEEPSEEK_API_KEY", "sk-test-456"); err != nil {
		t.Fatal(err)
	}
	if got := ReadEnvValue(envPath, "DEEPSEEK_API_KEY"); got != "sk-test-456" {
		t.Fatalf("got %q, want sk-test-456", got)
	}
	envRaw, _ := os.ReadFile(envPath)
	if !strings.Contains(string(envRaw), "# comment") {
		t.Fatalf("comment lost in .env: %s", string(envRaw))
	}
}
