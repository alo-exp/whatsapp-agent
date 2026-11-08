package sendpreview

import (
	"context"
	_ "embed"
	"encoding/binary"
	"fmt"
	"os/exec"
	"strconv"
	"time"
)

//go:embed youtube_fetch.py
var youtubePythonScript string

const maxPythonFrame = 8 + maxJSONBytes + maxJPEGBytes

func runYouTubePython(ctx context.Context, id string) ([]byte, []byte, error) {
	return runPythonProgram(ctx, youtubePythonScript, id)
}

// runPythonProgram is private: callers and the CLI cannot supply a program,
// interpreter path, host, URL, proxy, trust path or environment override.
func runPythonProgram(ctx context.Context, script, id string) ([]byte, []byte, error) {
	if !videoIDPattern.MatchString(id) {
		return nil, nil, fmt.Errorf("invalid YouTube video identity")
	}
	ctx, deadlineCancel := context.WithTimeout(ctx, 10*time.Second)
	defer deadlineCancel()
	if err := ctx.Err(); err != nil {
		return nil, nil, err
	}
	deadline, _ := ctx.Deadline()
	budget := time.Until(deadline).Seconds()
	if budget <= 0 {
		return nil, nil, context.DeadlineExceeded
	}
	childCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	cmd := exec.CommandContext(childCtx, "/usr/bin/python3", "-I", "-S", "-B", "-c", script, id, strconv.FormatFloat(budget, 'f', 6, 64))
	cmd.Env = []string{"PATH=/usr/bin:/bin", "TMPDIR=/tmp"}
	// CommandContext kills only its owned child. Run always waits/reaps it;
	// WaitDelay also bounds pipe cleanup if a future helper accidentally leaks it.
	cmd.WaitDelay = 250 * time.Millisecond
	stdout := &boundedPythonOutput{limit: maxPythonFrame, cancel: cancel}
	stderr := &boundedPythonOutput{limit: 4096, cancel: cancel}
	cmd.Stdout, cmd.Stderr = stdout, stderr
	err := cmd.Run()
	if ctx.Err() != nil {
		return nil, nil, ctx.Err()
	}
	if err != nil || stdout.overflow || stderr.overflow || len(stderr.data) != 0 {
		// Never include raw child stderr, script, environment or provider bytes.
		return nil, nil, fmt.Errorf("YouTube provider process failed")
	}
	return decodePythonFrame(stdout.data)
}

func decodePythonFrame(frame []byte) ([]byte, []byte, error) {
	if len(frame) < 8 || len(frame) > maxPythonFrame {
		return nil, nil, fmt.Errorf("invalid YouTube provider frame")
	}
	metadataSize := uint64(binary.BigEndian.Uint32(frame[:4]))
	jpegSize := uint64(binary.BigEndian.Uint32(frame[4:8]))
	if metadataSize == 0 || jpegSize == 0 || metadataSize > maxJSONBytes || jpegSize > maxJPEGBytes || metadataSize+jpegSize+8 != uint64(len(frame)) {
		return nil, nil, fmt.Errorf("invalid YouTube provider frame lengths")
	}
	return frame[8 : 8+int(metadataSize)], frame[8+int(metadataSize):], nil
}

type boundedPythonOutput struct {
	data     []byte
	limit    int
	overflow bool
	cancel   context.CancelFunc
}

func (w *boundedPythonOutput) Write(p []byte) (int, error) {
	if len(p) > w.limit-len(w.data) {
		w.overflow = true
		w.cancel()
		return 0, fmt.Errorf("YouTube provider output limit exceeded")
	}
	w.data = append(w.data, p...)
	return len(p), nil
}
