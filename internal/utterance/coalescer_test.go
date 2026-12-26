package utterance

import (
	"sync"
	"testing"
	"time"
)

func TestJoinUtterancesAndHeuristics(t *testing.T) {
	if !IsPureFiller("嗯，呃…") {
		t.Fatalf("expected pure filler")
	}
	if IsPureFiller("打开浏览器") {
		t.Fatalf("command should not be filler")
	}
	if !LooksIncompleteTail("帮我打开") {
		t.Fatalf("expected incomplete tail for bare transitive verb")
	}
	if !LooksIncompleteTail("open Chrome, then") {
		t.Fatalf("expected incomplete tail for English connector")
	}
	if LooksIncompleteTail("打开浏览器并搜索新闻") {
		t.Fatalf("expected complete command")
	}
	if got := JoinUtterances("帮我打开", "Clash Verge"); got != "帮我打开 Clash Verge" {
		t.Fatalf("unexpected join: %q", got)
	}
	if got := JoinUtterances("open Chrome", "then search news"); got != "open Chrome, then search news" {
		t.Fatalf("unexpected English join: %q", got)
	}
	if got := JoinUtterances("打开浏览器", "然后去签到"); got != "打开浏览器，然后去签到" {
		t.Fatalf("unexpected CJK join: %q", got)
	}
}

func TestCoalescerHoldMergeAndCancel(t *testing.T) {
	var mu sync.Mutex
	var got []string
	c := NewCoalescer(CoalescerOptions{
		OnDispatch: func(s string) {
			mu.Lock()
			got = append(got, s)
			mu.Unlock()
		},
		TurnHoldMS: 160,
		GraceMS:    60,
	})

	c.HoldIncomplete("帮我打开", false)
	time.Sleep(40 * time.Millisecond)
	if !c.HasPending() {
		t.Fatalf("expected pending buffer")
	}
	c.SubmitComplete("飞书", false, false)
	time.Sleep(180 * time.Millisecond)

	mu.Lock()
	defer mu.Unlock()
	if len(got) != 1 || got[0] != "帮我打开飞书" {
		t.Fatalf("unexpected dispatched utterances: %#v", got)
	}

	c.HoldIncomplete("等一下", false)
	c.Clear(false)
	time.Sleep(220 * time.Millisecond)
	if len(got) != 1 {
		t.Fatalf("cancelled buffer must not dispatch: %#v", got)
	}
}
