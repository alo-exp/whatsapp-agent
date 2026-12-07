package sendpreview

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"image/jpeg"
	"io"
	"mime"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/linkpreview"
)

const (
	maxJSONBytes = 64 << 10
	maxJPEGBytes = 300 << 10
	maxImageSide = 2048
)

var videoIDPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{11}$`)
var shareIDPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,128}$`)

// IsSupportedYouTubeURL reports whether raw enters the fixed-resource provider.
// It performs no network request and never accepts arbitrary thumbnail hosts.
func IsSupportedYouTubeURL(raw string) bool {
	_, ok := youtubeID(raw)
	return ok
}

// youtubeID accepts only unambiguous HTTPS video links; it never resolves hosts.
func youtubeID(raw string) (string, bool) {
	if len(raw) > 2048 || strings.ContainsAny(raw, "%#\\") {
		return "", false
	}
	u, err := url.Parse(raw)
	if err != nil || u.Scheme != "https" || u.User != nil || u.RawPath != "" || u.Opaque != "" || (u.ForceQuery && u.RawQuery == "") {
		return "", false
	}
	q, err := url.ParseQuery(u.RawQuery)
	if err != nil {
		return "", false
	}
	for key, values := range q {
		if len(values) != 1 || (key != "v" && key != "si") || (key == "si" && !shareIDPattern.MatchString(values[0])) {
			return "", false
		}
	}
	var id string
	switch u.Host {
	case "youtube.com", "www.youtube.com":
		if u.Path != "/watch" || len(q["v"]) != 1 {
			return "", false
		}
		id = q.Get("v")
	case "youtu.be":
		if len(q["v"]) != 0 || !strings.HasPrefix(u.Path, "/") {
			return "", false
		}
		id = strings.TrimPrefix(u.Path, "/")
	default:
		return "", false
	}
	return id, videoIDPattern.MatchString(id)
}

type oembed struct {
	Type            string `json:"type"`
	Version         string `json:"version"`
	ProviderName    string `json:"provider_name"`
	ProviderURL     string `json:"provider_url"`
	Title           string `json:"title"`
	ThumbnailURL    string `json:"thumbnail_url"`
	ThumbnailWidth  int    `json:"thumbnail_width"`
	ThumbnailHeight int    `json:"thumbnail_height"`
}

func youtubeFallback(ctx context.Context, client *http.Client, original, id string) (*linkpreview.Preview, error) {
	// Copy the safe client so the upstream ordinary path keeps its redirect policy.
	fallbackClient := *client
	fallbackClient.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	query := url.Values{"url": {"https://www.youtube.com/watch?v=" + id}, "format": {"json"}}
	body, err := boundedGet(ctx, &fallbackClient, "https://www.youtube.com/oembed?"+query.Encode(), "application/json", maxJSONBytes)
	if err != nil {
		return nil, fmt.Errorf("YouTube oEmbed: %w", err)
	}
	if _, err := decodeYouTubeMetadata(id, body); err != nil {
		return nil, err
	}
	thumbnailURL := "https://i.ytimg.com/vi/" + id + "/hqdefault.jpg"
	thumbnail, err := boundedGet(ctx, &fallbackClient, thumbnailURL, "image/jpeg", maxJPEGBytes)
	if err != nil {
		return nil, fmt.Errorf("YouTube thumbnail: %w", err)
	}
	return decodeYouTubePreview(ctx, original, id, body, thumbnail)
}

func decodeYouTubeMetadata(id string, body []byte) (oembed, error) {
	var metadata oembed
	if len(body) > maxJSONBytes {
		return metadata, fmt.Errorf("YouTube oEmbed too large")
	}
	if err := validateJSON(body); err != nil {
		return metadata, fmt.Errorf("YouTube oEmbed JSON: %w", err)
	}
	if err := json.Unmarshal(body, &metadata); err != nil {
		return metadata, fmt.Errorf("YouTube oEmbed metadata: %w", err)
	}
	thumbnailURL := "https://i.ytimg.com/vi/" + id + "/hqdefault.jpg"
	if metadata.Type != "video" || metadata.Version != "1.0" || metadata.ProviderName != "YouTube" || metadata.ProviderURL != "https://www.youtube.com/" || metadata.ThumbnailURL != thumbnailURL {
		return metadata, fmt.Errorf("invalid YouTube oEmbed identity or thumbnail")
	}
	if strings.TrimSpace(metadata.Title) == "" || len(metadata.Title) > 1024 || strings.ContainsFunc(metadata.Title, unicode.IsControl) {
		return metadata, fmt.Errorf("invalid YouTube oEmbed title")
	}
	if !validDimensions(metadata.ThumbnailWidth, metadata.ThumbnailHeight) {
		return metadata, fmt.Errorf("invalid YouTube thumbnail dimensions")
	}
	return metadata, nil
}

