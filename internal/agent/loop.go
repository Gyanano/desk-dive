package agent

import (
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"math"
	"strings"
	"sync"
	"time"

	"deskdive/internal/brain"
	"deskdive/internal/grounding"
	"deskdive/internal/native"
	"deskdive/internal/safety"
)

type CaptureResult struct {
	JPEG      []byte
	Width     int // deprecated alias; kept for backward-compat in tests
	Height    int
	ImgW      int
	ImgH      int
	ScreenW   int
	ScreenH   int
	HDRActive bool
}

func (c *CaptureResult) normalize() {
	if c.ImgW <= 0 {
		c.ImgW = c.Width
	}
	if c.ImgH <= 0 {
		c.ImgH = c.Height
	}
	if c.ScreenW <= 0 {
		c.ScreenW = c.ImgW
	}
	if c.ScreenH <= 0 {
		c.ScreenH = c.ImgH
	}
	if c.Width <= 0 {
		c.Width = c.ImgW
	}
	if c.Height <= 0 {
		c.Height = c.ImgH
	}
}

func imgToScreen(ix, iy, imgW, imgH, scrW, scrH int) (int, int) {
	if imgW <= 0 || imgH <= 0 || scrW <= 0 || scrH <= 0 {
		return ix, iy
	}
	sx := int(math.Round(float64(ix) * float64(scrW) / float64(imgW)))
	sy := int(math.Round(float64(iy) * float64(scrH) / float64(imgH)))
	if sx < 0 {
		sx = 0
	} else if sx >= scrW {
		sx = scrW - 1
	}
	if sy < 0 {
		sy = 0
	} else if sy >= scrH {
		sy = scrH - 1
	}
	return sx, sy
}

func screenToImg(sx, sy, imgW, imgH, scrW, scrH int) (int, int) {
	if imgW <= 0 || imgH <= 0 || scrW <= 0 || scrH <= 0 {
		return sx, sy
	}
	ix := int(math.Round(float64(sx) * float64(imgW) / float64(scrW)))
	iy := int(math.Round(float64(sy) * float64(imgH) / float64(scrH)))
	return ix, iy
}

func scaleRadius(r, imgW, imgH, scrW, scrH int) int {
	if imgW <= 0 || imgH <= 0 || scrW <= 0 || scrH <= 0 {
		return r
	}
	s := (float64(scrW)/float64(imgW) + float64(scrH)/float64(imgH)) * 0.5
	nr := int(math.Round(float64(r) * s))
	if nr < 1 {
		return 1
	}
	return nr
}

// Env abstracts desktop I/O so StateMachine can be thoroughly unit-tested offline.
type Env interface {
	CaptureScreen(maxEdge, quality int) (CaptureResult, error)
	CaptureCrop(x1, y1, x2, y2, padPX int, drawRuler bool, quality int) ([]byte, error)
	QueryUIA() []native.UIAElement
	OCRROI(x1, y1, x2, y2 int) []native.OCRBox
	ForegroundTitle() string
	OpenWindows() []brain.WindowSummary
	ExecuteAction(act safety.Action, x1, y1, x2, y2 int, delta int) error
	GetClipboard() string
	SetClipboard(text string) error
	SetAnnotations(anns []Annotation)
	ClearAnnotations()
	WaitConfirmation(ctx context.Context, reason string) bool
}

type Callbacks struct {
	OnState  func(state, caption string)
	OnReply  func(text string)
	OnNotice func(text string)
	OnLog    func(event string, fields map[string]any)
}

type BrainCaller interface {
	RequestPlan(ctx context.Context, messages []brain.Message) (brain.Plan, string, error)
}

type StateMachine struct {
	Brain      BrainCaller
	Env        Env
	Safety     *safety.Policy
	Memory     *ConversationMemory
	Callbacks  Callbacks
	MaxReplans int
	MaxEdge    int
	Quality    int
	SettleWait time.Duration
}

