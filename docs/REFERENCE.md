# CLI and configuration reference

Commands are run from the project checkout unless noted. Real configuration and output belong outside the repository. See the [synthetic config](../examples/agent-config.synthetic.json) and [synthetic allowlist](../examples/allowlist.synthetic.json).

## Configuration

Selection order: explicit `--config`, then `WHATSAPP_AGENT_CONFIG`, then `agent-config.json` next to the script. Path values in the config must be absolute after expanding a leading tilde. Unknown keys are rejected.

| Key | Meaning |
| --- | --- |
| `store` | Existing private wacli store. Must not be a symlink; use a directory owned by the running user with mode `0700`. Keep it outside the checkout. |
| `wacli` | Absolute path to the independently installed, qualified executable. |
| `allowlist` | Local JSON object with a nonempty `entries` list of unique `jid` and nonblank `name` values. Collector entries use `@g.us` or `@s.whatsapp.net` IDs. |
| `allowlist_sha256` | SHA-256 of the exact allowlist file bytes, including whitespace. A mismatch blocks collection. |
| `monitoring_dir` | Strict descendant of `store` for review packets and checkpoint, not the store root. |
| `acknowledgment_owner` | Nonblank operator label; only one scheduled owner. Not a secret or a credential. |
| `storage_limit_bytes` | Optional positive integer; omitted means 5 GiB. Explicit JSON `null` skips the receiver's sampled allocated-store check; track host free space separately. |
| `expected_groups`, `expected_direct_chats` | Optional nonnegative exact counts to verify the pinned scope. |

## Collector

```sh
python3 fixed-monitor.py --help
python3 fixed-monitor.py --config /absolute/private/agent-config.json
```

- `--owner LABEL`: only the exact configured label activates owner mode; other values behave as observer without `--ack`.
- `--limit N`: 1–200 rows per batch query, default 200. Deduplication may reduce the returned message count.
- `--bootstrap-lookback-hours N`: 1–168, default 24; only affects first-time sampling.
- `--ack BATCH_ID`: exact current pending ID with matching owner, only after complete external review. It validates pending state and packet, not live receiver health; acknowledgment is not a health probe.

| JSON status | Meaning / next step |
| --- | --- |
| `observer_idle` | Healthy enough to check, no pending packet available to the observer. Says nothing about unread messages or new rows. |
| `collected` | Owner created a nonempty packet. Review before acknowledging. |
| `pending_delivery` | Replay existing packet. Match its ID and digest; avoid duplicate notifications. |
| `no_new_messages` | No new reportable messages in this owner's page. Check `has_more`, which can remain true after deduplication. |
| `acknowledged` | Exact pending batch committed into the checkpoint. |
| `blocked` | Exit 2 for a failed collector operation; report the reason locally and preserve state. Successful JSON statuses exit 0. |

Do not print packet contents to shared logs. Typical metadata includes a private path and current receiver evidence, so even the status response is for local use. The packet can include baseline bounds, cursor interval, classification, UTC send time, text truncation and media type, but no attachment interpretation.

## Receiver and macOS service renderer

`python3 receiver_supervisor.py --config PATH` starts supervision; it is **not** a status command. Receiver and collector exit behavior differs: a deliberate stop or safety/config halt can produce a clean supervisor exit to avoid a restart loop. Inspect actual health and the diagnosed reason.

`python3 launchagent.py --config PATH --python ABS_PYTHON --runtime ABS_SUPERVISOR --label LABEL` prints a plist for inspection. It does not install or load it. Use the [runbook](RUNBOOK.md) for approved service changes. For preview-only and opt-in send tools see [preview payload](../tools/preview-payload/README.md) and [preview sender](../tools/wacli-preview/README.md).

### Local setup and health checks

`python3 -I -B wa_admin.py setup --config PATH --store PATH --allowlist PATH [--wacli PATH]` checks the existing snapshot schema and then creates but never replaces the config. It uses an existing scope, never alters it, and does not install or pair.

`python3 -I -B wa_admin.py doctor [--config PATH] [--fix]` checks the local prerequisites; its JSON has sanitized check details and never includes message rows or claims live sync. Exit 0 means no check remains actionable; exit 2 means remediation is required. Only explicit `--fix` can make a change, and only to create a missing default monitoring directory after the other checks pass. See the [plugin guide](../help/PLUGINS.md) for host commands and limitations.

### Operator-only private CSV delivery

This is not a plugin tool and does not manage the receiver. Sending requires
a separately [built and verified strict sender](../tools/wacli-strict-csv/README.md),
an authorized singleton handoff, `WAND_ENABLE_PRIVATE_CSV_SEND=1`, and an expiring
operator approval. Never point the option at the receiver executable. Each
invocation needs `--config /private/config.json`, `--sender /private/wacli-wand-strict-csv`,
`--sender-sha256 REVIEWED_BUILD_SHA256`, and `--to EXACT_PINNED_DM_JID`.

Run `wand_send_csv.py identity` with those options for an offline, read-only
cached PN/LID candidate. Keep the output private; it is not authorization.
If unavailable, ambiguous or not independently verifiable, stop. Run
`wand_send_csv.py plan` with those options and also
`--lid INDEPENDENTLY_VERIFIED_LID --file /private/tasks.csv --filename tasks.csv --caption-file /private/caption.txt`.
The plan does not contact WhatsApp or invoke the binary.