func decodeYouTubePreview(ctx context.Context, original, id string, body, thumbnail []byte) (*linkpreview.Preview, error) {
	metadata, err := decodeYouTubeMetadata(id, body)
	if err != nil {
		return nil, err
	}
	if len(thumbnail) > maxJPEGBytes {
		return nil, fmt.Errorf("YouTube thumbnail too large")
	}
	config, err := jpeg.DecodeConfig(bytes.NewReader(thumbnail))
	if err != nil || !validDimensions(config.Width, config.Height) || config.Width != metadata.ThumbnailWidth || config.Height != metadata.ThumbnailHeight {
		return nil, fmt.Errorf("invalid YouTube JPEG dimensions")
	}
	// One byte per Read prevents jpeg's private read-ahead buffer from hiding
	// trailing bytes. Both the encoded size and allocation dimensions are bounded.
	reader := &jpegReader{ctx: ctx, data: bytes.NewReader(thumbnail)}
	if _, err := jpeg.Decode(reader); err != nil {
		return nil, fmt.Errorf("invalid YouTube JPEG: %w", err)
	}
	if reader.data.Len() != 0 {
		return nil, fmt.Errorf("trailing YouTube JPEG data")
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	return &linkpreview.Preview{URL: original, Title: metadata.Title, Thumbnail: thumbnail}, nil
}

func validDimensions(width, height int) bool {
	return width > 0 && height > 0 && width <= maxImageSide && height <= maxImageSide
}

type jpegReader struct {
	ctx  context.Context
	data *bytes.Reader
}

func (r *jpegReader) Read(p []byte) (int, error) {
	if err := r.ctx.Err(); err != nil {
		return 0, err
	}
	if len(p) > 1 {
		p = p[:1]
	}
	return r.data.Read(p)
}

func boundedGet(ctx context.Context, client *http.Client, raw, contentType string, limit int64) ([]byte, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, raw, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("User-Agent", "wacli")
	req.Header.Set("Accept", contentType)
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("HTTP status %d", resp.StatusCode)
	}
	gotType, _, err := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	if err != nil || gotType != contentType {
		return nil, fmt.Errorf("unexpected response Content-Type")
	}
	if resp.ContentLength > limit {
		return nil, fmt.Errorf("response body too large")
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil {
		return nil, err
	}
	if int64(len(body)) > limit {
		return nil, fmt.Errorf("response body too large")
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	return body, nil
}

// Reject duplicate keys at every nesting level before decoding typed metadata.
func validateJSON(body []byte) error {
	if !utf8.Valid(body) {
		return fmt.Errorf("invalid UTF-8")
	}
	d := json.NewDecoder(bytes.NewReader(body))
	if err := jsonValue(d, 0); err != nil {
		return err
	}
	if _, err := d.Token(); err != io.EOF {
		return fmt.Errorf("trailing JSON data")
	}
	if len(bytes.TrimSpace(body)) == 0 || bytes.TrimSpace(body)[0] != '{' {
		return fmt.Errorf("expected JSON object")
	}
	return nil
}

func jsonValue(d *json.Decoder, depth int) error {
	if depth > 32 {
		return fmt.Errorf("JSON nesting too deep")
	}
	token, err := d.Token()
	if err != nil {
		return err
	}
	delim, compound := token.(json.Delim)
	if !compound {
		return nil
	}
	switch delim {
	case '{':
		seen := make(map[string]bool)
		for d.More() {
			key, err := d.Token()
			if err != nil {
				return err
			}
			name, ok := key.(string)
			if !ok || seen[name] {
				return fmt.Errorf("invalid or duplicate JSON key")
			}
			seen[name] = true
			if err := jsonValue(d, depth+1); err != nil {
				return err
			}
		}
	case '[':
		for d.More() {
			if err := jsonValue(d, depth+1); err != nil {
				return err
			}
		}
	default:
		return fmt.Errorf("unexpected JSON delimiter")
	}
	_, err = d.Token()
	return err
}
