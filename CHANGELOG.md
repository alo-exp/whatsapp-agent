# Changelog

## 0.4.0 - 2026-12-18

- Add opt-in Trusted Session sending (`prepare_message` / `send_message` / `message_status`) through the stock receiver socket: the owner's explicit instruction to Claude is the approval, drafts are shown by default, `skip_draft` is a separate opt-in that never permits autonomous sends, ambiguous recipients stop with candidates, and outcomes return the `message_id` and are never blindly retried. Trusted Session is off by default, trusts the local agent, and does not enforce approval against arbitrary same-user shell access; read-only and signed modes are unchanged. Any MCP host on this Mac that launches Wand with this config (Claude Code or Codex) gets these tools.
- Document the host-hash check and hash commands in the README and runbook, rewrite the security statements that predated Trusted Session, and note that the strict-CSV lane and the stock receiver socket are mutually exclusive.

## 0.3.0 - 2026-12-18

- Let the Claude Code plugin entry point opt in to group-text sending exactly like Codex: the shipped Claude manifest no longer forces `--read-only`. The opt-in still comes only from the owner's config (`guarded_csv_receiver.text_approval_inbox` plus the `group_text` policy), and every send still needs the owner's Ed25519 signature verified by the receiver. The only safeguard is that signature, not Claude's permission prompt — do not allowlist `send_group_text` in Claude permissions. A globally set `WHATSAPP_AGENT_CONFIG` makes every Claude session on that machine send-capable once the config opts in. `--read-only` remains a kill switch that hides the send tools. Send semantics are unchanged.
- Add independently signed, opt-in group text to the MCP (`send_group_text` / `group_text_status`): one exact message per separately owner-signed approval, verified group and membership version, full preview by default (no-preview only as a separate opt-in), spent-approval journaling, and no automatic retries or generic sending. Group text is isolated from the legacy guarded CSV transport, with live authority revocation when the canonical config, signer policy, or allowlist changes.
- Add the source-only signed guarded receiver candidate: a governed supervisor handoff with pinned policy/journal/authority descriptors and one shared receiver journal, building on the pinned strict CSV transport (strict delivery phases, no-send preflight, one-time expiring approvals, formula rejection, and hash-bound recovery).
- Add operator-approved Wand private CSV delivery and a bounded local archive reader: exact document receipts, pinned archive passes to store identity, and operator-approved group resolution for isolated archive jobs.
- Document Wand setup, scope, and troubleshooting, and clarify that the archive CLI requires the source checkout. The v0.2.0 marketplace listing remains retired; existing installations do not auto-upgrade.

## 0.2.0

- Add guided configuration for an existing private receiver store and approved allowlist. Validate the snapshot schema without reading messages and never overwrite an existing config.
- Add local doctor and a user-invoked skill for Claude Code and Codex. Diagnostics are read-only by default. Explicit repair creates only a missing default monitoring directory for an otherwise verified setup.
- Introduce the Wand display name and `wand-whatsapp-agent` install ID. The v0.1.0 marketplace listing is retired; existing installations do not auto-upgrade to Wand. The read-only MCP surface and private configuration are unchanged.