Use owner-only private input files. After independently authorizing the exact
phone JID, LID, CSV and caption, the local operator manually creates a separate
owner-only (`0600`) approval JSON outside the checkout. Wand does not create
it. It has exactly these keys (synthetic example; replace the digest with the
plan's `approval` value and use a Unix epoch integer up to 20 minutes ahead):

```json
{"version":2,"to":"15550001001@s.whatsapp.net","lid":"17770000005@lid","store":"/private/example-store","digest":"PLAN_DIGEST","expires_at":0}
```

Use the canonical store path. Re-run with `send` in place of `plan`, the same
arguments, `--approval-file /private/approval.json` and the explicit opt-in.
The digest binds the binary SHA-256, both approved identifiers, exact private
payload and caption, display name, store directory and paired session file
identity. It is a consistency check, not consent. This trusts the local
operator and is not a boundary against arbitrary code running as the same
macOS user. It refuses inherited read-only policy on a send, unknown selectors,
conflicting overrides and receiver pause/halt/lock/socket. The CSV must parse
as bounded rectangular UTF-8; deliberately literal spreadsheet-sensitive
fields need an apostrophe before approval.

A durable local intent prevents a second submission with the same CSV bytes to the same phone
JID, even with a recompiled sender or edited caption and after an ambiguous
result. Do not delete or reset it to retry.
Wand invokes strict wacli once for sending and does not call a receiver via
IPC. SDK retransmission with the same ID may still occur. An accepted receipt
identifies both exact approved addresses; verify the message in the approved DM
before claiming delivery. `local_history_warning: true` means wacli accepted
the send but could not record it locally; it does not authorize retry.
Unexpected receipts or errors are masked without raw stdout or stderr.

**Diagnose a blocked or uncertain operation without a file.** Offline
`identity` is unchanged. An optional separately authorized network
`preflight` verifies the exact recipient via the same strict transport and
exclusive store handoff. It may refresh the local identity cache but cannot
take a file or caption, upload, send, change an intent or authorize a retry.
Use the same config/sender/hash/PN and exact `--lid` options, no file
parameters, `WAND_ENABLE_CSV_RECIPIENT_PREFLIGHT=1`, and a new separately
approved private `--approval-file` outside the checkout:

```json
{"version":1,"operation":"recipient-preflight","to":"15550001001@s.whatsapp.net","lid":"17770000005@lid","store":"/private/example-store","sender_sha256":"QUALIFIED_BINARY_SHA256","expires_at":0}
```

If the pinned candidate exits before entering the upload operation, Wand can
return `not_uploaded` and a fixed safe reason (e.g. `store_busy`,
`registration_mismatch`, `directory_unavailable`). This requires a valid
structured phase response from that child invocation. A timeout, lost or
malformed phase result, or any transport failure once upload may have started
stays `uncertain`; missing local history is not delivery proof. New reserved
attempts retain their original intent and write a separate private terminal
phase record with no content, recipient or raw tool output; an unavailable
terminal record is not proof of inaction. Existing intents, including attempts
from older versions, are not altered or overridden by diagnosis or by later
preflight success. No automatic retry.

**One independently authorized recovery, not an automatic retry.** Only if
the prior operation is independently resolved as not having uploaded, make a
fresh `plan`/ordinary send approval and a separate private
`--recovery-file` consent. Set both send opt-in and
`WAND_ENABLE_CSV_SINGLE_RECOVERY=1`. The recovery manifest has exactly
`version: 1`, `operation: "single-csv-recovery"`, the same `to`, `lid`,
canonical `store`, fresh send `digest`, short `expires_at`, the
`previous_intent_sha256`, and a `proof` object. The original reservation must refer to the same exact decoded caption,
filename, CSV bytes, store, approved phone JID and LID across versions. The
deduplication key remains the same CSV bytes and logical phone JID so simply
changing a caption or filename cannot bypass it.

For a structured prior attempt, proof is
`{"kind":"structured-before-upload","terminal_sha256":"REVIEWED_ORIGINAL_TERMINAL_SHA256"}`.
Only a prior durable, authenticated strict-child `not_uploaded` terminal with
a known phase reason is eligible. An ambiguous or absent terminal does not
qualify. There is one narrowly scoped legacy exception for the pre-evidence
strict `0.20.0-wand-strict-csv.1` reservation format. Independent review must
confirm the original process terminated, singleton handoff was valid, no
matching receipt was found, and the persistent pre-upload marker's
authenticated custody and chronology rule out crossing the upload boundary.
The legacy proof has `kind: "legacy-before-upload"`,
`legacy_release: "0.20.0-wand-strict-csv.1"`, and exactly the boolean
attestations `previous_terminated`, `singleton_verified`,
`no_matching_receipt`, `independent_review`, all true. Supply either
`marker_before_sha256` and `marker_after_sha256` if both were observed, or
the independently reviewed existing marker's `marker_sha256` and
`marker_mtime_ns`. The proof also requires the preserved
`previous_sender_sha256` and `previous_approval_digest`; Wand recomputes the
previous approval digest from the exact supplied payload, caption, filename,
store and route to reject any logical change. Both embedded marker timestamp and filesystem mtime must
predate the old reservation; missing, replaced, untrusted or ambiguous
evidence blocks recovery. These corroborating checks do not replace the local
operator's review and do not validate arbitrary claims made by code running
as that same user. No source or message contents belong in the manifest.

Wand appends one separate private recovery intent with hashes linking the
original reservation, proof and fresh consent. It never clears or rewrites
any original record, and never tries a third time, including after a
pre-upload failure of the single recovery.


### Source-only signed MCP group text

The shipped MCP remains read-only by default. An independently reviewed
guarded receiver candidate can expose `send_group_text` and the separate
`group_text_status` only under explicit signed-owner policy. See the
[opt-in, identity review, signer and receipt contract](../tools/wacli-group-text/README.md).
This is not enabled by a tool-call confirmation, installation alone, or
publisher/launcher changes made without owner authorization.
