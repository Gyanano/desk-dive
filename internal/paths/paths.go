// Package paths resolves DeskDive runtime directories in both dev and release layouts.
package paths

import (
	"os"
	"path/filepath"
	"strings"
)

// AppRoot returns the root directory holding config.yaml, .env, .runtime/, and logs/.
// Override with DESKDIVE_ROOT when running dev builds or tests from another directory.
func AppRoot() string {
	if env := strings.TrimSpace(os.Getenv("DESKDIVE_ROOT")); env != "" {
		if abs, err := filepath.Abs(env); err == nil {
			return abs
		}
		return env
	}
	exe, err := os.Executable()
	if err == nil {
		exeDir := filepath.Dir(exe)
		if strings.EqualFold(filepath.Base(exeDir), "bin") {
			return filepath.Dir(exeDir)
		}
		return exeDir
	}
	wd, _ := os.Getwd()
	return wd
}

// BinDir returns the directory containing DeskDive.exe, desk_native.dll, and runtime DLLs.
func BinDir() string {
	exe, err := os.Executable()
	if err == nil {
		exeDir := filepath.Dir(exe)
		if exists(filepath.Join(exeDir, "desk_native.dll")) {
			return exeDir
		}
	}
	return filepath.Join(AppRoot(), "bin")
}

func RuntimeDir() string { return filepath.Join(AppRoot(), ".runtime") }
func ConfigPath() string { return filepath.Join(AppRoot(), "config.yaml") }
func EnvPath() string    { return filepath.Join(AppRoot(), ".env") }
func LogDir() string     { return filepath.Join(AppRoot(), "logs") }

func exists(p string) bool {
	_, err := os.Stat(p)
	return err == nil
}
