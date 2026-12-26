// Package config handles DeskDive YAML defaults, deep-merge loading, minimal saving, and .env helpers.
package config

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"

	"gopkg.in/yaml.v3"
)

type AudioConfig struct {
	Device              *int    `yaml:"device,omitempty" json:"device,omitempty"`
	PreRollMS           int     `yaml:"pre_roll_ms" json:"pre_roll_ms"`
	SilenceMS           int     `yaml:"silence_ms" json:"silence_ms"`
	Threshold           float64 `yaml:"threshold" json:"threshold"`
	MaxSeconds          int     `yaml:"max_seconds" json:"max_seconds"`
	TurnHoldMS          int     `yaml:"turn_hold_ms" json:"turn_hold_ms"`
	ContinuationGraceMS int     `yaml:"continuation_grace_ms" json:"continuation_grace_ms"`
	MergeWindowMS       int     `yaml:"merge_window_ms" json:"merge_window_ms"`
}

type CaptureConfig struct {
	Backend     string `yaml:"backend" json:"backend"`
	FPS         int    `yaml:"fps" json:"fps"`
	MaxEdge     int    `yaml:"max_edge" json:"max_edge"`
	JPEGQuality int    `yaml:"jpeg_quality" json:"jpeg_quality"`
}

type WhitelistConfig struct {
	AutoApproveSafeOpenApp bool     `yaml:"auto_approve_safe_open_app" json:"auto_approve_safe_open_app"`
	Hotkeys                []string `yaml:"hotkeys" json:"hotkeys"`
	Keywords               []string `yaml:"keywords" json:"keywords"`
	Apps                   []string `yaml:"apps" json:"apps"`
	Windows                []string `yaml:"windows" json:"windows"`
}

type SafetyConfig struct {
	TakeoverPX int             `yaml:"takeover_px" json:"takeover_px"`
	PreviewMS  int             `yaml:"preview_ms" json:"preview_ms"`
	Whitelist  WhitelistConfig `yaml:"whitelist" json:"whitelist"`
}

type HotkeysConfig struct {
	Run     string `yaml:"run" json:"run"`
	Quit    string `yaml:"quit" json:"quit"`
	Confirm string `yaml:"confirm" json:"confirm"`
}

type ASRConfig struct {
	Enabled  bool   `yaml:"enabled" json:"enabled"`
	ModelDir string `yaml:"model_dir" json:"model_dir"`
	Threads  int    `yaml:"threads" json:"threads"`
	Language string `yaml:"language" json:"language"`
}

type TemporalConfig struct {
	MaxFrames      int     `yaml:"max_frames" json:"max_frames"`
	WindowS        float64 `yaml:"window_s" json:"window_s"`
	DiffThreshold  float64 `yaml:"diff_threshold" json:"diff_threshold"`
	ContextEdge    int     `yaml:"context_edge" json:"context_edge"`
	ContextQuality int     `yaml:"context_quality" json:"context_quality"`
}

type BrainConfig struct {
	URL        string `yaml:"url" json:"url"`
	Model      string `yaml:"model" json:"model"`
	APIKeyEnv  string `yaml:"api_key_env" json:"api_key_env"`
	Thinking   string `yaml:"thinking" json:"thinking"`
	TimeoutS   int    `yaml:"timeout_s" json:"timeout_s"`
	MaxTokens  int    `yaml:"max_tokens" json:"max_tokens"`
	MaxReplans int    `yaml:"max_replans" json:"max_replans"`
}

type LoggingConfig struct {
	Enabled bool    `yaml:"enabled" json:"enabled"`
	Level   string  `yaml:"level" json:"level"`
	MaxMB   float64 `yaml:"max_mb" json:"max_mb"`
	Backups int     `yaml:"backups" json:"backups"`
}

type Config struct {
	InputMode string         `yaml:"input_mode" json:"input_mode"`
	Audio     AudioConfig    `yaml:"audio" json:"audio"`
	Capture   CaptureConfig  `yaml:"capture" json:"capture"`
	Safety    SafetyConfig   `yaml:"safety" json:"safety"`
	Hotkeys   HotkeysConfig  `yaml:"hotkeys" json:"hotkeys"`
	ASR       ASRConfig      `yaml:"asr" json:"asr"`
	Temporal  TemporalConfig `yaml:"temporal" json:"temporal"`
	Brain     BrainConfig    `yaml:"brain" json:"brain"`
	Logging   LoggingConfig  `yaml:"logging" json:"logging"`
}

