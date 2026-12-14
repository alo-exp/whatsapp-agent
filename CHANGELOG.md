# Changelog

## 0.2.0

- Add guided configuration for an existing private receiver store and approved allowlist. Validate the snapshot schema without reading messages and never overwrite an existing config.
- Add local doctor and a user-invoked skill for Claude Code and Codex. Diagnostics are read-only by default. Explicit repair creates only a missing default monitoring directory for an otherwise verified setup.
- Introduce the Wand display name and `wand-whatsapp-agent` install ID. The v0.1.0 marketplace listing is retired; existing installations do not auto-upgrade to Wand. The read-only MCP surface and private configuration are unchanged.
