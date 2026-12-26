// Package grounding implements fuzzy name matching and precision UIA/OCR box snapping.
package grounding

import (
	"math"
	"regexp"
	"strings"
	"unicode/utf8"

	"deskdive/internal/native"
)

type Box struct {
	X1     int
	Y1     int
	X2     int
	Y2     int
	Name   string
	Source string
	Score  float64
}

func (b Box) Center() (int, int) {
	return (b.X1 + b.X2) / 2, (b.Y1 + b.Y2) / 2
}

func (b Box) Area() int {
	w := b.X2 - b.X1
	h := b.Y2 - b.Y1
	if w <= 0 || h <= 0 {
		return 0
	}
	return w * h
}

var (
	genericLabels = map[string]struct{}{
		"这里": {}, "点这里": {}, "点击这里": {}, "此处": {}, "点击此处": {},
		"目标": {}, "按钮": {}, "区域": {}, "高亮": {}, "焦点": {},
		"主按钮": {}, "小图标": {}, "报错区域": {}, "错误提示": {},
		"第一步": {}, "第二步": {}, "第三步": {}, "第1步": {}, "第2步": {}, "第3步": {},
		"here": {}, "click here": {}, "target": {}, "button": {}, "box": {},
		"arrow": {}, "icon": {}, "area": {}, "focus": {}, "step 1": {}, "step 2": {},
	}
	stepLabelRe = regexp.MustCompile(`(?i)^(?:第[0-9一二三四五六七八九十]+步|step\s*\d+)$`)
	parenRe     = regexp.MustCompile(`[（(]([^()（）]+)[）)]`)
	extRe       = regexp.MustCompile(`(?i)\.(?:lnk|exe|url)$`)
	wsRe        = regexp.MustCompile(`\s+`)
)

func normText(s string) string {
	s = strings.TrimSpace(s)
	s = strings.Trim(s, `"'“”‘’`+"`「」『』")
	s = extRe.ReplaceAllString(s, "")
	s = wsRe.ReplaceAllString(s, " ")
	return strings.ToLower(strings.TrimSpace(s))
}

// IsGenericLabel returns true for labels that do not name a specific UI control.
func IsGenericLabel(label string) bool {
	n := normText(label)
	if n == "" {
		return true
	}
	if _, ok := genericLabels[n]; ok {
		return true
	}
	return stepLabelRe.MatchString(n)
}

func levenshteinRatio(a, b string) float64 {
	ra := []rune(a)
	rb := []rune(b)
	la, lb := len(ra), len(rb)
	if la == 0 && lb == 0 {
		return 1.0
	}
	if la == 0 || lb == 0 {
		return 0.0
	}
	prev := make([]int, lb+1)
	cur := make([]int, lb+1)
	for j := 0; j <= lb; j++ {
		prev[j] = j
	}
	for i := 1; i <= la; i++ {
		cur[0] = i
		for j := 1; j <= lb; j++ {
			cost := 1
			if ra[i-1] == rb[j-1] {
				cost = 0
			}
			del := prev[j] + 1
			ins := cur[j-1] + 1
			sub := prev[j-1] + cost
			m := del
			if ins < m {
				m = ins
			}
			if sub < m {
				m = sub
			}
			cur[j] = m
		}
		prev, cur = cur, prev
	}
	maxLen := la
	if lb > maxLen {
		maxLen = lb
	}
	return 1.0 - float64(prev[lb])/float64(maxLen)
}

func singleScore(q, c string) float64 {
	if q == "" || c == "" {
		return 0
	}
	if q == c {
		return 1.0
	}
	qNoSp := strings.ReplaceAll(q, " ", "")
	cNoSp := strings.ReplaceAll(c, " ", "")
	if qNoSp == cNoSp {
		return 0.96
	}
	if utf8.RuneCountInString(qNoSp) >= 2 && strings.Contains(cNoSp, qNoSp) {
		ratio := float64(utf8.RuneCountInString(qNoSp)) / float64(utf8.RuneCountInString(cNoSp))
		return 0.80 + 0.14*math.Min(1.0, ratio)
	}
	if utf8.RuneCountInString(cNoSp) >= 2 && strings.Contains(qNoSp, cNoSp) {
		ratio := float64(utf8.RuneCountInString(cNoSp)) / float64(utf8.RuneCountInString(qNoSp))
		if ratio >= 0.55 {
			return 0.72 + 0.14*ratio
		}
	}
	return levenshteinRatio(qNoSp, cNoSp) * 0.90
}

