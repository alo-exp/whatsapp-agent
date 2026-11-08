package sendpreview

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"image"
	"image/color"
	"image/jpeg"
	"io"
	"net/http"
	"net/url"
	"strings"
	"testing"
	"time"
)

const videoID = "Synthetic01"
const watchURL = "https://www.youtube.com/watch?v=" + videoID

func syntheticJPEG(t *testing.T, width, height int) []byte {
	t.Helper()
	img := image.NewRGBA(image.Rect(0, 0, width, height))
	for y := 0; y < height; y++ {
		for x := 0; x < width; x++ {
			img.Set(x, y, color.RGBA{30, 70, 110, 255})
		}
	}
	var b bytes.Buffer
	if err := jpeg.Encode(&b, img, nil); err != nil {
		t.Fatal(err)
	}
	return b.Bytes()
}

func metadataFor(id string) map[string]any {
	return map[string]any{
		"type": "video", "version": "1.0", "provider_name": "YouTube", "provider_url": "https://www.youtube.com/",
		"title": "SYNTHETIC: offline video", "author_name": "Synthetic author", "author_url": "https://example.test/author",
		"width": 200, "height": 113, "html": "<iframe></iframe>",
		"thumbnail_url": "https://i.ytimg.com/vi/" + id + "/hqdefault.jpg", "thumbnail_width": 16, "thumbnail_height": 12,
	}
}

func jsonBytes(t *testing.T, v any) []byte {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

type scenario struct {
	metadata        []byte
	thumbnail       []byte
	metadataStatus  int
	thumbnailStatus int
	metadataType    string
	thumbnailType   string
	calls           []string
	deadlines       []time.Time
}

func goodScenario(t *testing.T, id string) *scenario {
	return &scenario{metadata: jsonBytes(t, metadataFor(id)), thumbnail: syntheticJPEG(t, 16, 12), metadataStatus: 200, thumbnailStatus: 200, metadataType: "application/json; charset=utf-8", thumbnailType: "image/jpeg"}
}

func (s *scenario) client(t *testing.T) *http.Client {
	t.Helper()
	return &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
		s.calls = append(s.calls, r.URL.String())
		if deadline, ok := r.Context().Deadline(); ok {
			s.deadlines = append(s.deadlines, deadline)
		}
		switch {
		case r.URL.Host == "www.youtube.com" && r.URL.Path == "/oembed":
			return response(r, s.metadataStatus, s.metadataType, s.metadata), nil
		case r.URL.Host == "i.ytimg.com":
			return response(r, s.thumbnailStatus, s.thumbnailType, s.thumbnail), nil
		default:
			// Reproduce upstream's observed refusal of YouTube HTML above 1 MiB.
			return response(r, 200, "text/html", bytes.Repeat([]byte("x"), (1<<20)+1)), nil
		}
	})}
}

func TestYouTubeFallbackAfterOversizedOrdinaryPage(t *testing.T) {
	for _, tc := range []struct{ raw, id string }{
		{watchURL, videoID},
		{"https://youtu.be/Synthetic02?si=SYNTHETIC_SHARE_02", "Synthetic02"},
	} {
		t.Run(tc.id, func(t *testing.T) {
			s := goodScenario(t, tc.id)
			start := time.Now()
			got, err := fetch(context.Background(), s.client(t), tc.raw)
			if err != nil {
				t.Fatalf("expected oEmbed fallback after ordinary HTML refusal: %v", err)
			}
			if got.URL != tc.raw || got.Title != "SYNTHETIC: offline video" || !bytes.Equal(got.Thumbnail, s.thumbnail) {
				t.Fatalf("fallback mismatch: %#v", got)
			}
			if len(s.calls) != 3 {
				t.Fatalf("requests = %v", s.calls)
			}
			endpoint, err := url.Parse(s.calls[1])
			if err != nil {
				t.Fatal(err)
			}
			if endpoint.Scheme != "https" || endpoint.Host != "www.youtube.com" || endpoint.Path != "/oembed" || endpoint.Query().Get("url") != "https://www.youtube.com/watch?v="+tc.id || endpoint.Query().Get("format") != "json" {
				t.Fatalf("unofficial or noncanonical oEmbed request: %s", endpoint)
			}
			if len(s.deadlines) != 3 {
				t.Fatalf("missing total fetch deadline: %v", s.deadlines)
			}
			for _, deadline := range s.deadlines {
				if deadline != s.deadlines[0] || deadline.After(start.Add(10*time.Second+50*time.Millisecond)) {
					t.Fatalf("deadline reset or exceeds 10s: %v", s.deadlines)
				}
			}
		})
	}
}

