package grounding

import (
	"testing"

	"deskdive/internal/native"
)

func TestSnapBoxExactRescueAndOCRFallback(t *testing.T) {
	uia := []native.UIAElement{
		{Name: "OBS Studio", Source: "desktop", X1: 10, Y1: 100, X2: 90, Y2: 190},
		{Name: "Blender 5.2", Source: "desktop", X1: 100, Y1: 100, X2: 180, Y2: 190},
		{Name: "腾讯会议", Source: "desktop", X1: 300, Y1: 100, X2: 380, Y2: 190},
		{Name: "Big Container", Source: "foreground", X1: 0, Y1: 0, X2: 2400, Y2: 1300},
	}

	// Unique exact UIA rescue even with 350px drift!
	hint := &Box{X1: 650, Y1: 420, X2: 730, Y2: 500}
	snapped, ok := SnapBox("腾讯会议", hint, uia, nil, 2560, 1440)
	if !ok {
		t.Fatalf("expected UIA exact rescue")
	}
	if snapped.X1 != 300 || snapped.Y1 != 100 || snapped.Source != "uia:desktop" {
		t.Fatalf("unexpected snapped box: %+v", snapped)
	}

	// Generic labels are skipped.
	if _, ok := SnapBox("点这里", hint, uia, nil, 2560, 1440); ok {
		t.Fatalf("generic label must not snap")
	}

	// OCR fallback when UIA misses.
	ocr := []native.OCRBox{
		{Text: "个人资料", X1: 120, Y1: 620, X2: 210, Y2: 652},
	}
	got, ok := SnapBox("个人资料", &Box{X1: 140, Y1: 640, X2: 220, Y2: 670}, uia, ocr, 2560, 1440)
	if !ok || got.Source != "ocr:winrt" || got.X1 != 120 {
		t.Fatalf("expected OCR fallback snap, got (%v, %+v)", ok, got)
	}
}
