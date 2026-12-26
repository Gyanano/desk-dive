// Package executor implements pure-Go Windows desktop actuation (windows, clipboard, launch, input).
package executor

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"

	"deskdive/internal/native"
)

// Hook opcodes matching app/native/hooks.cpp Command enum (WM_APP + op).
const (
	OpArm          = 1
	OpEnd          = 2
	OpMove         = 3
	OpClick        = 4
	OpTestEscape   = 5
	OpTestMotion   = 6
	OpTestInjected = 7
	OpStop         = 8
	OpChord        = 9
	OpCharacter    = 10
	OpWheel        = 11
	OpDragDown     = 12
	OpDragUp       = 13
	OpPause        = 14
	OpAudioMode    = 15
)

var (
	user32                     = windows.NewLazySystemDLL("user32.dll")
	shell32                    = windows.NewLazySystemDLL("shell32.dll")
	kernel32                   = windows.NewLazySystemDLL("kernel32.dll")
	dwmapi                     = windows.NewLazySystemDLL("dwmapi.dll")
	procEnumWindows            = user32.NewProc("EnumWindows")
	procDwmGetWindowAttribute  = dwmapi.NewProc("DwmGetWindowAttribute")
	procIsWindowVisible        = user32.NewProc("IsWindowVisible")
	procGetWindowTextW         = user32.NewProc("GetWindowTextW")
	procGetWindowTextLengthW   = user32.NewProc("GetWindowTextLengthW")
	procGetForegroundWindow    = user32.NewProc("GetForegroundWindow")
	procSetForegroundWindow    = user32.NewProc("SetForegroundWindow")
	procShowWindow             = user32.NewProc("ShowWindow")
	procIsIconic               = user32.NewProc("IsIconic")
	procPostMessageW           = user32.NewProc("PostMessageW")
	procGetWindowThreadPID     = user32.NewProc("GetWindowThreadProcessId")
	procGetWindowRect          = user32.NewProc("GetWindowRect")
	procOpenClipboard          = user32.NewProc("OpenClipboard")
	procCloseClipboard         = user32.NewProc("CloseClipboard")
	procEmptyClipboard         = user32.NewProc("EmptyClipboard")
	procSetClipboardData       = user32.NewProc("SetClipboardData")
	procGetClipboardData       = user32.NewProc("GetClipboardData")
	procRegisterClipboardFmtW  = user32.NewProc("RegisterClipboardFormatW")
	procGlobalAlloc            = kernel32.NewProc("GlobalAlloc")
	procGlobalLock             = kernel32.NewProc("GlobalLock")
	procGlobalUnlock           = kernel32.NewProc("GlobalUnlock")
	procShellExecuteW          = shell32.NewProc("ShellExecuteW")
)

const (
	wmClose       = 0x0010
	swRestore     = 9
	swMinimize    = 6
	swShowNormal  = 1
	cfUnicodeText = 13
	gmemMoveable  = 0x0002
	dwmwaCloaked  = 14
)

type WindowInfo struct {
	HWND    uintptr
	Title   string
	Process string
	PID     uint32
}

type rect struct {
	Left, Top, Right, Bottom int32
}

func windowTitle(hwnd uintptr) string {
	n, _, _ := procGetWindowTextLengthW.Call(hwnd)
	if n <= 0 {
		return ""
	}
	buf := make([]uint16, n+1)
	procGetWindowTextW.Call(hwnd, uintptr(unsafe.Pointer(&buf[0])), uintptr(len(buf)))
	return windows.UTF16ToString(buf)
}

func processName(pid uint32) string {
	if pid == 0 {
		return ""
	}
	h, err := windows.OpenProcess(windows.PROCESS_QUERY_LIMITED_INFORMATION, false, pid)
	if err != nil {
		return ""
	}
	defer windows.CloseHandle(h)
	buf := make([]uint16, 260)
	sz := uint32(len(buf))
	if err := windows.QueryFullProcessImageName(h, 0, &buf[0], &sz); err != nil {
		return ""
	}
	return filepath.Base(windows.UTF16ToString(buf[:sz]))
}

