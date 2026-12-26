package agent

import (
	"errors"
	"fmt"
	"strconv"
	"strings"
	"unicode"
)

// Annotation represents a single HUD overlay drawing primitive passed to Direct2D.
type Annotation struct {
	Kind   string `json:"kind"` // box | circle | arrow | label | spotlight
	X1     int    `json:"x1"`
	Y1     int    `json:"y1"`
	X2     int    `json:"x2"`
	Y2     int    `json:"y2"`
	Radius int    `json:"radius,omitempty"`
	Label  string `json:"label,omitempty"`
	Color  string `json:"color,omitempty"`
	Step   int    `json:"step,omitempty"`
	TTLMS  int    `json:"ttl_ms,omitempty"`
	// Internal flag: true when coordinates were snapped by UIA/OCR.
	ExactGrounded bool `json:"-"`
}

// Call represents a single parsed primitive invocation inside the model's script.
type Call struct {
	Name   string
	Args   []any
	Kwargs map[string]any
}

type tokenKind int

const (
	tokEOF tokenKind = iota
	tokIdent
	tokNumber
	tokString
	tokLParen
	tokRParen
	tokLBracket
	tokRBracket
	tokComma
	tokAssign
	tokPlus
	tokMinus
	tokStar
	tokSlash
	tokNewline
)

type token struct {
	kind tokenKind
	val  string
}

func tokenize(src string) ([]token, error) {
	var toks []token
	i := 0
	n := len(src)
	for i < n {
		ch := src[i]
		if ch == ' ' || ch == '\t' || ch == '\r' {
			i++
			continue
		}
		if ch == '#' {
			for i < n && src[i] != '\n' {
				i++
			}
			continue
		}
		if ch == '\n' || ch == ';' {
			toks = append(toks, token{kind: tokNewline, val: "\n"})
			i++
			continue
		}
		switch ch {
		case '(':
			toks = append(toks, token{kind: tokLParen, val: "("})
			i++
		case ')':
			toks = append(toks, token{kind: tokRParen, val: ")"})
			i++
		case '[':
			toks = append(toks, token{kind: tokLBracket, val: "["})
			i++
		case ']':
			toks = append(toks, token{kind: tokRBracket, val: "]"})
			i++
		case ',':
			toks = append(toks, token{kind: tokComma, val: ","})
			i++
		case '=':
			toks = append(toks, token{kind: tokAssign, val: "="})
			i++
		case '+':
			toks = append(toks, token{kind: tokPlus, val: "+"})
			i++
		case '-':
			toks = append(toks, token{kind: tokMinus, val: "-"})
			i++
		case '*':
			toks = append(toks, token{kind: tokStar, val: "*"})
			i++
		case '/':
			if i+1 < n && src[i+1] == '/' {
				toks = append(toks, token{kind: tokSlash, val: "//"})
				i += 2
			} else {
				toks = append(toks, token{kind: tokSlash, val: "/"})
				i++
			}
		case '"', '\'':
			quote := ch
			i++
			var sb strings.Builder
			for i < n && src[i] != quote {
				if src[i] == '\\' && i+1 < n {
					i++
					switch src[i] {
					case 'n':
						sb.WriteByte('\n')
					case 'r':
						sb.WriteByte('\r')
					case 't':
						sb.WriteByte('\t')
					case '\\', '"', '\'':
						sb.WriteByte(src[i])
					default:
						sb.WriteByte(src[i])
					}
					i++
					continue
				}
				sb.WriteByte(src[i])
				i++
			}
			if i >= n {
				return nil, errors.New("unterminated string literal")
			}
			i++
			toks = append(toks, token{kind: tokString, val: sb.String()})
		default:
			if unicode.IsDigit(rune(ch)) {
				start := i
				for i < n && (unicode.IsDigit(rune(src[i])) || src[i] == '.') {
					i++
				}
				toks = append(toks, token{kind: tokNumber, val: src[start:i]})
			} else if unicode.IsLetter(rune(ch)) || ch == '_' {
				start := i
				for i < n && (unicode.IsLetter(rune(src[i])) || unicode.IsDigit(rune(src[i])) || src[i] == '_') {
					i++
				}
				toks = append(toks, token{kind: tokIdent, val: src[start:i]})
			} else {
				return nil, fmt.Errorf("unexpected character %q in script", ch)
			}
		}
	}
	toks = append(toks, token{kind: tokEOF})
	return toks, nil
}

