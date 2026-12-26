package brain

import (
	"context"
	"encoding/json"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"deskdive/internal/utterance"
)

const gateSystemPrompt = `你是桌面语音助手的听觉路由器。判断最新一句语音的类别，只返回 JSON {"decision": "..."}：
- direct：对助手下达的完整操作指令、提问、追问或纠正。
- incomplete：对助手说话，但明显还没说完、中间停顿或思考中。
- continue：顺着正在思考的指令继续补充或追加下一步。
- cancel：让助手立刻停止/取消当前动作或放弃说到一半的话。
- confirm：仅当处于 PAUSED 等待确认状态，且用户明确同意时选 confirm。
- mute：明确让助手退出语音监听、关闭麦克风或进入静默输入框（针对具体应用如“退出浏览器”属于 direct）。
- ignore：跟旁人说话、打电话、自言自语、语气词或无关闲聊。`

var (
	fastMuteRe   = regexp.MustCompile(`^(?:退出|退出吧|退出语音|退出语音模式|退出监听|退出监听模式|退出持续监听|关闭麦克风|关掉麦克风|关闭语音|停止监听|别听了|不要听了|切回输入框|切换成输入框|进入静默|静默模式|退下|退下吧)[。，、！？.,!?\s]*$`)
	fastCancelRe = regexp.MustCompile(`^(?:停|停下|停一下|停止|别动|不要动|取消|算了|不用了|先停一下)[。，、！？.,!?\s]*$`)
	fastDirectRe = regexp.MustCompile(`^(?:现在|那|好|再|去|用|在|请|麻烦|先|可以|能不能|我想|我要)?(?:帮我|给我|帮|给|把|将)?(?:打开|关闭|关掉|关了|启动|点击|点一下|点开|点这个|点那个|点|双击|右键|搜索|搜一下|查一下|找一下|输入|写一下|打字|发送|最小化|最大化|收起|切换|切到|返回|刷新|截屏|截图|复制|粘贴|保存|新建|移到|移动|拖到|把鼠标|往下|往上|向下|向上|滚|翻页|不对|不是|错了|听错|改成|换成|换一个|上面那个|下面那个|左边那个|右边那个|第一个|第二个|什么意思|怎么修|怎么办|为什么|解释一下|总结一下|翻译一下|帮我看看|看下屏幕|这是什么)`)
	fastMidBaRe  = regexp.MustCompile(`把.{1,18}?(?:打开|关闭|关掉|关了|最小化|最大化|切到|切换|移到|拖到|点开|点击|点一下|删掉|删除|收起)`)
	fastMidVRe   = regexp.MustCompile(`(?:点击|点一下|点开|双击|右键|打开|关掉|关闭|最小化|最大化|切到|切换|搜索|搜一下|查一下|输入|打字|粘贴|复制|刷新|翻页|往下滚|往上滚|向下滚|向上滚|截屏|截图|搜索框|输入框)`)
	validGates   = map[string]struct{}{
		"direct": {}, "incomplete": {}, "continue": {}, "ignore": {}, "cancel": {}, "confirm": {}, "mute": {},
	}
)

type SpeechGate struct {
	Client *Client
}

type GateInput struct {
	Text            string
	State           string
	Context         string
	LastOutcome     string
	Pending         string
	ActiveUtterance string
}

func PrefilterGate(in GateInput) string {
	cleaned := strings.TrimSpace(in.Text)
	if cleaned == "" {
		return "ignore"
	}
	if fastMuteRe.MatchString(cleaned) {
		return "mute"
	}
	if (in.State == "THINKING" || in.State == "ACTING" || in.State == "PAUSED" || in.Pending != "") && fastCancelRe.MatchString(cleaned) {
		return "cancel"
	}
	if in.Pending != "" || in.ActiveUtterance != "" {
		return ""
	}
	if in.State != "PAUSED" && in.LastOutcome != "ask_user" && utterance.IsPureFiller(cleaned) {
		return "ignore"
	}
	if in.State != "PAUSED" && !utterance.LooksIncompleteTail(cleaned) {
		if fastDirectRe.MatchString(cleaned) ||
			fastMidBaRe.MatchString(cleaned) ||
			(utf8.RuneCountInString(cleaned) <= 32 && fastMidVRe.MatchString(cleaned)) ||
			(utf8.RuneCountInString(cleaned) >= 4 && (strings.HasSuffix(cleaned, "?") || strings.HasSuffix(cleaned, "？"))) {
			return "direct"
		}
	}
	return ""
}

// Classify returns (decision, source) where source is "prefilter", "cloud", or "fallback".
func (g *SpeechGate) Classify(ctx context.Context, in GateInput) (string, string) {
	if quick := PrefilterGate(in); quick != "" {
		return quick, "prefilter"
	}
	decision := ""
	source := "fallback"

	if g != nil && g.Client != nil && g.Client.Configured() {
		gateCtx, cancel := context.WithTimeout(ctx, 3500*time.Millisecond)
		defer cancel()

		var b strings.Builder
		b.WriteString("助手当前状态：" + in.State + "\n")
		if in.Context != "" {
			b.WriteString("最近上下文：" + in.Context + "\n")
		}
		if in.ActiveUtterance != "" {
			b.WriteString("当前正在思考但尚未执行的指令：" + in.ActiveUtterance + "\n")
		}
		if in.Pending != "" {
			preview := utterance.JoinUtterances(in.Pending, in.Text)
			b.WriteString("已缓冲的前半句（等待说完）：" + in.Pending + "\n")
			b.WriteString("麦克风刚录到的后半句：" + in.Text + "\n")
			b.WriteString("若拼接后的完整语义：" + preview)
		} else {
			b.WriteString("麦克风录到的最新语音：" + in.Text)
		}
		msgs := []Message{
			{Role: "system", Content: gateSystemPrompt},
			{Role: "user", Content: b.String()},
		}
		if raw, err := g.Client.CompleteJSON(gateCtx, msgs, 24); err == nil {
			var obj struct {
				Decision string `json:"decision"`
			}
			if json.Unmarshal([]byte(raw), &obj) == nil {
				if _, ok := validGates[obj.Decision]; ok {
					decision = obj.Decision
					source = "cloud"
				}
			}
		}
	}

	if decision == "" {
		combined := in.Text
		if in.Pending != "" {
			combined = utterance.JoinUtterances(in.Pending, in.Text)
		}
		if utterance.LooksIncompleteTail(combined) {
			decision = "incomplete"
		} else {
			decision = "direct"
		}
	}
	if decision == "continue" && in.ActiveUtterance == "" {
		decision = "direct"
	}
	if decision == "cancel" && in.State != "THINKING" && in.State != "ACTING" && in.State != "PAUSED" && in.Pending == "" {
		decision = "direct"
	}
	if decision == "confirm" && in.State != "PAUSED" {
		if in.LastOutcome == "ask_user" {
			decision = "direct"
		} else {
			decision = "ignore"
		}
	}
	return decision, source
}
