// Package utterance implements hesitation detection, smart CJK/ASCII joining, and live turn coalescing.
package utterance

import (
	"regexp"
	"strings"
	"sync"
	"time"
	"unicode"
	"unicode/utf8"
)

var (
	pureFillerRe          = regexp.MustCompile(`^[嗯啊哦呃唉哈哎唔呵哼呢吧呀吗。，、！？.,!?…\s]+$`)
	bareQuestionOpenerRe  = regexp.MustCompile(`^(?:请问|可以|你可以|能不能|帮我|给我|你帮我|我想问)$`)
	bareCorrectionPauseRe = regexp.MustCompile(`^(?:不对|不是|错了|听错了|等一下|等会|稍等)$`)
	nonSubstantiveRe      = regexp.MustCompile(`^(?:那个|这个|就是|然后|但是|不过|其实|呃那个|嗯那个)$`)
	punctAndSpaceRe       = regexp.MustCompile(`[。，、！？.,!?;；:：…\-—–\s]+`)
	clauseSplitRe         = regexp.MustCompile(`[，,。！？!?;；]`)
	cjkMultiIncompleteRe  = regexp.MustCompile(`(?:然后|接着|并且|而且|但是|不过|顺便|或者|还是|如果|要是|只要|因为|所以|比如|就是|还有|以及|另外|同时|帮我|给我|让我|让你|我想|我要|我需要|你可以|能不能|麻烦|请问|关于|对于|那个|呃|嗯|什么来着)$`)
	cjkSingleStarterRe    = regexp.MustCompile(`(?:^|[，,、\s])(?:再|先|把|将|给|帮|往|从|跟|和|与)$`)
	cjkBareTransitiveRe   = regexp.MustCompile(`(?:打开|关闭|关掉|启动|点击|点一下|点开|双击|右键|搜索|搜一下|查一下|找一下|查找|输入|写一下|发送|切换|切到|移到|移动|拖到|翻到|跳到|转到|回到|删除|删掉|新建|修改|改成|换成|选择|选中|下载|安装|运行|执行)$`)
	enIncompleteRe        = regexp.MustCompile(`(?i)(?:^|\s)(?:and|then|but|or|so|because|if|to|for|with|in|on|at|the|a|an|that|this|open|close|click|search|find|type|go\s+to|help\s+me|can\s+you|could\s+you|please|um|uh)\s*$`)
)

// IsPureFiller returns true when text consists solely of hesitation sounds or punctuation.
func IsPureFiller(text string) bool {
	cleaned := strings.TrimSpace(text)
	return cleaned != "" && pureFillerRe.MatchString(cleaned)
}

// LooksIncompleteTail detects clearly unfinished spoken fragments.
func LooksIncompleteTail(text string) bool {
	raw := strings.TrimSpace(text)
	if raw == "" {
		return true
	}
	for _, suf := range []string{"...", "…", ",", "，", "、", ":", "：", "-", "—", "–"} {
		if strings.HasSuffix(raw, suf) {
			return true
		}
	}
	if strings.HasSuffix(raw, "?") || strings.HasSuffix(raw, "？") {
		qcore := strings.TrimRight(raw, "?？ \t\r\n")
		return qcore == "" || bareQuestionOpenerRe.MatchString(qcore)
	}
	core := strings.TrimRight(raw, "。！!. \t\r\n")
	if core == "" || utf8.RuneCountInString(core) <= 1 {
		return true
	}
	if bareCorrectionPauseRe.MatchString(core) {
		return true
	}
	if cjkMultiIncompleteRe.MatchString(core) || cjkSingleStarterRe.MatchString(core) {
		return true
	}
	parts := clauseSplitRe.Split(core, -1)
	tailClause := strings.TrimSpace(parts[len(parts)-1])
	if tailClause != "" && !strings.Contains(tailClause, "把") && !strings.Contains(tailClause, "将") {
		if cjkBareTransitiveRe.MatchString(tailClause) {
			return true
		}
	}
	if enIncompleteRe.MatchString(core) {
		return true
	}
	return false
}

// IsNonSubstantiveBuffer returns true if a timed-out buffer has no actionable intent.
func IsNonSubstantiveBuffer(text string) bool {
	cleaned := strings.TrimSpace(text)
	if cleaned == "" || IsPureFiller(cleaned) {
		return true
	}
	stripped := punctAndSpaceRe.ReplaceAllString(cleaned, "")
	if utf8.RuneCountInString(stripped) <= 1 {
		return true
	}
	return nonSubstantiveRe.MatchString(stripped)
}

func isASCIIAlnum(r rune) bool {
	return r < 128 && (unicode.IsLetter(r) || unicode.IsDigit(r))
}

