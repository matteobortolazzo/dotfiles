package main

import (
	"log"
	"os"
	"strings"
	"testing"
	"time"
)

func keysDown(ks ...int) [keyCount]bool {
	var s [keyCount]bool
	for _, k := range ks {
		s[k] = true
	}
	return s
}

func TestTapAndHoldClassification(t *testing.T) {
	var p pressTracker
	t0 := time.Unix(1000, 0)

	// Tap: ~0.1 s down-to-up.
	if got := p.Update(keysDown(3), t0); len(got) != 0 {
		t.Fatalf("down emitted %v", got)
	}
	if got := p.Update(keysDown(), t0.Add(100*time.Millisecond)); len(got) != 1 || got[0] != (press{3, tap}) {
		t.Fatalf("tap: got %v", got)
	}

	// Hold fires from Poll while still down, once, and release is silent.
	p.Update(keysDown(14), t0)
	if got := p.Poll(t0.Add(time.Second)); len(got) != 0 {
		t.Fatalf("early poll: %v", got)
	}
	if got := p.Poll(t0.Add(holdTime)); len(got) != 1 || got[0] != (press{14, hold}) {
		t.Fatalf("hold poll: %v", got)
	}
	if got := p.Poll(t0.Add(2 * holdTime)); len(got) != 0 {
		t.Fatalf("hold fired twice: %v", got)
	}
	if got := p.Update(keysDown(), t0.Add(2*holdTime)); len(got) != 0 {
		t.Fatalf("release after hold emitted %v", got)
	}

	// Long press released before any Poll still counts as a hold.
	p.Update(keysDown(5), t0)
	if got := p.Update(keysDown(), t0.Add(2*time.Second)); len(got) != 1 || got[0] != (press{5, hold}) {
		t.Fatalf("late release: %v", got)
	}

	// Repeated identical reports are not new presses.
	p.Update(keysDown(1), t0)
	p.Update(keysDown(1), t0.Add(50*time.Millisecond))
	if got := p.Update(keysDown(), t0.Add(80*time.Millisecond)); len(got) != 1 {
		t.Fatalf("duplicate report: %v", got)
	}
}

func lineTexts(tl Tile) string {
	var s []string
	for _, l := range tl.Lines {
		s = append(s, l.Text)
	}
	return strings.Join(s, "|")
}

func TestPowerKeyNeedsHoldThenPress(t *testing.T) {
	ui := NewUI(true, "exa")
	now := time.Now()
	ui.Press(press{14, tap}, now)
	if ui.page != pageMain {
		t.Fatal("a tap on power must not open the confirm page")
	}
	ui.Press(press{14, hold}, now)
	if ui.page != pagePower {
		t.Fatal("hold on power should open the confirm page")
	}
	ui.Press(press{12, tap}, now) // cancel
	if ui.page != pageMain {
		t.Fatal("cancel should return to main")
	}
	ui.Press(press{14, hold}, now)
	ui.Tick(now.Add(powerTimeout + time.Second))
	if ui.page != pageMain {
		t.Fatal("confirm page should time out")
	}
}

func TestUPSTakeover(t *testing.T) {
	ui := NewUI(true, "exa")
	t0 := time.Now()
	ui.page = pageAgents
	ui.SetStats(Stats{UPSOK: true, UPS: UPS{Status: "OB DISCHRG", Charge: 90}}, t0)
	tiles, _ := ui.frame(t0.Add(30 * time.Second))
	if got := lineTexts(tiles[4]); !strings.Contains(got, "4:30") {
		t.Fatalf("countdown tile = %q", got)
	}
	// upsc failing mid-outage keeps the takeover.
	ui.SetStats(Stats{}, t0.Add(time.Minute))
	if !ui.takeover() {
		t.Fatal("takeover lost on a failed probe")
	}
	ui.Press(press{10, tap}, t0) // back to normal view
	if ui.takeover() || ui.page != pageAgents {
		t.Fatal("dismiss should reveal the previous page")
	}
	ui.SetStats(Stats{UPSOK: true, UPS: UPS{Status: "OL CHRG"}}, t0.Add(2*time.Minute))
	if !ui.obSince.IsZero() || ui.upsDismissed {
		t.Fatal("OL should clear the outage")
	}
}

func TestAgentsRowCounts(t *testing.T) {
	ui := NewUI(true, "exa")
	now := time.Now()
	snap, err := decodeSnapshot([]byte(liveSnapshot))
	if err != nil {
		t.Fatal(err)
	}
	ui.SetSnapshot(snap, now)
	tiles, keys := ui.frame(now)
	want := []string{"▶ 1|RUNNING|", "! 1|INPUT|", "✗ 1|FAILED|", "✓ 1|DONE|", "~ 1|IDLE|"}
	for i, w := range want {
		if got := lineTexts(tiles[5+i]); got != w {
			t.Errorf("tile %d = %q, want %q", 5+i, got, w)
		}
	}
	keys[7].tap()
	if ui.page != pageAgents {
		t.Fatalf("tap on a count: page %v", ui.page)
	}
	ui.page = pageMain
	ui.SetSnapshot(nil, now)
	tiles, _ = ui.frame(now)
	if got := lineTexts(tiles[5]); got != "AGENTS|no|daemon" {
		t.Errorf("no daemon tile %q", got)
	}
}

