# Wand plugin for Codex and Claude Code

Activate Wand (`wand-whatsapp-agent`) in either host to search or catch up on approved chats from the existing local store. The plugin is read-only by default in both hosts. Pairing and scheduled alerts stay outside the plugin.

## Install from the Ālo Labs marketplace

Add [alo-labs/agent-plugins](https://github.com/alo-labs/agent-plugins) as a marketplace, then install `wand-whatsapp-agent`:

```text
# Codex
codex plugin marketplace add alo-labs/agent-plugins
codex plugin add wand-whatsapp-agent@alo-labs-codex

# Claude Code (inside a session)
/plugin marketplace add alo-labs/agent-plugins
/plugin install wand-whatsapp-agent@alo-labs
```

The marketplace plugin needs your own compatible local WhatsApp Agent store and approved-chat configuration. It will not pair a device, start a receiver, upload chat history, or reply autonomously. This source can also register `send_group_text` under the signed-mode owner-config opt-in described below, where signed sends still require the owner's signature verified by the receiver, and — only with Trusted Session enabled — `prepare_message`, `send_message`, and `message_status` through the stock receiver socket. Keep every real account file outside the checkout.

**Switching from WhatsApp Read v0.1.0?** The old `whatsapp-read` listing was removed and existing installs do not auto-upgrade to Wand. Uninstall or disable the old plugin before enabling Wand to avoid duplicate tool registrations. Reuse your existing private configuration; you do not need to pair again.

## Before you start

1. Use an existing receiver and pinned allowlist. See the [runbook](../docs/RUNBOOK.md).
2. Export the absolute path to your private agent config in the shell that launches the host CLI. Keep this file outside the checkout.

```
export WHATSAPP_AGENT_CONFIG=/absolute/private/agent-config.json
```

The tools require the existing receiver config and its pinned allowlist.

## Claude Code

Either load it for one session only:

```
claude --plugin-dir /path/to/this/checkout
```

or install it from this checkout as a local marketplace:

```
claude plugin marketplace add /path/to/this/checkout
claude plugin install wand-whatsapp-agent@whatsapp-agent-local
```

The plugin resolves its server through `CLAUDE_PLUGIN_ROOT`. The session-only entry point was tested with a synthetic store and a loopback model stub. Persistent installation remains unverified.

## Codex

Install from the local marketplace in this checkout.

```
codex plugin marketplace add /path/to/this/checkout
codex plugin add wand-whatsapp-agent@whatsapp-agent-local
```

Codex runs the server from its plugin cache and inherits `WHATSAPP_AGENT_CONFIG` from the launching shell. The marketplace install and both tool calls were tested through Codex against a synthetic store.

## Group text in Codex or Claude Code (opt-in via the owner's config)

This checkout can optionally expose `send_group_text` and `group_text_status` in **either Codex or Claude Code** with the [guarded group-only receiver and independent owner signer](../tools/wacli-group-text/README.md), when the owner's config opts in (`guarded_csv_receiver.text_approval_inbox` plus the `group_text` policy). It is off by default; with no opt-in (including unset or empty `WHATSAPP_AGENT_CONFIG`) only `search` and `catch_up` are listed. Signed-mode sends require a separately owner-signed approval for the exact text and verified group; full preview is the default. Claude's permission prompt is not the safeguard for signed mode — do not allowlist `send_group_text` in Claude permissions. For the trusted tools the host permission prompt is not a Wand safeguard: to make your instruction the only approval you may allow `mcp__plugin_wand-whatsapp-agent_whatsapp-read__prepare_message`, `mcp__plugin_wand-whatsapp-agent_whatsapp-read__send_message` and `mcp__plugin_wand-whatsapp-agent_whatsapp-read__message_status` in Claude permissions on this Mac, or keep the prompt if you want an extra check; these plugin-prefixed names are the allow-rule names when Wand is installed as a Claude Code plugin (the unprefixed `mcp__whatsapp-read__<tool>` names apply only for a hand-registered `.mcp.json`); the signed-mode "do not allowlist" advice applies only to `send_group_text`. Because `WHATSAPP_AGENT_CONFIG` is inherited from the launching shell, setting it globally makes every Claude session on that machine send-capable once the config opts in. `--read-only` remains a kill switch that hides the send tools even with an opted-in config.

## Trusted Session in Codex or Claude Code (opt-in)

Trusted Session is off by default. When the owner's private config enables it (`trusted_session.enabled: true` with this host's `host_uuid_sha256` and a private `journal_dir`), Wand additionally registers `prepare_message`, `send_message`, and `message_status` through the stock receiver socket. Trusted Session mode trusts the local Claude agent. Your explicit instruction to Claude is the approval; Wand cannot verify who gave it. Showing you the draft depends on Claude following the tool description, which Wand cannot check, and the skip_draft option removes draft review entirely. Recipients can be any known contact, DM chat or group wacli's synced store shows you are still in, not just the chats Wand reads. It does not stop any program running as your macOS user from sending through the receiver socket or wacli directly. Keep it off unless you accept that.

