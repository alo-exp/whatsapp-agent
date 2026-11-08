package sendpreview

import (
	"bytes"
	"testing"

	"github.com/alo-exp/whatsapp-agent/tools/preview-payload/internal/linkpreview"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"google.golang.org/protobuf/proto"
)

func TestBuildMessageRoundTripPreservesTextURLAndPreview(t *testing.T) {
	raw := "https://youtu.be/Synthetic03?si=SYNTHETIC_SHARE_03"
	text := "  SYNTHETIC: offline payload\n" + raw + "\nExact trailing space: "
	thumbnail := syntheticJPEG(t, 16, 12)
	preview := &linkpreview.Preview{URL: "https://example.test/normalized", Title: "SYNTHETIC title", Description: "SYNTHETIC description", Thumbnail: thumbnail}
	message, err := BuildMessage(text, raw, preview)
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := proto.Marshal(message)
	if err != nil {
		t.Fatal(err)
	}
	var decoded waE2E.Message
	if err := proto.Unmarshal(encoded, &decoded); err != nil {
		t.Fatal(err)
	}
	ext := decoded.GetExtendedTextMessage()
	if ext == nil {
		t.Fatal("missing ExtendedTextMessage envelope")
	}
	if ext.GetText() != text || ext.GetMatchedText() != raw {
		t.Fatalf("text/URL changed: text=%q URL=%q", ext.GetText(), ext.GetMatchedText())
	}
	if ext.GetTitle() != preview.Title || ext.GetDescription() != preview.Description {
		t.Fatalf("preview metadata changed: %v", ext)
	}
	if ext.GetPreviewType() != waE2E.ExtendedTextMessage_IMAGE || !bytes.Equal(ext.GetJPEGThumbnail(), thumbnail) {
		t.Fatal("missing IMAGE/JPEG thumbnail contract")
	}
	if decoded.GetConversation() != "" {
		t.Fatal("unexpected plain conversation envelope")
	}
}

func TestBuildMessageMetadataOnlyUsesNoneAndOmitsEmptyDescription(t *testing.T) {
	message, err := BuildMessage("SYNTHETIC text", watchURL, &linkpreview.Preview{Title: "SYNTHETIC metadata only"})
	if err != nil {
		t.Fatal(err)
	}
	ext := message.GetExtendedTextMessage()
	if ext == nil || ext.GetPreviewType() != waE2E.ExtendedTextMessage_NONE || len(ext.GetJPEGThumbnail()) != 0 || ext.Description != nil || ext.GetTitle() != "SYNTHETIC metadata only" {
		t.Fatal("metadata-only preview must use NONE and omit empty description")
	}
}

func TestBuildMessageRejectsMissingPreview(t *testing.T) {
	message, err := BuildMessage("SYNTHETIC text", watchURL, nil)
	if err == nil || message != nil {
		t.Fatal("missing preview accepted")
	}
}
