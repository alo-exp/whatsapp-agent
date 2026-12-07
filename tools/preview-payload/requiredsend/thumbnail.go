package requiredsend

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"image"
	"image/jpeg"
	"io"
	"net/url"
	"strings"
	"unicode"

	"go.mau.fi/whatsmeow"
)

func prepareImages(ctx context.Context, data []byte) ([]byte, []byte, int, int, error) {
	if len(data) == 0 || len(data) > 300<<10 {
		return nil, nil, 0, 0, errors.New("JPEG size")
	}
	cfg, err := jpeg.DecodeConfig(bytes.NewReader(data))
	if err != nil || cfg.Width < 300 || cfg.Height <= 0 || cfg.Width > 2048 || cfg.Height > 2048 {
		return nil, nil, 0, 0, errors.New("JPEG dimensions")
	}
	r := &exactJPEGReader{ctx: ctx, reader: bytes.NewReader(data)}
	src, err := jpeg.Decode(r)
	if err != nil || r.reader.Len() != 0 {
		return nil, nil, 0, 0, errors.New("JPEG decode or trailing bytes")
	}
	inline, _, _, err := scaledJPEG(ctx, src, 140, 75)
	if err != nil || len(inline) > 32<<10 {
		return nil, nil, 0, 0, errors.New("inline JPEG")
	}
	hq, width, height, err := scaledJPEG(ctx, src, 1200, 85)
	if err != nil || width < 300 || len(hq) > 300<<10 {
		return nil, nil, 0, 0, errors.New("uploaded JPEG")
	}
	return inline, hq, width, height, nil
}

// Each read exposes one byte so jpeg's private read-ahead cannot hide a suffix.
type exactJPEGReader struct {
	ctx    context.Context
	reader *bytes.Reader
}

func (r *exactJPEGReader) Read(p []byte) (int, error) {
	if err := r.ctx.Err(); err != nil {
		return 0, err
	}
	if len(p) > 1 {
		p = p[:1]
	}
	return r.reader.Read(p)
}

func scaledJPEG(ctx context.Context, src image.Image, bound, quality int) ([]byte, int, int, error) {
	bounds := src.Bounds()
	width, height := bounds.Dx(), bounds.Dy()
	if width > bound || height > bound {
		if width >= height {
			height = max(1, height*bound/width)
			width = bound
		} else {
			width = max(1, width*bound/height)
			height = bound
		}
	}
	dst := image.NewRGBA(image.Rect(0, 0, width, height))
	for y := 0; y < height; y++ {
		if err := ctx.Err(); err != nil {
			return nil, 0, 0, err
		}
		for x := 0; x < width; x++ {
			dst.Set(x, y, src.At(bounds.Min.X+x*bounds.Dx()/width, bounds.Min.Y+y*bounds.Dy()/height))
		}
	}
	var output bytes.Buffer
	if err := jpeg.Encode(&output, dst, &jpeg.Options{Quality: quality}); err != nil {
		return nil, 0, 0, err
	}
	if err := ctx.Err(); err != nil {
		return nil, 0, 0, err
	}
	return output.Bytes(), width, height, nil
}

func validUpload(response whatsmeow.UploadResponse, uploaded []byte) bool {
	path := response.DirectPath
	if len(path) == 0 || len(path) > 4096 || !strings.HasPrefix(path, "/") || strings.HasPrefix(path, "//") || strings.ContainsRune(path, '\\') || strings.ContainsFunc(path, func(r rune) bool { return unicode.IsControl(r) || unicode.IsSpace(r) }) {
		return false
	}
	u, err := url.ParseRequestURI(path)
	if err != nil || u.Scheme != "" || u.Host != "" || u.Fragment != "" {
		return false
	}
	hash := sha256.Sum256(uploaded)
	return response.FileLength == uint64(len(uploaded)) && bytes.Equal(response.FileSHA256, hash[:]) && len(response.FileEncSHA256) == 32 && len(response.MediaKey) == 32
}

var _ io.Reader = (*exactJPEGReader)(nil)
