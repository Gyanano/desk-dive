// Package agent implements DeskDive's safe script evaluator, conversation memory, and closed-loop state machine.
package agent

import (
	"fmt"
	"strings"
	"sync"
)

type MemoryTurn struct {
	Instruction string
	Outcome     string
	Reply       string
	Actions     []string
}

type ConversationMemory struct {
	mu          sync.Mutex
	turns       []MemoryTurn
	maxTurns    int
	lastOutcome string
}

func NewMemory(maxTurns int) *ConversationMemory {
	if maxTurns <= 0 {
		maxTurns = 8
	}
	return &ConversationMemory{maxTurns: maxTurns}
}

func (m *ConversationMemory) LastOutcome() string {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.lastOutcome
}

// SanitizeActions strips raw coordinates from annotate_* records so stale coords never poison future turns.
func SanitizeActions(actions []string) []string {
	out := make([]string, 0, len(actions))
	for _, a := range actions {
		if strings.HasPrefix(a, "annotate_") {
			if idx := strings.IndexByte(a, '('); idx > 0 {
				out = append(out, a[:idx]+"(...)")
				continue
			}
		}
		out = append(out, a)
	}
	return out
}

func (m *ConversationMemory) Record(instruction, outcome, reply string, actions []string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.lastOutcome = outcome
	m.turns = append(m.turns, MemoryTurn{
		Instruction: instruction,
		Outcome:     outcome,
		Reply:       reply,
		Actions:     SanitizeActions(actions),
	})
	if len(m.turns) > m.maxTurns {
		m.turns = m.turns[len(m.turns)-m.maxTurns:]
	}
}

func (m *ConversationMemory) FormatContext(limit int) string {
	m.mu.Lock()
	defer m.mu.Unlock()
	if len(m.turns) == 0 {
		return ""
	}
	if limit <= 0 || limit > len(m.turns) {
		limit = len(m.turns)
	}
	start := len(m.turns) - limit
	var b strings.Builder
	b.WriteString("最近对话记忆：\n")
	for i := start; i < len(m.turns); i++ {
		t := m.turns[i]
		fmt.Fprintf(&b, "- 用户：%s | 结果：%s", t.Instruction, t.Outcome)
		if t.Reply != "" {
			fmt.Fprintf(&b, " | 回复：%s", t.Reply)
		}
		if len(t.Actions) > 0 {
			fmt.Fprintf(&b, " | 动作：%s", strings.Join(t.Actions, ", "))
		}
		b.WriteByte('\n')
	}
	return strings.TrimSpace(b.String())
}