func (sm *StateMachine) log(event string, fields map[string]any) {
	if sm.Callbacks.OnLog != nil {
		sm.Callbacks.OnLog(event, fields)
	}
}

func (sm *StateMachine) setState(state, caption string) {
	if sm.Callbacks.OnState != nil {
		sm.Callbacks.OnState(state, caption)
	}
}

func (sm *StateMachine) reply(text string) {
	if sm.Callbacks.OnReply != nil && strings.TrimSpace(text) != "" {
		sm.Callbacks.OnReply(text)
	}
}

func (sm *StateMachine) notice(text string) {
	if sm.Callbacks.OnNotice != nil && strings.TrimSpace(text) != "" {
		sm.Callbacks.OnNotice(text)
	}
}

func anchorPoint(name string, w, h int) (int, int, bool) {
	switch strings.ToLower(strings.TrimSpace(name)) {
	case "top_left":
		return w / 10, h / 10, true
	case "top_center":
		return w / 2, h / 10, true
	case "top_right":
		return w * 9 / 10, h / 10, true
	case "center_left":
		return w / 10, h / 2, true
	case "center":
		return w / 2, h / 2, true
	case "center_right":
		return w * 9 / 10, h / 2, true
	case "bottom_left":
		return w / 10, h * 9 / 10, true
	case "bottom_center":
		return w / 2, h * 9 / 10, true
	case "bottom_right":
		return w * 9 / 10, h * 9 / 10, true
	default:
		return 0, 0, false
	}
}

