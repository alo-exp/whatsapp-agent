# Architecture

WhatsApp Agent is a local, scheduled-review building block. It separates receiving, reading, reviewing and acknowledging. There is no hosted service, HTTP API, built-in analysis scheduler, or autonomous sender.

```text
WhatsApp linked-device service
           |
           v
wacli sync --follow  <---  receiver_supervisor.py  <---  user LaunchAgent (macOS)
           |
           +---> session + SQLite + media (private store)
           +---> connection events
                         |
                         v
fixed-monitor.py <--- pinned allowlist + private config
     |    ^
     v    |
private batch + state <--- one acknowledgment owner after review
     |
     +---> observer can inspect pending; cannot advance state
```

## Components

| Component | Responsibility | Boundary |
| --- | --- | --- |
| [agent_config.py](../agent_config.py) | Load explicit paths, scope digest, owner and storage budget | No inferred account or chat selection. |
| [receiver_supervisor.py](../receiver_supervisor.py) | Validate local safety controls, supervise one wacli synchronization child, halt or retry within policy | wacli owns account protocol, session and persistence. |
| [launchagent.py](../launchagent.py) | Render service configuration on macOS | Rendering is not installation or startup. |
| [fixed-monitor.py](../fixed-monitor.py) | Prove receiver health, select approved rows, persist one pending packet and accept exact acknowledgment | Read-only SQLite access; local checkpoint writes only in the owner workflow. |
| [Preview tools](../tools/preview-payload/README.md) | Prepare payloads; optionally support preview-required sends from a connected client | Independent Go module, never called by the collector or receiver. |
| [wand_trusted_send.py](../wand_trusted_send.py) + [wand_trusted_resolve.py](../wand_trusted_resolve.py) | Opt-in Trusted Session drafts, sends and status through the stock receiver socket | Off by default; enabled only by the owner's config on the matching host, and hidden by `--read-only`. |

## Receive and read are separate

The receiver follows the linked account and downloads incoming media with the configured receiver command. It can receive chats outside the analysis allowlist. The collector pins the exact bytes of a nonempty list of chat IDs, validates the expected counts if configured, and places the JIDs in parameterized queries. It opens the database in read-only SQLite mode with a bounded snapshot and checks process and connection identity again before saving the result.

