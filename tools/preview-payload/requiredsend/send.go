// Package requiredsend provides an opt-in, preview-required group send operation.
// It accepts an existing connected client and never opens an account store.
package requiredsend

import (
	"context"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/linkpreview"
	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/sendpreview"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
	"google.golang.org/protobuf/proto"
)

// Client is satisfied by an already connected *whatsmeow.Client. Calling this
// operation is an actual send and requires the caller's recipient authorization.
type Client interface {
	IsLoggedIn() bool
	IsConnected() bool
	Upload(context.Context, []byte, whatsmeow.MediaType) (whatsmeow.UploadResponse, error)
	SendMessage(context.Context, types.JID, *waE2E.Message, ...whatsmeow.SendRequestExtra) (whatsmeow.SendResponse, error)
}

var _ Client = (*whatsmeow.Client)(nil)

// Request must contain an exact, independently verified group JID and a unique
// message ID saved by the caller before attempting a send. No retry is performed.
type Request struct {
	Recipient types.JID
	MessageID types.MessageID
	Text      string
}

// Send requires a validated YouTube preview and uploaded thumbnail before the
// one message-send attempt. It never falls back to plain text.
func Send(ctx context.Context, client Client, req Request) (whatsmeow.SendResponse, error) {
	return sendWithFetcher(ctx, client, req, sendpreview.Fetch)
}

type previewFetcher func(context.Context, string) (*linkpreview.Preview, error)

// ErrPreparation means no message send was attempted. A thumbnail upload may
// already have completed, but its reference was never sent to the group.
var ErrPreparation = errors.New("required preview preparation failed")

// ErrUncertainSend means the one send call was made without a matching successful
// acknowledgment. Inspect the saved message ID; do not retry automatically.
var ErrUncertainSend = errors.New("message send outcome uncertain")

var groupPattern = regexp.MustCompile(`^[0-9]{5,30}(-[0-9]{5,20})?$`)
var messageIDPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,128}$`)

// ValidateRequest performs the same request checks as Send, without accessing a
// client, store or network. Commands should call it before opening an account.
func ValidateRequest(req Request) (string, error) {
	if req.Recipient.Server != types.GroupServer || !groupPattern.MatchString(req.Recipient.User) || req.Recipient.Device != 0 || req.Recipient.RawAgent != 0 || req.Recipient.Integrator != 0 || !messageIDPattern.MatchString(string(req.MessageID)) {
		return "", preparationError("verified group and saved message ID required", nil)
	}
	if len(req.Text) == 0 || len(req.Text) > 32768 || !utf8.ValidString(req.Text) || strings.ContainsRune(req.Text, 0) {
		return "", preparationError("invalid message text", nil)
	}
	rawURL := linkpreview.FindFirstHTTPURL(req.Text)
	if !sendpreview.IsSupportedYouTubeURL(rawURL) {
		return "", preparationError("first URL must be a supported HTTPS YouTube video", nil)
	}
	return rawURL, nil
}

func sendWithFetcher(ctx context.Context, client Client, req Request, fetch previewFetcher) (whatsmeow.SendResponse, error) {
	ctx, cancel := context.WithTimeout(ctx, 70*time.Second)
	defer cancel()
	if err := ctx.Err(); err != nil {
		return whatsmeow.SendResponse{}, err
	}
	if client == nil || !client.IsLoggedIn() || !client.IsConnected() {
		return whatsmeow.SendResponse{}, preparationError("connected authenticated client required", nil)
	}
	rawURL, err := ValidateRequest(req)
	if err != nil {
		return whatsmeow.SendResponse{}, err
	}
	fetchCtx, fetchCancel := context.WithTimeout(ctx, 10*time.Second)
	p, err := fetch(fetchCtx, rawURL)
	fetchCause := fetchCtx.Err()
	fetchCancel()
	if err != nil || fetchCause != nil {
		return whatsmeow.SendResponse{}, preparationError("preview fetch failed", fetchCause)
	}
	if p == nil || p.URL != rawURL || strings.TrimSpace(p.Title) == "" || len(p.Title) > 1024 || !utf8.ValidString(p.Title) || strings.ContainsFunc(p.Title, unicode.IsControl) || len(p.Description) > 4096 || !utf8.ValidString(p.Description) || strings.ContainsRune(p.Description, 0) {
		return whatsmeow.SendResponse{}, preparationError("invalid preview metadata", nil)
	}
	inline, hq, width, height, err := prepareImages(ctx, p.Thumbnail)
	if err != nil {
		return whatsmeow.SendResponse{}, preparationError("invalid preview JPEG", ctx.Err())
	}
	if err := ready(ctx, client); err != nil {
		return whatsmeow.SendResponse{}, err
	}
	uploadCtx, uploadCancel := context.WithTimeout(ctx, 30*time.Second)
	upload, err := client.Upload(uploadCtx, hq, whatsmeow.MediaLinkThumbnail)
	uploadCause := uploadCtx.Err()
	uploadCancel()
	if err != nil || uploadCause != nil {
		return whatsmeow.SendResponse{}, preparationError("thumbnail upload failed", uploadCause)
	}
	if !validUpload(upload, hq) {
		return whatsmeow.SendResponse{}, preparationError("invalid thumbnail upload response", nil)
	}
	if err := ready(ctx, client); err != nil {
		return whatsmeow.SendResponse{}, err
	}
	ext := &waE2E.ExtendedTextMessage{
		Text: proto.String(req.Text), MatchedText: proto.String(rawURL), Title: proto.String(p.Title),
		PreviewType: waE2E.ExtendedTextMessage_IMAGE.Enum(), JPEGThumbnail: inline,
		ThumbnailDirectPath: proto.String(upload.DirectPath), ThumbnailSHA256: append([]byte(nil), upload.FileSHA256...),
		ThumbnailEncSHA256: append([]byte(nil), upload.FileEncSHA256...), MediaKey: append([]byte(nil), upload.MediaKey...),
		MediaKeyTimestamp: proto.Int64(time.Now().Unix()), ThumbnailWidth: proto.Uint32(uint32(width)), ThumbnailHeight: proto.Uint32(uint32(height)),
	}
	if p.Description != "" {
		ext.Description = proto.String(p.Description)
	}
	sendCtx, sendCancel := context.WithTimeout(ctx, 30*time.Second)
	response, err := client.SendMessage(sendCtx, req.Recipient, &waE2E.Message{ExtendedTextMessage: ext}, whatsmeow.SendRequestExtra{ID: req.MessageID, Timeout: 30 * time.Second})
	sendCause := sendCtx.Err()
	sendCancel()
	if err != nil || sendCause != nil || response.ID != req.MessageID {
		if response.ID == "" {
			response.ID = req.MessageID
		}
		return response, errors.Join(ErrUncertainSend, sendCause)
	}
	return response, nil
}

func ready(ctx context.Context, client Client) error {
	if err := ctx.Err(); err != nil {
		return preparationError("operation canceled before send", err)
	}
	if !client.IsLoggedIn() || !client.IsConnected() {
		return preparationError("client unavailable before send", nil)
	}
	return nil
}

func preparationError(stage string, cause error) error {
	// Provider/upload errors may contain credentials or signed URLs; never return
	// their raw text. Context identity remains available through errors.Is.
	return fmt.Errorf("%s: %w", stage, errors.Join(ErrPreparation, cause))
}