// Run executes the full Observe -> Act -> Observe -> Verify closed loop for an instruction.
// Returns outcome: "done", "reply", "ask_user", "cancelled", or "error".
func (sm *StateMachine) Run(ctx context.Context, instruction string) string {
	maxTurns := sm.MaxReplans
	if maxTurns <= 0 {
		maxTurns = 12
	}
	maxEdge := sm.MaxEdge
	if maxEdge <= 0 {
		maxEdge = 1920
	}
	quality := sm.Quality
	if quality <= 0 {
		quality = 88
	}
	settle := sm.SettleWait
	if settle <= 0 {
		settle = 280 * time.Millisecond
	}

	sm.setState("THINKING", "正在观察屏幕...")
	sm.Env.ClearAnnotations()

	frame, err := sm.Env.CaptureScreen(maxEdge, quality)
	if err != nil {
		sm.log("capture_failed", map[string]any{"error": err.Error()})
		sm.setState("IDLE", "")
		sm.notice("截图失败，请重试")
		return "error"
	}
	frame.normalize()

	// Prefetch Windows UIA concurrently with Turn-0 LLM HTTP call (0ms wall-clock penalty).
	var uiaMu sync.Mutex
	var uiaItems []native.UIAElement
	var uiaReady = make(chan struct{})
	go func() {
		defer close(uiaReady)
		items := sm.Env.QueryUIA()
		uiaMu.Lock()
		uiaItems = items
		uiaMu.Unlock()
	}()
	getUIA := func() []native.UIAElement {
		<-uiaReady
		uiaMu.Lock()
		defer uiaMu.Unlock()
		return uiaItems
	}

	preWin := sm.Env.ForegroundTitle()
	openWins := sm.Env.OpenWindows()
	memText := ""
	if sm.Memory != nil {
		memText = sm.Memory.FormatContext(3)
	}

	messages := []brain.Message{
		{Role: "system", Content: brain.PTCSystemPrompt},
		brain.BuildInitialObservation(brain.InitialObsParams{
			Instruction: instruction,
			ImageB64:    base64.StdEncoding.EncodeToString(frame.JPEG),
			Width:       frame.ImgW,
			Height:      frame.ImgH,
			WindowTitle: preWin,
			OpenWindows: openWins,
			MemoryText:  memText,
		}),
	}

	var executedLog []string
	var activeAnns []Annotation
	outcome := "done"
	finalReply := ""
	verifiedAnns := false

	for turn := 0; turn < maxTurns; turn++ {
		if ctx.Err() != nil {
			outcome = "cancelled"
			break
		}
		sm.setState("THINKING", fmt.Sprintf("思考中... (%d/%d)", turn+1, maxTurns))
		plan, raw, err := sm.Brain.RequestPlan(ctx, messages)
		if err != nil {
			if ctx.Err() != nil || errors.Is(err, context.Canceled) {
				outcome = "cancelled"
				break
			}
			sm.log("step_error", map[string]any{"turn": turn, "error": err.Error()})
			outcome = "error"
			sm.notice("模型请求失败，请检查 API Key 或网络")
			break
		}

		messages = append(messages, brain.Message{Role: "assistant", Content: raw})
		if plan.Reply != "" {
			finalReply = plan.Reply
		}

		drewAnns := false
		desktopActed := false
		allAnnsExact := true
		turnActions := []string{}
		aborted := false

		if strings.TrimSpace(plan.Script) != "" {
			sm.setState("ACTING", plan.Intent)
			evalErr := EvalScript(plan.Script, func(call Call) (any, error) {
				if ctx.Err() != nil {
					return nil, context.Canceled
				}
				switch call.Name {
				case "find_element":
					if len(call.Args) == 0 {
						return nil, nil
					}
					q := AsString(call.Args[0])
					var hint *grounding.Box
					if nearVal, ok := call.Kwargs["near"]; ok {
						if nx, ny, ok2 := AsPoint(nearVal); ok2 {
							sx, sy := imgToScreen(nx, ny, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
							hint = &grounding.Box{X1: sx - 10, Y1: sy - 10, X2: sx + 10, Y2: sy + 10}
						}
					}
					uia := getUIA()
					if b, ok := grounding.SnapBox(q, hint, uia, nil, frame.ScreenW, frame.ScreenH); ok {
						ix1, iy1 := screenToImg(b.X1, b.Y1, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
						ix2, iy2 := screenToImg(b.X2, b.Y2, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
						return []any{float64(ix1), float64(iy1), float64(ix2), float64(iy2)}, nil
					}
					ocr := sm.Env.OCRROI(0, 0, frame.ScreenW, frame.ScreenH)
					if b, ok := grounding.SnapBox(q, hint, uia, ocr, frame.ScreenW, frame.ScreenH); ok {
						ix1, iy1 := screenToImg(b.X1, b.Y1, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
						ix2, iy2 := screenToImg(b.X2, b.Y2, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
						return []any{float64(ix1), float64(iy1), float64(ix2), float64(iy2)}, nil
					}
					return nil, nil

				case "clear_annotations":
					activeAnns = nil
					sm.Env.ClearAnnotations()
					turnActions = append(turnActions, "clear_annotations()")
					return nil, nil

				case "annotate_box", "annotate_spotlight":
					if len(call.Args) < 4 {
						return nil, errors.New(call.Name + " expects 4 coordinates")
					}
					ix1, _ := AsInt(call.Args[0])
					iy1, _ := AsInt(call.Args[1])
					ix2, _ := AsInt(call.Args[2])
					iy2, _ := AsInt(call.Args[3])
					x1, y1 := imgToScreen(ix1, iy1, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					x2, y2 := imgToScreen(ix2, iy2, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					label := AsString(call.Kwargs["label"])
					color := AsString(call.Kwargs["color"])
					if color == "" {
						color = "white"
					}
					ttl, ok := AsInt(call.Kwargs["ttl_ms"])
					if !ok || ttl <= 0 {
						ttl = 10000
					}
					exact := false
					if label != "" && !grounding.IsGenericLabel(label) {
						hint := &grounding.Box{X1: x1, Y1: y1, X2: x2, Y2: y2}
						if snapped, ok := grounding.SnapBox(label, hint, getUIA(), nil, frame.ScreenW, frame.ScreenH); ok {
							x1, y1, x2, y2 = snapped.X1, snapped.Y1, snapped.X2, snapped.Y2
							exact = true
							sm.log("grounding_snap", map[string]any{"source": snapped.Source, "score": snapped.Score})
						} else {
							pad := 220
							ocr := sm.Env.OCRROI(max(0, x1-pad), max(0, y1-pad), min(frame.ScreenW, x2+pad), min(frame.ScreenH, y2+pad))
							if snapped, ok := grounding.SnapBox(label, hint, nil, ocr, frame.ScreenW, frame.ScreenH); ok {
								x1, y1, x2, y2 = snapped.X1, snapped.Y1, snapped.X2, snapped.Y2
								exact = true
								sm.log("grounding_snap", map[string]any{"source": snapped.Source, "score": snapped.Score})
							}
						}
					}
					kind := "box"
					if call.Name == "annotate_spotlight" {
						kind = "spotlight"
					}
					activeAnns = append(activeAnns, Annotation{
						Kind: kind, X1: x1, Y1: y1, X2: x2, Y2: y2,
						Label: label, Color: color, TTLMS: ttl, ExactGrounded: exact,
					})
					sm.Env.SetAnnotations(activeAnns)
					drewAnns = true
					if !exact {
						allAnnsExact = false
					}
					turnActions = append(turnActions, fmt.Sprintf("%s(%d,%d,%d,%d)", call.Name, x1, y1, x2, y2))
					return nil, nil

				case "annotate_circle":
					if len(call.Args) < 2 {
						return nil, errors.New("annotate_circle expects x, y")
					}
					icx, _ := AsInt(call.Args[0])
					icy, _ := AsInt(call.Args[1])
					ir := 36
					if len(call.Args) >= 3 {
						if v, ok := AsInt(call.Args[2]); ok && v > 0 {
							ir = v
						}
					}
					if v, ok := AsInt(call.Kwargs["radius"]); ok && v > 0 {
						ir = v
					}
					cx, cy := imgToScreen(icx, icy, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					r := scaleRadius(ir, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					label := AsString(call.Kwargs["label"])
					color := AsString(call.Kwargs["color"])
					if color == "" {
						color = "white"
					}
					ttl, ok := AsInt(call.Kwargs["ttl_ms"])
					if !ok || ttl <= 0 {
						ttl = 10000
					}
					exact := false
					if label != "" && !grounding.IsGenericLabel(label) {
						hint := &grounding.Box{X1: cx - r, Y1: cy - r, X2: cx + r, Y2: cy + r}
						if snapped, ok := grounding.SnapBox(label, hint, getUIA(), nil, frame.ScreenW, frame.ScreenH); ok {
							cx, cy = snapped.Center()
							bw, bh := snapped.X2-snapped.X1, snapped.Y2-snapped.Y1
							if nr := max(bw, bh)/2 + 6; nr > 18 && nr < 90 {
								r = nr
							}
							exact = true
						}
					}
					activeAnns = append(activeAnns, Annotation{
						Kind: "circle", X1: cx, Y1: cy, Radius: r,
						Label: label, Color: color, TTLMS: ttl, ExactGrounded: exact,
					})
					sm.Env.SetAnnotations(activeAnns)
					drewAnns = true
					if !exact {
						allAnnsExact = false
					}
					turnActions = append(turnActions, fmt.Sprintf("annotate_circle(%d,%d,%d)", cx, cy, r))
					return nil, nil

				case "annotate_arrow":
					if len(call.Args) < 4 {
						return nil, errors.New("annotate_arrow expects x1,y1,x2,y2")
					}
					ix1, _ := AsInt(call.Args[0])
					iy1, _ := AsInt(call.Args[1])
					ix2, _ := AsInt(call.Args[2])
					iy2, _ := AsInt(call.Args[3])
					x1, y1 := imgToScreen(ix1, iy1, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					x2, y2 := imgToScreen(ix2, iy2, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					label := AsString(call.Kwargs["label"])
					color := AsString(call.Kwargs["color"])
					if color == "" {
						color = "white"
					}
					ttl, ok := AsInt(call.Kwargs["ttl_ms"])
					if !ok || ttl <= 0 {
						ttl = 10000
					}
					activeAnns = append(activeAnns, Annotation{
						Kind: "arrow", X1: x1, Y1: y1, X2: x2, Y2: y2,
						Label: label, Color: color, TTLMS: ttl,
					})
					sm.Env.SetAnnotations(activeAnns)
					drewAnns = true
					allAnnsExact = false
					turnActions = append(turnActions, fmt.Sprintf("annotate_arrow(%d,%d,%d,%d)", x1, y1, x2, y2))
					return nil, nil

				case "annotate_label":
					if len(call.Args) < 3 {
						return nil, errors.New("annotate_label expects x,y,text")
					}
					ilx, _ := AsInt(call.Args[0])
					ily, _ := AsInt(call.Args[1])
					lx, ly := imgToScreen(ilx, ily, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					txt := AsString(call.Args[2])
					color := AsString(call.Kwargs["color"])
					if color == "" {
						color = "white"
					}
					step, _ := AsInt(call.Kwargs["step"])
					ttl, ok := AsInt(call.Kwargs["ttl_ms"])
					if !ok || ttl <= 0 {
						ttl = 10000
					}
					activeAnns = append(activeAnns, Annotation{
						Kind: "label", X1: lx, Y1: ly, Label: txt, Color: color, Step: step, TTLMS: ttl,
					})
					sm.Env.SetAnnotations(activeAnns)
					drewAnns = true
					turnActions = append(turnActions, "annotate_label(...)")
					return nil, nil

				case "wait":
					ms := 500
					if len(call.Args) > 0 {
						if v, ok := AsInt(call.Args[0]); ok {
							ms = v
						}
					}
					if ms < 0 {
						ms = 0
					}
					if ms > 10000 {
						ms = 10000
					}
					select {
					case <-ctx.Done():
						return nil, context.Canceled
					case <-time.After(time.Duration(ms) * time.Millisecond):
					}
					desktopActed = true
					turnActions = append(turnActions, fmt.Sprintf("wait(%d)", ms))
					return nil, nil

				case "wait_window", "wait_stable":
					select {
					case <-ctx.Done():
						return nil, context.Canceled
					case <-time.After(600 * time.Millisecond):
					}
					desktopActed = true
					turnActions = append(turnActions, call.Name+"()")
					return nil, nil

				case "reply":
					if len(call.Args) > 0 {
						finalReply = AsString(call.Args[0])
					}
					return nil, nil

				case "need_screen":
					desktopActed = true
					return nil, nil

				case "get_clipboard":
					return sm.Env.GetClipboard(), nil

				case "set_clipboard":
					if len(call.Args) > 0 {
						_ = sm.Env.SetClipboard(AsString(call.Args[0]))
					}
					return nil, nil

				case "open_url", "open_app", "close_window", "focus_window", "minimize_window":
					target := ""
					if len(call.Args) > 0 {
						target = AsString(call.Args[0])
					}
					act := safety.Action{Kind: call.Name, Target: target}
					if sm.needsConfirm(ctx, act, preWin, plan.Intent) {
						aborted = true
						return nil, errors.New("confirmation_denied")
					}
					if err := sm.Env.ExecuteAction(act, 0, 0, 0, 0, 0); err != nil {
						turnActions = append(turnActions, fmt.Sprintf("%s(%q) ERR:%v", call.Name, target, err))
						return nil, nil
					}
					desktopActed = true
					turnActions = append(turnActions, fmt.Sprintf("%s(%q)", call.Name, target))
					return nil, nil

				case "click", "double_click", "right_click", "move":
					if len(call.Args) == 0 {
						return nil, errors.New(call.Name + " expects point")
					}
					var ix, iy int
					var ok bool
					if ix, iy, ok = AsPoint(call.Args[0]); !ok && len(call.Args) >= 2 {
						ix, _ = AsInt(call.Args[0])
						iy, _ = AsInt(call.Args[1])
						ok = true
					}
					if !ok {
						return nil, errors.New(call.Name + " invalid point")
					}
					x, y := imgToScreen(ix, iy, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					act := safety.Action{Kind: call.Name}
					if sm.needsConfirm(ctx, act, preWin, plan.Intent) {
						aborted = true
						return nil, errors.New("confirmation_denied")
					}
					if err := sm.Env.ExecuteAction(act, x, y, 0, 0, 0); err != nil {
						turnActions = append(turnActions, fmt.Sprintf("%s(%d,%d) ERR:%v", call.Name, ix, iy, err))
						return nil, nil
					}
					desktopActed = true
					turnActions = append(turnActions, fmt.Sprintf("%s(%d,%d)", call.Name, ix, iy))
					return nil, nil

				case "move_anchor":
					if len(call.Args) == 0 {
						return nil, errors.New("move_anchor expects anchor name")
					}
					ax, ay, ok := anchorPoint(AsString(call.Args[0]), frame.ScreenW, frame.ScreenH)
					if !ok {
						return nil, errors.New("unknown anchor")
					}
					if err := sm.Env.ExecuteAction(safety.Action{Kind: "move"}, ax, ay, 0, 0, 0); err != nil {
						turnActions = append(turnActions, fmt.Sprintf("move_anchor ERR:%v", err))
						return nil, nil
					}
					desktopActed = true
					turnActions = append(turnActions, "move_anchor")
					return nil, nil

				case "drag":
					if len(call.Args) < 4 {
						return nil, errors.New("drag expects 4 ints")
					}
					ix1, _ := AsInt(call.Args[0])
					iy1, _ := AsInt(call.Args[1])
					ix2, _ := AsInt(call.Args[2])
					iy2, _ := AsInt(call.Args[3])
					x1, y1 := imgToScreen(ix1, iy1, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					x2, y2 := imgToScreen(ix2, iy2, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					act := safety.Action{Kind: "drag"}
					if sm.needsConfirm(ctx, act, preWin, plan.Intent) {
						aborted = true
						return nil, errors.New("confirmation_denied")
					}
					if err := sm.Env.ExecuteAction(act, x1, y1, x2, y2, 0); err != nil {
						turnActions = append(turnActions, fmt.Sprintf("drag(%d,%d,%d,%d) ERR:%v", ix1, iy1, ix2, iy2, err))
						return nil, nil
					}
					desktopActed = true
					turnActions = append(turnActions, fmt.Sprintf("drag(%d,%d,%d,%d)", ix1, iy1, ix2, iy2))
					return nil, nil

				case "type_text":
					if len(call.Args) == 0 {
						return nil, nil
					}
					txt := AsString(call.Args[0])
					enter := AsBool(call.Kwargs["enter"])
					act := safety.Action{Kind: "type_text", Text: txt, Enter: enter}
					if sm.needsConfirm(ctx, act, sm.Env.ForegroundTitle(), plan.Intent) {
						aborted = true
						return nil, errors.New("confirmation_denied")
					}
					if err := sm.Env.ExecuteAction(act, 0, 0, 0, 0, 0); err != nil {
						turnActions = append(turnActions, fmt.Sprintf("type_text ERR:%v", err))
						return nil, nil
					}
					desktopActed = true
					turnActions = append(turnActions, "type_text")
					return nil, nil

				case "type_into":
					if len(call.Args) < 2 {
						return nil, errors.New("type_into expects point and text")
					}
					ix, iy, ok := AsPoint(call.Args[0])
					if !ok {
						return nil, errors.New("type_into invalid point")
					}
					x, y := imgToScreen(ix, iy, frame.ImgW, frame.ImgH, frame.ScreenW, frame.ScreenH)
					txt := AsString(call.Args[1])
					enter := AsBool(call.Kwargs["enter"])
					clear := AsBool(call.Kwargs["clear"])
					act := safety.Action{Kind: "type_into", Text: txt, Enter: enter}
					if sm.needsConfirm(ctx, act, sm.Env.ForegroundTitle(), plan.Intent) {
						aborted = true
						return nil, errors.New("confirmation_denied")
					}
					if err := sm.Env.ExecuteAction(safety.Action{Kind: "click"}, x, y, 0, 0, 0); err != nil {
						turnActions = append(turnActions, fmt.Sprintf("type_into click ERR:%v", err))
						return nil, nil
					}
					if clear {
						_ = sm.Env.ExecuteAction(safety.Action{Kind: "hotkey", Keys: []string{"ctrl", "a"}}, 0, 0, 0, 0, 0)
					}
					if err := sm.Env.ExecuteAction(safety.Action{Kind: "type_text", Text: txt, Enter: enter}, 0, 0, 0, 0, 0); err != nil {
						turnActions = append(turnActions, fmt.Sprintf("type_into text ERR:%v", err))
						return nil, nil
					}
					desktopActed = true
					turnActions = append(turnActions, "type_into")
					return nil, nil

				case "hotkey":
					var keys []string
					for _, a := range call.Args {
						keys = append(keys, AsString(a))
					}
					act := safety.Action{Kind: "hotkey", Keys: keys}
					if sm.needsConfirm(ctx, act, sm.Env.ForegroundTitle(), plan.Intent) {
						aborted = true
						return nil, errors.New("confirmation_denied")
					}
					if err := sm.Env.ExecuteAction(act, 0, 0, 0, 0, 0); err != nil {
						turnActions = append(turnActions, fmt.Sprintf("hotkey(%s) ERR:%v", strings.Join(keys, "+"), err))
						return nil, nil
					}
					desktopActed = true
					turnActions = append(turnActions, "hotkey("+strings.Join(keys, "+")+")")
					return nil, nil

				case "scroll":
					delta := -360
					if len(call.Args) > 0 {
						if d, ok := AsInt(call.Args[0]); ok {
							delta = d
						}
					}
					_ = sm.Env.ExecuteAction(safety.Action{Kind: "scroll"}, 0, 0, 0, 0, delta)
					desktopActed = true
					turnActions = append(turnActions, fmt.Sprintf("scroll(%d)", delta))
					return nil, nil

				default:
					return nil, nil
				}
			})
			if evalErr != nil {
				if errors.Is(evalErr, context.Canceled) {
					outcome = "cancelled"
					break
				}
				if aborted {
					outcome = "cancelled"
					sm.notice("未通过确认，已取消执行")
					break
				}
				sm.log("annotation_script_error", map[string]any{"error": evalErr.Error()})
			}
		}

		executedLog = append(executedLog, turnActions...)

		if plan.Status == "done" {
			outcome = "done"
			break
		}
		if plan.Status == "ask_user" {
			outcome = "ask_user"
			break
		}
		if plan.Status == "reply" {
			// Mandatory Turn-0 visual self-check when annotations were drawn without exact UIA/OCR grounding.
			if drewAnns && !allAnnsExact && !verifiedAnns && turn+1 < maxTurns {
				verifiedAnns = true
				select {
				case <-ctx.Done():
					outcome = "cancelled"
				case <-time.After(settle):
				}
				if ctx.Err() != nil {
					outcome = "cancelled"
					break
				}
				nextFrame, err := sm.Env.CaptureScreen(maxEdge, quality)
				if err != nil {
					outcome = "reply"
					break
				}
				nextFrame.normalize()
				cropB64 := ""
				var cropRect [4]int
				if len(activeAnns) > 0 {
					a := activeAnns[0]
					cropRect = [4]int{
						max(0, a.X1-220), max(0, a.Y1-220),
						min(nextFrame.ScreenW, max(a.X2, a.X1+a.Radius)+220),
						min(nextFrame.ScreenH, max(a.Y2, a.Y1+a.Radius)+220),
					}
					if crop, err := sm.Env.CaptureCrop(cropRect[0], cropRect[1], cropRect[2], cropRect[3], 0, true, quality); err == nil {
						cropB64 = base64.StdEncoding.EncodeToString(crop)
					}
				}
				messages = append(messages, brain.BuildFeedbackObservation(brain.FeedbackObsParams{
					Turn:             turn + 1,
					MaxTurns:         maxTurns,
					ImageB64:         base64.StdEncoding.EncodeToString(nextFrame.JPEG),
					CropB64:          cropB64,
					CropRect:         cropRect,
					Width:            nextFrame.ImgW,
					Height:           nextFrame.ImgH,
					PreWindow:        preWin,
					PostWindow:       sm.Env.ForegroundTitle(),
					OpenWindows:      sm.Env.OpenWindows(),
					ExecutedLog:      turnActions,
					AnnotationVerify: true,
				}))
				frame = nextFrame
				continue
			}
			outcome = "reply"
			break
		}

		// status == "act": capture fresh post-action screenshot and loop for visual verification.
		if !desktopActed && !drewAnns {
			outcome = "done"
			break
		}
		select {
		case <-ctx.Done():
			outcome = "cancelled"
		case <-time.After(settle):
		}
		if ctx.Err() != nil {
			outcome = "cancelled"
			break
		}
		postFrame, err := sm.Env.CaptureScreen(maxEdge, quality)
		if err != nil {
			outcome = "error"
			break
		}
		postFrame.normalize()
		postWin := sm.Env.ForegroundTitle()
		annVerify := drewAnns && !desktopActed
		cropB64 := ""
		var cropRect [4]int
		if annVerify && !allAnnsExact && len(activeAnns) > 0 {
			a := activeAnns[0]
			cropRect = [4]int{
				max(0, a.X1-220), max(0, a.Y1-220),
				min(postFrame.ScreenW, max(a.X2, a.X1+a.Radius)+220),
				min(postFrame.ScreenH, max(a.Y2, a.Y1+a.Radius)+220),
			}
			if crop, err := sm.Env.CaptureCrop(cropRect[0], cropRect[1], cropRect[2], cropRect[3], 0, true, quality); err == nil {
				cropB64 = base64.StdEncoding.EncodeToString(crop)
			}
		}
		messages = append(messages, brain.BuildFeedbackObservation(brain.FeedbackObsParams{
			Turn:             turn + 1,
			MaxTurns:         maxTurns,
			ImageB64:         base64.StdEncoding.EncodeToString(postFrame.JPEG),
			CropB64:          cropB64,
			CropRect:         cropRect,
			Width:            postFrame.ImgW,
			Height:           postFrame.ImgH,
			PreWindow:        preWin,
			PostWindow:       postWin,
			OpenWindows:      sm.Env.OpenWindows(),
			ExecutedLog:      executedLog,
			AnnotationVerify: annVerify,
		}))
		preWin = postWin
		frame = postFrame
		if annVerify && allAnnsExact {
			outcome = "reply"
			break
		}
	}

	if sm.Memory != nil && outcome != "cancelled" {
		sm.Memory.Record(instruction, outcome, finalReply, executedLog)
	}
	if finalReply != "" && outcome != "cancelled" {
		sm.reply(finalReply)
	}
	sm.setState("IDLE", "")
	sm.log("task_result", map[string]any{"outcome": outcome, "steps": len(executedLog)})
	return outcome
}

func (sm *StateMachine) needsConfirm(ctx context.Context, act safety.Action, windowTitle, intent string) bool {
	if sm.Safety == nil {
		return false
	}
	need, reason, wl := sm.Safety.CheckAction(act, windowTitle, intent)
	if wl {
		sm.log("safety_whitelist_allow", map[string]any{"action": act.Kind, "reason": reason})
		return false
	}
	if !need {
		return false
	}
	sm.setState("PAUSED", "待 F7 确认："+reason)
	sm.notice("检测到高危操作（" + reason + "），按 F7 放行或 Esc 取消")
	return !sm.Env.WaitConfirmation(ctx, reason)
}
