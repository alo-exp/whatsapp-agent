# Preview payload builder

The `preview-payload` command fetches public link metadata and writes a local WhatsApp protobuf message containing the exact supplied text, matched URL, title and JPEG thumbnail when available. The command prepares a file only: it does not send messages, connect to WhatsApp, access an account store, install a sender or deploy anything. The separate opt-in [`requiredsend` Go package](requiredsend/README.md) provides a preview-required send operation for callers that already own a connected authenticated client. See the repository [README](../../README.md) and [security policy](../../SECURITY.md).

## Requirements and build

- Go 1.27 or newer; qualified with Go 1.27.3.
- A POSIX system with Python 3.9 or newer at the fixed absolute path `/usr/bin/python3` for supported YouTube links. The helper uses the standard library and requires no pip packages. The interpreter path is not configurable.
- Working public DNS, HTTPS and the system Python certificate trust store for live requests.

Run these commands from this module directory:

```sh
go test ./... -count=1
go test -race ./... -count=1
go vet ./...
mkdir -p .build
go build -o .build/preview-payload ./cmd/preview-payload
```

The tests use synthetic fixtures, fake upload/send clients and local test servers; they do not fetch live video metadata or use a WhatsApp account. The Go suite also runs the Python helper's offline security tests. CI runs the offline suite and build on Linux and macOS; those checks do not establish live provider compatibility or WhatsApp rendering.

## Write a payload

Choose a public video URL and a new output filename. The URL below uses a synthetic 11-character identifier; replace it with a real public video of your choice before running:

```sh
preview_url='https://youtu.be/Synthetic01'
mkdir -p out
.build/preview-payload --live \
  --url "$preview_url" \
  --text "Public video: $preview_url" \
  --out out/preview.pb
```

`--live` explicitly enables public metadata and thumbnail requests. `--url` must exactly equal the first HTTP or HTTPS URL in `--text`; the text and original URL are preserved in the message. The output is created exclusively with mode `0600`; existing paths, including symlinks, are refused. The parent output directory must already exist. A successful run prints a JSON summary with the output path, bounded title, preview type, payload size, thumbnail size and thumbnail SHA-256. These outputs may contain the selected URL and title; keep generated files local as appropriate.

## Fetch behavior and limits

Strict HTTPS video links on `youtube.com/watch`, `www.youtube.com/watch` and `youtu.be` use YouTube's official oEmbed title and the fixed `i.ytimg.com` HQ JPEG resource, normally 480 × 360. Optional `si` share parameters are accepted; ambiguous URLs, additional query parameters, encoded paths, fragments, credentials and explicit ports do not enter this provider path. It supplies no description because oEmbed does not provide one. Other URLs retain the upstream Go preview behavior.

The embedded helper receives only a validated video ID. It can request only the two fixed official resources, resolves approved hosts once, connects to validated public IP addresses, verifies TLS certificates and hostnames, requires TLS 1.2 or newer, and refuses redirects. Metadata is limited to 64 KiB and JPEG data to 300 KiB. Go validates metadata identity, duplicate JSON keys, complete JPEG decoding and dimensions no greater than 2048 pixels per side. Both requests share a ten-second context. The owned subprocess runs with isolated Python flags and a minimal environment, has bounded stdout and stderr, and is cancelled and reaped on failure or timeout.

Live payload generation was qualified on macOS arm64 using system Python 3.9.6 with LibreSSL 2.8.3: selected public videos produced the expected titles and JPEG thumbnails. This does not verify how an actual WhatsApp client will render a sent message. An earlier Go TCP connection issue was observed in that environment; a later reproduction connected successfully but rejected YouTube HTML over the unchanged upstream 1 MiB limit. The fixed-resource Python path avoids fetching the full video page and preserves the existing bounds. Python and Go use different network and certificate trust implementations, so this qualification does not establish compatibility on every host. The tool makes no OS network or trust-store changes.

## Provenance and licensing

The `internal/linkpreview` files are unmodified copies from openclaw/wacli v0.20.0. Their MIT license and pinned source identities are retained in [UPSTREAM.md](UPSTREAM.md) and [UPSTREAM-LICENSE](UPSTREAM-LICENSE). No new license is selected for the original code in this module; the repository's original code remains unlicensed.