func TestUnsupportedURLsNeverUseFallback(t *testing.T) {
	for _, raw := range []string{
		"http://www.youtube.com/watch?v=" + videoID,
		"https://www.youtube.com.evil.test/watch?v=" + videoID,
		"https://evilyoutube.com/watch?v=" + videoID,
		"https://www.youtube.com@evil.test/watch?v=" + videoID,
		"https://user@www.youtube.com/watch?v=" + videoID,
		"https://www.youtube.com:443/watch?v=" + videoID,
		"https://www.youtube.com./watch?v=" + videoID,
		"https://m.youtube.com/watch?v=" + videoID,
		"https://www.youtube.com/shorts/" + videoID,
		"https://www.youtube.com/embed/" + videoID,
		"https://www.youtube.com/watch/?v=" + videoID,
		"https://www.youtube.com/%77atch?v=" + videoID,
		watchURL + "&v=Synthetic02", watchURL + "&list=arbitrary", watchURL + "#fragment",
		"https://www.youtube.com/watch?v=Synthetic0", "https://www.youtube.com/watch?v=Synthetic011",
		"https://www.youtube.com/watch?v=../../other", "https://www.youtube.com/watch?v=%53ynthetic01",
		"https://youtu.be/" + videoID + "/extra", "https://youtu.be/" + videoID + "?v=Synthetic02",
		"https://youtu.be/" + videoID + "?si=one&si=two", "https://youtu.be/" + videoID + "?si=",
		"https://127.0.0.1/watch?v=" + videoID, "https://[::1]/watch?v=" + videoID,
	} {
		t.Run(raw, func(t *testing.T) {
			s := goodScenario(t, videoID)
			got, err := fetch(context.Background(), s.client(t), raw)
			if err == nil || got != nil {
				t.Fatalf("unsupported URL received a preview: %#v, %v", got, err)
			}
			if len(s.calls) > 1 {
				t.Fatalf("unsupported URL triggered fallback: %v", s.calls)
			}
		})
	}
}