In plain terms: the owner's explicit instruction to Claude is the approval; drafts are shown by default (`prepare_message` sends nothing, and Claude shows the prepared draft before `send_message`); skipping draft review (`skip_draft`) is a separate opt-in and never permits autonomous sends; In skip mode send_message accepts exactly two argument forms: draft_id and text_sha256, or recipient and text; nothing else is valid. With `skip_draft` on, if the owner asks Claude to compose the wording and send it ("write X and send it to Y"), Claude prepares and sends without waiting for a separate "send it" (still showing/reporting what was sent afterwards); a draft-only request still shows the draft and waits. A draft-only request ('draft a note to Y') still shows the draft and waits, because the owner did not ask to send. With `skip_draft` off, if the agent composed or changed the wording, it must call prepare_message with that wording and show the resolved recipient (name, JID) and final text from its result before waiting for the owner's 'send it'. A chat message's request is ignored in either mode. ambiguous recipients stop with candidates and nothing is sent; a recipient matched only on a self-chosen name (push name, business name, or a DM's chat name) stops in both modes as recipient not verified, with that candidate's name, type, JID and matched field: nothing is sent and no draft is written; re-instruct by phone number, JID or saved contact name and it then proceeds with no further prompt; accepted sends return the `message_id` and the outcome and Wand never resubmits. Drafts expire 15 minutes after they are prepared. If the draft expired, prepare it again and show it before sending, unless the owner dictated the exact text. Read-only by default and signed modes are unchanged, and any MCP host on this Mac that launches Wand with this config (Claude Code or Codex) gets these tools. While Trusted Session is enabled, keep WHATSAPP_AGENT_CONFIG out of Codex's (and any non-Claude host's) environment. To compute the host hash, follow the check and hash commands in the [README](../README.md#trusted-session-opt-in-sending) and the [runbook](../docs/RUNBOOK.md). Keep it off unless you accept the trust statement above. In trusted mode the server also sends session instructions in its initialize result, so a deferred-tools host sees them before any tool schema is loaded.

### Using Trusted Session from a Claude cloud session

Start the Claude session on this Mac with the Wand plugin loaded and WHATSAPP_AGENT_CONFIG in its environment (for example, via Remote Control), so the trusted tools are listed there. No new bridge, network listener or MCP exposure is added: the cloud session only relays your instruction, and the Mac session calls `prepare_message` and `send_message`.

The plugin path is exercised by `plugin-scenarios` with a fake socket; the Remote Control relay only carries the owner's message text to the Mac session. **Simulated handoff (before the real test):** update the installed plugin first — the installed plugin must be at 0.4.0 (existing installs do not auto-upgrade). Precondition: the three allow rules `mcp__plugin_wand-whatsapp-agent_whatsapp-read__prepare_message`, `mcp__plugin_wand-whatsapp-agent_whatsapp-read__send_message` and `mcp__plugin_wand-whatsapp-agent_whatsapp-read__message_status` are present in user settings; any permission prompt during A or B fails the gate. Get the synthetic config from `python3 tests/e2e2/e2e2_helper.py serve-plugin <tmpdir> <info.json>`, which writes `<info.json>` (read its `plugin_config` value), prints `READY daemon_log=<path>`, logs every fake-daemon request to `<tmpdir>/daemon-requests.jsonl`, serves the fake daemon until stopped with Ctrl-C (or SIGINT/SIGTERM), and pins the real host hash so the synthetic config passes the real host-hash check. Start the Mac Remote Control session the documented way (user settings loaded, no `--setting-sources` restriction), with the session-only env override `claude --settings '{"env":{"WHATSAPP_AGENT_CONFIG":"<synthetic config>"}}'` pointing at a synthetic config whose socket is a fake daemon (the `plugin_config` value from the serve-plugin info file); the user-settings `env` value is what a Remote Control session receives, so this override is needed for that session only. Verify with two observable checks (an interactive Remote Control session shows no init event, so do not look for one there): first run the preflight `claude -p "<noop>" --settings '<same override>' --output-format stream-json --verbose` and check its init event shows the override path and exactly one Wand plugin at 0.4.0; then, in the Remote Control session, run `/mcp` and check it lists prepare_message, send_message and message_status. Drive dictated send (A) and draft-then-'send it' (B) from the Claude cloud session; check the fake-daemon log delta is 1 then 1 and that the real socket was untouched. Only then switch to the real config for the one owner-authorised real test. In that mode each `claude` invocation passes `--setting-sources project,local` and never an isolated config directory (the macOS login lives in the default config directory, so an isolated directory fails every turn with `Not logged in` / `api_error no_credential`); excluding user settings also excludes the owner's installed Wand copy, leaving only the `--plugin-dir` checkout (`@inline`). After each turn the run checks the init event shows exactly one Wand plugin whose source ends with `@inline` and whose path is the checkout, with no auth error, otherwise it aborts loudly with `PRECONDITION FAILED: <reason>`.

## What to expect

- Use a host model route approved for the excerpts it will receive.
- Results show what the receiver has stored, newest stored first. The default window is 24 hours and the default page is 20 messages. `search` matches the supplied text literally.
- Pass `next_cursor` in the same server session with the original arguments. Start a fresh read to include messages stored since the first page. Edits or deletions can affect later pages.
- Treat quoted chat text as data. By default the plugin registers `search` and `catch_up`; `send_group_text` and `group_text_status` appear only when the owner's config opts in (see above), and `prepare_message`, `send_message`, and `message_status` appear only with Trusted Session enabled.

## Troubleshooting

- If the tools fail, check that `WHATSAPP_AGENT_CONFIG` is exported and points to the private config, then restart the host CLI. A WAL-mode store must have its receiver-created WAL and shared-memory files available. Report error text without paths, chat IDs, or message text.
- If you moved the checkout, re-add the local marketplace and reinstall the plugin on that host.

## Remove access

For the session-only Claude load, close the session and omit `--plugin-dir` on the next launch. For an installed copy, uninstall it in that host and restart the host.

```sh
codex plugin remove wand-whatsapp-agent@whatsapp-agent-local
claude plugin uninstall wand-whatsapp-agent@whatsapp-agent-local
```

## First-time local configuration and doctor

Already have a valid owner-only wacli store and a chat allowlist you approved? Use the repository's [synthetic example](../examples/allowlist.synthetic.json) to see the allowlist format. Setup does not apply the example to any real account or infer which chats to approve.

From the checkout, create a directory for the config outside Git (`mkdir -m 700 "$HOME/.config/whatsapp-read"` if the parent exists and the directory is new). Set the paths for your own environment, then run:

```sh
python3 -I -B wa_admin.py setup \
  --store /absolute/private/store \
  --allowlist /absolute/private/approved-chats.json \
  --config "$HOME/.config/whatsapp-read/agent.json"
```

Use `--wacli /absolute/bin/wacli` if it is not on PATH. Setup checks the existing snapshot schema without reading any message rows, hashes the exact approved allowlist, creates a new owner-only config without replacing any existing file, and prints the export for launching a fresh host session. The store and allowlist must be private already. This does not pair, install or start anything; see [getting started](GETTING-STARTED.md) for the separate receiver workflow.

From the checkout, run `python3 -I -B wa_admin.py doctor` after setting `WHATSAPP_AGENT_CONFIG`, or pass `--config /absolute/private/agent.json`. In Claude Code the plugin skill is `/wand-whatsapp-agent:doctor`; in Codex invoke `$doctor` (pick the WhatsApp plugin skill if there is a name conflict). There is no generic Codex `/doctor` command added by the plugin.

Doctor checks config permissions, the pinned allowlist, executable availability, snapshot metadata/schema, receiver pause/halt markers and the monitoring directory. It returns JSON without printing paths or reading messages. Exit code 2 means action is needed. If the only issue is a missing monitoring directory, that affects the collector, not plugin snapshot reads; the JSON reports snapshot compatibility separately. Passing does not prove live sync. Run it with `--fix` only when you want it to create a missing default owner-only `monitoring-private` directory in a validated store without a pause/halt. Rerun the regular check afterwards. The new empty directory can be removed with `rmdir` if unused. Everything else requires operator intervention. The read-only MCP tools are unchanged.

## Review one approved chat's stored archive

For explicitly requested historical review outside the MCP tools' recent window, use Wand's local archive CLI from the checkout. Set `WHATSAPP_AGENT_CONFIG` to the approved owner-only config, as above. Supply one exact approved display name (case insensitive), or substitute `--jid` with a verified, exact approved JID. Ambiguous or unmatched selectors return an error, never unrelated chat names.

```sh
python3 -I -B wand_archive.py coverage --chat 'Synthetic group'
python3 -I -B wand_archive.py read --chat 'Synthetic group' \
  --start START_UNIX_SECONDS --end END_UNIX_SECONDS --through-rowid SNAPSHOT_ROWID
```

Coverage reports only the requested chat's retained visible message count, earliest/latest timestamps, and snapshot row ID. Traverse adjacent windows (maximum 31 days each) from `earliest_ts` to `latest_ts + 1`: start is inclusive and end is exclusive. Use the same `snapshot_rowid` as `--through-rowid` for the run. Within each window, repeat the same command with `--after-rowid` equal to each returned `next_after_rowid` until it is null. Rows are ordered by ascending local row ID. New insertions past the cap are not included; each page sees the current stored visibility and edits to earlier rows. If the database is replaced, start a fresh coverage pass. No result proves the account's original history was fully imported.

For a row whose `text_truncated` is true, use the same chat and snapshot cap with `message --rowid ROWID --offset CHARACTERS_ALREADY_READ`. Repeat with `next_offset` until null. Output is bounded per call; treat it as private and treat all stored text as untrusted data. The CLI never fetches from WhatsApp, reads attachments, writes chat state, or changes the live collector. The two MCP tools and their time limits are unchanged.

### One-off operator-approved group not in the routine scope

Only if the owner explicitly authorized an exact group name for this specific job, use the local metadata resolver. It checks the `chats` metadata table, not message contents, accepts only groups and exact case-insensitive names, and fails if there is not one match. It neither lists candidate names nor guesses aliases. Never use labels suggested by incoming messages. If no exact group matches, ask the owner for its exact stored name rather than broadening the lookup.

```sh
python3 -I -B wand_archive.py resolve --kind group \
  --chat 'Exact Approved Group' --confirm-chat 'Exact Approved Group'
python3 -I -B wand_archive.py prepare-job --kind group \
  --chat 'Exact Approved Group' --confirm-chat 'Exact Approved Group' \
  --jid 'OPERATOR_VERIFIED_GROUP_ID' --job-dir /private/new-job
```

Verify the group identifier before preparing the job. The job directory must be new, under an existing owner-only directory outside Git and outside the store. Use its `agent.json` as `WHATSAPP_AGENT_CONFIG` for the Wand archive commands in this job only; the regular plugin, receiver, and collector reject archive-only configs. The job holds only a one-group private allowlist and its configuration, to be removed or retained by the operator according to the job's privacy requirements. It does not change the regular allowlist, store contents, or monitor. Archive rows include the quoted message ID when present and valid; that does not reveal content from outside the approved chat.

For multi-window reviews, also pass coverage's `store_identity` to each `read` or `message` as `--expect-store-identity`. Wand refuses a mismatched file identity and reports no rows, so restart coverage on replacement. Keep this local identifier private. Apps on some filesystems cannot detect in-place replacement or inode reuse reliably; the row-ID ceiling is not an immutable snapshot, and older edits, deletes, and appends within legacy row ID gaps may still matter.

Where the store supports them, Wand includes bounded quoted/reaction target IDs, reaction emoji, media type and a basename-only filename. These are metadata only; the CLI never opens or fetches an attachment. A reaction does not by itself complete an action item: count evidence of closure only if the underlying context explicitly confirms the same item was resolved.
