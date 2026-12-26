// Package telemetry provides bounded rotating JSONL logging with strict PII redaction.
package telemetry

import (
	"archive/zip"
	"bytes"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"

	"deskdive/internal/config"
)

const (
	LevelDebug   = 10
	LevelInfo    = 20
	LevelWarning = 30
	LevelError   = 40
)

var levelNames = map[int]string{
	LevelDebug:   "DEBUG",
	LevelInfo:    "INFO",
	LevelWarning: "WARNING",
	LevelError:   "ERROR",
}

var nameLevels = map[string]int{
	"DEBUG":   LevelDebug,
	"INFO":    LevelInfo,
	"WARNING": LevelWarning,
	"ERROR":   LevelError,
}

var droppedKeys = map[string]struct{}{
	"asr_text": {}, "utterance": {}, "text": {}, "reply": {}, "window_title": {},
	"host": {}, "url": {}, "target": {}, "resolved": {}, "matched": {},
	"cause": {}, "detail": {}, "missing": {}, "raw": {}, "exec_pts": {},
	"pts": {}, "notices": {}, "failures": {},
}

var (
	winUserBSRe = regexp.MustCompile(`(?i)[A-Za-z]:\\Users\\[^\\/\s'"]+`)
	winUserFSRe = regexp.MustCompile(`(?i)[A-Za-z]:/Users/[^\\/\s'"]+`)
	unixHomeRe  = regexp.MustCompile(`/(?:home|Users)/[^/\s'"]+`)
	apiKeyRe    = regexp.MustCompile(`\bsk-[A-Za-z0-9_-]{8,}\b`)
	bearerRe    = regexp.MustCompile(`(?i)\bBearer\s+[A-Za-z0-9._\-]+`)
	emailRe     = regexp.MustCompile(`\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b`)
	ipv4Re      = regexp.MustCompile(`\b(?:\d{1,3}\.){3}\d{1,3}\b`)
	urlRe       = regexp.MustCompile(`\b[A-Za-z][A-Za-z0-9+.\-]*://\S+`)
)

func scrubString(s string, maxLen int) string {
	s = winUserBSRe.ReplaceAllString(s, `C:\Users\<USER>`)
	s = winUserFSRe.ReplaceAllString(s, `C:/Users/<USER>`)
	s = unixHomeRe.ReplaceAllString(s, `/home/<USER>`)
	s = bearerRe.ReplaceAllString(s, `Bearer [REDACTED]`)
	s = apiKeyRe.ReplaceAllString(s, `[REDACTED]`)
	s = urlRe.ReplaceAllString(s, `[URL]`)
	s = emailRe.ReplaceAllString(s, `[EMAIL]`)
	s = ipv4Re.ReplaceAllStringFunc(s, func(ip string) string {
		if ip == "127.0.0.1" {
			return ip
		}
		return "[IP]"
	})
	if maxLen > 0 && len(s) > maxLen {
		s = s[:maxLen] + "...[truncated]"
	}
	return s
}

func sanitizeValue(v any, maxLen int) any {
	switch x := v.(type) {
	case string:
		return scrubString(x, maxLen)
	case []any:
		limit := len(x)
		if limit > 32 {
			limit = 32
		}
		out := make([]any, 0, limit)
		for i := 0; i < limit; i++ {
			out = append(out, sanitizeValue(x[i], maxLen))
		}
		return out
	case map[string]any:
		out := make(map[string]any, len(x))
		for k, val := range x {
			if _, drop := droppedKeys[k]; drop {
				continue
			}
			out[k] = sanitizeValue(val, maxLen)
		}
		return out
	default:
		return v
	}
}

type Logger struct {
	mu        sync.Mutex
	enabled   bool
	minLevel  int
	logDir    string
	maxBytes  int64
	backups   int
	sessionID string
	file      *os.File
	curSize   int64
}

func newSessionID() string {
	b := make([]byte, 4)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

func NewLogger(logDir string, cfg config.LoggingConfig) (*Logger, error) {
	lvl := nameLevels[strings.ToUpper(cfg.Level)]
	if lvl == 0 {
		lvl = LevelInfo
	}
	maxMB := cfg.MaxMB
	if maxMB < 0.001 {
		maxMB = 2
	}
	backups := cfg.Backups
	if backups < 1 {
		backups = 3
	}
	if backups > 10 {
		backups = 10
	}
	l := &Logger{
		enabled:   cfg.Enabled,
		minLevel:  lvl,
		logDir:    logDir,
		maxBytes:  int64(maxMB * 1024 * 1024),
		backups:   backups,
		sessionID: newSessionID(),
	}
	if l.enabled {
		if err := l.openFileLocked(); err != nil {
			return l, err
		}
	}
	return l, nil
}

func (l *Logger) SetMaxBytes(n int64) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if n > 0 {
		l.maxBytes = n
	}
}

