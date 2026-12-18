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
  -ldflags '-X main.version=0.20.0-wand-group-text.4' \
  -o ../wacli-wand-group-text ./cmd/wacli
```

The end-to-end test reads the shipped Codex and Claude MCP manifests and
launches their actual Python stdio commands with synthetic configuration. The test uses the
actual guarded Unix socket, signature checks and journal, but its transport
and directory are synthetic. It does not connect a real receiver or send.

## Explicit owner configuration

Without opt-in, the MCP lists only `search` and `catch_up`; the manifests
are unchanged. Use the **same private managed configuration** already passed
as WHATSAPP_AGENT_CONFIG. The existing guarded receiver object retains
pinned `policy_file`, `policy_sha256` and qualified `receiver_sha256`; the
owner additionally sets `text_approval_inbox` to an absolute owner-only
directory outside both source and paired store. Keep all settings private.
No extra MCP environment variable or signer secret is used. The
supervisor requires the exact `wacli 0.20.0-wand-group-text.4` identity and
pinned executable digest for group-only policy, and explicitly refuses
to launch .2/.3 for it. Existing CSV-only .2/.3 policies keep their original
version gate and two-descriptor handoff; do not change their executable or
consents just to update the Python supervisor. A .4 candidate never starts
under CSV-only or combined configuration. Stock and the separate direct CSV
path remain unchanged, except they must not compete with an active guarded
receiver. Both the Codex and Claude entry points can opt in the same way:
the opt-in comes only from the owner's config
(`guarded_csv_receiver.text_approval_inbox` plus the `group_text` policy),
and signed-mode sends still need the owner's Ed25519 signature verified by the
receiver (see the trust statement in the
[plugin guide](../../../help/PLUGINS.md) for the separate Trusted Session mode, which is off by default). There is no host permission-prompt safeguard — do not allowlist
`send_group_text` in Claude permissions. Setting `WHATSAPP_AGENT_CONFIG`
globally makes every Claude session on that machine send-capable once the
config opts in. `--read-only` remains a kill switch that hides the send
tools even with an opted-in config.

The independently reviewed guarded receiver policy retains its existing
journal identity, account, and public key. Add `group_text` containing
`scope_sha256` (the exact checked Wand scope hash) and a list `groups` of
exact `{"jid":"123456789001@g.us","name":"Synthetic Group"}` entries. Each
JID and name must occur as one unique approved group in that same pinned
scope. The optional `group_text.allow_no_preview` boolean defaults to
false. The group-text policy must set the CSV `to` field to the empty string.
Do not add group text to an existing nonempty CSV `to` policy; both supervisor
and .4 reject it. It does not enable DMs. Update the pinned policy SHA through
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

### Preview defaults and per-send consent

Use the reviewed standalone `owner-sign.py` **on an independent owner
device**, with an owner-held Ed25519 key and a real controlling terminal,
rather than on the agent/receiver host. There is no approving MCP tool,
assumed host confirmation UI, `--yes` flag, broker by the language model or
unattended signer. The owner copies only the public verification key to Wand.
Prepare an owner-only signer policy with exact `store`, `account`,
`scope_sha256`, `group_jid`, `group_name`, `operator_public_key`, and
optional `allow_no_preview` (default false). The review file is the
successful guarded inspection result, independently checked against the
owner's expected account and group. Run from the independent device:

```sh
python3 -I -B owner-sign.py   --review-file /private/verified-review.json   --signer-policy /private/independent-owner-policy.json   --text-file /private/final-exact-message.txt   --private-key /private/owner-ed25519-key.pem   --owner-outbox /private/owner-outbox   --openssl /absolute/trusted/openssl
```

The default displays the action, exact account and group title/JID, then
the **complete final message** with newlines intact and the digest. The
owner must type the one-time action challenge in the independent terminal
before any approval is signed. Wrong answers, noninteractive invocation,
hidden control/format characters in a draft, or mismatched metadata stop the
operation. It produces a raw 64-byte Ed25519 signature and the exact
bounded approval JSON, not a reusable permission. Keep the private key and
signer policy off the agent host.

No-preview is a **separate opt-in, off by default**. It requires
`group_text.allow_no_preview: true` in the live receiver policy and
`allow_no_preview: true` in the independent owner signer policy. The owner
must then explicitly request `--no-preview` on that invocation. It displays
the action, linked account, exact group name/JID, membership version and
prepared text digest/byte count, with an explicit warning that the message
body is not displayed. It requires a distinct **SEND WITHOUT PREVIEW**
challenge every time. The MCP still cannot assert preview or approval: a
trusted owner has to sign the mode and the exact prepared bytes. A trusted
key holder who deliberately bypasses the helper is outside that boundary.

The receiver revalidates authoritative policy before dispatch and rejects
no-preview unless currently enabled. Turning **off the live canonical
receiver policy** revokes its generation immediately, including still-valid
older no-preview signatures; re-enable only with an approved supervised
generation and fresh per-send consent. Turning off the separate signer
policy blocks new signatures on that device, but it cannot communicate a
revocation to an already-running receiver, so change the canonical receiver
policy to revoke existing consent.

Required consent fields:

| Field | Meaning |
| --- | --- |
| `version`, `operation` | Integer 1, literal `wand-owner-group-text-v1` |
| `approval_id` | Owner-generated random 32 lower-case hex characters |
| `store`, `account`, `scope_sha256`, `authority_sha256` | Exact values from the guarded inspection |
| `group_name`, `group_jid`, `participant_version_id` | The reviewed exact title, JID and live membership version |
| `text_sha256` | SHA-256 of the exact prepared UTF-8 message bytes; no trimming or newline normalization |
| `consent_mode` | Literal `full_preview` or separately enabled `no_preview`; signed, never a caller argument |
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

The private pinned journal spends the approval ID before preflight and
reserves the stable group/text bytes at the durable submit boundary, before
one SDK invocation. A deterministic pre-submit refusal such as changed
membership does not consume the text; if the owner still wants to send
it, independently verify current membership and obtain a fresh signed
approval. The original approval remains spent. A transient pause or halt
also spends a verified approval when the current authority and journal
allow admission. If they do not allow durable admission, Wand returns
`not_admitted` rather than claiming the approval was spent. Resolve the
guard and get a fresh owner approval; never automatically retry the old
approval. Once the submit boundary is
crossed, no approval can resend identical group/text bytes, even if the
transport later becomes uncertain. Existing payload markers are retained. The receiver
writes a separate owner-only local terminal receipt and an approval hash
before replying; a journal failure or interrupted IPC cannot authorize
retry. `group_text_status` reads the local receipt by ID without contacting
WhatsApp or sending. Server acceptance returns the exact message ID and
does not establish delivery, visibility or read by recipients. If status is
uncertain or missing, independently reconcile the original operation; no
automatic retry, stock generic socket fallback, or second linked session.

## Live revocation and local trust

The supervisor passes a private descriptor pinning the **current canonical**
owner config, signer policy and allowlist paths, content hashes, file
identities, and change timestamps. The receiver checks those files itself at
admission and just before any operation can submit. A changed, removed,
replaced or unreadable file latches the current receiver authority revoked.
An in-progress preparation is canceled on observed change; an already
submitted message cannot be recalled and may require receipt reconciliation.
Even restoring the same contents changes the authority generation and must
not revive older signed approvals. A guarded receiver that exits unexpectedly
requires operator review before restarting; there is no generic fallback.
The private configuration paths must be canonical without symlink aliases.

The local socket uses private ownership and mode and is within a trusted
same-owner process boundary. Those checks do **not** cryptographically attest
the identity of the process returning a reply, and same-UID software can
interfere with local state. The operator signature authenticates consent,
not the socket reply. Acceptance means a WhatsApp server acknowledgement
observed through that trusted receiver, not recipient delivery, rendering or
read. A signed message is plain Conversation text, with no URL or preview
fetch by Wand.

Clearing a separate host's environment switch only hides its tools; to
revoke an already-running receiver, change/remove the exact canonical
supervisor configuration, signer policy or allowlist being monitored. A
signed approval from the superseded generation will not work through direct
local IPC either.


## Migration boundary: one receiver, two explicitly separate versions

This release candidate does not support a combined config and does not
convert historical CSV approvals to the newer live group-authority scheme.
The existing .2/.3 CSV-only receiver remains on its original qualified binary
and policy; it does not gain the .4 group revocation semantics or socket.
Any future switch to .4 is a separately approved replacement of the normal
one-receiver configuration, not a live binary swap, fallback, second
connection, or re-pair. Use the guarded rollback procedure, preserve the
journal, and obtain a new group-only approval policy. The .4 dedicated
`.wand-group-v4.sock` never forwards to `.wand-csv.sock` or generic IPC;
legacy guarded endpoints and old approvals cannot serve group text.
