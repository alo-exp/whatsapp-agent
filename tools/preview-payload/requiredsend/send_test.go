package requiredsend

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"image"
	"image/color"
	"image/jpeg"
	"strings"
	"testing"
	"time"

	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/linkpreview"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
	"google.golang.org/protobuf/proto"
)

const testURL = "https://youtu.be/Synthetic01?si=SYNTHETIC_SHARE"

func request() Request {
	return Request{Recipient: types.NewJID("1234567890", types.GroupServer), MessageID: "SYNTHETIC_MESSAGE_01", Text: testURL + "\n\n*Synthetic title*\nExact text. "}
}

func jpegFixture(t *testing.T, width, height int) []byte {
	t.Helper()
	img := image.NewRGBA(image.Rect(0, 0, width, height))
	for y := 0; y < height; y++ {
		for x := 0; x < width; x++ {
			img.Set(x, y, color.RGBA{uint8(x % 100), uint8(y % 120), 80, 255})
		}
	}
	var b bytes.Buffer
	if err := jpeg.Encode(&b, img, &jpeg.Options{Quality: 80}); err != nil {
		t.Fatal(err)
	}
	return b.Bytes()
}

func preview(t *testing.T) *linkpreview.Preview {
	return &linkpreview.Preview{URL: testURL, Title: "Synthetic video", Thumbnail: jpegFixture(t, 480, 360)}
}

type fakeClient struct {
	loggedIn, connected          bool
	uploads, sends               int
	uploadErr, sendErr           error
	responseID                   types.MessageID
	waitUpload                   bool
	uploadHook                   func(context.Context, []byte, *whatsmeow.UploadResponse)
	uploaded                     []byte
	uploadType                   whatsmeow.MediaType
	message                      *waE2E.Message
	extra                        []whatsmeow.SendRequestExtra
	to                           types.JID
	uploadDeadline, sendDeadline time.Time
}

func client() *fakeClient               { return &fakeClient{loggedIn: true, connected: true} }
func (f *fakeClient) IsLoggedIn() bool  { return f != nil && f.loggedIn }
func (f *fakeClient) IsConnected() bool { return f != nil && f.connected }
func (f *fakeClient) Upload(ctx context.Context, data []byte, kind whatsmeow.MediaType) (whatsmeow.UploadResponse, error) {
	f.uploads++
	f.uploaded = bytes.Clone(data)
	f.uploadType = kind
	f.uploadDeadline, _ = ctx.Deadline()
	if f.waitUpload {
		<-ctx.Done()
		return whatsmeow.UploadResponse{}, ctx.Err()
	}
	hash := sha256.Sum256(data)
	r := whatsmeow.UploadResponse{DirectPath: "/v/synthetic.enc?fixture=1", FileSHA256: bytes.Clone(hash[:]), FileEncSHA256: bytes.Repeat([]byte{2}, 32), MediaKey: bytes.Repeat([]byte{3}, 32), FileLength: uint64(len(data))}
	if f.uploadHook != nil {
		f.uploadHook(ctx, data, &r)
	}
	return r, f.uploadErr
}
func (f *fakeClient) SendMessage(ctx context.Context, to types.JID, msg *waE2E.Message, extra ...whatsmeow.SendRequestExtra) (whatsmeow.SendResponse, error) {
	f.sends++
	f.to = to
	f.message = proto.Clone(msg).(*waE2E.Message)
	f.extra = extra
	f.sendDeadline, _ = ctx.Deadline()
	id := request().MessageID
	if f.responseID != "" {
		id = f.responseID
	}
	return whatsmeow.SendResponse{ID: id, Timestamp: time.Unix(1, 0)}, f.sendErr
}