func hasNonASCII(s string) bool {
	for _, r := range s {
		if r > 127 {
			return true
		}
	}
	return false
}

// JoinUtterances merges paused speech segments cleanly across CJK and ASCII boundaries.
func JoinUtterances(prev, next string) string {
	rawA := strings.TrimSpace(prev)
	rawB := strings.TrimSpace(next)
	if rawA == "" {
		return rawB
	}
	if rawB == "" {
		return rawA
	}
	a := strings.TrimRight(rawA, "。.… \t\r\n")
	b := strings.TrimLeft(rawB, "，,。、 \t\r\n")
	if a == "" || b == "" {
		if rawA != "" {
			return rawA
		}
		return rawB
	}
	lastA, _ := utf8.DecodeLastRuneInString(a)
	firstB, _ := utf8.DecodeRuneInString(b)
	aAlnum := isASCIIAlnum(lastA)
	bAlnum := isASCIIAlnum(firstB)

	sep := ""
	switch {
	case strings.ContainsRune("，,、：:？！?!", lastA):
		if strings.ContainsRune(",:?", lastA) && firstB < 128 {
			sep = " "
		}
	case LooksIncompleteTail(a):
		if aAlnum || bAlnum {
			sep = " "
		}
	default:
		if hasNonASCII(a) || hasNonASCII(b) {
			sep = "，"
		} else {
			sep = ", "
		}
	}
	return a + sep + b
}

// LiveUtteranceCoalescer buffers hesitant speech segments and flushes them as one coherent turn.
type LiveUtteranceCoalescer struct {
	mu sync.Mutex

	onDispatch func(combined string)
	onPreview  func(text string, partial bool)
	onClearUI  func()

	turnHold     time.Duration
	grace        time.Duration
	mergeWindow  time.Duration
	maxSegments  int
	maxBufferAge time.Duration

	segments          []string
	firstBufferedAt   time.Time
	lastDispatchedAt  time.Time
	mode              string // "" | "incomplete" | "grace"
	speaking          bool
	clipsInFlight     int
	timer             *time.Timer
	timerGen          uint64
}

type CoalescerOptions struct {
	OnDispatch    func(combined string)
	OnPreview     func(text string, partial bool)
	OnClearUI     func()
	TurnHoldMS    int
	GraceMS       int
	MergeWindowMS int
	MaxSegments   int
	MaxBufferS    float64
}

func NewCoalescer(opt CoalescerOptions) *LiveUtteranceCoalescer {
	hold := time.Duration(opt.TurnHoldMS) * time.Millisecond
	if hold < 50*time.Millisecond {
		hold = 2400 * time.Millisecond
	}
	grace := time.Duration(opt.GraceMS) * time.Millisecond
	if grace < 0 {
		grace = 380 * time.Millisecond
	}
	mergeWin := time.Duration(opt.MergeWindowMS) * time.Millisecond
	if mergeWin <= 0 {
		mergeWin = 5000 * time.Millisecond
	}
	maxSeg := opt.MaxSegments
	if maxSeg < 2 {
		maxSeg = 6
	}
	maxBuf := time.Duration(opt.MaxBufferS * float64(time.Second))
	if maxBuf < time.Second {
		maxBuf = 20 * time.Second
	}
	return &LiveUtteranceCoalescer{
		onDispatch:   opt.OnDispatch,
		onPreview:    opt.OnPreview,
		onClearUI:    opt.OnClearUI,
		turnHold:     hold,
		grace:        grace,
		mergeWindow:  mergeWin,
		maxSegments:  maxSeg,
		maxBufferAge: maxBuf,
	}
}

func (c *LiveUtteranceCoalescer) pendingTextLocked() string {
	acc := ""
	for _, seg := range c.segments {
		acc = JoinUtterances(acc, seg)
	}
	return acc
}

func (c *LiveUtteranceCoalescer) PendingText() string {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.pendingTextLocked()
}

func (c *LiveUtteranceCoalescer) HasPending() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return len(c.segments) > 0
}

func (c *LiveUtteranceCoalescer) FormatPreview(partial string) string {
	c.mu.Lock()
	defer c.mu.Unlock()
	p := strings.TrimSpace(partial)
	if len(c.segments) > 0 {
		return JoinUtterances(c.pendingTextLocked(), p)
	}
	return p
}

func (c *LiveUtteranceCoalescer) stopTimerLocked() {
	c.timerGen++
	if c.timer != nil {
		c.timer.Stop()
		c.timer = nil
	}
}

func (c *LiveUtteranceCoalescer) armTimerLocked(delay time.Duration) {
	c.stopTimerLocked()
	gen := c.timerGen
	c.timer = time.AfterFunc(delay, func() {
		c.onTimer(gen)
	})
}

