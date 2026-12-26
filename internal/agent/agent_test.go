package agent

import (
	"context"
	"testing"
	"time"

	"deskdive/internal/brain"
	"deskdive/internal/config"
	"deskdive/internal/native"
	"deskdive/internal/safety"
)

type fakeEnv struct {
	actions  []safety.Action
	coords   [][2]int
	anns     []Annotation
	uia      []native.UIAElement
	confirm  bool
	clears   int
	capRes   *CaptureResult
}

func (f *fakeEnv) CaptureScreen(maxEdge, quality int) (CaptureResult, error) {
	if f.capRes != nil {
		return *f.capRes, nil
	}
	return CaptureResult{JPEG: []byte{0xFF, 0xD8, 0xFF, 0xD9}, Width: 2560, Height: 1440, ImgW: 2560, ImgH: 1440, ScreenW: 2560, ScreenH: 1440}, nil
}
func (f *fakeEnv) CaptureCrop(x1, y1, x2, y2, padPX int, drawRuler bool, quality int) ([]byte, error) {
	return []byte{0xFF, 0xD8, 0xFF, 0xD9}, nil
}
func (f *fakeEnv) QueryUIA() []native.UIAElement           { return f.uia }
func (f *fakeEnv) OCRROI(x1, y1, x2, y2 int) []native.OCRBox { return nil }
func (f *fakeEnv) ForegroundTitle() string                  { return "桌面" }
func (f *fakeEnv) OpenWindows() []brain.WindowSummary       { return nil }
func (f *fakeEnv) ExecuteAction(act safety.Action, x1, y1, x2, y2, delta int) error {
	f.actions = append(f.actions, act)
	f.coords = append(f.coords, [2]int{x1, y1})
	return nil
}
func (f *fakeEnv) GetClipboard() string          { return "clip" }
func (f *fakeEnv) SetClipboard(text string) error { return nil }
func (f *fakeEnv) SetAnnotations(anns []Annotation) {
	f.anns = append([]Annotation(nil), anns...)
}
func (f *fakeEnv) ClearAnnotations() { f.clears++; f.anns = nil }
func (f *fakeEnv) WaitConfirmation(ctx context.Context, reason string) bool {
	return f.confirm
}

type fakeBrain struct {
	plans []brain.Plan
	idx   int
}

func (b *fakeBrain) RequestPlan(ctx context.Context, messages []brain.Message) (brain.Plan, string, error) {
	p := b.plans[b.idx]
	if b.idx+1 < len(b.plans) {
		b.idx++
	}
	return p, `{"status":"` + p.Status + `"}`, nil
}

func TestEvalScriptSafeAndBlocksImports(t *testing.T) {
	var seen []string
	err := EvalScript(`
# find and click
box = find_element("QQ")
click((box[0], box[1]))
type_into((100, 200), "hello", enter=True)
`, func(c Call) (any, error) {
		seen = append(seen, c.Name)
		if c.Name == "find_element" {
			return []any{float64(50), float64(60), float64(90), float64(100)}, nil
		}
		return nil, nil
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if len(seen) != 3 || seen[0] != "find_element" || seen[1] != "click" || seen[2] != "type_into" {
		t.Fatalf("unexpected call sequence: %#v", seen)
	}

	if err := EvalScript(`import os`, func(c Call) (any, error) { return nil, nil }); err == nil {
		t.Fatalf("expected import rejection")
	}
}

func TestStateMachineClosedLoopAndGroundingSnap(t *testing.T) {
	env := &fakeEnv{
		uia: []native.UIAElement{
			{Name: "飞书", Source: "desktop", X1: 420, Y1: 40, X2: 500, Y2: 120},
		},
	}
	br := &fakeBrain{
		plans: []brain.Plan{
			{Status: "act", Intent: "标注飞书", Script: `annotate_box(600, 80, 680, 160, label="飞书")`, Reply: "找到了飞书"},
		},
	}
	sm := &StateMachine{
		Brain:      br,
		Env:        env,
		Safety:     safety.FromConfig(config.Defaults().Safety),
		Memory:     NewMemory(5),
		SettleWait: 5 * time.Millisecond,
	}
	out := sm.Run(context.Background(), "帮我标出飞书")
	if out != "reply" {
		t.Fatalf("expected exact-grounded 1-turn reply, got %s", out)
	}
	if len(env.anns) != 1 || env.anns[0].X1 != 420 || env.anns[0].Y1 != 40 {
		t.Fatalf("expected UIA-snapped annotation, got %#v", env.anns)
	}
	// Memory must sanitize raw coordinates out of annotate_*.
	mem := sm.Memory.FormatContext(1)
	if len(mem) == 0 || mem == "420" {
		t.Fatalf("expected sanitized memory")
	}
}

func TestStateMachineMultiTurnActVerifyDone(t *testing.T) {
	env := &fakeEnv{}
	br := &fakeBrain{
		plans: []brain.Plan{
			{Status: "act", Intent: "打开浏览器", Script: `open_url("https://example.com")`},
			{Status: "done", Intent: "已核验", Reply: "网页已打开"},
		},
	}
	sm := &StateMachine{
		Brain:      br,
		Env:        env,
		Safety:     safety.FromConfig(config.Defaults().Safety),
		Memory:     NewMemory(5),
		SettleWait: 5 * time.Millisecond,
	}
	out := sm.Run(context.Background(), "打开 example.com")
	if out != "done" || len(env.actions) != 1 || env.actions[0].Kind != "open_url" {
		t.Fatalf("unexpected multi-turn result: out=%s actions=%#v", out, env.actions)
	}
}

func TestImageToScreenCoordinateScaling(t *testing.T) {
	env := &fakeEnv{
		capRes: &CaptureResult{
			JPEG:    []byte{0xFF, 0xD8, 0xFF, 0xD9},
			ImgW:    1920,
			ImgH:    1080,
			ScreenW: 2560,
			ScreenH: 1440,
		},
		uia: []native.UIAElement{
			{Name: "关闭", Source: "foreground", X1: 2440, Y1: 600, X2: 2480, Y2: 640},
		},
	}
	br := &fakeBrain{
		plans: []brain.Plan{
			{
				Status: "act",
				Intent: "点击弹窗关闭按钮",
				Script: `click((1845, 469))
b = find_element("关闭")
click((b[0], b[1]))`,
			},
			{Status: "done", Intent: "已完成", Reply: "已关闭"},
		},
	}
	sm := &StateMachine{
		Brain:      br,
		Env:        env,
		Safety:     safety.FromConfig(config.Defaults().Safety),
		Memory:     NewMemory(4),
		SettleWait: 5 * time.Millisecond,
	}
	out := sm.Run(context.Background(), "关掉弹窗")
	if out != "done" || len(env.coords) != 2 {
		t.Fatalf("expected 2 scaled clicks, got out=%s coords=%v", out, env.coords)
	}
	// (1845, 469) in 1920x1080 JPEG -> (2460, 625) in 2560x1440 physical screen!
	if env.coords[0] != [2]int{2460, 625} {
		t.Fatalf("expected physical (2460, 625), got %v", env.coords[0])
	}
	// find_element round-trips physical (2440, 600) -> image -> physical with <=1px rounding.
	dx := env.coords[1][0] - 2440
	dy := env.coords[1][1] - 600
	if dx < -1 || dx > 1 || dy < -1 || dy > 1 {
		t.Fatalf("expected round-tripped (2440, 600), got %v", env.coords[1])
	}
}
