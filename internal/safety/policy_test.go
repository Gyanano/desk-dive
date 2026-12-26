package safety

import (
	"testing"

	"deskdive/internal/config"
)

func TestSafetyPolicyDefaultsAndWhitelist(t *testing.T) {
	cfg := config.Defaults().Safety
	p := FromConfig(cfg)

	// Normal desktop operations pass without F7.
	if need, reason, _ := p.CheckAction(Action{Kind: "open_app", Target: "chrome"}, "桌面", "打开浏览器"); need {
		t.Fatalf("expected open_app chrome allowed, got %s", reason)
	}
	if need, reason, _ := p.CheckAction(Action{Kind: "click"}, "Chrome", "点击搜索框"); need {
		t.Fatalf("expected normal click allowed, got %s", reason)
	}
	if need, reason, _ := p.CheckAction(Action{Kind: "annotate_box"}, "桌面", "删除? 无关标注"); need {
		t.Fatalf("expected annotate_box allowed, got %s", reason)
	}

	// Dangerous blacklist operations require F7 confirmation.
	if need, _, wl := p.CheckAction(Action{Kind: "hotkey", Keys: []string{"alt", "f4"}}, "Notepad", "关闭"); !need || wl {
		t.Fatalf("expected alt+f4 to require confirmation")
	}
	if need, _, _ := p.CheckAction(Action{Kind: "open_app", Target: "powershell.exe"}, "桌面", "打开"); !need {
		t.Fatalf("expected powershell blocked")
	}
	if need, _, _ := p.CheckAction(Action{Kind: "type_text", Text: "hello", Enter: true}, "微信", "发消息"); !need {
		t.Fatalf("expected enter in WeChat to require confirmation")
	}
	if need, _, _ := p.CheckAction(Action{Kind: "click"}, "VS Code", "修改 config.yaml"); !need {
		t.Fatalf("expected config.yaml intent to require confirmation")
	}

	// Whitelist overrides blacklist cleanly.
	cfg.Whitelist.Apps = []string{"powershell"}
	cfg.Whitelist.Hotkeys = []string{"alt+f4"}
	cfg.Whitelist.Keywords = []string{"删除临时文件"}
	cfg.Whitelist.Windows = []string{"测试沙盒"}
	pw := FromConfig(cfg)

	if need, _, wl := pw.CheckAction(Action{Kind: "open_app", Target: "powershell.exe"}, "桌面", "打开"); need || !wl {
		t.Fatalf("expected whitelisted powershell auto-approved, got need=%v wl=%v", need, wl)
	}
	if need, _, wl := pw.CheckAction(Action{Kind: "hotkey", Keys: []string{"Alt", "F4"}}, "Notepad", "关闭"); need || !wl {
		t.Fatalf("expected whitelisted alt+f4 auto-approved")
	}
	if need, _, wl := pw.CheckAction(Action{Kind: "click"}, "Explorer", "删除临时文件"); need || !wl {
		t.Fatalf("expected whitelisted keyword auto-approved")
	}
	if need, _, wl := pw.CheckAction(Action{Kind: "type_text", Text: "ls", Enter: true}, "测试沙盒 - 终端", "执行"); need || !wl {
		t.Fatalf("expected whitelisted window auto-approved")
	}
}
