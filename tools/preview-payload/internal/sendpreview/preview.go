// Package sendpreview prepares preview metadata without a WhatsApp connection.
package sendpreview

import (
	"context"
	"net/http"
	"time"

	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/linkpreview"
)

// Fetch uses a fixed-resource, bounded Python HTTPS helper for the strict
// YouTube video URL subset, and upstream's unchanged safe client otherwise.
func Fetch(ctx context.Context, rawURL string) (*linkpreview.Preview, error) {
	client := linkpreview.NewSafeHTTPClient()
	defer client.CloseIdleConnections()
	return fetchWithProvider(ctx, client, rawURL, runYouTubePython)
}

// fetchWithProvider routes only the strict official-video URL subset. The
// provider receives an ID, never an arbitrary URL or caller-controlled host.
func fetchWithProvider(ctx context.Context, client *http.Client, rawURL string, provider func(context.Context, string) ([]byte, []byte, error)) (*linkpreview.Preview, error) {
	if id, ok := youtubeID(rawURL); ok {
		ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
		defer cancel()
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		metadata, thumbnail, err := provider(ctx, id)
		if err != nil {
			return nil, err
		}
		return decodeYouTubePreview(ctx, rawURL, id, metadata, thumbnail)
	}
	return fetch(ctx, client, rawURL)
}

func fetch(ctx context.Context, client *http.Client, rawURL string) (*linkpreview.Preview, error) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	preview, err := linkpreview.Fetch(ctx, client, rawURL)
	if err == nil {
		return preview, nil
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	id, ok := youtubeID(rawURL)
	if !ok {
		return nil, err
	}
	return youtubeFallback(ctx, client, rawURL, id)
}