func ForegroundWindow() WindowInfo {
	hwnd, _, _ := procGetForegroundWindow.Call()
	if hwnd == 0 {
		return WindowInfo{}
	}
	var pid uint32
	procGetWindowThreadPID.Call(hwnd, uintptr(unsafe.Pointer(&pid)))
	return WindowInfo{
		HWND:    hwnd,
		Title:   windowTitle(hwnd),
		Process: processName(pid),
		PID:     pid,
	}
}

var (
	enumMu      sync.Mutex
	enumOnce    sync.Once
	enumCB      uintptr
	enumSelfPID uint32
	enumResults []WindowInfo
)

func initEnumCallback() uintptr {
	enumOnce.Do(func() {
		enumCB = syscall.NewCallback(func(hwnd, _ uintptr) uintptr {
			vis, _, _ := procIsWindowVisible.Call(hwnd)
			if vis == 0 {
				return 1
			}
			var pid uint32
			procGetWindowThreadPID.Call(hwnd, uintptr(unsafe.Pointer(&pid)))
			if pid == enumSelfPID {
				return 1
			}
			var rc rect
			procGetWindowRect.Call(hwnd, uintptr(unsafe.Pointer(&rc)))
			if rc.Right-rc.Left < 100 || rc.Bottom-rc.Top < 80 {
				return 1
			}
			title := strings.TrimSpace(windowTitle(hwnd))
			if title == "" {
				return 1
			}
			enumResults = append(enumResults, WindowInfo{
				HWND:    hwnd,
				Title:   title,
				Process: processName(pid),
				PID:     pid,
			})
			return 1
		})
	})
	return enumCB
}

func EnumOpenWindows(selfPID uint32) []WindowInfo {
	cb := initEnumCallback()
	enumMu.Lock()
	defer enumMu.Unlock()
	enumSelfPID = selfPID
	enumResults = nil
	procEnumWindows.Call(cb, 0)
	out := make([]WindowInfo, len(enumResults))
	copy(out, enumResults)
	enumResults = nil
	return out
}

func isWindowCloaked(hwnd uintptr) bool {
	var cloaked uint32
	hr, _, _ := procDwmGetWindowAttribute.Call(
		hwnd,
		dwmwaCloaked,
		uintptr(unsafe.Pointer(&cloaked)),
		unsafe.Sizeof(cloaked),
	)
	return hr == 0 && cloaked != 0
}

var (
	voiceTypingMu     sync.Mutex
	voiceTypingOnce   sync.Once
	voiceTypingCB     uintptr
	voiceTypingActive bool
)

func initVoiceTypingCallback() uintptr {
	voiceTypingOnce.Do(func() {
		voiceTypingCB = syscall.NewCallback(func(hwnd, _ uintptr) uintptr {
			vis, _, _ := procIsWindowVisible.Call(hwnd)
			if vis == 0 || isWindowCloaked(hwnd) {
				return 1
			}
			var rc rect
			procGetWindowRect.Call(hwnd, uintptr(unsafe.Pointer(&rc)))
			w := rc.Right - rc.Left
			h := rc.Bottom - rc.Top
			if w < 80 || h < 32 {
				return 1
			}
			var pid uint32
			procGetWindowThreadPID.Call(hwnd, uintptr(unsafe.Pointer(&pid)))
			proc := strings.ToLower(processName(pid))
			title := strings.ToLower(strings.TrimSpace(windowTitle(hwnd)))

			matched := false
			if proc == "textinputhost.exe" && w <= 640 && h <= 480 {
				matched = true
			} else if proc == "voiceaccess.exe" {
				matched = true
			} else if title != "" {
				for _, kw := range []string{"voice typing", "语音输入", "语音听写", "voice access", "语音访问", "dictation"} {
					if strings.Contains(title, kw) {
						matched = true
						break
					}
				}
			}
			if matched {
				voiceTypingActive = true
				return 0
			}
			return 1
		})
	})
	return voiceTypingCB
}

// IsSystemVoiceTypingActive reports whether Windows Voice Typing (Win+H) or Voice Access is visibly open.
func IsSystemVoiceTypingActive() bool {
	cb := initVoiceTypingCallback()
	voiceTypingMu.Lock()
	defer voiceTypingMu.Unlock()
	voiceTypingActive = false
	procEnumWindows.Call(cb, 0)
	return voiceTypingActive
}

