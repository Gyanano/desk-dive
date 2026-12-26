package executor

import (
	"os"
	"testing"
)

func TestEnumOpenWindowsReusesCallback(t *testing.T) {
	pid := uint32(os.Getpid())
	for i := 0; i < 25; i++ {
		_ = EnumOpenWindows(pid)
	}
}
