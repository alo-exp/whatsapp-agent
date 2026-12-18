# Wand

**Search the WhatsApp chats you’ve approved, from Codex or Claude Code.** Wand reads from an existing local [wacli](https://github.com/openclaw/wacli) linked-device store. Ask what you missed, find a decision, or review what was kept from an older conversation without giving the assistant unrestricted chat search.

[Install Wand](#quick-start) · [User guide](help/README.md) · [Troubleshooting](#troubleshooting) · [Maintainer docs](docs/README.md)

| I want to… | Use… |
| --- | --- |
| Find a phrase in a recent conversation | `search` in Codex or Claude Code |
| Catch up on an approved chat | `catch_up` in either host |
| Review older messages retained locally | [Wand archive CLI](help/PLUGINS.md#review-one-approved-chats-stored-archive) from the current source checkout |
| Review incoming messages in batches | [Local monitor](docs/REFERENCE.md), with one designated reviewer |

**The default plugin is read-only in both Codex and Claude Code.** It does not pair devices, send or reply to messages, schedule alerts, or change the collector’s cursor. This source also has an [experimental group-text option](tools/wacli-group-text/README.md) that **both hosts can opt in to via the owner's config** (`guarded_csv_receiver.text_approval_inbox` plus the `group_text` policy). It is off by default, requires the dedicated guarded receiver, and every send still needs the owner's Ed25519 signature for the exact message, verified by the receiver — that signature, not Claude's permission prompt, is the safeguard; do not allowlist `send_group_text` in Claude permissions. Setting `WHATSAPP_AGENT_CONFIG` globally makes every Claude session on that machine send-capable once the config opts in. `--read-only` remains a kill switch that hides the send tools. It has been tested only with synthetic fixtures and cannot reply autonomously.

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