func TestVT1HighlightAndStream(t *testing.T) {
	ui := NewUI(true, "exa")
	now := time.Now()
	ui.SetStats(Stats{VT1OK: true, VT1: "greetd-autologin@gamescope.service", Stream: true}, now)
	tiles, _ := ui.frame(now)
	if tiles[11].Tint != cAccent || tiles[10].Tint == cAccent {
		t.Error("GAME should be the gold tile")
	}
	if !strings.Contains(lineTexts(tiles[11]), "live") {
		t.Error("streaming badge missing")
	}
}

func TestWrap(t *testing.T) {
	got := wrap("Claude Code refine ticket", 9, 2)
	if len(got) != 2 || got[0] != "Claude" || got[1] != "Code" {
		t.Errorf("got %q", got)
	}
}

func TestDesktopModesNeedHold(t *testing.T) {
	ui := NewUI(true, "exa")
	now := time.Now()
	ui.SetStats(Stats{VT1OK: true}, now)
	_, keys := ui.frame(now)
	for key := 10; key <= 13; key++ {
		keys[key].tap()
		if !ui.pending[key].IsZero() {
			t.Errorf("key %d: a tap started an action", key)
		}
		if keys[key].hold == nil {
			t.Fatalf("key %d: no hold action", key)
		}
		keys[key].hold()
		if ui.pending[key].IsZero() {
			t.Errorf("key %d: hold did not start the action", key)
		}
	}
}

// runLog captures what -dry-run would have executed.
func runLog(t *testing.T) *strings.Builder {
	t.Helper()
	var b strings.Builder
	log.SetOutput(&b)
	t.Cleanup(func() { log.SetOutput(os.Stderr) })
	return &b
}

func TestActiveSessionKeyStopsIt(t *testing.T) {
	for _, tc := range []struct {
		key  int
		unit string
	}{
		{10, "greetd-autologin@niri.service"},
		{11, "greetd-autologin@gamescope.service"},
		{12, "greetd.service"},
	} {
		ui := NewUI(true, "exa")
		now := time.Now()
		ui.SetStats(Stats{VT1OK: true, VT1: tc.unit}, now)
		tiles, keys := ui.frame(now)
		if got := lineTexts(tiles[tc.key]); got != tiles[tc.key].Lines[0].Text+"|● on|hold: off" {
			t.Errorf("key %d tile = %q", tc.key, got)
		}
		out := runLog(t)
		keys[tc.key].tap()
		keys[tc.key].hold()
		if got := out.String(); !strings.HasSuffix(strings.TrimSpace(got), "desktop down") || strings.Count(got, "would run") != 1 {
			t.Errorf("key %d: hold while on ran %q, want only desktop down", tc.key, got)
		}
		// The other session keys still start theirs.
		for other := 10; other <= 12; other++ {
			if other == tc.key {
				continue
			}
			if strings.Contains(lineTexts(tiles[other]), "off") {
				t.Errorf("key %d: inactive key offers off", other)
			}
		}
	}
}

func TestInactiveSessionKeyStartsIt(t *testing.T) {
	ui := NewUI(true, "exa")
	now := time.Now()
	ui.SetStats(Stats{VT1OK: true}, now) // plain tty
	_, keys := ui.frame(now)
	out := runLog(t)
	keys[10].hold()
	keys[11].hold()
	keys[13].hold()
	got := out.String()
	for _, want := range []string{"desktop up niri", "desktop up gamescope", "desktop down"} {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q in %q", want, got)
		}
	}
}

func TestSecondHoldWhilePendingIsIgnored(t *testing.T) {
	ui := NewUI(true, "exa")
	t0 := time.Now()
	ui.SetStats(Stats{VT1OK: true}, t0)
	out := runLog(t)
	ui.Press(press{10, hold}, t0)
	// vt1 flips to the session just started; a second hold inside the "…"
	// window must not turn it straight back off.
	ui.SetStats(Stats{VT1OK: true, VT1: "greetd-autologin@niri.service"}, t0.Add(2*time.Second))
	ui.Press(press{10, hold}, t0.Add(3*time.Second))
	if got := out.String(); strings.Contains(got, "desktop down") || strings.Count(got, "would run") != 1 {
		t.Fatalf("second hold ran something: %q", got)
	}
	ui.Press(press{10, hold}, t0.Add(pendingShown+time.Second))
	if got := out.String(); !strings.Contains(got, "desktop down") {
		t.Fatalf("hold after the pending window should stop niri: %q", got)
	}
}
