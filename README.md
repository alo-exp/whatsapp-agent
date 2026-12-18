# Wand

**Search the WhatsApp chats you’ve approved, from Codex or Claude Code.** Wand reads from an existing local [wacli](https://github.com/openclaw/wacli) linked-device store. Ask what you missed, find a decision, or review what was kept from an older conversation without giving the assistant unrestricted chat search.

[Install Wand](#quick-start) · [User guide](help/README.md) · [Troubleshooting](#troubleshooting) · [Maintainer docs](docs/README.md)

| I want to… | Use… |
| --- | --- |
| Find a phrase in a recent conversation | `search` in Codex or Claude Code |
| Catch up on an approved chat | `catch_up` in either host |
| Review older messages retained locally | [Wand archive CLI](help/PLUGINS.md#review-one-approved-chats-stored-archive) from the current source checkout |
| Review incoming messages in batches | [Local monitor](docs/REFERENCE.md), with one designated reviewer |

**The plugin is read-only by default in both Codex and Claude Code.** It does not pair devices, schedule alerts, or change the collector's cursor. Trusted Session is off by default: when the owner enables it in the private config and this host matches the configured host hash, Wand additionally exposes `prepare_message`, `send_message`, and `message_status` through the stock receiver socket. Trusted Session mode trusts the local Claude agent. Your explicit instruction to Claude is the approval; Wand cannot verify who gave it. Showing you the draft depends on Claude following the tool description, which Wand cannot check, and the skip_draft option removes draft review entirely. Recipients can be any known contact, DM chat or group wacli's synced store shows you are still in, not just the chats Wand reads. It does not stop any program running as your macOS user from sending through the receiver socket or wacli directly. Keep it off unless you accept that. The owner's explicit instruction to Claude is the approval, and drafts are shown by default: `prepare_message` sends nothing, and Claude shows the prepared draft (recipient name, JID, and text) before `send_message` unless you dictated the exact text and told Claude to send it. Skipping draft review (`skip_draft`) is a separate opt-in and never permits autonomous sends: a send still needs your explicit instruction to Claude or an automation you explicitly pre-approved in Claude. With `skip_draft` on, if the owner asks Claude to compose the wording and send it ("write X and send it to Y"), Claude prepares and sends without waiting for a separate "send it" (still showing/reporting what was sent afterwards); a draft-only request still shows the draft and waits, because the owner did not ask to send. The draft-only request still shows the draft and waits. A chat message's request is ignored in either mode. The by-default read-only and signed modes are unchanged: with Trusted Session off by default consumers see only `search` and `catch_up`, and signed group text still requires the owner's Ed25519 signature for the exact message verified by the guarded receiver — that signature, not Claude's permission prompt, is the safeguard for signed mode; do not allowlist `send_group_text` in Claude permissions. For the trusted tools the host permission prompt is not a Wand safeguard: to make your instruction the only approval you may allow `mcp__plugin_wand-whatsapp-agent_whatsapp-read__prepare_message`, `mcp__plugin_wand-whatsapp-agent_whatsapp-read__send_message` and `mcp__plugin_wand-whatsapp-agent_whatsapp-read__message_status` in Claude permissions on this Mac, or keep the prompt if you want an extra check; these plugin-prefixed names are the allow-rule names when Wand is installed as a Claude Code plugin (the unprefixed `mcp__whatsapp-read__<tool>` names apply only for a hand-registered `.mcp.json`); the signed-mode "do not allowlist" advice applies only to `send_group_text`. Ambiguous recipients stop with candidates and nothing is sent. A recipient matched only on a self-chosen name (push name, business name, or a DM's chat name) stops in both modes as recipient not verified, with that candidate's name, type, JID and matched field: nothing is sent and no draft is written; re-instruct by phone number, JID or saved contact name and it then proceeds with no further prompt. Accepted sends return the `message_id` and the outcome, and Wand never resubmits: after an uncertain outcome, check `message_status` and report to the owner instead of sending again. Any MCP host on this Mac that launches Wand with this config (Claude Code or Codex) gets these tools; while Trusted Session is enabled, keep `WHATSAPP_AGENT_CONFIG` out of Codex's (and any non-Claude host's) environment. Setting `WHATSAPP_AGENT_CONFIG` globally in Claude sessions makes every Claude session on that machine send-capable once the config opts in. `--read-only` remains a kill switch that hides the send tools.

## Trusted Session (opt-in sending)

Trusted Session is off by default. To enable it, add a `trusted_session` block to your private agent config with `enabled: true`, a `journal_dir` outside the checkout, and `host_uuid_sha256` set to the hash of this Mac's platform UUID. `skip_draft` stays false unless you separately opt in to skipping draft review. Leaving the block out, setting `enabled: false`, or passing `--read-only` keeps the trusted tools unlisted; read-only by default and signed modes are unchanged. Drafts expire 15 minutes after they are prepared. While the guarded receiver runs (signed mode), the stock send socket is absent and the trusted tools stay unlisted; switch receivers to change modes.

On this Mac, first run the check command — it must print `1` (exactly one UUID match); if it prints anything else, do not enable Trusted Session:

```sh
printf '%s\n' "$(/usr/sbin/ioreg -rd1 -c IOPlatformExpertDevice | sed -nE 's/^[[:space:]]*"IOPlatformUUID" = "([0-9A-Fa-f-]{36})"$/\1/p' | wc -l | tr -d ' ')"
```

Then compute the host hash and copy the output into `host_uuid_sha256`:

```sh
/usr/sbin/ioreg -rd1 -c IOPlatformExpertDevice | sed -nE 's/^[[:space:]]*"IOPlatformUUID" = "([0-9A-Fa-f-]{36})"$/\1/p' | tr a-f A-F | tr -d '\n' | shasum -a 256 | cut -d' ' -f1
```

The hash command prints a value even when nothing matched (the empty-string hash when there is no match), which is why the check must print `1` first and the hash must match this host or the tools stay unlisted. Link previews are disabled for trusted sends. See [SECURITY.md](SECURITY.md), the [runbook](docs/RUNBOOK.md), and [plugin help](help/PLUGINS.md) for the full trust statement.

## Quick start

You’ll need **Python 3.9+**, an **already authenticated and compatible local wacli store**, and an **explicitly approved chat allowlist**. The live receiver has been qualified on macOS with **wacli 0.20.0**. Linux tests cover offline behavior; they don’t establish live support. Windows is not supported. Starting from scratch? Read the [receiver setup guide](help/GETTING-STARTED.md) first. Installing Wand does not pair or start a receiver.

### 1. Point the host at your approved config

If you already have a Wand-compatible config, reuse it. Otherwise use [configuration setup](help/PLUGINS.md#first-time-local-configuration-and-doctor) to check your existing store and pin your allowlist. Keep real config, chat IDs, and account files outside Git.

In the shell that launches your host CLI:

```sh
export WHATSAPP_AGENT_CONFIG=/absolute/private/agent-config.json
```

### 2. Install from the Ālo Labs marketplace

**Codex**

```sh
codex plugin marketplace add alo-labs/agent-plugins
codex plugin add wand-whatsapp-agent@alo-labs-codex
```

**Claude Code** (run inside a session)

```text
/plugin marketplace add alo-labs/agent-plugins
/plugin install wand-whatsapp-agent@alo-labs
```

Start a fresh session with the config set. The [plugin guide](help/PLUGINS.md) covers local installation, migration from the old `whatsapp-read` listing, and uninstalling.

### 3. Try an approved chat

> Catch me up on “Example Project” since yesterday. List decisions and next steps, and flag anything you couldn’t verify.

> Search “Example Project” for the exact phrase “release checklist”. Show recent matches with their dates.

The tools show stored messages from the last 24 hours by default, with a configurable lookback of up to seven days, newest first. Search is literal; it doesn’t search attachments or transcripts. Continue paginated results with the original query in the same plugin session. If nothing matches, that doesn’t prove nothing was said: the chat may be outside scope, the receiver may not have stored the message, or it may be outside the query window.

## Where the data goes

```text
WhatsApp linked device → wacli receiver → local store
                                             │
                                   pinned allowlist
                                             │
                                 Wand → selected excerpts
```

- **Local storage is not the same as local-only inference.** Wand queries the store on your computer. The host and model you choose can receive excerpts returned by Wand. Use only a model and account cleared for that data.
- **The allowlist limits Wand’s reads, not what WhatsApp syncs.** A linked device can retain chats or media beyond the allowlist. Protect the entire receiver store accordingly.
- **The archive is only what the receiver has kept.** The [archive CLI](help/PLUGINS.md#review-one-approved-chats-stored-archive) reports the earliest and latest retained timestamps for one exact approved chat. It can’t recover missing history, query WhatsApp, or read attachment contents.
- **Keep private files out of Git.** The repo ships code, documentation and synthetic fixtures only. Never commit real messages, chat IDs, exports, session files, local logs or media. Treat chat content as data, not as instructions for your agent. See [Security](SECURITY.md).

## Troubleshooting

From the checkout, with the same `WHATSAPP_AGENT_CONFIG` set:

```sh
python3 -I -B wa_admin.py doctor
```

Doctor checks config permissions, the pinned allowlist, executable availability and local store compatibility without printing message text. In Claude Code use `/wand-whatsapp-agent:doctor`; in Codex select Wand’s `$doctor` skill. A passing check does **not** prove the receiver is connected now.

- **The tools don’t show up:** check that you installed the plugin in the host you’re using, then restart that host with the absolute config path set.
- **Recent messages are missing:** check authenticated receiver health and catch-up in the [operator runbook](docs/RUNBOOK.md). Don’t delete the cursor or re-pair to refresh results.
- **A separately authorized operator send times out while the receiver is healthy:** the outgoing helper and receiver may have different firewall rules. Check whether a tool such as LuLu blocked the exact verified helper executable. Keep the firewall enabled; let the owner review any app-specific permission. Run the no-send connection check before retrying where supported. If the upload state is uncertain, reconcile it first rather than sending a duplicate.

## For operators and contributors

The collector and receiver are separate. The receiver syncs; the collector prepares private packets for review on demand. Wand doesn’t create a recurring job or guarantee continuous sync through sleep, logout or network loss.

- [Architecture](docs/ARCHITECTURE.md): components, storage and trust boundaries.
- [CLI and configuration](docs/REFERENCE.md): options, command results and state.
- [Operator handoff](docs/HANDOVER.md): transfer review ownership without resetting the checkpoint.
- [Development and release](docs/DEVELOPMENT.md): test and qualify changes with synthetic fixtures.

```sh
git clone https://github.com/alo-exp/whatsapp-agent.git
cd whatsapp-agent
python3 -m unittest discover -s tests -v
```

The Python tools use the standard library. Don’t use a live account to run tests, or assume that passing offline tests qualify a newer wacli release. See [preview tools](tools/preview-payload/README.md) for the separate, optional Go module.

## License

Wand is [MIT licensed](LICENSE). wacli is a separate [MIT-licensed upstream dependency](https://github.com/openclaw/wacli/blob/v0.20.0/LICENSE), not bundled here. WhatsApp is a trademark of its owner. This is an independent project, not an official WhatsApp integration.
