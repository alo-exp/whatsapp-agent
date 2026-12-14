# Guarded receiver-local CSV candidate

**Source-only candidate. Not deployed, paired, released or live-tested.** A
separate overlay adds an off-by-default route inside the normally launched,
already authenticated receiver, not a second WhatsApp session.

## Build and test offline

Obtain a clean pinned v0.20.0 upstream tree via the [strict recipe](../wacli-strict-csv/README.md)
and apply its strict patch first without installing it. From the Wand root:

```sh
python3 -I -B tools/wacli-guarded-receiver/verify-overlay.py .build/strict-csv-src
overlay="$PWD/tools/wacli-guarded-receiver/wacli-v0.20.0-guarded-receiver.patch"
git -C .build/strict-csv-src apply --check "$overlay"
git -C .build/strict-csv-src apply "$overlay"
cd .build/strict-csv-src
go mod verify
go test ./cmd/wacli ./internal/app ./internal/wa
go test -tags sqlite_fts5 ./cmd/wacli ./internal/app ./internal/wa
go test -race ./cmd/wacli -run '^TestWandGuarded'
CGO_ENABLED=1 CGO_CFLAGS=-Wno-error=missing-braces go build -tags sqlite_fts5 \
  -ldflags '-X main.version=0.20.0-wand-guarded-csv.1' \
  -o ../wacli-wand-guarded-csv ./cmd/wacli
```

Tests use the actual local client command and Unix socket against fake
transport. Tests cover signature and payload tampering, unsafe CSV,
phase classification, restart replay, cross-lane replay and one append-only
legacy recovery. No build artifact is shipped or installed by this recipe.

## Intended approved scope

Only an explicitly approved follow-mode receiver with its existing paired
store may pass `--wand-guarded-csv-policy` (owner-only operator configuration).
For that invocation, the dedicated socket replaces generic delegated
sending; ordinary read-only or unchanged installs are not affected. The
legacy generic socket is never a fallback.

Policy keys: `operator_public_key` (hex Ed25519 public key),
`journal_directory` (canonical private `0700` **existing Wand monitoring
journal inside the paired store**), `account` (linked phone JID), and `to`
(independently confirmed and approved personal phone JID). A configured
`WACLI_MEDIA_ROOTS` policy blocks this first in-memory design because it
cannot attest path provenance inside the receiver. Do not remove or loosen
that protection to enable it. Existing rate, quiet mode and storage limits
must remain in place.

An independent operator signs the exact consent JSON bytes using an
Ed25519 key unavailable to the receiver or normal agent. No candidate
command makes an approval. The signed JSON binds:
`version: 1`, `operation: "wand-receiver-csv"`, canonical `store`,
`account`, exact `to`, exact approved `lid`, `filename`, `payload_sha256`,
`caption_sha256`, and integer `expires_at` (up to 20 minutes ahead).
The owner-only client files are passed to `wand-receiver-csv --json` via
`--receiver-dir`, `--approval-file`, `--signature-file` (raw 64-byte
signature), `--file` and `--caption-file`. The private Unix endpoint trusts
the owner boundary; it is not isolation against arbitrary same-UID code.
Keep consent, files and signer material private.

The receiver verifies the already confirmed account and fresh bidirectional
recipient evidence before upload. It binds the remote route to the approved
LID and cancels on session changes, without opening a second connection or
repeating the send operation. It writes an exclusive reservation, a durable
upload boundary and a separate terminal record. A loss after the boundary
stays uncertain. An accepted receipt binds the signed approval hash and exact
document metadata but does not prove recipient display. Agency logs do not
include the file, caption or original approval. Normal WhatsApp history and
receiver logs retain their usual local private handling.

## Optional legacy recovery

Normal signed requests never override older intents. For an independently
established **r1 pre-upload failure only**, the new signed consent adds a
`recovery` object: `version: 1`, `kind: "legacy-r1-before-upload"`,
`previous_sender_sha256`, `previous_approval_sha256`,
`original_intent_sha256`, `marker_sha256`, `marker_mtime_ns`, and
`previous_terminated`, `singleton_verified`, `no_matching_receipt`,
`independent_review` (all true). Pass the separately preserved owner-only
original approval with `--prior-approval-file`. Wand recomputes the original
r1 approval from the exact file, caption, filename, PN/LID, original sender
digest and same canonical paired store/device/inode identity. Unverifiable
paths, changed paired identity, missing evidence, a newer or changed marker,
an original terminal/upload marker, or a previous retry block this route.
Both the saved marker timestamp and filesystem mtime must predate the original
intent. Process termination, exclusivity and absence of an independently
matched receipt are operator-reviewed facts, not inferred from missing history.

The candidate appends the **same exclusive** `.retry.intent` key as the
direct lane, linking hashes to original evidence. It never changes original
state or permits a third attempt. No receiver recovery is provided for newer
structured attempts in this first overlay.

## First deployment and rollback plan

1. Obtain separate deployment authorization. Use only the existing normal
   receiver launcher, never another launcher or session to evade restrictions.
   Verify the candidate build and signer provenance; paired account/store;
   private journal, policy and cursor; storage/rate limits; and exactly one
   healthy receiver. Record the old binary/config and health/catch-up evidence
   without exporting a session or message data.
2. In an approved reversible maintenance window, stage the candidate with
   the same approved launcher and store. Verify healthy authenticated quiet
   catch-up, cursor, media handling and storage limits. Check the generic
   send socket is unavailable in guarded mode. Use **only known-invalid
   unsigned requests** for the initial blocking/no-upload smoke test.
   Any actual signed delivery requires separate exact authorization,
   independent receipt/replay review and recipient confirmation.
3. If anything changes unexpectedly, use the normal operator rollback to
   restore the exact prior binary/config. Do not delete intent, upload,
   terminal, or cursor state. Do not re-pair or retry through ordinary IPC.
   Verify one healthy authenticated receiver, catch-up and preserved cursor
   and media evidence. Only manually reconcile stale endpoint ownership
   after confirming there is no live owner.
