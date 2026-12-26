package runtime

import (
	"testing"

	"deskdive/internal/agent"
	"deskdive/internal/brain"
	"deskdive/internal/utterance"
)

func TestMuteFenceDropsStaleTranscripts(t *testing.T) {
	dispatched := 0
	a := &App{
		state:     "LISTENING",
		listening: true,
		listenGen: 1,
		memory:    agent.NewMemory(4),
		gate:      &brain.SpeechGate{},
	}
	a.coalescer = utterance.NewCoalescer(utterance.CoalescerOptions{
		OnDispatch: func(string) { dispatched++ },
		TurnHoldMS: 500,
		GraceMS:    200,
	})

	oldGen := a.listenGen
	a.coalescer.HoldIncomplete("帮我打开", false)
	if !a.coalescer.HasPending() {
		t.Fatalf("expected buffered utterance before mute")
	}

	// Simulate mute without requiring native DLL tray/window handles.
	a.mu.Lock()
	a.listening = false
	a.listenGen++
	if a.state == "LISTENING" {
		a.state = "IDLE"
	}
	a.mu.Unlock()
	a.coalescer.Clear(false)

	if a.state != "IDLE" {
		t.Fatalf("expected LISTENING -> IDLE on mute, got %s", a.state)
	}
	if a.coalescer.HasPending() {
		t.Fatalf("expected coalescer buffer cleared on mute")
	}
	if a.isListeningGen(oldGen) {
		t.Fatalf("old listen generation must be rejected after mute")
	}

	// Stale in-flight transcript from before mute must be silently dropped.
	a.handleTranscript("打开浏览器", oldGen)
	if a.coalescer.HasPending() || dispatched != 0 {
		t.Fatalf("stale transcript leaked after mute: pending=%v dispatched=%d", a.coalescer.HasPending(), dispatched)
	}

	// Re-enabling increments generation again; old gen remains invalid.
	a.mu.Lock()
	a.listening = true
	a.listenGen++
	newGen := a.listenGen
	a.mu.Unlock()
	if a.isListeningGen(oldGen) || !a.isListeningGen(newGen) {
		t.Fatalf("generation check mismatch: old=%d new=%d", oldGen, newGen)
	}
}