func findWindow(substr string, selfPID uint32) (WindowInfo, bool) {
	q := strings.ToLower(strings.TrimSpace(substr))
	if q == "" {
		return ForegroundWindow(), true
	}
	wins := EnumOpenWindows(selfPID)
	for _, w := range wins {
		if strings.Contains(strings.ToLower(w.Title), q) || strings.Contains(strings.ToLower(w.Process), q) {
			return w, true
		}
	}
	return WindowInfo{}, false
}

func FocusWindow(substr string, selfPID uint32) error {
	w, ok := findWindow(substr, selfPID)
	if !ok || w.HWND == 0 {
		return fmt.Errorf("window not found: %s", substr)
	}
	iconic, _, _ := procIsIconic.Call(w.HWND)
	if iconic != 0 {
		procShowWindow.Call(w.HWND, swRestore)
	}
	procSetForegroundWindow.Call(w.HWND)
	return nil
}

func CloseWindow(substr string, selfPID uint32) error {
	w, ok := findWindow(substr, selfPID)
	if !ok || w.HWND == 0 {
		return fmt.Errorf("window not found: %s", substr)
	}
	procPostMessageW.Call(w.HWND, wmClose, 0, 0)
	return nil
}

func MinimizeWindow(substr string, selfPID uint32) error {
	w, ok := findWindow(substr, selfPID)
	if !ok || w.HWND == 0 {
		return fmt.Errorf("window not found: %s", substr)
	}
	procShowWindow.Call(w.HWND, swMinimize)
	return nil
}

func ShellExecute(verb, target string) error {
	v, err := windows.UTF16PtrFromString(verb)
	if err != nil {
		return err
	}
	t, err := windows.UTF16PtrFromString(target)
	if err != nil {
		return err
	}
	r, _, _ := procShellExecuteW.Call(0, uintptr(unsafe.Pointer(v)), uintptr(unsafe.Pointer(t)), 0, 0, swShowNormal)
	if r <= 32 {
		return fmt.Errorf("ShellExecuteW(%s) failed: %d", target, r)
	}
	return nil
}

func OpenURL(rawURL string) error {
	u := strings.TrimSpace(rawURL)
	if u == "" {
		return errors.New("empty URL")
	}
	if !strings.HasPrefix(u, "http://") && !strings.HasPrefix(u, "https://") {
		u = "https://" + u
	}
	return ShellExecute("open", u)
}

func lookupAppPath(name string) string {
	candidates := []string{name}
	if !strings.HasSuffix(strings.ToLower(name), ".exe") {
		candidates = append(candidates, name+".exe")
	}
	roots := []registry.Key{registry.CURRENT_USER, registry.LOCAL_MACHINE}
	for _, root := range roots {
		for _, c := range candidates {
			k, err := registry.OpenKey(root, `SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\`+c, registry.QUERY_VALUE)
			if err == nil {
				val, _, err := k.GetStringValue("")
				k.Close()
				if err == nil && strings.TrimSpace(val) != "" {
					return strings.Trim(strings.TrimSpace(val), `"`)
				}
			}
		}
	}
	// Scan Start Menu and Desktop shortcuts.
	var dirs []string
	for _, env := range []string{"USERPROFILE", "PUBLIC"} {
		if b := os.Getenv(env); b != "" {
			dirs = append(dirs, filepath.Join(b, "Desktop"))
		}
	}
	if ad := os.Getenv("APPDATA"); ad != "" {
		dirs = append(dirs, filepath.Join(ad, `Microsoft\Windows\Start Menu\Programs`))
	}
	if pd := os.Getenv("PROGRAMDATA"); pd != "" {
		dirs = append(dirs, filepath.Join(pd, `Microsoft\Windows\Start Menu\Programs`))
	}
	q := strings.ToLower(strings.TrimSuffix(name, ".exe"))
	for _, d := range dirs {
		var hit string
		_ = filepath.WalkDir(d, func(p string, e os.DirEntry, err error) error {
			if err != nil || e.IsDir() || hit != "" {
				return nil
			}
			ext := strings.ToLower(filepath.Ext(e.Name()))
			if ext != ".lnk" && ext != ".url" {
				return nil
			}
			stem := strings.ToLower(strings.TrimSuffix(e.Name(), ext))
			if stem == q || strings.Contains(stem, q) {
				hit = p
				return filepath.SkipAll
			}
			return nil
		})
		if hit != "" {
			return hit
		}
	}
	return ""
}

