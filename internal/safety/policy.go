// Package safety implements DeskDive's coexisting blacklist (danger) + whitelist (auto-approve) policy.
package safety

import (
	"strings"

	"deskdive/internal/config"
)

// Action represents a desktop operation checked by the safety policy.
type Action struct {
	Kind   string   // "open_url", "open_app", "click", "double_click", "right_click", "move", "drag", "type_text", "type_into", "hotkey", "scroll", "close_window", "focus_window", "minimize_window", "set_clipboard", etc.
	Target string   // app name, URL, window title hint, etc.
	Text   string   // typed text
	Keys   []string // hotkey chord
	Enter  bool
}

var defaultBlacklistHotkeys = []string{"delete", "alt+f4", "win+r"}

var defaultBlacklistKeywords = []string{
	"删除", "永久删除", "清空", "格式化",
	"修改配置", "改配置", "编辑配置", "覆盖配置", "重置配置",
	"卸载", "关机", "重启", "注册表", "环境变量",
	"付款", "支付", "转账", "购买", "下单", "提交订单",
	"发送邮件", "发消息", "发微信", "覆盖", "执行命令",
	".env", "config.yaml", "settings.json", "hosts",
	"delete", "format", "uninstall", "shutdown",
	"pay", "purchase", "transfer",
	"send mail", "send email", "send message", "submit order",
	"modify config", "edit config",
}

var defaultBlacklistEnterContexts = []string{
	"cmd", "powershell", "终端", "terminal", "bash", "wt.exe",
	"微信", "wechat", "飞书", "feishu", "钉钉", "dingtalk",
	"slack", "teams", "discord", "telegram",
	"邮件", "mail", "outlook", "gmail",
	"配置", "config", ".env", "hosts",
	"删除", "支付", "付款", "转账", "下单", "购买", "提交", "发送",
	"delete", "pay", "send", "submit",
}

var defaultBlockedApps = []string{
	"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
	"wscript", "wscript.exe", "cscript", "cscript.exe", "mshta", "mshta.exe",
	"regedit", "regedit.exe", "format", "diskpart", "shutdown", "shutdown.exe",
}

func normChord(keys []string) string {
	parts := make([]string, 0, len(keys))
	for _, k := range keys {
		p := strings.ToLower(strings.TrimSpace(k))
		if p != "" {
			parts = append(parts, p)
		}
	}
	return strings.Join(parts, "+")
}

func normChordStr(s string) string {
	return normChord(strings.Split(s, "+"))
}

func cleanLowerSlice(in []string) []string {
	out := make([]string, 0, len(in))
	for _, s := range in {
		c := strings.ToLower(strings.TrimSpace(s))
		if c != "" {
			out = append(out, c)
		}
	}
	return out
}

func matchesAny(text string, terms []string) string {
	if text == "" || len(terms) == 0 {
		return ""
	}
	hay := strings.ToLower(text)
	for _, t := range terms {
		if t != "" && strings.Contains(hay, t) {
			return t
		}
	}
	return ""
}

func appVariants(name string) []string {
	raw := strings.ToLower(strings.TrimSpace(name))
	if raw == "" {
		return nil
	}
	if strings.HasSuffix(raw, ".exe") {
		return []string{raw, strings.TrimSuffix(raw, ".exe")}
	}
	return []string{raw, raw + ".exe"}
}

// Policy enforces default-allow for normal actions, F7 confirmation for dangerous actions,
// and whitelist overrides that auto-approve specific flagged operations.
type Policy struct {
	singleBlackKeys  map[string]struct{}
	chordBlackKeys   map[string]struct{}
	blackKeywords    []string
	blackEnterCtx    []string
	blockedApps      map[string]struct{}
	singleWhiteKeys  map[string]struct{}
	chordWhiteKeys   map[string]struct{}
	whiteKeywords    []string
	whiteApps        map[string]struct{}
	whiteWindows     []string
	autoApproveOpen  bool
}

// FromConfig creates a Policy from DeskDive's SafetyConfig.
func FromConfig(cfg config.SafetyConfig) *Policy {
	p := &Policy{
		singleBlackKeys: map[string]struct{}{},
		chordBlackKeys:  map[string]struct{}{},
		blackKeywords:   cleanLowerSlice(defaultBlacklistKeywords),
		blackEnterCtx:   cleanLowerSlice(defaultBlacklistEnterContexts),
		blockedApps:     map[string]struct{}{},
		singleWhiteKeys: map[string]struct{}{},
		chordWhiteKeys:  map[string]struct{}{},
		whiteKeywords:   cleanLowerSlice(cfg.Whitelist.Keywords),
		whiteApps:       map[string]struct{}{},
		whiteWindows:    cleanLowerSlice(cfg.Whitelist.Windows),
		autoApproveOpen: cfg.Whitelist.AutoApproveSafeOpenApp,
	}
	for _, raw := range defaultBlacklistHotkeys {
		ch := normChordStr(raw)
		if ch == "" {
			continue
		}
		if !strings.Contains(ch, "+") {
			p.singleBlackKeys[ch] = struct{}{}
		}
		p.chordBlackKeys[ch] = struct{}{}
	}
	for _, a := range defaultBlockedApps {
		p.blockedApps[strings.ToLower(a)] = struct{}{}
	}
	for _, raw := range cfg.Whitelist.Hotkeys {
		ch := normChordStr(raw)
		if ch == "" {
			continue
		}
		if !strings.Contains(ch, "+") {
			p.singleWhiteKeys[ch] = struct{}{}
		}
		p.chordWhiteKeys[ch] = struct{}{}
	}
	for _, a := range cfg.Whitelist.Apps {
		for _, v := range appVariants(a) {
			p.whiteApps[v] = struct{}{}
		}
	}
	return p
}

