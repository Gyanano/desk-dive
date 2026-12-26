package server

import (
	"bytes"
	"encoding/json"
	"errors"
	"net/http"
	"testing"
)

func TestServerAuthAndEndpoints(t *testing.T) {
	var gotAction ActionRequest
	srv, err := Start(Handlers{
		GetState: func() StateSnapshot {
			return StateSnapshot{State: "LISTENING", Listening: true, Autostart: false, Onboarding: true}
		},
		ApplySettings: func(u SettingsUpdate) error {
			if u.APIKey == "" {
				return errors.New("请先填写 API Key")
			}
			return nil
		},
		OnAction: func(a ActionRequest) {
			gotAction = a
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	defer srv.Close()

	// Unauthorized request blocked.
	resp, err := http.Get("http://" + srv.listener.Addr().String() + "/api/state")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401, got %d", resp.StatusCode)
	}

	// Authorized state check (including Onboarding flag).
	req, _ := http.NewRequest(http.MethodGet, "http://"+srv.listener.Addr().String()+"/api/state", nil)
	req.Header.Set("X-DeskDive-Token", srv.Token())
	resp, err = http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	var st StateSnapshot
	_ = json.NewDecoder(resp.Body).Decode(&st)
	resp.Body.Close()
	if st.State != "LISTENING" || !st.Listening || !st.Onboarding {
		t.Fatalf("unexpected state: %+v", st)
	}

	// Missing API key validation returns HTTP 400 with JSON error.
	reqBad, _ := http.NewRequest(
		http.MethodPost,
		"http://"+srv.listener.Addr().String()+"/api/settings",
		bytes.NewBufferString(`{"api_key":""}`),
	)
	reqBad.Header.Set("X-DeskDive-Token", srv.Token())
	respBad, err := http.DefaultClient.Do(reqBad)
	if err != nil {
		t.Fatal(err)
	}
	var errBody map[string]string
	_ = json.NewDecoder(respBad.Body).Decode(&errBody)
	respBad.Body.Close()
	if respBad.StatusCode != http.StatusBadRequest || errBody["error"] != "请先填写 API Key" {
		t.Fatalf("expected 400 validation error, got status=%d body=%v", respBad.StatusCode, errBody)
	}

	// Authorized action check.
	req2, _ := http.NewRequest(
		http.MethodPost,
		"http://"+srv.listener.Addr().String()+"/api/action",
		bytes.NewBufferString(`{"type":"submit_text","text":"open chrome"}`),
	)
	req2.Header.Set("X-DeskDive-Token", srv.Token())
	resp2, err := http.DefaultClient.Do(req2)
	if err != nil {
		t.Fatal(err)
	}
	resp2.Body.Close()
	if gotAction.Type != "submit_text" || gotAction.Text != "open chrome" {
		t.Fatalf("unexpected action: %+v", gotAction)
	}
}