func OpenApp(name string) error {
	target := strings.TrimSpace(name)
	if target == "" {
		return errors.New("empty app name")
	}
	if strings.HasPrefix(target, "http://") || strings.HasPrefix(target, "https://") {
		return OpenURL(target)
	}
	if resolved := lookupAppPath(target); resolved != "" {
		return ShellExecute("open", resolved)
	}
	if p, err := exec.LookPath(target); err == nil {
		return ShellExecute("open", p)
	}
	return ShellExecute("open", target)
}

func GetClipboard() string {
	r, _, _ := procOpenClipboard.Call(0)
	if r == 0 {
		return ""
	}
	defer procCloseClipboard.Call()
	h, _, _ := procGetClipboardData.Call(cfUnicodeText)
	if h == 0 {
		return ""
	}
	ptr, _, _ := procGlobalLock.Call(h)
	if ptr == 0 {
		return ""
	}
	defer procGlobalUnlock.Call(h)
	// Read up to 64k UTF-16 code units.
	u16 := unsafe.Slice((*uint16)(unsafe.Pointer(ptr)), 65536)
	end := 0
	for end < len(u16) && u16[end] != 0 {
		end++
	}
	return windows.UTF16ToString(u16[:end])
}

func SetClipboard(text string) error {
	u16, err := windows.UTF16FromString(text)
	if err != nil {
		return err
	}
	byteLen := uintptr(len(u16) * 2)
	r, _, _ := procOpenClipboard.Call(0)
	if r == 0 {
		return errors.New("OpenClipboard failed")
	}
	defer procCloseClipboard.Call()
	procEmptyClipboard.Call()

	hMem, _, _ := procGlobalAlloc.Call(gmemMoveable, byteLen)
	if hMem == 0 {
		return errors.New("GlobalAlloc failed")
	}
	ptr, _, _ := procGlobalLock.Call(hMem)
	if ptr == 0 {
		return errors.New("GlobalLock failed")
	}
	dst := unsafe.Slice((*uint16)(unsafe.Pointer(ptr)), len(u16))
	copy(dst, u16)
	procGlobalUnlock.Call(hMem)
	procSetClipboardData.Call(cfUnicodeText, hMem)

	// Mark ownership with DeskDive.PasteOwner format.
	fmtName, _ := windows.UTF16PtrFromString("DeskDive.PasteOwner")
	fmtID, _, _ := procRegisterClipboardFmtW.Call(uintptr(unsafe.Pointer(fmtName)))
	if fmtID != 0 {
		hm, _, _ := procGlobalAlloc.Call(gmemMoveable, 1)
		if hm != 0 {
			procSetClipboardData.Call(fmtID, hm)
		}
	}
	return nil
}

