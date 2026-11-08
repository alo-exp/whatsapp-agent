package sendpreview

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// All provider bytes in these tests are explicitly synthetic; no network runs.
func TestProviderDispatchAvoidsOrdinaryYouTubeTCP(t *testing.T) {
	s := goodScenario(t, videoID)
	ordinaryCalls, providerCalls := 0, 0
	client := &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) {
		ordinaryCalls++
		return nil, errors.New("SYNTHETIC: Go TCP unavailable")
	})}
	start := time.Now()
	got, err := fetchWithProvider(context.Background(), client, watchURL, func(ctx context.Context, id string) ([]byte, []byte, error) {
		providerCalls++
		deadline, ok := ctx.Deadline()
		if id != videoID || !ok || deadline.After(start.Add(10*time.Second+50*time.Millisecond)) {
			t.Fatalf("provider identity/deadline lost: %q %v", id, deadline)
		}
		return s.metadata, s.thumbnail, nil
	})
	if err != nil || got == nil || got.URL != watchURL || !bytes.Equal(got.Thumbnail, s.thumbnail) || ordinaryCalls != 0 || providerCalls != 1 {
		t.Fatalf("direct official provider was not used: got=%#v err=%v ordinary=%d provider=%d", got, err, ordinaryCalls, providerCalls)
	}
}

func TestProviderDispatchUnsupportedURLNeverStartsHelper(t *testing.T) {
	for _, raw := range []string{"https://example.test/page", "http://youtu.be/" + videoID, "https://youtu.be.evil.test/" + videoID, watchURL + "&v=Synthetic02", "https://user@www.youtube.com/watch?v=" + videoID, "https://www.youtube.com:443/watch?v=" + videoID} {
		calls := 0
		client := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
			calls++
			return response(r, 200, "text/html", []byte("<title>SYNTHETIC ordinary</title>")), nil
		})}
		got, err := fetchWithProvider(context.Background(), client, raw, func(context.Context, string) ([]byte, []byte, error) {
			t.Fatal("unsupported URL reached Python")
			return nil, nil, nil
		})
		if err != nil || got == nil || got.Title != "SYNTHETIC ordinary" || calls != 1 {
			t.Fatalf("ordinary path changed for %q: %#v %v calls=%d", raw, got, err, calls)
		}
	}
}

