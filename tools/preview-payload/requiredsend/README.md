# Preview-required group sends

This opt-in Go package implements a single send attempt using an **existing connected authenticated** `*whatsmeow.Client`. It does not open an account store, authenticate, connect, start a receiver, install a command, replace wacli, create a job or grant permission to contact a recipient. The file-only `preview-payload` command remains unchanged.

The caller must independently verify the exact group and obtain authorization for the exact post. This first implementation supports group JIDs and strictly validated HTTPS YouTube video links only. It preserves the exact text and first URL; it does not add replies, mentions, disappearing-message options, edits or other message types. Ordinary previews in the file-only command retain their existing behavior.

## Calling contract

Import `github.com/alo-exp/whatsapp-agent/tools/preview-payload/requiredsend`. Pass an existing client, a verified group JID, the exact approved text, and a unique message ID that the caller has **already saved in its operation journal**:

```go
response, err := requiredsend.Send(ctx, connectedClient, requiredsend.Request{
    Recipient: verifiedGroup,
    MessageID: savedMessageID,
    Text:      approvedText,
})
```

This call can upload and send when used with a real client. It is not a dry run. This package never opens an account or deploys anything. A separate optional [operational command adapter](../../wacli-preview/README.md) opens only the existing account under its exclusive store lock; it does not pair, relink, delegate or replace the receiver. A caller integrating it into an existing monitor must keep that deployment's singleton handover, complete-store storage check, safety halts, account ownership, recipient approval, operation journal and post-send recovery. This package does not replace those controls or expand an analysis allowlist.

The request is limited to 32 KiB of valid UTF-8 text, a bare numeric group JID (including the legacy numeric-hyphen form), and a bounded explicit message ID. Direct chats, device-addressed JIDs, missing IDs and unsupported first URLs fail before fetching or uploading. There is one application-level `SendMessage` call per invocation; this is **not** durable deduplication, a cross-process lock or an exactly-once delivery guarantee. Never invoke it concurrently with another owner of the same account.

## Preparation and failure behavior

1. Require a connected authenticated client. Fetch only the validated YouTube video ID through the existing bounded official-resource provider: ten seconds, 64 KiB metadata and 300 KiB JPEG, with TLS verification, pinned public addresses, no redirects and owned-child cancellation.
2. Validate the title, original URL, complete JPEG and dimensions again. Reject a source wider/taller than 2048, narrower than 300, malformed data or trailing bytes. Produce an inline JPEG no larger than 140 pixels per side and an upload JPEG no larger than 1200 pixels per side or 300 KiB. Reject an upload image narrower than 300 pixels.
3. Upload using `whatsmeow.MediaLinkThumbnail` within thirty seconds. Require the relative upload path, matching plaintext SHA-256 and file length, encrypted SHA-256 and media key before proceeding. No response URL is fetched. Attach the small inline JPEG plus the uploaded path, hashes, media key, timestamp and dimensions to an IMAGE `ExtendedTextMessage`.
4. Recheck connection, authentication and cancellation, then make one send call with the saved message ID and a thirty-second deadline. The whole operation is capped at seventy seconds and respects a shorter caller deadline. Implementations of the client interface must honor contexts; the native WhatsApp SDK is the intended implementation.

Any fetch, image or upload failure returns an error before the message-send call. There is **no plain-text fallback**. A preparation failure after upload can leave an unused encrypted upload on WhatsApp's media service; it has not posted a message to the group. Errors suppress raw provider, upload and send diagnostics because those may contain signed paths or credentials.

`errors.Is(err, requiredsend.ErrUncertainSend)` means a send was attempted without a matching successful acknowledgment. **Do not retry automatically.** Reconcile the journaled message ID through the existing authorized workflow first. A successful SDK acknowledgment still does not establish recipient delivery, read status or thumbnail rendering.

## Local tests and remaining verification

From the module root:

```sh
go test ./... -count=1
go test -race ./... -count=1
go vet ./...
go mod verify
go build ./...
```

Tests use synthetic video metadata/JPEGs and fake upload/send methods. They verify the actual protobuf fields, exact text, correct media type, matching digest, one send on success, zero sends for preparation failures, deadlines, connection/authentication loss, malformed input and uncertain acknowledgments. The interface is compile-checked against `*whatsmeow.Client`.

Live metadata retrieval can be qualified without an account using a fake upload/send client. That verifies preparation and field construction, **not a real media upload or WhatsApp display**. No claim of reliable client rendering is made until a separately authorized recipient test confirms it. Existing posts are not edited or replaced by this package.
