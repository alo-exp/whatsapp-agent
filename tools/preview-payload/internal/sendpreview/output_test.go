package sendpreview

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"

	"go.mau.fi/whatsmeow/proto/waE2E"
	"google.golang.org/protobuf/proto"
)

func TestWritePayloadCreatesPrivateRoundTripFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "synthetic.pb")
	message := &waE2E.Message{ExtendedTextMessage: &waE2E.ExtendedTextMessage{Text: proto.String("SYNTHETIC private payload")}}
	if err := WritePayload(path, message); err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(path)
	if err != nil {
		t.Fatalf("payload file missing: %v", err)
	}
	if info.Mode().Perm() != 0600 {
		t.Fatalf("permissions = %o, want 0600", info.Mode().Perm())
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var decoded waE2E.Message
	if err := proto.Unmarshal(data, &decoded); err != nil {
		t.Fatal(err)
	}
	if !proto.Equal(message, &decoded) {
		t.Fatal("protobuf file changed payload")
	}
}

func TestWritePayloadRefusesExistingFilesAndSymlinks(t *testing.T) {
	for _, symlink := range []bool{false, true} {
		t.Run(map[bool]string{false: "file", true: "symlink"}[symlink], func(t *testing.T) {
			dir := t.TempDir()
			target := filepath.Join(dir, "existing.pb")
			want := []byte("SYNTHETIC existing content")
			if err := os.WriteFile(target, want, 0600); err != nil {
				t.Fatal(err)
			}
			path := target
			if symlink {
				path = filepath.Join(dir, "link.pb")
				if err := os.Symlink(target, path); err != nil {
					t.Fatal(err)
				}
			}
			if err := WritePayload(path, &waE2E.Message{}); err == nil {
				t.Fatal("existing output accepted")
			}
			got, err := os.ReadFile(target)
			if err != nil || !bytes.Equal(got, want) {
				t.Fatalf("existing content changed: %q, %v", got, err)
			}
		})
	}
}

func TestWritePayloadNilLeavesNoFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "absent.pb")
	if err := WritePayload(path, nil); err == nil {
		t.Fatal("nil payload accepted")
	}
	if _, err := os.Lstat(path); !os.IsNotExist(err) {
		t.Fatalf("failed payload left an output: %v", err)
	}
}

func TestWritePayloadMissingParentReturnsCreateError(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "missing")
	if err := WritePayload(filepath.Join(dir, "payload.pb"), &waE2E.Message{}); err == nil {
		t.Fatal("missing-parent output accepted")
	}
	if _, err := os.Stat(dir); !os.IsNotExist(err) {
		t.Fatalf("unexpected directory created: %v", err)
	}
}