type EvalFunc func(call Call) (any, error)

type parser struct {
	toks []token
	pos  int
	vars map[string]any
	exec EvalFunc
}

func (p *parser) peek() token {
	if p.pos >= len(p.toks) {
		return token{kind: tokEOF}
	}
	return p.toks[p.pos]
}

func (p *parser) next() token {
	t := p.peek()
	if p.pos < len(p.toks) {
		p.pos++
	}
	return t
}

// EvalScript safely parses and executes DeskDive's restricted Python-like script.
func EvalScript(src string, execFn EvalFunc) error {
	if strings.TrimSpace(src) == "" {
		return nil
	}
	toks, err := tokenize(src)
	if err != nil {
		return err
	}
	p := &parser{
		toks: toks,
		vars: map[string]any{},
		exec: execFn,
	}
	for p.peek().kind != tokEOF {
		if p.peek().kind == tokNewline {
			p.next()
			continue
		}
		// Reject disallowed keywords.
		if p.peek().kind == tokIdent {
			kw := p.peek().val
			switch kw {
			case "import", "from", "def", "class", "exec", "eval", "open", "os", "sys", "subprocess":
				return fmt.Errorf("disallowed script keyword: %s", kw)
			}
		}
		// Assignment: ident = expr
		if p.peek().kind == tokIdent && p.pos+1 < len(p.toks) && p.toks[p.pos+1].kind == tokAssign {
			name := p.next().val
			p.next() // '='
			val, err := p.parseExpr()
			if err != nil {
				return err
			}
			p.vars[name] = val
		} else {
			if _, err := p.parseExpr(); err != nil {
				return err
			}
		}
		for p.peek().kind == tokNewline {
			p.next()
		}
	}
	return nil
}

func (p *parser) parseExpr() (any, error) {
	return p.parseAdd()
}

func (p *parser) parseAdd() (any, error) {
	left, err := p.parseMul()
	if err != nil {
		return nil, err
	}
	for p.peek().kind == tokPlus || p.peek().kind == tokMinus {
		op := p.next().kind
		right, err := p.parseMul()
		if err != nil {
			return nil, err
		}
		lf, lok := AsFloat(left)
		rf, rok := AsFloat(right)
		if lok && rok {
			if op == tokPlus {
				left = lf + rf
			} else {
				left = lf - rf
			}
		} else if op == tokPlus {
			ls, ok1 := left.(string)
			rs, ok2 := right.(string)
			if ok1 && ok2 {
				left = ls + rs
			}
		}
	}
	return left, nil
}

func (p *parser) parseMul() (any, error) {
	left, err := p.parsePrimary()
	if err != nil {
		return nil, err
	}
	for p.peek().kind == tokStar || p.peek().kind == tokSlash {
		op := p.next()
		right, err := p.parsePrimary()
		if err != nil {
			return nil, err
		}
		lf, lok := AsFloat(left)
		rf, rok := AsFloat(right)
		if lok && rok {
			switch op.kind {
			case tokStar:
				left = lf * rf
			case tokSlash:
				if rf == 0 {
					return nil, errors.New("division by zero")
				}
				if op.val == "//" {
					left = float64(int(lf / rf))
				} else {
					left = lf / rf
				}
			}
		}
	}
	return left, nil
}