func TestFallbackRejectsInvalidMetadataAndImages(t *testing.T) {
	for _, tc := range []struct {
		name   string
		mutate func(*scenario)
	}{
		{"metadata_status", func(s *scenario) { s.metadataStatus = 404 }},
		{"metadata_type", func(s *scenario) { s.metadataType = "text/html" }},
		{"metadata_missing_type", func(s *scenario) { s.metadataType = "" }},
		{"malformed_json", func(s *scenario) { s.metadata = []byte(`{"title":`) }},
		{"trailing_json", func(s *scenario) { s.metadata = append(s.metadata, []byte(` {}`)...) }},
		{"duplicate_title", func(s *scenario) { s.metadata = append([]byte(`{"title":"ambiguous",`), s.metadata[1:]...) }},
		{"escaped_duplicate_title", func(s *scenario) { s.metadata = append([]byte(`{"t\u0069tle":"ambiguous",`), s.metadata[1:]...) }},
		{"nested_duplicate_json", func(s *scenario) { s.metadata = append([]byte(`{"extra":{"x":1,"x":2},`), s.metadata[1:]...) }},
		{"invalid_utf8_json", func(s *scenario) { s.metadata = append([]byte("{\"extra\":\"\xff\","), s.metadata[1:]...) }},
		{"oversized_json", func(s *scenario) { s.metadata = append(s.metadata, bytes.Repeat([]byte(" "), (64<<10)+1)...) }},
		{"wrong_provider", func(s *scenario) {
			m := metadataFor(videoID)
			m["provider_name"] = "Other"
			s.metadata = jsonBytes(t, m)
		}},
		{"wrong_provider_url", func(s *scenario) {
			m := metadataFor(videoID)
			m["provider_url"] = "https://www.youtube.com.evil.test/"
			s.metadata = jsonBytes(t, m)
		}},
		{"wrong_type", func(s *scenario) { m := metadataFor(videoID); m["type"] = "link"; s.metadata = jsonBytes(t, m) }},
		{"wrong_version", func(s *scenario) { m := metadataFor(videoID); m["version"] = "2.0"; s.metadata = jsonBytes(t, m) }},
		{"empty_title", func(s *scenario) { m := metadataFor(videoID); m["title"] = "  "; s.metadata = jsonBytes(t, m) }},
		{"control_title", func(s *scenario) {
			m := metadataFor(videoID)
			m["title"] = "unsafe\x00title"
			s.metadata = jsonBytes(t, m)
		}},
		{"long_title", func(s *scenario) {
			m := metadataFor(videoID)
			m["title"] = strings.Repeat("a", 1025)
			s.metadata = jsonBytes(t, m)
		}},
		{"private_thumbnail", func(s *scenario) {
			m := metadataFor(videoID)
			m["thumbnail_url"] = "https://127.0.0.1/vi/" + videoID + "/hqdefault.jpg"
			s.metadata = jsonBytes(t, m)
		}},
		{"deceptive_thumbnail", func(s *scenario) {
			m := metadataFor(videoID)
			m["thumbnail_url"] = "https://i.ytimg.com.evil.test/vi/" + videoID + "/hqdefault.jpg"
			s.metadata = jsonBytes(t, m)
		}},
		{"wrong_video_thumbnail", func(s *scenario) {
			m := metadataFor(videoID)
			m["thumbnail_url"] = "https://i.ytimg.com/vi/Synthetic02/hqdefault.jpg"
			s.metadata = jsonBytes(t, m)
		}},
		{"thumbnail_userinfo", func(s *scenario) {
			m := metadataFor(videoID)
			m["thumbnail_url"] = "https://user@i.ytimg.com/vi/" + videoID + "/hqdefault.jpg"
			s.metadata = jsonBytes(t, m)
		}},
		{"thumbnail_query", func(s *scenario) {
			m := metadataFor(videoID)
			m["thumbnail_url"] = "https://i.ytimg.com/vi/" + videoID + "/hqdefault.jpg?x=1"
			s.metadata = jsonBytes(t, m)
		}},
		{"image_status", func(s *scenario) { s.thumbnailStatus = 500 }},
		{"image_type", func(s *scenario) { s.thumbnailType = "image/png" }},
		{"image_missing_type", func(s *scenario) { s.thumbnailType = "" }},
		{"oversized_image", func(s *scenario) { s.thumbnail = bytes.Repeat([]byte("a"), (300<<10)+1) }},
		{"fake_image", func(s *scenario) { s.thumbnail = []byte("jpeg") }},
		{"truncated_image", func(s *scenario) { s.thumbnail = s.thumbnail[:len(s.thumbnail)-10] }},
		{"jpeg_trailing_bytes", func(s *scenario) { s.thumbnail = append(s.thumbnail, []byte("untrusted")...) }},
		{"jpeg_trailing_second_eoi", func(s *scenario) { s.thumbnail = append(s.thumbnail, 0xff, 0xd9) }},
		{"dimensions_mismatch", func(s *scenario) { s.thumbnail = syntheticJPEG(t, 15, 12) }},
		{"dimensions_bound", func(s *scenario) {
			m := metadataFor(videoID)
			m["thumbnail_width"] = 65535
			s.metadata = jsonBytes(t, m)
		}},
		{"dimensions_zero", func(s *scenario) { m := metadataFor(videoID); m["thumbnail_height"] = 0; s.metadata = jsonBytes(t, m) }},
		{"jpeg_decode_dimensions_bound", func(s *scenario) { s.thumbnail = syntheticJPEG(t, 2049, 1) }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := goodScenario(t, videoID)
			tc.mutate(s)
			got, err := fetch(context.Background(), s.client(t), watchURL)
			if err == nil || got != nil {
				t.Fatalf("unsafe fallback succeeded: preview=%#v err=%v", got, err)
			}
			if len(s.calls) < 2 {
				t.Fatalf("validation was never reached: %v", s.calls)
			}
		})
	}
}