func TestRequiredPreviewSendsExactTextWithUploadedThumbnail(t *testing.T) {
	f := client()
	req := request()
	p := preview(t)
	calls := 0
	var fetchDeadline time.Time
	r, err := sendWithFetcher(context.Background(), f, req, func(ctx context.Context, raw string) (*linkpreview.Preview, error) {
		calls++
		fetchDeadline, _ = ctx.Deadline()
		if raw != testURL {
			t.Fatalf("URL changed: %q", raw)
		}
		return p, nil
	})
	if err != nil {
		t.Fatalf("required preview send must succeed after preparation: %v", err)
	}
	if calls != 1 || f.uploads != 1 || f.sends != 1 || r.ID != req.MessageID {
		t.Fatal("expected one fetch, upload and send")
	}
	ext := f.message.GetExtendedTextMessage()
	if ext == nil || ext.GetText() != req.Text || ext.GetMatchedText() != testURL || ext.GetTitle() != p.Title || ext.GetPreviewType() != waE2E.ExtendedTextMessage_IMAGE || f.message.GetConversation() != "" {
		t.Fatal("text/preview envelope changed")
	}
	if f.to != req.Recipient || len(f.extra) != 1 || f.extra[0].ID != req.MessageID || f.uploadType != whatsmeow.MediaLinkThumbnail {
		t.Fatal("recipient, message ID or thumbnail encryption type changed")
	}
	inline, err := jpeg.Decode(bytes.NewReader(ext.GetJPEGThumbnail()))
	if err != nil {
		t.Fatal(err)
	}
	if inline.Bounds().Dx() > 140 || inline.Bounds().Dy() > 140 {
		t.Fatal("inline thumbnail not bounded")
	}
	hq, err := jpeg.Decode(bytes.NewReader(f.uploaded))
	if err != nil {
		t.Fatal(err)
	}
	hash := sha256.Sum256(f.uploaded)
	if hq.Bounds().Dx() != 480 || hq.Bounds().Dy() != 360 || ext.GetThumbnailWidth() != 480 || ext.GetThumbnailHeight() != 360 || ext.GetThumbnailDirectPath() == "" || !bytes.Equal(ext.GetThumbnailSHA256(), hash[:]) || len(ext.GetThumbnailEncSHA256()) != 32 || len(ext.GetMediaKey()) != 32 || ext.GetMediaKeyTimestamp() <= 0 {
		t.Fatal("incomplete uploaded-thumbnail fields")
	}
	if fetchDeadline.IsZero() || f.uploadDeadline.IsZero() || f.sendDeadline.IsZero() {
		t.Fatal("unbounded operation")
	}
}

func TestPreparationFailuresNeverSend(t *testing.T) {
	for _, name := range []string{"fetch", "nil_preview", "missing_title", "changed_url", "missing_jpeg", "invalid_jpeg", "trailing_jpeg", "oversized_jpeg", "oversized_dimensions", "too_small", "upload", "missing_path", "external_path", "missing_digest", "wrong_digest", "missing_encrypted_digest", "missing_key", "wrong_size", "cancel_after_fetch", "cancel_after_upload", "disconnect_after_upload", "auth_lost_after_upload"} {
		t.Run(name, func(t *testing.T) {
			f := client()
			p := preview(t)
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			f.uploadHook = func(_ context.Context, _ []byte, r *whatsmeow.UploadResponse) {
				switch name {
				case "missing_path":
					r.DirectPath = ""
				case "external_path":
					r.DirectPath = "https://example.test/image"
				case "missing_digest":
					r.FileSHA256 = nil
				case "wrong_digest":
					r.FileSHA256 = bytes.Repeat([]byte{9}, 32)
				case "missing_encrypted_digest":
					r.FileEncSHA256 = nil
				case "missing_key":
					r.MediaKey = nil
				case "wrong_size":
					r.FileLength++
				case "cancel_after_upload":
					cancel()
				case "disconnect_after_upload":
					f.connected = false
				case "auth_lost_after_upload":
					f.loggedIn = false
				}
			}
			if name == "upload" {
				f.uploadErr = errors.New("SYNTHETIC_SECRET must not appear in errors")
			}
			fetch := func(context.Context, string) (*linkpreview.Preview, error) {
				switch name {
				case "fetch":
					return nil, errors.New("SYNTHETIC_SECRET must not appear in errors")
				case "nil_preview":
					return nil, nil
				case "missing_title":
					p.Title = ""
				case "changed_url":
					p.URL = "https://example.test/changed"
				case "missing_jpeg":
					p.Thumbnail = nil
				case "invalid_jpeg":
					p.Thumbnail = []byte("fake jpeg")
				case "trailing_jpeg":
					p.Thumbnail = append(p.Thumbnail, 1)
				case "oversized_jpeg":
					p.Thumbnail = bytes.Repeat([]byte{0}, (300<<10)+1)
				case "oversized_dimensions":
					p.Thumbnail = jpegFixture(t, 2049, 1)
				case "too_small":
					p.Thumbnail = jpegFixture(t, 299, 100)
				case "cancel_after_fetch":
					cancel()
				}
				return p, nil
			}
			_, err := sendWithFetcher(ctx, f, request(), fetch)
			if err == nil || f.sends != 0 {
				t.Fatalf("failure must block message send: err=%v sends=%d", err, f.sends)
			}
			if strings.Contains(err.Error(), "SYNTHETIC_SECRET") {
				t.Fatal("external error leaked")
			}
		})
	}
}