// NameMatchScore scores how closely a UI candidate matches a label query in [0, 1].
func NameMatchScore(query, candidate string) float64 {
	q := normText(query)
	c := normText(candidate)
	best := singleScore(q, c)
	// Also test parenthetical alias stripped / extracted.
	if m := parenRe.FindStringSubmatch(query); len(m) == 2 {
		if s := singleScore(normText(m[1]), c); s > best {
			best = s
		}
		stripped := normText(parenRe.ReplaceAllString(query, ""))
		if s := singleScore(stripped, c); s > best {
			best = s
		}
	}
	return best
}

// SnapBox snaps a model-predicted hint box to the best exact UIA element or WinRT OCR box.
func SnapBox(
	query string,
	hint *Box,
	uiaItems []native.UIAElement,
	ocrBoxes []native.OCRBox,
	screenW, screenH int,
) (Box, bool) {
	if IsGenericLabel(query) {
		return Box{}, false
	}
	maxArea := int(float64(screenW*screenH) * 0.25)
	if maxArea <= 0 {
		maxArea = 2560 * 1440 / 4
	}
	diag := math.Hypot(float64(screenW), float64(screenH))
	if diag < 100 {
		diag = 2937
	}

	type scored struct {
		box   Box
		score float64
		dist  float64
		rank  float64
	}

	var uiaExact []scored
	var uiaGood []scored

	for _, it := range uiaItems {
		b := Box{X1: it.X1, Y1: it.Y1, X2: it.X2, Y2: it.Y2, Name: it.Name, Source: "uia:" + it.Source}
		if b.Area() <= 0 || b.Area() > maxArea {
			continue
		}
		s := NameMatchScore(query, it.Name)
		if s < 0.72 {
			continue
		}
		dist := 0.0
		if hint != nil {
			hx, hy := hint.Center()
			bx, by := b.Center()
			dist = math.Hypot(float64(bx-hx), float64(by-hy))
		}
		rank := s - 0.35*math.Min(1.0, dist/(diag*0.4))
		cand := scored{box: b, score: s, dist: dist, rank: rank}
		cand.box.Score = s
		if s >= 0.92 {
			uiaExact = append(uiaExact, cand)
		}
		uiaGood = append(uiaGood, cand)
	}

	// Unique exact UIA match rescue (even if model drifted >300px!).
	if len(uiaExact) == 1 {
		return uiaExact[0].box, true
	}
	if len(uiaGood) > 0 {
		best := uiaGood[0]
		for _, c := range uiaGood[1:] {
			if c.rank > best.rank {
				best = c
			}
		}
		// Reject distant fuzzy matches when there are multiple candidates.
		if hint == nil || best.score >= 0.92 || best.dist <= 420 {
			return best.box, true
		}
	}

	// Fallback to WinRT OCR boxes.
	var ocrBest *scored
	for _, ob := range ocrBoxes {
		b := Box{X1: ob.X1, Y1: ob.Y1, X2: ob.X2, Y2: ob.Y2, Name: ob.Text, Source: "ocr:winrt"}
		if b.Area() <= 0 || b.Area() > maxArea {
			continue
		}
		s := NameMatchScore(query, ob.Text)
		if s < 0.74 {
			continue
		}
		dist := 0.0
		if hint != nil {
			hx, hy := hint.Center()
			bx, by := b.Center()
			dist = math.Hypot(float64(bx-hx), float64(by-hy))
		}
		rank := s - 0.35*math.Min(1.0, dist/(diag*0.4))
		if ocrBest == nil || rank > ocrBest.rank {
			b.Score = s
			ocrBest = &scored{box: b, score: s, dist: dist, rank: rank}
		}
	}
	if ocrBest != nil && (hint == nil || ocrBest.score >= 0.92 || ocrBest.dist <= 380) {
		return ocrBest.box, true
	}
	return Box{}, false
}
