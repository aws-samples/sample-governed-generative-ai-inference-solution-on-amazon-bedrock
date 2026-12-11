package main

// ABOUTME: Pins that a quota response with no token limit (a cost-only policy) prints no "/ 0 tokens"
// ABOUTME: usage line in the terminal messages and no monthly token section on the browser page.

import (
	"bytes"
	"os"
	"strings"
	"testing"

	"gip-go/internal/quota"
)

func captureStderr(t *testing.T, fn func()) string {
	t.Helper()
	old := os.Stderr
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatalf("os.Pipe: %v", err)
	}
	os.Stderr = w
	fn()
	w.Close()
	os.Stderr = old
	var buf bytes.Buffer
	if _, err := buf.ReadFrom(r); err != nil {
		t.Fatalf("read stderr: %v", err)
	}
	return buf.String()
}

// costOnlyBlock is the quota_check response for a user over a $1.00 monthly budget with no token limit.
func costOnlyBlock() *quota.Result {
	return &quota.Result{
		Allowed: false,
		Reason:  "monthly_cost_exceeded",
		Message: "Monthly spend limit exceeded: $1.25 / $1.00 (125.0%). Contact your administrator.",
		Usage: map[string]interface{}{
			"monthly_tokens":  float64(1234567),
			"monthly_limit":   float64(0),
			"monthly_percent": float64(0),
			"daily_tokens":    float64(1000),
		},
		Policy: map[string]interface{}{"type": "user", "identifier": "alice@example.com"},
	}
}

func TestPrintQuotaBlockedCostOnlyHasNoZeroTokenLine(t *testing.T) {
	t.Setenv("GIP_NO_BROWSER_NOTIFICATION", "1")
	out := captureStderr(t, func() { printQuotaBlocked(costOnlyBlock()) })
	if !strings.Contains(out, "Monthly spend limit exceeded: $1.25 / $1.00") {
		t.Errorf("message missing:\n%s", out)
	}
	if strings.Contains(out, "/ 0 tokens") {
		t.Errorf("printed a usage line against a zero token limit:\n%s", out)
	}
	if strings.Contains(out, "Current Usage:") {
		t.Errorf("printed a Current Usage heading with no line under it:\n%s", out)
	}
	if !strings.Contains(out, "Policy: user:alice@example.com") {
		t.Errorf("policy line missing:\n%s", out)
	}
}

func TestPrintQuotaBlockedTokenLimitKeepsUsageLine(t *testing.T) {
	t.Setenv("GIP_NO_BROWSER_NOTIFICATION", "1")
	qr := costOnlyBlock()
	qr.Reason = "monthly_exceeded"
	qr.Usage["monthly_limit"] = float64(1000)
	qr.Usage["monthly_percent"] = float64(123456.7)
	out := captureStderr(t, func() { printQuotaBlocked(qr) })
	if !strings.Contains(out, "Current Usage:") || !strings.Contains(out, "Monthly: 1,234,567 / 1,000 tokens") {
		t.Errorf("token usage line missing:\n%s", out)
	}
}

func TestPrintQuotaWarningCostOnlyHasNoZeroTokenLine(t *testing.T) {
	t.Setenv("GIP_NO_BROWSER_NOTIFICATION", "1")
	qr := &quota.Result{
		Allowed: true,
		Usage: map[string]interface{}{
			"monthly_tokens":  float64(5000),
			"monthly_limit":   float64(0),
			"monthly_percent": float64(0),
			"daily_tokens":    float64(1700000),
			"daily_limit":     float64(2000000),
			"daily_percent":   float64(85),
		},
	}
	out := captureStderr(t, func() { printQuotaWarning(qr) })
	if !strings.Contains(out, "QUOTA WARNING") {
		t.Fatalf("no warning at 85%% of the daily limit:\n%s", out)
	}
	if strings.Contains(out, "/ 0 tokens") {
		t.Errorf("printed a usage line against a zero token limit:\n%s", out)
	}
	if !strings.Contains(out, "Daily: 1,700,000 / 2,000,000 tokens") {
		t.Errorf("daily line missing:\n%s", out)
	}
}

func TestQuotaPageOmitsMonthlySectionWithoutTokenLimit(t *testing.T) {
	qr := costOnlyBlock()
	page := renderQuotaPage(t, qr.Usage, qr.Message, true)
	if strings.Contains(page, "Monthly Usage") {
		t.Errorf("monthly token section rendered with no token limit:\n%s", page)
	}
	if strings.Contains(page, " / 0 (") {
		t.Errorf("page shows usage against a zero limit:\n%s", page)
	}
	if !strings.Contains(page, "Monthly spend limit exceeded") {
		t.Errorf("message missing:\n%s", page)
	}

	withLimit := renderQuotaPage(t, warningResult().Usage, "", false)
	if !strings.Contains(withLimit, "Monthly Usage") {
		t.Errorf("monthly section missing when a token limit is set:\n%s", withLimit)
	}
}
