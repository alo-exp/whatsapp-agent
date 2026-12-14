# Strict CSV sender candidate

Wand's opt-in local CSV path needs an isolated, specifically reviewed
wacli v0.20.0 build. This is not a receiver upgrade, marketplace prerequisite,
or new pairing. Never replace the receiver executable with this candidate.
It is not part of the read-only plugin distribution.

## Reproduce and qualify

Use Go 1.27.1 with CGO and keep standard Go module verification enabled. Base
sources and patch are pinned in `PROVENANCE.json`. From the repository root,
use a fresh build directory (do not overwrite a previous build or checkout):

```sh
mkdir -p .build
git clone --depth 1 --branch v0.20.0 https://github.com/openclaw/wacli.git .build/strict-csv-src
python3 -I -B tools/wacli-strict-csv/verify-source.py .build/strict-csv-src
cd .build/strict-csv-src
git apply --check ../../tools/wacli-strict-csv/wacli-v0.20.0-wand-strict-csv.patch
git apply ../../tools/wacli-strict-csv/wacli-v0.20.0-wand-strict-csv.patch
go mod verify
go test ./cmd/wacli ./internal/wa
go test -tags sqlite_fts5 ./cmd/wacli ./internal/wa
CGO_ENABLED=1 CGO_CFLAGS=-Wno-error=missing-braces go build -tags sqlite_fts5 \
  -o ../wacli-wand-strict-csv ./cmd/wacli
../wacli-wand-strict-csv --version
shasum -a 256 ../wacli-wand-strict-csv
```

Require `wacli 0.20.0-wand-strict-csv.1`. Record the executable hash from this
qualified build and supply it to Wand. Never choose a hash produced by an
unreviewed or externally supplied executable. Neither version string nor a
hash provided by the same untrusted party authenticates the sender. Never
publish the binary, approval, store, actual identity pair or message data as
part of source qualification.

## Limits

An offline identity lookup reads one cached mapping from the existing paired
store, checks uniqueness in both directions, and returns only the exact scoped
pair to the local operator. It cannot establish that the mapping is current or
that the number belongs to the intended person. Missing, malformed or
ambiguous mapping blocks the workflow. Independently verify both values before
approval. The live invocation, if separately approved, checks the cached pair
while holding the store lock, then confirms the exact registered phone JID,
the fresh server-returned LID, and reverse mapping before upload. The pinned SDK
would silently substitute a LID when handed a phone JID; strict mode instead
hands it the independently approved LID, leaves core protocol routing and
protections intact, and records the logical scoped phone JID for local history.
A strict receipt includes both addresses.

A busy store is an error and strict mode does not contact a receiver socket.
It enters the upload/send operation only once and does not use wacli's
whole-operation retry. The pinned SDK may retransmit the same protocol frame
with the same ID and process retry receipts; end-to-end exactly-once delivery
is not guaranteed. Do not retry any ambiguous operation. No live session,
account or send is needed to run the synthetic tests.