func (p *parser) parsePrimary() (any, error) {
	t := p.peek()
	var val any
	switch t.kind {
	case tokMinus:
		p.next()
		inner, err := p.parsePrimary()
		if err != nil {
			return nil, err
		}
		if f, ok := AsFloat(inner); ok {
			val = -f
		} else {
			return nil, errors.New("unary '-' expects number")
		}
	case tokNumber:
		p.next()
		f, err := strconv.ParseFloat(t.val, 64)
		if err != nil {
			return nil, err
		}
		val = f
	case tokString:
		p.next()
		val = t.val
	case tokLParen:
		p.next()
		if p.peek().kind == tokRParen {
			p.next()
			val = []any{}
		} else {
			first, err := p.parseExpr()
			if err != nil {
				return nil, err
			}
			if p.peek().kind == tokComma {
				items := []any{first}
				for p.peek().kind == tokComma {
					p.next()
					if p.peek().kind == tokRParen {
						break
					}
					it, err := p.parseExpr()
					if err != nil {
						return nil, err
					}
					items = append(items, it)
				}
				if p.next().kind != tokRParen {
					return nil, errors.New("expected ')'")
				}
				val = items
			} else {
				if p.next().kind != tokRParen {
					return nil, errors.New("expected ')'")
				}
				val = first
			}
		}
	case tokLBracket:
		p.next()
		var items []any
		for p.peek().kind != tokRBracket && p.peek().kind != tokEOF {
			it, err := p.parseExpr()
			if err != nil {
				return nil, err
			}
			items = append(items, it)
			if p.peek().kind == tokComma {
				p.next()
			} else {
				break
			}
		}
		if p.next().kind != tokRBracket {
			return nil, errors.New("expected ']'")
		}
		val = items
	case tokIdent:
		p.next()
		switch t.val {
		case "True", "true":
			val = true
		case "False", "false":
			val = false
		case "None", "null":
			val = nil
		default:
			if p.peek().kind == tokLParen {
				p.next() // '('
				call := Call{Name: t.val, Kwargs: map[string]any{}}
				for p.peek().kind != tokRParen && p.peek().kind != tokEOF {
					if p.peek().kind == tokIdent && p.pos+1 < len(p.toks) && p.toks[p.pos+1].kind == tokAssign {
						k := p.next().val
						p.next() // '='
						v, err := p.parseExpr()
						if err != nil {
							return nil, err
						}
						call.Kwargs[k] = v
					} else {
						v, err := p.parseExpr()
						if err != nil {
							return nil, err
						}
						call.Args = append(call.Args, v)
					}
					if p.peek().kind == tokComma {
						p.next()
					} else {
						break
					}
				}
				if p.next().kind != tokRParen {
					return nil, fmt.Errorf("expected ')' after %s(", call.Name)
				}
				var err error
				val, err = p.exec(call)
				if err != nil {
					return nil, err
				}
			} else {
				v, ok := p.vars[t.val]
				if !ok {
					return nil, fmt.Errorf("undefined variable: %s", t.val)
				}
				val = v
			}
		}
	default:
		return nil, fmt.Errorf("unexpected token %q in script", t.val)
	}

	// Support postfix indexing: expr[idx]
	for p.peek().kind == tokLBracket {
		p.next()
		idxVal, err := p.parseExpr()
		if err != nil {
			return nil, err
		}
		if p.next().kind != tokRBracket {
			return nil, errors.New("expected ']'")
		}
		idx, ok := AsInt(idxVal)
		if !ok {
			return nil, errors.New("index must be integer")
		}
		slice, ok := val.([]any)
		if !ok || idx < 0 || idx >= len(slice) {
			return nil, errors.New("index out of range")
		}
		val = slice[idx]
	}
	return val, nil
}

func AsFloat(v any) (float64, bool) {
	switch x := v.(type) {
	case float64:
		return x, true
	case int:
		return float64(x), true
	case int64:
		return float64(x), true
	default:
		return 0, false
	}
}

func AsInt(v any) (int, bool) {
	f, ok := AsFloat(v)
	if !ok {
		return 0, false
	}
	return int(f + 0.5*sign(f)), true
}

func sign(f float64) float64 {
	if f < 0 {
		return -1
	}
	return 1
}

func AsString(v any) string {
	if s, ok := v.(string); ok {
		return s
	}
	if v == nil {
		return ""
	}
	return fmt.Sprintf("%v", v)
}

func AsBool(v any) bool {
	if b, ok := v.(bool); ok {
		return b
	}
	return false
}

func AsPoint(v any) (int, int, bool) {
	sl, ok := v.([]any)
	if !ok || len(sl) < 2 {
		return 0, 0, false
	}
	x, ok1 := AsInt(sl[0])
	y, ok2 := AsInt(sl[1])
	return x, y, ok1 && ok2
}