// IsBlockedApp returns true if app is on the blocked executable list and not whitelisted.
func (p *Policy) IsBlockedApp(app string) bool {
	variants := appVariants(app)
	if len(variants) == 0 {
		return false
	}
	blocked := false
	for _, v := range variants {
		if _, ok := p.blockedApps[v]; ok {
			blocked = true
			break
		}
	}
	if !blocked {
		return false
	}
	for _, v := range variants {
		if _, ok := p.whiteApps[v]; ok {
			return false
		}
	}
	return true
}

func (p *Policy) isHotkeyWhitelisted(keys []string) bool {
	chord := normChord(keys)
	if chord == "" {
		return false
	}
	if _, ok := p.chordWhiteKeys[chord]; ok {
		return true
	}
	for _, k := range strings.Split(chord, "+") {
		if _, ok := p.singleWhiteKeys[k]; ok {
			return true
		}
	}
	return false
}

func (p *Policy) isHotkeyBlacklisted(keys []string) string {
	chord := normChord(keys)
	if chord == "" {
		return ""
	}
	if _, ok := p.chordBlackKeys[chord]; ok {
		return chord
	}
	for _, k := range strings.Split(chord, "+") {
		if _, ok := p.singleBlackKeys[k]; ok {
			return k
		}
	}
	return ""
}

// CheckAction evaluates whether an action requires F7 confirmation.
// Returns (needsConfirm, reason, whitelisted).
func (p *Policy) CheckAction(act Action, windowTitle, intent string) (bool, string, bool) {
	if p == nil {
		return false, "", false
	}
	// Annotations and passive helpers never require confirmation.
	if strings.HasPrefix(act.Kind, "annotate_") ||
		act.Kind == "clear_annotations" ||
		act.Kind == "wait" ||
		act.Kind == "wait_window" ||
		act.Kind == "wait_stable" ||
		act.Kind == "move" ||
		act.Kind == "move_anchor" ||
		act.Kind == "scroll" ||
		act.Kind == "find_element" ||
		act.Kind == "get_clipboard" ||
		act.Kind == "reply" ||
		act.Kind == "need_screen" ||
		act.Kind == "focus_window" ||
		act.Kind == "minimize_window" {
		return false, "", false
	}

	reason := ""
	switch act.Kind {
	case "open_app":
		variants := appVariants(act.Target)
		for _, v := range variants {
			if _, ok := p.blockedApps[v]; ok {
				reason = "blocked_app:" + v
				break
			}
		}
		if reason == "" && p.autoApproveOpen {
			return false, "", false
		}
	case "hotkey":
		if hit := p.isHotkeyBlacklisted(act.Keys); hit != "" {
			reason = "blacklist_hotkey:" + hit
		}
	case "type_text", "type_into":
		if act.Enter {
			if hit := matchesAny(windowTitle, p.blackEnterCtx); hit != "" {
				reason = "enter_in_sensitive_window:" + hit
			}
		}
		if reason == "" {
			if hit := matchesAny(act.Text, p.blackKeywords); hit != "" {
				reason = "blacklist_keyword:" + hit
			}
		}
	}

	if reason == "" && intent != "" {
		if hit := matchesAny(intent, p.blackKeywords); hit != "" {
			reason = "blacklist_intent:" + hit
		}
	}

	if reason == "" {
		return false, "", false
	}

	// Whitelist override checks.
	if act.Kind == "open_app" {
		for _, v := range appVariants(act.Target) {
			if _, ok := p.whiteApps[v]; ok {
				return false, reason, true
			}
		}
	}
	if act.Kind == "hotkey" && p.isHotkeyWhitelisted(act.Keys) {
		return false, reason, true
	}
	if matchesAny(windowTitle, p.whiteWindows) != "" {
		return false, reason, true
	}
	if matchesAny(intent+" "+act.Text+" "+act.Target, p.whiteKeywords) != "" {
		return false, reason, true
	}
	return true, reason, false
}
