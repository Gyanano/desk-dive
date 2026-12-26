// Package server serves the embedded TypeScript UI and local token-protected SSE/HTTP API.
package server

import (
	"crypto/rand"
	"embed"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io/fs"
	"net"
	"net/http"
	"strings"
	"sync"

	"deskdive/internal/config"
)

//go:embed all:webdist
var webFS embed.FS

type StateSnapshot struct {
	State      string        `json:"state"`
	Listening  bool          `json:"listening"`
	Autostart  bool          `json:"autostart"`
	Drawing    bool          `json:"drawing"`
	Onboarding bool          `json:"onboarding"`
	HasAPIKey  bool          `json:"has_api_key"`
	Config     config.Config `json:"config"`
}

type SettingsUpdate struct {
	APIKey    string `json:"api_key"`
	InputMode string `json:"input_mode"`
	Brain     struct {
		URL      string `json:"url"`
		Model    string `json:"model"`
		Thinking string `json:"thinking"`
	} `json:"brain"`
	Logging struct {
		Enabled bool `json:"enabled"`
	} `json:"logging"`
	Autostart bool `json:"autostart"`
	Safety    struct {
		Whitelist struct {
			AutoApproveSafeOpenApp bool     `json:"auto_approve_safe_open_app"`
			Keywords               []string `json:"keywords"`
			Hotkeys                []string `json:"hotkeys"`
			Apps                   []string `json:"apps"`
			Windows                []string `json:"windows"`
		} `json:"whitelist"`
	} `json:"safety"`
}

type ActionRequest struct {
	Type  string `json:"type"`
	Text  string `json:"text,omitempty"`
	W     int    `json:"w,omitempty"`
	H     int    `json:"h,omitempty"`
	Focus bool   `json:"focus,omitempty"`
}

type Handlers struct {
	GetState      func() StateSnapshot
	ApplySettings func(u SettingsUpdate) error
	OnAction      func(a ActionRequest)
}

type Server struct {
	token    string
	listener net.Listener
	httpSrv  *http.Server
	handlers Handlers

	mu      sync.Mutex
	clients map[chan []byte]struct{}
}

func randomToken() string {
	b := make([]byte, 16)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

func Start(handlers Handlers) (*Server, error) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return nil, err
	}
	s := &Server{
		token:    randomToken(),
		listener: ln,
		handlers: handlers,
		clients:  map[chan []byte]struct{}{},
	}

	subFS, err := fs.Sub(webFS, "webdist")
	if err != nil {
		_ = ln.Close()
		return nil, err
	}
	fileSrv := http.FileServer(http.FS(subFS))

	mux := http.NewServeMux()
	mux.HandleFunc("/api/state", s.auth(s.handleState))
	mux.HandleFunc("/api/settings", s.auth(s.handleSettings))
	mux.HandleFunc("/api/action", s.auth(s.handleAction))
	mux.HandleFunc("/api/events", s.auth(s.handleEvents))
	mux.Handle("/", fileSrv)

	s.httpSrv = &http.Server{Handler: mux}
	go func() {
		_ = s.httpSrv.Serve(ln)
	}()
	return s, nil
}

func (s *Server) Token() string { return s.token }

func (s *Server) IslandURL() string {
	return fmt.Sprintf("http://%s/island.html?token=%s", s.listener.Addr().String(), s.token)
}

func (s *Server) SettingsURL() string {
	return fmt.Sprintf("http://%s/settings.html?token=%s", s.listener.Addr().String(), s.token)
}

func (s *Server) Close() {
	if s.httpSrv != nil {
		_ = s.httpSrv.Close()
	}
	s.mu.Lock()
	for ch := range s.clients {
		close(ch)
		delete(s.clients, ch)
	}
	s.mu.Unlock()
}

func (s *Server) auth(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		tok := strings.TrimSpace(r.Header.Get("X-DeskDive-Token"))
		if tok == "" {
			tok = strings.TrimSpace(r.URL.Query().Get("token"))
		}
		if tok != s.token {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		next(w, r)
	}
}

func (s *Server) handleState(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	if s.handlers.GetState != nil {
		_ = json.NewEncoder(w).Encode(s.handlers.GetState())
		return
	}
	_ = json.NewEncoder(w).Encode(StateSnapshot{State: "IDLE"})
}

func (s *Server) handleSettings(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	var upd SettingsUpdate
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 256*1024)).Decode(&upd); err != nil {
		http.Error(w, "invalid json", http.StatusBadRequest)
		return
	}
	if s.handlers.ApplySettings != nil {
		if err := s.handlers.ApplySettings(upd); err != nil {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusBadRequest)
			_ = json.NewEncoder(w).Encode(map[string]string{"error": err.Error()})
			return
		}
	}
	w.Header().Set("Content-Type", "application/json")
	_, _ = w.Write([]byte(`{"ok":true}`))
}

func (s *Server) handleAction(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	var req ActionRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 64*1024)).Decode(&req); err != nil {
		http.Error(w, "invalid json", http.StatusBadRequest)
		return
	}
	if s.handlers.OnAction != nil {
		s.handlers.OnAction(req)
	}
	w.Header().Set("Content-Type", "application/json")
	_, _ = w.Write([]byte(`{"ok":true}`))
}

func (s *Server) handleEvents(w http.ResponseWriter, r *http.Request) {
	flusher, ok := w.(http.Flusher)
	if !ok {
		http.Error(w, "streaming unsupported", http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-cache")
	w.Header().Set("Connection", "keep-alive")

	ch := make(chan []byte, 64)
	s.mu.Lock()
	s.clients[ch] = struct{}{}
	s.mu.Unlock()
	defer func() {
		s.mu.Lock()
		if _, ok := s.clients[ch]; ok {
			delete(s.clients, ch)
			close(ch)
		}
		s.mu.Unlock()
	}()

	_, _ = w.Write([]byte(": connected\n\n"))
	flusher.Flush()

	ctx := r.Context()
	for {
		select {
		case <-ctx.Done():
			return
		case msg, open := <-ch:
			if !open {
				return
			}
			_, _ = w.Write([]byte("data: "))
			_, _ = w.Write(msg)
			_, _ = w.Write([]byte("\n\n"))
			flusher.Flush()
		}
	}
}

func (s *Server) Broadcast(payload map[string]any) {
	raw, err := json.Marshal(payload)
	if err != nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	for ch := range s.clients {
		select {
		case ch <- raw:
		default:
			// Drop oldest frame if a slow client lags behind live audio level updates.
		}
	}
}
