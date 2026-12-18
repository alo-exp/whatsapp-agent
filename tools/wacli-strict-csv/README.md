# Strict CSV sender candidate

Wand's opt-in local CSV path needs an isolated, specifically reviewed
wacli v0.20.0 build. This is not a receiver upgrade, marketplace prerequisite,
or new pairing. Never replace the receiver executable with this candidate.
It is not part of the plugin distribution. The strict-CSV lane and the stock receiver socket are mutually exclusive: strict CSV also refuses while `<store>/.send.sock` is present, which Trusted Session uses — so enable at most one of them per store.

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

Require `wacli 0.20.0-wand-strict-csv.4`. Record the executable hash from this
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

The candidate also supplies structured pre-upload phase evidence without
recipient data or raw errors. After entering the upload/send closure it no
longer emits a deterministic `not_uploaded` phase. The optional
`wand-csv-preflight` command has no file or send arguments and shares the
lock/authentication/exact mapping checks. It does contact WhatsApp and may
refresh the paired store's identity cache; only use it through Wand's
separately authorized operator preflight. Do not confuse it with the offline
cached identity command. Neither is a way to reset an uncertain attempt.

The strict session uses the same bounded detached socket dial and quiet
presence policy as an authenticated receiver, with the ordinary command's
confirmed-login gate still required. A 45-second connection/login deadline
runs within Wand's 65-second overall child deadline; the Python watchdog is
70 seconds. Strict mode explicitly disables background reconnect. Phases
distinguish WebSocket dial, Noise handshake and login confirmation failures,
without reporting private URLs or raw transport diagnostics.
