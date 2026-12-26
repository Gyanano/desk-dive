package brain

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"sync"
	"time"

	"deskdive/internal/config"
)

type Client struct {
	mu      sync.RWMutex
	cfg     config.BrainConfig
	envPath string
	http    *http.Client
}

func NewClient(cfg config.BrainConfig, envPath string) *Client {
	timeout := time.Duration(cfg.TimeoutS) * time.Second
	if timeout < 5*time.Second {
		timeout = 30 * time.Second
	}
	return &Client{
		cfg:     cfg,
		envPath: envPath,
		http: &http.Client{
			Timeout: timeout,
		},
	}
}

func (c *Client) UpdateConfig(cfg config.BrainConfig) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.cfg = cfg
	timeout := time.Duration(cfg.TimeoutS) * time.Second
	if timeout < 5*time.Second {
		timeout = 30 * time.Second
	}
	c.http.Timeout = timeout
}

func (c *Client) Config() config.BrainConfig {
	c.mu.RLock()
	defer c.mu.RUnlock()
	return c.cfg
}

func (c *Client) APIKey() string {
	c.mu.RLock()
	envName := c.cfg.APIKeyEnv
	envPath := c.envPath
	c.mu.RUnlock()
	if envName == "" {
		envName = "DEEPSEEK_API_KEY"
	}
	if v := strings.TrimSpace(os.Getenv(envName)); v != "" {
		return v
	}
	if envPath != "" {
		return config.ReadEnvValue(envPath, envName)
	}
	return ""
}

func (c *Client) Configured() bool {
	return c.APIKey() != "" && c.Config().URL != ""
}

type chatCompletionResp struct {
	Choices []struct {
		Message struct {
			Content string `json:"content"`
		} `json:"message"`
	} `json:"choices"`
	Error *struct {
		Message string `json:"message"`
	} `json:"error,omitempty"`
}

// CompleteJSON sends a chat completion request expecting a JSON object string response.
func (c *Client) CompleteJSON(ctx context.Context, messages []Message, maxTokens int) (string, error) {
	cfg := c.Config()
	key := c.APIKey()
	if key == "" {
		return "", errors.New("API key not configured")
	}
	if maxTokens <= 0 {
		maxTokens = cfg.MaxTokens
		if maxTokens <= 0 {
			maxTokens = 1024
		}
	}
	reqBody := map[string]any{
		"model":           cfg.Model,
		"temperature":     0,
		"max_tokens":      maxTokens,
		"response_format": map[string]any{"type": "json_object"},
		"messages":        messages,
	}
	applyProviderOptions(reqBody, cfg.URL, cfg.Model, cfg.Thinking)

	rawReq, err := json.Marshal(reqBody)
	if err != nil {
		return "", err
	}
	httpReq, err := http.NewRequestWithContext(ctx, http.MethodPost, cfg.URL, bytes.NewReader(rawReq))
	if err != nil {
		return "", err
	}
	httpReq.Header.Set("Content-Type", "application/json")
	httpReq.Header.Set("Authorization", "Bearer "+key)

	resp, err := c.http.Do(httpReq)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()

	body, err := io.ReadAll(io.LimitReader(resp.Body, 4*1024*1024))
	if err != nil {
		return "", err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return "", fmt.Errorf("HTTP %d from model API", resp.StatusCode)
	}
	var parsed chatCompletionResp
	if err := json.Unmarshal(body, &parsed); err != nil {
		return "", fmt.Errorf("decode completion JSON: %w", err)
	}
	if parsed.Error != nil && parsed.Error.Message != "" {
		return "", fmt.Errorf("model API error: %s", parsed.Error.Message)
	}
	if len(parsed.Choices) == 0 {
		return "", errors.New("model returned empty choices")
	}
	return parsed.Choices[0].Message.Content, nil
}

// RequestPlan sends the multimodal history and parses a structured DeskDive Plan.
func (c *Client) RequestPlan(ctx context.Context, messages []Message) (Plan, string, error) {
	raw, err := c.CompleteJSON(ctx, messages, 0)
	if err != nil {
		return Plan{}, "", err
	}
	plan, err := ParsePlan(raw)
	if err != nil {
		return Plan{}, raw, err
	}
	return plan, raw, nil
}