func TestFallbackNetworkErrors(t *testing.T) {
	for _, failAt := range []int{2, 3} {
		t.Run(string(rune('0'+failAt)), func(t *testing.T) {
			s := goodScenario(t, videoID)
			base := s.client(t).Transport
			calls := 0
			want := errors.New("SYNTHETIC: upstream unavailable")
			client := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
				calls++
				if calls == failAt {
					return nil, want
				}
				return base.RoundTrip(r)
			})}
			got, err := fetch(context.Background(), client, watchURL)
			if got != nil || !errors.Is(err, want) || calls != failAt {
				t.Fatalf("network error lost: got=%#v err=%v calls=%d", got, err, calls)
			}
		})
	}
}

type brokenBody struct{}

func (brokenBody) Read([]byte) (int, error) { return 0, errors.New("SYNTHETIC: response body failed") }
func (brokenBody) Close() error             { return nil }

func TestFallbackReadErrors(t *testing.T) {
	for _, failAt := range []int{2, 3} {
		calls := 0
		s := goodScenario(t, videoID)
		base := s.client(t).Transport
		client := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
			calls++
			resp, err := base.RoundTrip(r)
			if calls == failAt {
				resp.Body = brokenBody{}
			}
			return resp, err
		})}
		got, err := fetch(context.Background(), client, watchURL)
		if got != nil || err == nil || calls != failAt {
			t.Fatalf("body error lost at stage %d: %#v %v calls=%d", failAt, got, err, calls)
		}
	}
}

func TestCancellationStopsFallback(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	calls := 0
	client := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) { calls++; cancel(); return nil, context.Canceled })}
	got, err := fetch(ctx, client, watchURL)
	if got != nil || !errors.Is(err, context.Canceled) || calls != 1 {
		t.Fatalf("cancellation lost: %#v %v calls=%d", got, err, calls)
	}
}

func TestTotalDeadlineIsNotResetAfterOrdinaryFailure(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 40*time.Millisecond)
	defer cancel()
	calls := 0
	var deadlines []time.Time
	client := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
		calls++
		deadline, ok := r.Context().Deadline()
		if !ok {
			t.Fatal("missing total deadline")
		}
		deadlines = append(deadlines, deadline)
		if calls == 1 {
			return response(r, 500, "text/html", nil), nil
		}
		<-r.Context().Done()
		return nil, r.Context().Err()
	})}
	got, err := fetch(ctx, client, watchURL)
	if got != nil || !errors.Is(err, context.DeadlineExceeded) || calls != 2 {
		t.Fatalf("total timeout lost: %#v %v calls=%d", got, err, calls)
	}
	if deadlines[0] != deadlines[1] {
		t.Fatalf("deadline reset: %v", deadlines)
	}
}

func TestFallbackRejectsRedirectsBeforeFollowing(t *testing.T) {
	for _, failAt := range []int{2, 3} {
		for _, target := range []string{"https://127.0.0.1/private", "https://www.youtube.com/other", "http://www.youtube.com/oembed"} {
			calls := 0
			s := goodScenario(t, videoID)
			base := s.client(t).Transport
			client := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
				calls++
				if calls != failAt {
					return base.RoundTrip(r)
				}
				resp := response(r, 302, "application/json", nil)
				resp.Header.Set("Location", target)
				return resp, nil
			})}
			got, err := fetch(context.Background(), client, watchURL)
			if got != nil || err == nil || calls != failAt {
				t.Fatalf("fallback followed redirect to %s at stage %d: %#v %v calls=%d", target, failAt, got, err, calls)
			}
		}
	}
}

func TestPublicFetchRetainsPrivateAddressRejection(t *testing.T) {
	// Literal private/reserved addresses are rejected before any socket opens.
	for _, raw := range []string{"http://127.0.0.1:1/", "http://[::1]:1/", "http://169.254.169.254/", "http://100.64.1.1/", "http://192.0.2.1/"} {
		got, err := Fetch(context.Background(), raw)
		if got != nil || err == nil || !strings.Contains(err.Error(), "private or local address") {
			t.Fatalf("SSRF guard changed for %s: %#v %v", raw, got, err)
		}
	}
}

var _ io.ReadCloser = brokenBody{}
