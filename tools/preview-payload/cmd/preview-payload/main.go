// Command preview-payload fetches public metadata and writes a local protobuf.
package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"

	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/linkpreview"
	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/sendpreview"
	"google.golang.org/protobuf/proto"
)

type previewFetcher func(context.Context, string) (*linkpreview.Preview, error)

func run(ctx context.Context, args []string, stdout, stderr io.Writer, fetch previewFetcher) error {
	flags := flag.NewFlagSet("preview-payload", flag.ContinueOnError)
	flags.SetOutput(stderr)
	live := flags.Bool("live", false, "allow public metadata and thumbnail requests")
	rawURL := flags.String("url", "", "original URL, also first HTTP URL in text")
	text := flags.String("text", "", "exact visible message text")
	out := flags.String("out", "", "new local protobuf file; existing paths are refused")
	if err := flags.Parse(args); err != nil {
		return err
	}
	if !*live || *rawURL == "" || *text == "" || *out == "" || flags.NArg() != 0 {
		return fmt.Errorf("require --live --url URL --text TEXT --out NEW_FILE and no positional arguments")
	}
	if linkpreview.FindFirstHTTPURL(*text) != *rawURL {
		return fmt.Errorf("--url must equal the first HTTP URL in --text")
	}
	outputPath, err := filepath.Abs(*out)
	if err != nil {
		return fmt.Errorf("resolve output path: %w", err)
	}
	preview, err := fetch(ctx, *rawURL)
	if err != nil {
		return fmt.Errorf("fetch preview: %w", err)
	}
	message, err := sendpreview.BuildMessage(*text, *rawURL, preview)
	if err != nil {
		return err
	}
	if err := sendpreview.WritePayload(outputPath, message); err != nil {
		return err
	}
	title := []rune(preview.Title)
	if len(title) > 160 {
		title = title[:160]
	}
	return json.NewEncoder(stdout).Encode(map[string]any{
		"output":           outputPath,
		"title":            string(title),
		"preview_type":     message.GetExtendedTextMessage().GetPreviewType().String(),
		"payload_bytes":    proto.Size(message),
		"thumbnail_bytes":  len(preview.Thumbnail),
		"thumbnail_sha256": fmt.Sprintf("%x", sha256.Sum256(preview.Thumbnail)),
	})
}

func main() {
	if err := run(context.Background(), os.Args[1:], os.Stdout, os.Stderr, sendpreview.Fetch); err != nil {
		fmt.Fprintln(os.Stderr, "preview-payload:", err)
		os.Exit(1)
	}
}
