package autostart

import (
	"fmt"
	"os"
	"testing"
)

type memStore struct {
	data map[string]string
}

func (m *memStore) GetString(name string) (string, bool, error) {
	v, ok := m.data[name]
	return v, ok, nil
}

func (m *memStore) SetString(name, value string) error {
	m.data[name] = value
	return nil
}

func (m *memStore) Delete(name string) error {
	delete(m.data, name)
	return nil
}

func TestRegistryToggleMocked(t *testing.T) {
	st := &memStore{data: map[string]string{}}
	if en, err := IsEnabled(st, DefaultValueName); err != nil || en {
		t.Fatalf("expected initially disabled, got (%v, %v)", en, err)
	}
	if en, err := SetEnabled(st, DefaultValueName, false, `C:\Apps\desk-dive.exe`); err != nil || en {
		t.Fatalf("expected idempotent disable, got (%v, %v)", en, err)
	}
	if en, err := SetEnabled(st, DefaultValueName, true, `C:\Apps\desk-dive.exe`); err != nil || !en {
		t.Fatalf("expected enabled, got (%v, %v)", en, err)
	}
	cmd, err := GetCommand(st, DefaultValueName)
	if err != nil || cmd != `"C:\Apps\desk-dive.exe"` {
		t.Fatalf("unexpected command: %q (%v)", cmd, err)
	}
	if en, err := SetEnabled(st, DefaultValueName, false, ""); err != nil || en {
		t.Fatalf("expected disabled, got (%v, %v)", en, err)
	}
}

func TestSingleInstanceMutex(t *testing.T) {
	name := fmt.Sprintf(`Local\DeskDiveGoTestMutex_%d`, os.Getpid())
	h1, err := AcquireSingleInstance(name)
	if err != nil || h1 == 0 {
		t.Fatalf("expected primary handle, got (%v, %v)", h1, err)
	}
	h2, err := AcquireSingleInstance(name)
	if err != nil || h2 != 0 {
		if h2 != 0 {
			ReleaseSingleInstance(h2)
		}
		t.Fatalf("expected duplicate rejection (0, nil), got (%v, %v)", h2, err)
	}
	ReleaseSingleInstance(h1)

	h3, err := AcquireSingleInstance(name)
	if err != nil || h3 == 0 {
		t.Fatalf("expected re-acquire success, got (%v, %v)", h3, err)
	}
	ReleaseSingleInstance(h3)
}
