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

This is not a plugin tool, and sending is disabled unless the operator sets
`WAND_ENABLE_PRIVATE_CSV_SEND=1`. Use only after explicit approval of the
exact private DM, document and caption, with the authorized singleton handoff.
It does not stop, start, relink or reconfigure the receiver. It refuses the
inherited read-only policy, unknown wacli environment selectors, store override
mismatches, active pause/halt, a receiver send socket, and a locked or
unverified store. It retains existing media-root and storage policies. Keep
competing processes stopped for the entire handoff: v0.20.0 can delegate a
send through its socket if the receiver starts during a lock race.

```sh
python3 -I -B wand_send_csv.py plan --config /private/config.json --to APPROVED_DM_JID \
  --file /private/tasks.csv --filename tasks.csv --caption-file /private/caption.txt
```

Use private owner-only files. After independently authorizing the exact
recipient, CSV and caption, the local operator manually creates a separate
owner-only (`0600`) approval JSON outside the checkout. Wand does not create
it. It has exactly these keys (synthetic example; replace the digest with the
plan's `approval` value, and use a Unix epoch integer up to 20 minutes ahead):

```json
{"version":1,"to":"15550001001@s.whatsapp.net","store":"/private/example-store","digest":"PLAN_DIGEST","expires_at":0}
```

Use the canonical store path. Re-run with `send` in place of `plan`, the
same arguments, `--approval-file /private/approval.json` and the explicit
opt-in. The digest binds the exact payload, recipient, display name, caption
bytes and store directory identity. It is a consistency check, not consent.
This trusts the local operator and is not a boundary against arbitrary code
running as the same macOS user. The CSV must parse as bounded rectangular
UTF-8; formula-leading fields are refused. Prefix deliberately literal
spreadsheet-sensitive text with an apostrophe before approval.

A durable local intent prevents a second submission with the same digest,
including after an ambiguous result. Do not delete or reset the intent to
retry. Wand invokes wacli once; its internal protocol retry behavior is
separate. Verify any accepted message in the approved DM before claiming
delivery. A response with `local_history_warning: true` means wacli accepted
the send but could not record it locally; it does not authorize retry.
Unexpected receipts or transport errors are reported without raw stdout or
stderr.