func (c *LiveUtteranceCoalescer) onTimer(gen uint64) {
	c.mu.Lock()
	if gen != c.timerGen || len(c.segments) == 0 {
		c.mu.Unlock()
		return
	}
	if c.speaking || c.clipsInFlight > 0 {
		// Wait briefly for the active utterance chunk to finish ASR.
		c.armTimerLocked(220 * time.Millisecond)
		c.mu.Unlock()
		return
	}
	combined := c.pendingTextLocked()
	c.segments = nil
	c.mode = ""
	c.stopTimerLocked()
	if IsNonSubstantiveBuffer(combined) {
		clearUI := c.onClearUI
		c.mu.Unlock()
		if clearUI != nil {
			clearUI()
		}
		return
	}
	c.lastDispatchedAt = time.Now()
	dispatch := c.onDispatch
	c.mu.Unlock()
	if dispatch != nil {
		dispatch(combined)
	}
}

func (c *LiveUtteranceCoalescer) HoldIncomplete(text string, replacePending bool) {
	cleaned := strings.TrimSpace(text)
	if cleaned == "" {
		return
	}
	c.mu.Lock()
	now := time.Now()
	if replacePending || len(c.segments) == 0 {
		c.segments = []string{cleaned}
		c.firstBufferedAt = now
	} else {
		c.segments = append(c.segments, cleaned)
	}
	c.mode = "incomplete"
	preview := c.pendingTextLocked()
	expired := len(c.segments) >= c.maxSegments || now.Sub(c.firstBufferedAt) >= c.maxBufferAge
	if expired {
		c.segments = nil
		c.mode = ""
		c.stopTimerLocked()
		c.lastDispatchedAt = now
		dispatch := c.onDispatch
		c.mu.Unlock()
		if dispatch != nil && !IsNonSubstantiveBuffer(preview) {
			dispatch(preview)
		}
		return
	}
	c.armTimerLocked(c.turnHold)
	onPreview := c.onPreview
	c.mu.Unlock()
	if onPreview != nil {
		onPreview(preview, true)
	}
}

func (c *LiveUtteranceCoalescer) SubmitComplete(text string, immediate bool, replacePending bool) {
	cleaned := strings.TrimSpace(text)
	if cleaned == "" {
		return
	}
	c.mu.Lock()
	now := time.Now()
	if replacePending || len(c.segments) == 0 {
		c.segments = []string{cleaned}
		c.firstBufferedAt = now
	} else {
		c.segments = append(c.segments, cleaned)
	}
	combined := c.pendingTextLocked()
	if immediate || c.grace <= 0 || len(c.segments) >= c.maxSegments || now.Sub(c.firstBufferedAt) >= c.maxBufferAge {
		c.segments = nil
		c.mode = ""
		c.stopTimerLocked()
		c.lastDispatchedAt = now
		dispatch := c.onDispatch
		c.mu.Unlock()
		if dispatch != nil {
			dispatch(combined)
		}
		return
	}
	c.mode = "grace"
	c.armTimerLocked(c.grace)
	onPreview := c.onPreview
	c.mu.Unlock()
	if onPreview != nil {
		onPreview(combined, true)
	}
}

func (c *LiveUtteranceCoalescer) ExtendHold() {
	c.mu.Lock()
	defer c.mu.Unlock()
	if len(c.segments) > 0 {
		c.armTimerLocked(c.turnHold)
	}
}

func (c *LiveUtteranceCoalescer) OnSpeechState(speaking bool) {
	c.mu.Lock()
	c.speaking = speaking
	if speaking && len(c.segments) > 0 {
		c.stopTimerLocked()
	} else if !speaking && len(c.segments) > 0 && c.timer == nil {
		delay := c.turnHold
		if c.mode == "grace" {
			delay = c.grace
		}
		c.armTimerLocked(delay)
	}
	c.mu.Unlock()
}

func (c *LiveUtteranceCoalescer) NoteClipQueued() {
	c.mu.Lock()
	c.clipsInFlight++
	c.mu.Unlock()
}

func (c *LiveUtteranceCoalescer) NoteClipDone() {
	c.mu.Lock()
	if c.clipsInFlight > 0 {
		c.clipsInFlight--
	}
	c.mu.Unlock()
}

func (c *LiveUtteranceCoalescer) WithinMergeWindow() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return !c.lastDispatchedAt.IsZero() && time.Since(c.lastDispatchedAt) <= c.mergeWindow
}

func (c *LiveUtteranceCoalescer) Clear(notifyUI bool) {
	c.mu.Lock()
	c.segments = nil
	c.mode = ""
	c.stopTimerLocked()
	clearUI := c.onClearUI
	c.mu.Unlock()
	if notifyUI && clearUI != nil {
		clearUI()
	}
}