var vkMap = map[string]int{
	"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "super": 0x5B,
	"enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
	"backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
	"home": 0x24, "end": 0x23, "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
	"left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
	"f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
	"f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}

func ResolveVK(name string) (int, bool) {
	k := strings.ToLower(strings.TrimSpace(name))
	if v, ok := vkMap[k]; ok {
		return v, true
	}
	if len(k) == 1 {
		ch := k[0]
		if ch >= 'a' && ch <= 'z' {
			return int(ch - 'a' + 'A'), true
		}
		if ch >= '0' && ch <= '9' {
			return int(ch), true
		}
	}
	return 0, false
}

// InputDriver wraps hook-guarded SendInput commands via desk_native.dll.
type InputDriver struct {
	mu       sync.Mutex
	dll      *native.DLL
	hwnd     uintptr
	nextID   int
	curLease int
}

func NewInputDriver(dll *native.DLL) *InputDriver {
	return &InputDriver{dll: dll}
}

func (d *InputDriver) SetHWND(hwnd uintptr) {
	d.mu.Lock()
	d.hwnd = hwnd
	d.mu.Unlock()
}

func (d *InputDriver) cmd(op, lease, x, y int, focus uintptr) int {
	d.mu.Lock()
	hwnd := d.hwnd
	d.mu.Unlock()
	if d.dll == nil || hwnd == 0 {
		return -1
	}
	return d.dll.HookCommand(hwnd, op, lease, x, y, focus)
}

func (d *InputDriver) ArmLease() (int, bool) {
	d.mu.Lock()
	d.nextID++
	id := d.nextID
	d.mu.Unlock()
	if d.cmd(OpArm, id, 0, 0, 0) != 1 {
		return 0, false
	}
	d.mu.Lock()
	d.curLease = id
	d.mu.Unlock()
	return id, true
}

func (d *InputDriver) EndLease(lease int) {
	if lease > 0 {
		d.cmd(OpEnd, lease, 0, 0, 0)
	}
	d.mu.Lock()
	if d.curLease == lease {
		d.curLease = 0
	}
	d.mu.Unlock()
}

func (d *InputDriver) Move(lease, x, y int) bool {
	return d.cmd(OpMove, lease, x, y, 0) == 1
}

func (d *InputDriver) Click(lease, x, y int, right bool) bool {
	if !d.Move(lease, x, y) {
		return false
	}
	time.Sleep(18 * time.Millisecond)
	btn := 0
	if right {
		btn = 1
	}
	return d.cmd(OpClick, lease, btn, 0, 0) == 1
}

func (d *InputDriver) DoubleClick(lease, x, y int) bool {
	if !d.Click(lease, x, y, false) {
		return false
	}
	time.Sleep(55 * time.Millisecond)
	return d.cmd(OpClick, lease, 0, 0, 0) == 1
}

func (d *InputDriver) Drag(lease, x1, y1, x2, y2 int) bool {
	if !d.Move(lease, x1, y1) {
		return false
	}
	time.Sleep(25 * time.Millisecond)
	if d.cmd(OpDragDown, lease, 0, 0, 0) != 1 {
		return false
	}
	steps := 8
	for i := 1; i <= steps; i++ {
		nx := x1 + (x2-x1)*i/steps
		ny := y1 + (y2-y1)*i/steps
		if !d.Move(lease, nx, ny) {
			d.cmd(OpDragUp, lease, 0, 0, 0)
			return false
		}
		time.Sleep(14 * time.Millisecond)
	}
	return d.cmd(OpDragUp, lease, 0, 0, 0) == 1
}

func (d *InputDriver) Scroll(lease, delta int) bool {
	return d.cmd(OpWheel, lease, delta, 0, 0) == 1
}

func (d *InputDriver) Hotkey(lease int, keys ...string) bool {
	var vks []int
	for _, k := range keys {
		vk, ok := ResolveVK(k)
		if !ok {
			return false
		}
		vks = append(vks, vk)
	}
	if len(vks) == 0 {
		return false
	}
	for _, vk := range vks {
		if d.cmd(OpChord, lease, vk, 0, 0) != 1 {
			return false
		}
		time.Sleep(12 * time.Millisecond)
	}
	for i := len(vks) - 1; i >= 0; i-- {
		d.cmd(OpChord, lease, vks[i]|0x20000, 0, 0)
		time.Sleep(10 * time.Millisecond)
	}
	return true
}

func (d *InputDriver) TypeText(lease int, text string, enter bool) bool {
	if text != "" {
		if err := SetClipboard(text); err == nil {
			time.Sleep(20 * time.Millisecond)
			if !d.Hotkey(lease, "ctrl", "v") {
				return false
			}
			time.Sleep(40 * time.Millisecond)
		} else {
			for _, u16 := range windows.StringToUTF16(text) {
				if u16 == 0 {
					continue
				}
				d.cmd(OpCharacter, lease, int(u16), 0, 0)
				d.cmd(OpCharacter, lease, int(u16)|0x20000, 0, 0)
			}
		}
	}
	if enter {
		time.Sleep(25 * time.Millisecond)
		return d.Hotkey(lease, "enter")
	}
	return true
}
