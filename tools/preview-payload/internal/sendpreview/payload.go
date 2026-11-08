package sendpreview

import (
	"fmt"
	"os"

	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/linkpreview"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"google.golang.org/protobuf/proto"
)

// BuildMessage prepares an envelope locally; it never connects to WhatsApp.
func BuildMessage(text, rawURL string, preview *linkpreview.Preview) (*waE2E.Message, error) {
	if preview == nil {
		return nil, fmt.Errorf("preview is required")
	}
	ext := &waE2E.ExtendedTextMessage{
		Text:        proto.String(text),
		MatchedText: proto.String(rawURL),
		PreviewType: waE2E.ExtendedTextMessage_NONE.Enum(),
	}
	if preview.Title != "" {
		ext.Title = proto.String(preview.Title)
	}
	if preview.Description != "" {
		ext.Description = proto.String(preview.Description)
	}
	if len(preview.Thumbnail) > 0 {
		ext.PreviewType = waE2E.ExtendedTextMessage_IMAGE.Enum()
		ext.JPEGThumbnail = preview.Thumbnail
	}
	return &waE2E.Message{ExtendedTextMessage: ext}, nil
}

// WritePayload writes a new private protobuf file and refuses existing paths.
func WritePayload(path string, message *waE2E.Message) (err error) {
	if message == nil {
		return fmt.Errorf("payload is required")
	}
	data, err := proto.Marshal(message)
	if err != nil {
		return fmt.Errorf("marshal payload: %w", err)
	}
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return fmt.Errorf("create payload: %w", err)
	}
	defer func() {
		if closeErr := file.Close(); err == nil && closeErr != nil {
			err = fmt.Errorf("close payload: %w", closeErr)
		}
		if err != nil {
			_ = os.Remove(path)
		}
	}()
	if _, err = file.Write(data); err != nil {
		return fmt.Errorf("write payload: %w", err)
	}
	return nil
}
