# Operational preview-required sender

This local extension adds `send preview` to an isolated build of wacli v0.20.0. It calls the repository's `requiredsend.Send` operation through the wrapper's **existing authenticated client**. It does not replace the installed binary or change the receiver configuration. No live upload, send, edit or replacement post is part of its local qualification.

The patch applies to upstream commit `a4f23eef7395473931e3a44c93eacd6ebebdc313` (tag v0.20.0). It retains the upstream MIT-licensed source and uses the separately maintained local preview module. The patch does not add an account, session, credential, allowlist, job or network/security setting. See `PROVENANCE.json` for source-file and patch hashes.

## Rebuild from this checkout

Use an existing approved Go 1.27+ toolchain and C compiler. These commands install no global tool and change no shell profile. Run from the repository root:

```sh
mkdir -p .build
git clone --depth 1 --branch v0.20.0 https://github.com/openclaw/wacli.git .build/wacli-preview-source
cd .build/wacli-preview-source
git rev-parse HEAD
# Require a4f23eef7395473931e3a44c93eacd6ebebdc313 before proceeding.
git apply --check ../../tools/wacli-preview/wacli-v0.20.0-preview.patch
git apply ../../tools/wacli-preview/wacli-v0.20.0-preview.patch
go mod edit -require=github.com/alo-exp/whatsapp-agent/tools/preview-payload@v0.0.0
go mod edit -replace=github.com/alo-exp/whatsapp-agent/tools/preview-payload=../../tools/preview-payload
go test ./cmd/wacli ./internal/wa
go test -tags sqlite_fts5 ./cmd/wacli ./internal/wa
go vet ./...
go mod verify
CGO_ENABLED=1 CGO_CFLAGS=-Wno-error=missing-braces go build -tags sqlite_fts5 \
  -ldflags='-X main.version=0.20.0-preview-required-local' \
  -o ../wacli-preview-required ./cmd/wacli
```

Keep Go checksum verification enabled. The source dependency uses this checkout, not a nonexistent remote `v0.0.0` release. The built executable remains under ignored `.build/`; do not commit it, caches, qualification payloads or real operational data. Do not use this build for authentication, synchronization or receiver replacement.

## Authorized operation only

This is an actual sending command when invoked with a real account. It is not a dry run. Before each use, verify the recipient and exact approved post; inspect previous send/journal records for duplicates or uncertain outcomes; journal a unique message ID; and follow the existing deployment's approved singleton handover, complete-store storage guard, safety-halt checks and restoration procedure. Preserve the collector's cursor, deduplication and analysis scope. This command does not manage that handover and must not be run concurrently with the receiver.

The new command requires:

- Explicit `--store` or `--account`, with existing regular `session.db` and `wacli.db` files. A missing account fails before creating a store or opening a session; there is no pairing flow.
- Exact group JID, exact expected live group name, an approved body and a message ID already saved in the caller's operation journal.
- A strictly supported HTTPS YouTube video as the first URL. Direct chats, aliases, replies, mentions, edits and disappearing-message groups are outside this first command.
- Exclusive store ownership. It refuses a busy store and never delegates to an older running sender or retries through the ordinary reconnect/send wrapper.

Synthetic example; replace all placeholders only under explicit sending authorization:

```sh
.build/wacli-preview-required --store /absolute/existing/private-store --json --timeout 90s \
  send preview --to '1234567890@g.us' --expect-group-name 'Synthetic Group' \
  --message-id 'SYNTHETIC_UNIQUE_JOURNALED_ID' \
  --message 'https://youtu.be/Synthetic01'
```

Use argument arrays in an orchestration language when supplying multiline text. Preserve literal text; do not interpolate it into executable shell code.

## Guarantees and limits

The command verifies the live group name/JID, rejects an already-recorded message ID, calls the bounded preview pipeline, and persists an accepted send through wacli's existing outbound-message path. Preview preparation failure blocks the message send. A send failure is uncertain and is never retried automatically. A local persistence failure after acceptance remains a successful send with a warning; inspect the saved ID before another attempt. These controls do not provide durable cross-process deduplication or exactly-once delivery.

JSON success distinguishes `preview_prepared` and `thumbnail_uploaded` from `rendering: "unverified"`. Server acknowledgment is not recipient delivery or client-display proof. Locally, metadata/JPEG retrieval, protobuf fields, fake uploads/sends, store-lock refusal, read-only rejection, missing-account refusal, plain/FTS tests, race checks, vet and build have been qualified. A real upload and recipient-render test still require separate authorization. Never use a group or self-chat acceptance acknowledgment as an unverified display test.

Rollback removes the additive local build/source when no longer needed. The installed executable, receiver, authentication and monitoring state are unchanged by this extension's preparation. Never substitute the ordinary text sender after a preview-required operation fails.
