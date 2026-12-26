// Package autostart manages Windows login auto-start (HKCU\...\Run) and single-instance mutex locking.
package autostart

import (
	"errors"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

const (
	RunSubkey          = `Software\Microsoft\Windows\CurrentVersion\Run`
	DefaultValueName   = "DeskDive"
	DefaultMutexName   = `Local\DeskDiveSingleInstance`
)

// Store abstracts registry access so unit tests never touch the real HKCU Run key.
type Store interface {
	GetString(name string) (string, bool, error)
	SetString(name, value string) error
	Delete(name string) error
}

type winRegistryStore struct {
	subkey string
}

func (s winRegistryStore) GetString(name string) (string, bool, error) {
	k, err := registry.OpenKey(registry.CURRENT_USER, s.subkey, registry.QUERY_VALUE)
	if err != nil {
		if errors.Is(err, registry.ErrNotExist) {
			return "", false, nil
		}
		return "", false, err
	}
	defer k.Close()
	val, _, err := k.GetStringValue(name)
	if err != nil {
		if errors.Is(err, registry.ErrNotExist) {
			return "", false, nil
		}
		return "", false, err
	}
	return strings.TrimSpace(val), val != "", nil
}

func (s winRegistryStore) SetString(name, value string) error {
	k, _, err := registry.CreateKey(registry.CURRENT_USER, s.subkey, registry.SET_VALUE)
	if err != nil {
		return err
	}
	defer k.Close()
	return k.SetStringValue(name, value)
}

func (s winRegistryStore) Delete(name string) error {
	k, err := registry.OpenKey(registry.CURRENT_USER, s.subkey, registry.SET_VALUE)
	if err != nil {
		if errors.Is(err, registry.ErrNotExist) {
			return nil
		}
		return err
	}
	defer k.Close()
	if err := k.DeleteValue(name); err != nil && !errors.Is(err, registry.ErrNotExist) {
		return err
	}
	return nil
}

// Command returns the quoted executable path for HKCU\...\Run.
func Command(exePath string) string {
	if exePath == "" {
		exePath, _ = os.Executable()
	}
	abs, err := filepath.Abs(exePath)
	if err == nil {
		exePath = abs
	}
	return `"` + exePath + `"`
}

func IsEnabled(store Store, valueName string) (bool, error) {
	if store == nil {
		store = winRegistryStore{subkey: RunSubkey}
	}
	if valueName == "" {
		valueName = DefaultValueName
	}
	val, ok, err := store.GetString(valueName)
	return ok && strings.TrimSpace(val) != "", err
}

func GetCommand(store Store, valueName string) (string, error) {
	if store == nil {
		store = winRegistryStore{subkey: RunSubkey}
	}
	if valueName == "" {
		valueName = DefaultValueName
	}
	val, ok, err := store.GetString(valueName)
	if err != nil || !ok {
		return "", err
	}
	return val, nil
}

func SetEnabled(store Store, valueName string, enabled bool, exePath string) (bool, error) {
	if store == nil {
		store = winRegistryStore{subkey: RunSubkey}
	}
	if valueName == "" {
		valueName = DefaultValueName
	}
	if enabled {
		if err := store.SetString(valueName, Command(exePath)); err != nil {
			return false, err
		}
	} else {
		if err := store.Delete(valueName); err != nil {
			return false, err
		}
	}
	return IsEnabled(store, valueName)
}

// AcquireSingleInstance acquires a named Win32 mutex.
// Returns (0, nil) when another instance already owns the mutex.
func AcquireSingleInstance(name string) (windows.Handle, error) {
	if name == "" {
		name = DefaultMutexName
	}
	ptr, err := windows.UTF16PtrFromString(name)
	if err != nil {
		return 0, err
	}
	h, err := windows.CreateMutex(nil, false, ptr)
	if err != nil {
		if errors.Is(err, windows.ERROR_ALREADY_EXISTS) {
			if h != 0 {
				_ = windows.CloseHandle(h)
			}
			return 0, nil
		}
		return 0, err
	}
	return h, nil
}

// ReleaseSingleInstance closes a handle returned by AcquireSingleInstance.
func ReleaseSingleInstance(h windows.Handle) {
	if h != 0 {
		_ = windows.CloseHandle(h)
	}
}