func (l *Logger) logPath() string {
	return filepath.Join(l.logDir, "usage.jsonl")
}

func (l *Logger) openFileLocked() error {
	if err := os.MkdirAll(l.logDir, 0o755); err != nil {
		return err
	}
	f, err := os.OpenFile(l.logPath(), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	info, err := f.Stat()
	if err == nil {
		l.curSize = info.Size()
	}
	l.file = f
	return nil
}

func (l *Logger) rotateLocked() {
	if l.file != nil {
		_ = l.file.Close()
		l.file = nil
	}
	base := l.logPath()
	for i := l.backups; i >= 1; i-- {
		dst := fmt.Sprintf("%s.%d", base, i)
		if i == l.backups {
			_ = os.Remove(dst)
		}
		src := base
		if i > 1 {
			src = fmt.Sprintf("%s.%d", base, i-1)
		}
		if _, err := os.Stat(src); err == nil {
			_ = os.Rename(src, dst)
		}
	}
	l.curSize = 0
	_ = l.openFileLocked()
}

func (l *Logger) Log(level int, event string, fields map[string]any) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if !l.enabled || level < l.minLevel {
		return
	}
	rec := make(map[string]any, len(fields)+4)
	for k, v := range fields {
		if _, drop := droppedKeys[k]; drop {
			continue
		}
		limit := 160
		if k == "traceback" {
			limit = 2000
		}
		rec[k] = sanitizeValue(v, limit)
	}
	rec["ts"] = float64(time.Now().UnixNano()) / 1e9
	rec["event"] = event
	rec["level"] = levelNames[level]
	if rec["level"] == "" {
		rec["level"] = "INFO"
	}
	rec["session_id"] = l.sessionID

	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(rec); err != nil {
		return
	}
	line := buf.Bytes()
	if l.file == nil {
		if err := l.openFileLocked(); err != nil {
			return
		}
	}
	if l.maxBytes > 0 && l.curSize+int64(len(line)) > l.maxBytes {
		l.rotateLocked()
	}
	if l.file != nil {
		n, _ := l.file.Write(line)
		l.curSize += int64(n)
	}
}

func (l *Logger) Info(event string, fields map[string]any)  { l.Log(LevelInfo, event, fields) }
func (l *Logger) Warn(event string, fields map[string]any)  { l.Log(LevelWarning, event, fields) }
func (l *Logger) Error(event string, fields map[string]any) { l.Log(LevelError, event, fields) }

func (l *Logger) Close() {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.file != nil {
		_ = l.file.Close()
		l.file = nil
	}
}

// ExportDiagnosticsZip writes a privacy-safe zip archive of usage.jsonl* logs and sanitized metadata.
func ExportDiagnosticsZip(logDir, outDir string, cfg config.Config) (string, error) {
	if err := os.MkdirAll(outDir, 0o755); err != nil {
		return "", err
	}
	zipPath := filepath.Join(outDir, fmt.Sprintf("deskdive-diagnostics-%d.zip", time.Now().Unix()))
	zf, err := os.Create(zipPath)
	if err != nil {
		return "", err
	}
	defer zf.Close()

	zw := zip.NewWriter(zf)
	defer zw.Close()

	meta := map[string]any{
		"input_mode": cfg.InputMode,
		"model":      cfg.Brain.Model,
		"thinking":   cfg.Brain.Thinking,
		"capture_fps": cfg.Capture.FPS,
		"log_level":  cfg.Logging.Level,
	}
	if w, err := zw.Create("meta.json"); err == nil {
		enc, _ := json.MarshalIndent(meta, "", "  ")
		_, _ = w.Write(enc)
	}

	entries, err := os.ReadDir(logDir)
	if err == nil {
		for _, e := range entries {
			if e.IsDir() || !strings.HasPrefix(e.Name(), "usage.jsonl") {
				continue
			}
			raw, err := os.ReadFile(filepath.Join(logDir, e.Name()))
			if err != nil {
				continue
			}
			if w, err := zw.Create(e.Name()); err == nil {
				_, _ = w.Write(raw)
			}
		}
	}
	if err := zw.Close(); err != nil {
		return "", err
	}
	return zipPath, nil
}
