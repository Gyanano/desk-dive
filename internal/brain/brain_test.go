package brain

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"deskdive/internal/config"
)

func TestParsePlanAndProviderOptions(t *testing.T) {
	raw := "Sure! Here is JSON:\n```json\n{\"status\":\"ptc\",\"intent\":\"打开浏览器\",\"reply\":\"\",\"script\":\"open_app(\\\"chrome\\\")\"}\n```"
	p, err := ParsePlan(raw)
	if err != nil {
		t.Fatalf("ParsePlan failed: %v", err)
	}
	if p.Status != "act" || p.Intent != "打开浏览器" {
		t.Fatalf("unexpected plan: %+v", p)
	}

	req := applyProviderOptions(map[string]any{}, "https://api.deepseek.com/v1/chat/completions", "deepseek-flash", "disabled")
	th, ok := req["thinking"].(map[string]any)
	if !ok || th["type"] != "disabled" {
		t.Fatalf("expected deepseek thinking disabled, got %#v", req)
	}
}

func TestClientAndSpeechGateMockServer(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		maxTok, _ := body["max_tokens"].(float64)
		content := `{"status":"done","intent":"完成","reply":"已打开","script":""}`
		if maxTok == 24 {
			content = `{"decision":"ignore"}`
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{
				{"message": map[string]any{"content": content}},
			},
		})
	}))
	defer srv.Close()

	dir := t.TempDir()
	envPath := filepath.Join(dir, ".env")
	_ = os.WriteFile(envPath, []byte("TEST_KEY=sk-mock-123\n"), 0o600)

	cfg := config.Defaults().Brain
	cfg.URL = srv.URL
	cfg.APIKeyEnv = "TEST_KEY"
	client := NewClient(cfg, envPath)

	plan, _, err := client.RequestPlan(context.Background(), []Message{{Role: "user", Content: "hi"}})
	if err != nil || plan.Status != "done" || plan.Reply != "已打开" {
		t.Fatalf("unexpected plan result: %+v err=%v", plan, err)
	}

	gate := &SpeechGate{Client: client}
	if d, src := gate.Classify(context.Background(), GateInput{Text: "退出监听", State: "LISTENING"}); d != "mute" || src != "prefilter" {
		t.Fatalf("expected prefilter mute, got (%s, %s)", d, src)
	}
	if d, src := gate.Classify(context.Background(), GateInput{Text: "你一会儿去哪吃饭啊", State: "LISTENING"}); d != "ignore" || src != "cloud" {
		t.Fatalf("expected cloud ignore, got (%s, %s)", d, src)
	}
}
