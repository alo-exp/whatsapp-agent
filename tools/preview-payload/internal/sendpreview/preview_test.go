package sendpreview

import (
	"context"
	"errors"
	"io"
	"net/http"
	"reflect"
	"strings"
	"testing"

	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/linkpreview"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func response(r *http.Request, status int, contentType string, body []byte) *http.Response {
	return &http.Response{
		StatusCode: status,
		Status:     http.StatusText(status),
		Header:     http.Header{"Content-Type": []string{contentType}},
		Body:       io.NopCloser(strings.NewReader(string(body))),
		Request:    r,
	}
}

func TestOrdinaryPreviewUnchanged(t *testing.T) {
	for _, raw := range []string{"https://example.test/page", "https://www.youtube.com/watch?v=Synthetic01"} {
		t.Run(raw, func(t *testing.T) {
			calls := 0
			client := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
				calls++
				switch r.URL.Path {
				case "/thumb.jpg":
					return response(r, 200, "image/jpeg", []byte("upstream opaque thumbnail")), nil
				default:
					return response(r, 200, "text/html", []byte(`<title> Ordinary   title </title><meta property="og:description" content="unchanged"><meta property="og:image" content="/thumb.jpg">`)), nil
				}
			})}
			want, err := linkpreview.Fetch(context.Background(), client, raw)
			if err != nil {
				t.Fatal(err)
			}
			calls = 0
			got, err := fetch(context.Background(), client, raw)
			if err != nil {
				t.Fatal(err)
			}
			if !reflect.DeepEqual(got, want) {
				t.Fatalf("ordinary preview changed: got %#v, want %#v", got, want)
			}
			if calls != 2 {
				t.Fatalf("ordinary successful fetch made %d requests, want 2", calls)
			}
		})
	}
}

func TestOrdinaryFailureUnchanged(t *testing.T) {
	wantErr := errors.New("synthetic ordinary failure")
	calls := 0
	client := &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) {
		calls++
		return nil, wantErr
	})}
	got, err := fetch(context.Background(), client, "https://example.test/page")
	if got != nil || !errors.Is(err, wantErr) {
		t.Fatalf("got %#v, %v; want original error", got, err)
	}
	if calls != 1 {
		t.Fatalf("non-YouTube failure made %d requests", calls)
	}
}