func TestProviderFailureAndCanceledContextDoNotUseOrdinary(t *testing.T) {
	want := errors.New("SYNTHETIC: provider unavailable")
	client := &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) {
		t.Fatal("provider route attempted ordinary TCP")
		return nil, nil
	})}
	got, err := fetchWithProvider(context.Background(), client, watchURL, func(context.Context, string) ([]byte, []byte, error) { return nil, nil, want })
	if got != nil || !errors.Is(err, want) {
		t.Fatalf("provider failure lost: %#v %v", got, err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	got, err = fetchWithProvider(ctx, client, watchURL, func(context.Context, string) ([]byte, []byte, error) {
		t.Fatal("canceled call started provider")
		return nil, nil, nil
	})
	if got != nil || !errors.Is(err, context.Canceled) {
		t.Fatalf("cancellation lost: %#v %v", got, err)
	}
}

func TestProviderBytesRetainRawValidation(t *testing.T) {
	for _, mutate := range []func(*scenario){
		func(s *scenario) { s.metadata = append([]byte(`{"title":"duplicate",`), s.metadata[1:]...) },
		func(s *scenario) { s.metadata = append([]byte("{\"extra\":\"\xff\","), s.metadata[1:]...) },
		func(s *scenario) { s.thumbnail = append(s.thumbnail, []byte("trailing")...) },
		func(s *scenario) { s.metadata = bytes.Repeat([]byte("x"), maxJSONBytes+1) },
		func(s *scenario) { s.thumbnail = bytes.Repeat([]byte("x"), maxJPEGBytes+1) },
	} {
		s := goodScenario(t, videoID)
		mutate(s)
		got, err := fetchWithProvider(context.Background(), s.client(t), watchURL, func(context.Context, string) ([]byte, []byte, error) { return s.metadata, s.thumbnail, nil })
		if err == nil || got != nil {
			t.Fatalf("unsafe raw provider bytes accepted: %#v %v", got, err)
		}
	}
}

func syntheticFrame(metadata, thumbnail []byte) []byte {
	frame := make([]byte, 8, 8+len(metadata)+len(thumbnail))
	binary.BigEndian.PutUint32(frame[:4], uint32(len(metadata)))
	binary.BigEndian.PutUint32(frame[4:8], uint32(len(thumbnail)))
	return append(append(frame, metadata...), thumbnail...)
}

func TestPythonFrameExactBoundaries(t *testing.T) {
	metadata, thumbnail := []byte("SYNTHETIC raw metadata"), []byte("SYNTHETIC raw JPEG")
	valid := syntheticFrame(metadata, thumbnail)
	gotMetadata, gotJPEG, err := decodePythonFrame(valid)
	if err != nil || !bytes.Equal(gotMetadata, metadata) || !bytes.Equal(gotJPEG, thumbnail) {
		t.Fatalf("valid raw frame lost: %q %q %v", gotMetadata, gotJPEG, err)
	}
	maxMetadata, maxJPEG := bytes.Repeat([]byte("m"), maxJSONBytes), bytes.Repeat([]byte("j"), maxJPEGBytes)
	if _, _, err := decodePythonFrame(syntheticFrame(maxMetadata, maxJPEG)); err != nil {
		t.Fatalf("bounded maximum rejected: %v", err)
	}
	for _, frame := range [][]byte{nil, valid[:7], valid[:len(valid)-1], append(append([]byte{}, valid...), 0), syntheticFrame(nil, thumbnail), syntheticFrame(metadata, nil), syntheticFrame(append(maxMetadata, 0), thumbnail), syntheticFrame(metadata, append(maxJPEG, 0)), {0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff}} {
		if _, _, err := decodePythonFrame(frame); err == nil {
			t.Fatalf("malformed frame accepted (len=%d)", len(frame))
		}
	}
}

func pythonWriteFrame(metadata, jpeg string) string {
	return fmt.Sprintf("import struct,sys\nm=%q.encode(); j=%q.encode()\nsys.stdout.buffer.write(struct.pack('>II',len(m),len(j))+m+j)\n", metadata, jpeg)
}

func TestPythonProcessCleanEnvironmentAndRawFrame(t *testing.T) {
	t.Setenv("PYTHONPATH", "/SYNTHETIC/untrusted")
	t.Setenv("HTTPS_PROXY", "http://127.0.0.1:1")
	t.Setenv("SSL_CERT_FILE", "/SYNTHETIC/untrusted.pem")
	script := "import os,sys\nassert sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode\nassert 'PYTHONPATH' not in os.environ and 'HTTPS_PROXY' not in os.environ and 'SSL_CERT_FILE' not in os.environ\nassert os.environ['TMPDIR']=='/tmp'\nassert sys.argv[1]=='Synthetic01' and 0<float(sys.argv[2])<=10\n" + pythonWriteFrame("SYNTHETIC metadata", "SYNTHETIC jpeg")
	metadata, jpeg, err := runPythonProgram(context.Background(), script, videoID)
	if err != nil || string(metadata) != "SYNTHETIC metadata" || string(jpeg) != "SYNTHETIC jpeg" {
		t.Fatalf("bounded isolated subprocess failed: %q %q %v", metadata, jpeg, err)
	}
}

func TestPythonProcessFailureNeverLeaksStderrOrPartialOutput(t *testing.T) {
	for name, script := range map[string]string{
		"exit":            "import sys; sys.stderr.write('SYNTHETIC_SECRET'); sys.exit(2)",
		"stderr":          "import sys; sys.stderr.write('SYNTHETIC_SECRET')\n" + pythonWriteFrame("metadata", "jpeg"),
		"truncated":       "import sys; sys.stdout.buffer.write(b'bad')",
		"trailing":        pythonWriteFrame("metadata", "jpeg") + "sys.stdout.buffer.write(b'extra')",
		"stdout_overflow": "import sys,time; sys.stdout.buffer.write(b'x'*400000); sys.stdout.buffer.flush(); time.sleep(5)",
		"stderr_overflow": "import sys,time; sys.stderr.write('SYNTHETIC_SECRET'*1000); sys.stderr.flush(); time.sleep(5)",
	} {
		t.Run(name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			defer cancel()
			start := time.Now()
			metadata, jpeg, err := runPythonProgram(ctx, script, videoID)
			if err == nil || metadata != nil || jpeg != nil || strings.Contains(err.Error(), "SYNTHETIC_SECRET") || time.Since(start) > time.Second {
				t.Fatalf("unsafe child result: meta=%d jpeg=%d err=%v elapsed=%v", len(metadata), len(jpeg), err, time.Since(start))
			}
		})
	}
}

func TestPythonCancellationReapsOwnedChild(t *testing.T) {
	pidFile := t.TempDir() + "/synthetic-child.pid"
	script := fmt.Sprintf("import os,time\nwith open(%q,'w') as f: f.write(str(os.getpid()))\ntime.sleep(30)\n", pidFile)
	ctx, cancel := context.WithTimeout(context.Background(), 400*time.Millisecond)
	defer cancel()
	start := time.Now()
	metadata, jpeg, err := runPythonProgram(ctx, script, videoID)
	if metadata != nil || jpeg != nil || !errors.Is(err, context.DeadlineExceeded) || time.Since(start) > time.Second {
		t.Fatalf("canceled subprocess was not bounded: %q %q %v %v", metadata, jpeg, err, time.Since(start))
	}
	pidBytes, readErr := os.ReadFile(pidFile)
	if readErr != nil {
		t.Fatalf("child was never observed running: %v", readErr)
	}
	pid, parseErr := strconv.Atoi(string(pidBytes))
	if parseErr != nil || syscall.Kill(pid, 0) != syscall.ESRCH {
		t.Fatalf("owned child still exists after cancellation: pid=%d parse=%v", pid, parseErr)
	}
}

func TestPythonProcessRejectsInvalidIDBeforeStarting(t *testing.T) {
	for _, id := range []string{"", videoID + "\n", "../anything", videoID + ";echo BAD"} {
		if _, _, err := runPythonProgram(context.Background(), pythonWriteFrame("metadata", "jpeg"), id); err == nil {
			t.Fatalf("unsafe id reached subprocess: %q", id)
		}
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, _, err := runPythonProgram(ctx, pythonWriteFrame("metadata", "jpeg"), videoID); !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled subprocess started: %v", err)
	}
}

func TestPythonSyntheticNetworkSecuritySuite(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/usr/bin/python3", "-I", "-S", "-B", "youtube_fetch_test.py")
	cmd.Env = []string{"PATH=/usr/bin:/bin", "TMPDIR=/tmp"}
	if output, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("synthetic Python network-policy suite failed: %v\n%s", err, output)
	}
}