func TestInvalidRequestsDoNotFetchUploadOrSend(t *testing.T) {
	for _, name := range []string{"empty_group", "direct_chat", "device_group", "invalid_group", "empty_id", "invalid_id", "empty_text", "too_long_text", "invalid_utf8", "no_url", "ordinary_url", "deceptive_url", "disconnected", "unauthenticated", "canceled"} {
		t.Run(name, func(t *testing.T) {
			f := client()
			req := request()
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			switch name {
			case "empty_group":
				req.Recipient = types.EmptyJID
			case "direct_chat":
				req.Recipient.Server = types.DefaultUserServer
			case "device_group":
				req.Recipient.Device = 1
			case "invalid_group":
				req.Recipient.User = "invalid/group"
			case "empty_id":
				req.MessageID = ""
			case "invalid_id":
				req.MessageID = "unsafe\nidentifier"
			case "empty_text":
				req.Text = ""
			case "too_long_text":
				req.Text += strings.Repeat("a", 32769)
			case "invalid_utf8":
				req.Text += string([]byte{0xff})
			case "no_url":
				req.Text = "no URL"
			case "ordinary_url":
				req.Text = "https://example.test/video"
			case "deceptive_url":
				req.Text = "https://youtu.be.evil.test/Synthetic01"
			case "disconnected":
				f.connected = false
			case "unauthenticated":
				f.loggedIn = false
			case "canceled":
				cancel()
			}
			fetches := 0
			_, err := sendWithFetcher(ctx, f, req, func(context.Context, string) (*linkpreview.Preview, error) { fetches++; return preview(t), nil })
			if err == nil || fetches != 0 || f.uploads != 0 || f.sends != 0 {
				t.Fatalf("invalid request reached side effects: err=%v fetch=%d upload=%d send=%d", err, fetches, f.uploads, f.sends)
			}
		})
	}
}

func TestSendFailureIsUncertainAndNeverRetried(t *testing.T) {
	f := client()
	f.sendErr = errors.New("SYNTHETIC_SECRET transport error")
	r, err := sendWithFetcher(context.Background(), f, request(), func(context.Context, string) (*linkpreview.Preview, error) { return preview(t), nil })
	if f.sends != 1 || err == nil || !strings.Contains(err.Error(), "uncertain") || strings.Contains(err.Error(), "SYNTHETIC_SECRET") || r.ID != request().MessageID {
		t.Fatalf("send uncertainty must preserve ID without retry: calls=%d response=%v err=%v", f.sends, r.ID, err)
	}
}

func TestExistingCanceledContextPreserved(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	_, err := Send(ctx, client(), request())
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("context cause lost: %v", err)
	}
}

func TestCallerDeadlineBoundsUploadAndBlocksSend(t *testing.T) {
	f := client()
	f.waitUpload = true
	ctx, cancel := context.WithTimeout(context.Background(), 35*time.Millisecond)
	defer cancel()
	start := time.Now()
	_, err := sendWithFetcher(ctx, f, request(), func(context.Context, string) (*linkpreview.Preview, error) { return preview(t), nil })
	if !errors.Is(err, context.DeadlineExceeded) || f.sends != 0 || time.Since(start) > time.Second {
		t.Fatalf("upload timeout did not fail closed: err=%v sends=%d", err, f.sends)
	}
}

func TestMismatchedSendAcknowledgmentIsUncertain(t *testing.T) {
	f := client()
	f.responseID = "SYNTHETIC_OTHER_ID"
	_, err := sendWithFetcher(context.Background(), f, request(), func(context.Context, string) (*linkpreview.Preview, error) { return preview(t), nil })
	if !errors.Is(err, ErrUncertainSend) || f.sends != 1 {
		t.Fatalf("mismatched acknowledgment accepted: %v", err)
	}
}

func TestLargeSourceIsDownscaledBeforeUpload(t *testing.T) {
	f := client()
	p := preview(t)
	p.Thumbnail = jpegFixture(t, 1600, 900)
	_, err := sendWithFetcher(context.Background(), f, request(), func(context.Context, string) (*linkpreview.Preview, error) { return p, nil })
	if err != nil {
		t.Fatal(err)
	}
	ext := f.message.GetExtendedTextMessage()
	if ext.GetThumbnailWidth() != 1200 || ext.GetThumbnailHeight() != 675 || len(f.uploaded) > 300<<10 {
		t.Fatal("uploaded dimensions/bytes exceed bounds")
	}
}

func TestNilClientsDoNotFetch(t *testing.T) {
	var native *whatsmeow.Client
	for _, c := range []Client{nil, native} {
		calls := 0
		_, err := sendWithFetcher(context.Background(), c, request(), func(context.Context, string) (*linkpreview.Preview, error) { calls++; return preview(t), nil })
		if err == nil || calls != 0 {
			t.Fatal("nil client reached fetch")
		}
	}
}