// Defaults returns the built-in default DeskDive configuration.
func Defaults() Config {
	return Config{
		InputMode: "live",
		Audio: AudioConfig{
			PreRollMS:           400,
			SilenceMS:           650,
			Threshold:           0.5,
			MaxSeconds:          25,
			TurnHoldMS:          2400,
			ContinuationGraceMS: 380,
			MergeWindowMS:       5000,
		},
		Capture: CaptureConfig{
			Backend:     "auto",
			FPS:         12,
			MaxEdge:     1920,
			JPEGQuality: 88,
		},
		Safety: SafetyConfig{
			TakeoverPX: 35,
			PreviewMS:  120,
			Whitelist: WhitelistConfig{
				AutoApproveSafeOpenApp: true,
				Hotkeys:                []string{},
				Keywords:               []string{},
				Apps:                   []string{},
				Windows:                []string{},
			},
		},
		Hotkeys: HotkeysConfig{
			Run:     "F8",
			Quit:    "F9",
			Confirm: "F7",
		},
		ASR: ASRConfig{
			Enabled:  true,
			ModelDir: ".runtime/sensevoice",
			Threads:  4,
			Language: "auto",
		},
		Temporal: TemporalConfig{
			MaxFrames:      5,
			WindowS:        2.0,
			DiffThreshold:  1.2,
			ContextEdge:    768,
			ContextQuality: 65,
		},
		Brain: BrainConfig{
			URL:        "https://api.deepseek.com/v1/chat/completions",
			Model:      "deepseek-flash",
			APIKeyEnv:  "DEEPSEEK_API_KEY",
			Thinking:   "disabled",
			TimeoutS:   30,
			MaxTokens:  1024,
			MaxReplans: 16,
		},
		Logging: LoggingConfig{
			Enabled: true,
			Level:   "INFO",
			MaxMB:   2,
			Backups: 3,
		},
	}
}

// LoadMerged reads a minimal or missing YAML config merged over built-in defaults.
func LoadMerged(path string) (Config, error) {
	cfg := Defaults()
	data, err := os.ReadFile(path)
	if err != nil {
		if os.IsNotExist(err) {
			return cfg, nil
		}
		return cfg, err
	}
	if len(bytes.TrimSpace(data)) == 0 {
		return cfg, nil
	}
	if err := yaml.Unmarshal(data, &cfg); err != nil {
		return cfg, err
	}
	if cfg.Safety.Whitelist.Hotkeys == nil {
		cfg.Safety.Whitelist.Hotkeys = []string{}
	}
	if cfg.Safety.Whitelist.Keywords == nil {
		cfg.Safety.Whitelist.Keywords = []string{}
	}
	if cfg.Safety.Whitelist.Apps == nil {
		cfg.Safety.Whitelist.Apps = []string{}
	}
	if cfg.Safety.Whitelist.Windows == nil {
		cfg.Safety.Whitelist.Windows = []string{}
	}
	return cfg, nil
}

func deepMergeMap(base, override map[string]any) map[string]any {
	out := make(map[string]any, len(base)+len(override))
	for k, v := range base {
		out[k] = v
	}
	for k, v := range override {
		if vMap, ok := v.(map[string]any); ok {
			if bMap, ok2 := out[k].(map[string]any); ok2 {
				out[k] = deepMergeMap(bMap, vMap)
				continue
			}
		}
		out[k] = v
	}
	return out
}

// SaveMinimal merges updates into existing minimal YAML without dumping hidden defaults.
func SaveMinimal(path string, updates map[string]any) (Config, error) {
	existing := map[string]any{}
	if data, err := os.ReadFile(path); err == nil && len(bytes.TrimSpace(data)) > 0 {
		_ = yaml.Unmarshal(data, &existing)
	}
	merged := deepMergeMap(existing, updates)
	encoded, err := yaml.Marshal(merged)
	if err != nil {
		return Defaults(), err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return Defaults(), err
	}
	if err := os.WriteFile(path, encoded, 0o600); err != nil {
		return Defaults(), err
	}
	return LoadMerged(path)
}

// ReadEnvValue reads a single KEY value from a .env file without modifying anything.
func ReadEnvValue(envPath, key string) string {
	data, err := os.ReadFile(envPath)
	if err != nil {
		return ""
	}
	for _, line := range strings.Split(string(data), "\n") {
		s := strings.TrimSpace(line)
		if s == "" || strings.HasPrefix(s, "#") {
			continue
		}
		k, v, ok := strings.Cut(s, "=")
		if !ok {
			continue
		}
		if strings.TrimSpace(k) == key {
			return strings.Trim(strings.TrimSpace(v), `"'`)
		}
	}
	return ""
}

// WriteEnvValue updates or appends KEY=value in .env while preserving comments and other keys.
func WriteEnvValue(envPath, key, value string) error {
	var lines []string
	if data, err := os.ReadFile(envPath); err == nil {
		raw := strings.ReplaceAll(string(data), "\r\n", "\n")
		raw = strings.TrimSuffix(raw, "\n")
		if raw != "" {
			lines = strings.Split(raw, "\n")
		}
	}
	newLine := key + "=" + strings.TrimSpace(value)
	replaced := false
	out := make([]string, 0, len(lines)+1)
	for _, line := range lines {
		s := strings.TrimSpace(line)
		if !replaced && s != "" && !strings.HasPrefix(s, "#") {
			if k, _, ok := strings.Cut(s, "="); ok && strings.TrimSpace(k) == key {
				out = append(out, newLine)
				replaced = true
				continue
			}
		}
		out = append(out, line)
	}
	if !replaced {
		out = append(out, newLine)
	}
	if err := os.MkdirAll(filepath.Dir(envPath), 0o755); err != nil {
		return err
	}
	return os.WriteFile(envPath, []byte(strings.Join(out, "\n")+"\n"), 0o600)
}
