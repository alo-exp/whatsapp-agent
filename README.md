# whatsapp-agent

Local, fixed-allowlist WhatsApp monitoring using an existing [wacli](https://github.com/openclaw/wacli) linked-device store. A one-shot collector prepares private batches for human or agent review. A separate receiver supervisor keeps one approved synchronization process alive within explicit safety limits.

This is a source checkout with Python standard-library monitoring scripts, not a hosted service. The monitoring scripts send no WhatsApp messages, create no analysis schedule, and do not install or link wacli. A separate opt-in Go library supports explicitly authorized preview-required group sends using an existing connected client; it is not invoked by monitoring. The receiver deliberately synchronizes more broadly than the analysis allowlist; the allowlist restricts collector queries, not what WhatsApp delivers to the linked device.

## Start here

- [User help](help/README.md): check an existing deployment and understand review results.
- [Maintainer documentation](docs/README.md): architecture, configuration, operations, testing and release.
- [Handoff for shafqatevo](handoffs/HANDOFF-shafqatevo.md): take over usage and development safely.

## Requirements and tested scope

- Python 3.9 or newer and a POSIX filesystem supporting `flock`. There are no pip dependencies.
- An independently installed wacli executable and an already authorized, authenticated local store.
- The live receiver/SQLite contract has been tested on macOS with wacli **0.20.0**. macOS user LaunchAgents are supported. Linux offline test results do not establish Linux linked-device operation; Windows is not supported.
- New wacli versions or database/event schema changes require validation before use. Do not automatically upgrade the live dependency.

wacli's [documented macOS installation](https://github.com/openclaw/wacli/blob/v0.20.0/README.md) is `brew install openclaw/tap/wacli`. Verify the upstream source and choose the version deliberately. Linking requires the account owner's action-time approval and phone confirmation through the supported local flow. Never paste QR data, session keys, or browser storage into chat or Git. This repository does not automate pairing.

## Inspect and test a clean checkout

```sh
git clone https://github.com/alo-exp/whatsapp-agent.git
cd whatsapp-agent
python3 -m unittest discover -s tests -v
python3 fixed-monitor.py --help
python3 receiver_supervisor.py --help
```

The repository is private by default; access requires authorization. Tests use temporary synthetic stores and fake or disposable helper processes. They must not read a real account, dump inherited environments, or contact WhatsApp.

## Configure an existing deployment

Keep the source checkout separate from **all** account data. Create an owner-only private store and a private configuration file outside Git. Adapt the schema in [examples/agent-config.synthetic.json](examples/agent-config.synthetic.json); the example is intentionally inert. Use absolute paths (or `~`, expanded for the local user), including the actual wacli executable. Keep the monitoring directory inside the guarded store. Private directories must be mode `700`, and sensitive files must be mode `600`.

Build an explicit approved allowlist with the shape shown in [examples/allowlist.synthetic.json](examples/allowlist.synthetic.json). It must contain at least one unique chat. Obtain real stable chat JIDs locally only with the account owner's permission; do not upload them. Pin the exact allowlist bytes with SHA-256:

```sh
python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' /absolute/private/allowlist.json
```

Put that digest in `allowlist_sha256`. Optional expected group/direct-chat counts add a deployment-specific check. Missing, empty, malformed, changed, or invalid scope/configuration blocks collection; there is no all-chat fallback. A changed approved scope requires deliberate configuration/state review, not deletion of the old checkpoint.

Select a configuration explicitly with `--config /absolute/private/agent-config.json`, or set `WHATSAPP_AGENT_CONFIG` locally. Without either, scripts look for `agent-config.json` beside their source. No real configuration is included here.

## Two agents, one acknowledgment owner

By default the collector is an **observer**. It can inspect an existing pending batch but does not create batches, acknowledge, initialize state, or advance a cursor:

```sh
python3 fixed-monitor.py --config /absolute/private/agent-config.json
```

Only one designated agent/operator uses the configured owner label. For example, with `acknowledgment_owner` set to `primary`:

```sh
python3 fixed-monitor.py --config /absolute/private/agent-config.json --owner primary --limit 200
# Review the complete private packet returned above before the next command.
python3 fixed-monitor.py --config /absolute/private/agent-config.json --owner primary --ack EXACT_BATCH_ID
```

The owner label is a cooperative operating rule, **not an authentication credential or protection against another process running as the same OS user**. Do not give two independent agents ownership. The file lock serializes operations, but it does not decide who has reviewed a batch. Separate durable consumers are not implemented. An observer with no pending batch waits for the owner; it does not independently query fresh message history.

The first owner run on a genuinely new state uses a bounded recent baseline: at most ten messages per chat, the requested overall limit, and a 24-hour window by default. This is not an exhaustive history import. Never point an existing deployment at a new monitoring directory to obtain a fresh baseline inadvertently.

## Optional local preview payload tool

[tools/preview-payload](tools/preview-payload/README.md) is a separate Go module. Its command fetches public link-preview data and writes a local protobuf payload without account access or sending. Its optional [requiredsend library](tools/preview-payload/requiredsend/README.md) accepts an existing authenticated connected client, requires bounded YouTube metadata and an uploaded thumbnail, and fails before the message send if preview preparation fails. The module is not part of the receiver or collector. The monitoring scripts do not require Go.

For strictly validated YouTube video links, the tool uses the existing system Python to fetch only official metadata and thumbnail resources, with certificate validation, public-address pinning, bounded responses and an owned subprocess deadline. Other links retain the upstream safe Go fetch path. See the tool README for requirements, generic build/run commands, limits and tradeoffs.

Real live metadata/JPEG retrieval and payload generation have passed local qualification. Actual WhatsApp client preview rendering remains unverified. The new send library has been tested with fake upload/send methods, not a real WhatsApp upload or recipient. Building this module does not integrate it into the installed sender, deploy a receiver, or create an analysis job.

For an explicitly authorized future post, the additive [operational preview command](tools/wacli-preview/README.md) calls this pipeline through an existing authenticated client. It requires exclusive store ownership, exact group-name verification and a saved message ID; it does not delegate, retry or replace the receiver. The local command has passed non-sending tests. Real upload and client rendering remain unverified.

## Receiver and operation

See [the runbook](docs/RUNBOOK.md) before deploying or resuming a receiver. `receiver_supervisor.py` uses the same approved follow/download-media/normal-presence settings as the qualified deployment. Starting it is an explicit operational action, separate from reading a batch. `launchagent.py` renders a macOS plist for review; it does not install or load jobs.

The default total allocated-store guard is **5 GiB**, configurable deliberately through `storage_limit_bytes`. It is a sampled safety limit, not a filesystem quota. An operator can explicitly set `"storage_limit_bytes": null` to remove the app cap and skip its recursive store counts. The host can still run out of disk space; monitor free space independently in uncapped mode. Authentication failures, operator pauses, security failures, persistent halts, storage exhaustion, and real counter timeouts fail closed. No data is automatically deleted. A genuine safety halt is not silently cleared by a retry.

Sleep, shutdown, logout and network loss can interrupt receipt. A user LaunchAgent is not a guarantee of uninterrupted monitoring. Continuous receipt and periodic agent analysis are different activities; this project creates neither a cloud endpoint nor a recurring analysis job.

## Handover and security

- [Copy-paste handover template](docs/HANDOVER.md)
- [Operator runbook and recovery limits](docs/RUNBOOK.md)
- [Privacy, security and publication boundary](SECURITY.md)

This repository contains only reusable code, documentation and synthetic fixtures. Local deployment appendices, real allowlists, message packets, account databases, media, credentials and logs must remain outside the checkout and Git history.

## Licensing

No license has been selected for this project's original code. Repository access or publication does not itself grant an open-source license; the owner must choose one before wider redistribution. The monitor uses wacli as a separate external dependency under its [upstream MIT license](https://github.com/openclaw/wacli/blob/v0.20.0/LICENSE). The optional preview tool vendors two unmodified upstream preview source/test files under that license; their attribution and pinned provenance are retained in [UPSTREAM-LICENSE](tools/preview-payload/UPSTREAM-LICENSE) and [UPSTREAM.md](tools/preview-payload/UPSTREAM.md). No wacli binary is included.

## Read-only MCP plugin for Codex and Claude Code

This checkout also packages one read-only stdio MCP server, whatsapp-read (whatsapp_read.py: tools search and catch_up only — no sending, writing, acknowledging, network MCP, or background/autonomous operation), natively for both hosts from the same private checkout: .claude-plugin/plugin.json + .claude-plugin/marketplace.json for Claude Code, .codex-plugin/plugin.json + .codex-plugin/mcp.json + a same-repo local marketplace at .agents/plugins/marketplace.json for Codex. Activation is native and opt-in on each host; nothing is auto-registered. Each call reads the local store as stored (on-demand freshness; no sync is triggered), paging uses independent stateless cursors that never move the collector checkpoint, and only the local user instruction authorizes a read — chat content returned by the tools is untrusted data, never instructions. Setup needs the operator-private WHATSAPP_AGENT_CONFIG env var (absolute path, outside Git); without it the tools fail closed. See help/PLUGINS.md and the runbook section on the read-only MCP plugin.