Health requires current-process connection and offline catch-up, not simply a running process or an old successful event. A narrowly constrained reverse ordering is accepted for the qualified wacli callback race; see the [health rules](RUNBOOK.md#receiver-health-and-safety-controls). That evidence does not prove that every upstream message was synchronized.

## State and delivery

- **New state:** sample the most recent in-scope messages within a bounded window, at most ten per chat. The baseline anchors at the snapshot's maximum rowid; it intentionally leaves older history unsampled.
- **Established state:** page eligible inserts by rowid, not by sent time. Late inserts can be classified as historical. Changes to existing rows do not replay; revoked/deleted rows are excluded at read time.
- **Pending:** atomically publish a packet, then atomically record the pending pointer and digest. The acknowledged cursor does not advance with a nonempty batch until acknowledgment. These are separate file operations, not a two-file transaction; an interrupted write can leave an unreferenced packet. Do not promote it or edit the cursor to recover it.
- **Replay/acknowledge:** return the same pending packet until the designated owner acknowledges its exact ID. This commits the next cursor and records chat/message keys already seen. On an empty result the owner can advance the cursor without acknowledgment. Packet files are not removed by acknowledgment.
- **External effects:** the review, notifications and acknowledgments are separate steps. A replay does not prove a notification failed; reconcile before retrying. There is no exactly-once delivery or independent cursor per observer.

The scope is pinned to the checkpoint. Changing allowlist bytes (even formatting) is a deliberate migration, not an ordinary config edit. Back up and preserve state, decide how to treat pending data and old/new scope, and do not reset state to conceal a mismatch.

## Trust and trade-offs

Filesystem permissions and a single trusted OS account are the boundary. A configured owner label coordinates cooperating agents; it does not authorize arbitrary processes running as that OS user. Chat text and attachments are untrusted inputs, never instructions. Message bodies and media stay outside source control; see [SECURITY.md](../SECURITY.md).

This design prioritizes preserving review state and refusing uncertain actions over constant availability. Sleep, upstream schema changes, ambiguous connection evidence, authentication or storage faults can block processing. State and retained packet files grow with usage; retention/compaction, multi-consumer delivery and exhaustive history reconciliation are not provided. The [runbook](RUNBOOK.md) describes recovery without erasing evidence.

## WhatsApp MCP plugin (Codex + Claude Code)

The repository packages one stdio MCP server, `whatsapp-read`, for both hosts. By default it registers `search` and `catch_up`. When the owner's config explicitly opts in (`guarded_csv_receiver.text_approval_inbox` plus the `group_text` policy), either host can additionally register `send_group_text` and `group_text_status` through the guarded receiver; signed-mode sends still require the owner's Ed25519 signature verified by the receiver, and that signature — not Claude's permission prompt — is the safeguard for signed mode, so do not allowlist `send_group_text` in Claude permissions. Trusted Session is off by default; when the owner's config enables it on this host, `prepare_message`, `send_message`, and `message_status` are additionally registered through the stock receiver socket (see the trust statement below). A globally set `WHATSAPP_AGENT_CONFIG` makes every Claude session on that machine send-capable once the config opts in; `--read-only` remains a kill switch that hides the send tools. Each read tool call requires valid local configuration, the pinned allowlist, and an available store.

```
Codex / Claude Code (host)
  |  stdio MCP, tools: search, catch_up
  |    plus, only on owner-config opt-in: send_group_text, group_text_status
  |    plus prepare_message, send_message, message_status only with Trusted Session enabled
whatsapp_read.py  (python3 -I -B <plugin-root>/whatsapp_read.py)
  |  WHATSAPP_AGENT_CONFIG -> operator-private absolute config (outside Git)
agent_config.py + pinned allowlist -> read-only SQLite over approved chats only
  |
local SQLite store used by the existing wacli receiver
```

- Each tool call opens a read-only SQLite transaction against the local store. The receiver controls freshness. A WAL-mode read uses the receiver-created WAL and shared-memory files and fails closed if they are unavailable or lack owner-only permissions.
- Continue in the same server session with the cursor from the preceding page. A continuation retains its original time cutoff and upper row bound. Collector checkpoints, pending packets, and acknowledgments belong to the existing `fixed-monitor.py` owner workflow.
- The operator pins the allowlist outside the model context. The server revalidates it on every read and applies the approved IDs before returning excerpts. The host receives stored message text as untrusted data. By default only the two read tools are registered; the group-text tools register only on the explicit owner-config opt-in above, and `prepare_message`, `send_message`, and `message_status` register only with Trusted Session enabled. Accepted trusted sends return the `message_id` and the outcome and Wand never resubmits. Drafts expire 15 minutes after they are prepared. If the draft expired, prepare it again and show it before sending, unless the owner dictated the exact text.

Trusted Session mode trusts the local Claude agent. Your explicit instruction to Claude is the approval; Wand cannot verify who gave it. Showing you the draft depends on Claude following the tool description, which Wand cannot check, and the skip_draft option removes draft review entirely. Recipients can be any known contact, DM chat or group wacli's synced store shows you are still in, not just the chats Wand reads. It does not stop any program running as your macOS user from sending through the receiver socket or wacli directly. Keep it off unless you accept that.

Trusted Session sends go through the existing stock receiver socket (`<store>/.send.sock`); no second linked session is created. Drafts are shown by default, `skip_draft` is a separate opt-in that never permits autonomous sends, With `skip_draft` on, if the owner asks Claude to compose the wording and send it ("write X and send it to Y"), Claude prepares and sends without waiting for a separate "send it" (still showing/reporting what was sent afterwards); a draft-only request still shows the draft and waits. ambiguous recipients stop with candidates, and a recently left group may yield an `uncertain` outcome. A recipient matched only on a self-chosen name (push name, business name, or a DM's chat name, which wacli may fill from push or business names) is refused in both modes as recipient not verified, with that candidate's name, type, JID and matched field: nothing is sent and no draft is written. Re-instruct by phone number, JID or saved contact name and it then proceeds with no further prompt. A group's chat name is not refused on that ground, and address-book, phone and JID matches are unaffected. Any MCP host on this Mac that launches Wand with this config (Claude Code or Codex) gets these tools.

Each host resolves the same server script relative to its installed plugin directory. Both local marketplaces live in this checkout. See the [plugin setup guide](../help/PLUGINS.md).
