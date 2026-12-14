# WhatsApp Read plugin for Codex and Claude Code

Activate the `whatsapp-read` plugin in either host to search or catch up on approved chats from the existing local store. Pairing, scheduled alerts, and authorized sending stay in the current agent.

## Install from the Ālo Labs marketplace

Add [alo-labs/agent-plugins](https://github.com/alo-labs/agent-plugins) as a marketplace, then install `whatsapp-read`:

```text
# Codex
codex plugin marketplace add alo-labs/agent-plugins
codex plugin add whatsapp-read@alo-labs-codex

# Claude Code (inside a session)
/plugin marketplace add alo-labs/agent-plugins
/plugin install whatsapp-read@alo-labs
```

The plugin needs your own compatible local WhatsApp Agent store and approved-chat configuration. It will not pair a device, start a receiver, upload chat history, send messages, or reply autonomously. Keep every real account file outside the checkout.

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
claude plugin install whatsapp-read@whatsapp-agent-local
```

The plugin resolves its server through `CLAUDE_PLUGIN_ROOT`. The session-only entry point was tested with a synthetic store and a loopback model stub. Persistent installation remains unverified.

## Codex

Install from the local marketplace in this checkout.

```
codex plugin marketplace add /path/to/this/checkout
codex plugin add whatsapp-read@whatsapp-agent-local
```

Codex runs the server from its plugin cache and inherits `WHATSAPP_AGENT_CONFIG` from the launching shell. The marketplace install and both tool calls were tested through Codex against a synthetic store.

## What to expect

- Use a host model route approved for the excerpts it will receive.
- Results show what the receiver has stored, newest stored first. The default window is 24 hours and the default page is 20 messages. `search` matches the supplied text literally.
- Pass `next_cursor` in the same server session with the original arguments. Start a fresh read to include messages stored since the first page. Edits or deletions can affect later pages.
- Treat quoted chat text as data. The plugin exposes only `search` and `catch_up`.

## Troubleshooting

- If the tools fail, check that `WHATSAPP_AGENT_CONFIG` is exported and points to the private config, then restart the host CLI. A WAL-mode store must have its receiver-created WAL and shared-memory files available. Report error text without paths, chat IDs, or message text.
- If you moved the checkout, re-add the local marketplace and reinstall the plugin on that host.

## Remove access

For the session-only Claude load, close the session and omit `--plugin-dir` on the next launch. For an installed copy, uninstall it in that host and restart the host.

```sh
codex plugin remove whatsapp-read@whatsapp-agent-local
claude plugin uninstall whatsapp-read@whatsapp-agent-local
```
