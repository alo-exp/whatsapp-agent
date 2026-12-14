# Source-only signed MCP group text

Not deployed, released, or tested with a WhatsApp account. This separate
overlay builds on the governed receiver at Wand commit
`456ce0eb97e7d22da5f9df2cad730ac9923737c5`. It must not be substituted into
an ordinary stock receiver. Review the
[guarded receiver launch and rollback plan](../wacli-guarded-receiver/README.md)
before a separately authorized deployment.

## Verify offline

Apply the pinned strict and guarded receiver patches first using their
documented checks. Then, from the repository root with that isolated
upstream checkout at `.build/strict-csv-src`:

```sh
python3 -I -B tools/wacli-group-text/verify-overlay.py .build/strict-csv-src
export WAND_GUARDED_PYTHON_PROJECT="$PWD"
group_patch="$PWD/tools/wacli-group-text/wacli-v0.20.0-signed-group-text.patch"
git -C .build/strict-csv-src apply --check "$group_patch"
git -C .build/strict-csv-src apply "$group_patch"
cd .build/strict-csv-src
go mod verify
go test ./cmd/wacli ./internal/app ./internal/wa
go test -tags sqlite_fts5 ./cmd/wacli ./internal/app ./internal/wa
go test -race ./cmd/wacli -run '^TestWand(GroupText|Guarded)'
CGO_ENABLED=1 CGO_CFLAGS=-Wno-error=missing-braces go build -tags sqlite_fts5 \
  -ldflags '-X main.version=0.20.0-wand-guarded-csv.3' \
  -o ../wacli-wand-group-text ./cmd/wacli
```

The end-to-end test reads the shipped Codex MCP manifest and launches its
actual Python stdio command with synthetic configuration. The test uses the
actual guarded Unix socket, signature checks and journal, but its transport
and directory are synthetic. It does not connect a real receiver or send.

## Explicit owner configuration

Without opt-in, the MCP lists only `search` and `catch_up`; the manifests
are unchanged. Use the **same private managed configuration** already passed
as WHATSAPP_AGENT_CONFIG. The existing guarded receiver object retains
pinned `policy_file`, `policy_sha256` and qualified `receiver_sha256`; the
owner additionally sets `text_approval_inbox` to an absolute owner-only
directory outside both source and paired store. Keep all settings private.
No extra MCP environment variable or signer secret is used. Group text
requires a qualified .3 guarded receiver. Existing .2 remains valid only for
previous CSV-only settings.

The independently reviewed guarded receiver policy retains its existing
journal identity, account, and public key. Add `group_text` containing
`scope_sha256` (the exact checked Wand scope hash) and a list `groups` of
exact `{"jid":"123456789001@g.us","name":"Synthetic Group"}` entries. Each
JID and name must occur as one unique approved group in that same pinned
scope. A group-text-only policy sets the policy's CSV `to` field to an
empty string; this does not enable DMs. Update the pinned policy SHA through
the ordinary operator workflow. Never relax an existing storage, media,
scope, network or approval policy to activate this capability. A group-only
policy leaves media-root constraints in place and never opens an outgoing
file; a combined CSV policy retains the old media-root incompatibility gate.

## Independent owner approval

No bundled host-confirmation UI is presumed to cryptographically bind the
same final operation. An approval boolean, MCP prompt, generated token, or
message in WhatsApp is insufficient. Use the
[independent signer procedure](../wacli-guarded-receiver/README.md#owner-signer-provisioning-not-automatic).
The approved, normally launched guarded receiver's scoped
`wand-receiver-group-inspect --json` operator command takes
`--receiver-dir` and one exact `--group-name`. It fetches only enough current
identity evidence to return the specific pinned group JID/name, linked
account, canonical store, scope hash and group participant version. This is
an explicit network metadata check on the already connected receiver; it
cannot send. No matching membership version or ambiguous live match means
stop. Do not look for a similarly named alternate group.

On an independently controlled signer, display **the exact group name and
stable JID, account, and the complete final text** including all newlines.
The owner reviews these before signing the exact consent JSON bytes.
Required consent fields:

| Field | Meaning |
| --- | --- |
| `version`, `operation` | Integer 1, literal `wand-owner-group-text-v1` |
| `approval_id` | Owner-generated random 32 lower-case hex characters |
| `store`, `account`, `scope_sha256` | Exact values from the guarded inspection |
| `group_name`, `group_jid`, `participant_version_id` | The reviewed exact title, JID and live membership version |
| `text_sha256` | SHA-256 of the exact displayed UTF-8 message bytes; no trimming or newline normalization |
| `expires_at` | Integer Unix seconds within 20 minutes |

Place the exact signed approval JSON and raw Ed25519 detached signature in
owner-only files named by the approval ID with suffixes `.json` and `.sig`
inside the configured inbox. Do not let the agent create or access the
signing key. The MCP reads only the files for that opaque owner-provided ID.
It cannot sign or grant an approval, and the receiver independently verifies
signature, scope, account, exact message hash and expiry before any group
verification or submission.

## Send once and check separately

`send_group_text` accepts only exact `group_name`, exact final `text`
(up to 4000 UTF-8 bytes), and the owner-supplied `approval_id`. No generic
recipient, preview, filename, link fetch, mention, scheduled or automatic
response is added. Regular HTTPS links are inert text only.

The receiver checks fresh joined membership, uniqueness of the title,
current exact group metadata and unchanged approved membership version just
before sending to the approved JID; it aborts on observed group or receiver
session change. The WhatsApp protocol does not offer an atomic
submit-if-membership-version precondition, so a change after verification
can never be fully ruled out. Ephemeral, parent/community or suspended group
contexts without the checks required here are not eligible. No unknown
metadata case is treated as proof.

The same private pinned journal atomically reserves both approval ID and
stable group/text bytes before one SDK invocation. A fresh approval ID
cannot resend identical text after acceptance or uncertainty. The receiver
writes a separate owner-only local terminal receipt and an approval hash
before replying; a journal failure or interrupted IPC cannot authorize
retry. `group_text_status` reads the local receipt by ID without contacting
WhatsApp or sending. Server acceptance returns the exact message ID and
does not establish delivery, visibility or read by recipients. If status is
uncertain or missing, independently reconcile the original operation; no
automatic retry, stock generic socket fallback, or second linked session.
