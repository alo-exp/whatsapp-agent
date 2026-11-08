package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"image"
	"image/jpeg"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/linkpreview"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"google.golang.org/protobuf/proto"
)

const syntheticURL = "https://youtu.be/Synthetic03?si=SYNTHETIC_SHARE_03"

func syntheticPreview(t *testing.T) *linkpreview.Preview {
	t.Helper()
	var thumbnail bytes.Buffer
	if err := jpeg.Encode(&thumbnail, image.NewRGBA(image.Rect(0, 0, 16, 12)), nil); err != nil {
		t.Fatal(err)
	}
	return &linkpreview.Preview{URL: syntheticURL, Title: "SYNTHETIC " + strings.Repeat("x", 600) + "\n", Description: "SYNTHETIC offline CLI fixture", Thumbnail: thumbnail.Bytes()}
}

func TestRunRejectsInvalidInputsBeforeNetworkOrOutput(t *testing.T) {
	for _, tc := range []struct {
		name  string
		flags []string
	}{
		{"missing live", []string{"--url", syntheticURL, "--text", syntheticURL}},
		{"missing url", []string{"--live", "--text", syntheticURL}},
		{"missing text", []string{"--live", "--url", syntheticURL}},
		{"empty text", []string{"--live", "--url", syntheticURL, "--text", ""}},
		{"url absent from text", []string{"--live", "--url", syntheticURL, "--text", "SYNTHETIC no visible URL"}},
		{"other first url", []string{"--live", "--url", syntheticURL, "--text", "https://example.test/first " + syntheticURL}},
		{"extra positional", []string{"--live", "--url", syntheticURL, "--text", syntheticURL, "extra"}},
		{"unknown account flag", []string{"--live", "--account", "SYNTHETIC"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "absent.pb")
			args := append(append([]string(nil), tc.flags...), "--out", path)
			calls := 0
			var stdout, stderr bytes.Buffer
			err := run(context.Background(), args, &stdout, &stderr, func(context.Context, string) (*linkpreview.Preview, error) { calls++; return syntheticPreview(t), nil })
			if err == nil {
				t.Fatal("invalid CLI input accepted")
			}
			if calls != 0 || stdout.Len() != 0 {
				t.Fatalf("rejected input fetched %d times or produced success output %q", calls, stdout.String())
			}
			if _, err := os.Lstat(path); !os.IsNotExist(err) {
				t.Fatalf("rejected input created output: %v", err)
			}
		})
	}
	var stdout, stderr bytes.Buffer
	if err := run(context.Background(), []string{"--live", "--url", syntheticURL, "--text", syntheticURL}, &stdout, &stderr, func(context.Context, string) (*linkpreview.Preview, error) {
		t.Fatal("missing out fetched")
		return nil, nil
	}); err == nil {
		t.Fatal("missing output path accepted")
	}
}

func TestRunWritesPrivateProtobufAndBoundedSummary(t *testing.T) {
	path := filepath.Join(t.TempDir(), "synthetic.pb")
	text := "  SYNTHETIC CLI\n" + syntheticURL + "\nTrailing space "
	preview := syntheticPreview(t)
	var stdout, stderr bytes.Buffer
	calls := 0
	ctx := context.WithValue(context.Background(), struct{}{}, "SYNTHETIC context")
	err := run(ctx, []string{"--live", "--url", syntheticURL, "--text", text, "--out", path}, &stdout, &stderr, func(gotCtx context.Context, raw string) (*linkpreview.Preview, error) {
		calls++
		if gotCtx != ctx || raw != syntheticURL {
			t.Fatal("fetch context or original URL changed")
		}
		return preview, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if calls != 1 {
		t.Fatalf("fetch calls = %d", calls)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("payload missing: %v", err)
	}
	info, err := os.Stat(path)
	if err != nil || info.Mode().Perm() != 0600 {
		t.Fatalf("private file mode: %v, %v", info, err)
	}
	var message waE2E.Message
	if err := proto.Unmarshal(data, &message); err != nil {
		t.Fatal(err)
	}
	ext := message.GetExtendedTextMessage()
	if ext == nil || ext.GetText() != text || ext.GetMatchedText() != syntheticURL || ext.GetTitle() != preview.Title || !bytes.Equal(ext.GetJPEGThumbnail(), preview.Thumbnail) || ext.GetPreviewType() != waE2E.ExtendedTextMessage_IMAGE {
		t.Fatal("CLI protobuf contract mismatch")
	}
	var summary struct {
		Title           string `json:"title"`
		Output          string `json:"output"`
		ThumbnailBytes  int    `json:"thumbnail_bytes"`
		ThumbnailSHA256 string `json:"thumbnail_sha256"`
		PayloadBytes    int    `json:"payload_bytes"`
		PreviewType     string `json:"preview_type"`
	}
	if err := json.Unmarshal(stdout.Bytes(), &summary); err != nil {
		t.Fatalf("summary is not one JSON object: %q: %v", stdout.String(), err)
	}
	hash := sha256.Sum256(preview.Thumbnail)
	if !strings.HasPrefix(summary.Title, "SYNTHETIC ") || len([]rune(summary.Title)) > 160 || summary.Output != path || summary.ThumbnailBytes != len(preview.Thumbnail) || summary.ThumbnailSHA256 != hex.EncodeToString(hash[:]) || summary.PayloadBytes != len(data) || summary.PreviewType != "IMAGE" {
		t.Fatalf("summary contract mismatch: %s", stdout.String())
	}
	if stdout.Len() > 1024 || stderr.Len() != 0 {
		t.Fatalf("summary is unbounded or stderr nonempty: stdout=%d stderr=%q", stdout.Len(), stderr.String())
	}
}

func TestRunFetchFailureLeavesNoOutputOrSuccessSummary(t *testing.T) {
	path := filepath.Join(t.TempDir(), "absent.pb")
	want := errors.New("SYNTHETIC fetch failed")
	var stdout, stderr bytes.Buffer
	err := run(context.Background(), []string{"--live", "--url", syntheticURL, "--text", syntheticURL, "--out", path}, &stdout, &stderr, func(context.Context, string) (*linkpreview.Preview, error) { return nil, want })
	if !errors.Is(err, want) || stdout.Len() != 0 {
		t.Fatalf("fetch failure obscured: %v, stdout=%q", err, stdout.String())
	}
	if _, err := os.Lstat(path); !os.IsNotExist(err) {
		t.Fatalf("fetch failure created file: %v", err)
	}
}

func TestRunRefusesExistingOutputWithoutSuccessSummary(t *testing.T) {
	path := filepath.Join(t.TempDir(), "existing.pb")
	want := []byte("SYNTHETIC existing content")
	if err := os.WriteFile(path, want, 0600); err != nil {
		t.Fatal(err)
	}
	var stdout, stderr bytes.Buffer
	err := run(context.Background(), []string{"--live", "--url", syntheticURL, "--text", syntheticURL, "--out", path}, &stdout, &stderr, func(context.Context, string) (*linkpreview.Preview, error) { return syntheticPreview(t), nil })
	if err == nil || stdout.Len() != 0 {
		t.Fatalf("overwrite accepted or success printed: %v %q", err, stdout.String())
	}
	got, err := os.ReadFile(path)
	if err != nil || !bytes.Equal(got, want) {
		t.Fatalf("existing output changed: %q, %v", got, err)
	}
}
