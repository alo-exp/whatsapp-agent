# wacli v0.28.0 upgrade qualification

**Hold cutover as of 2026-12-14.** Keep the stock 0.20.0 receiver in service while qualifying the existing sender against the migrated store and proving paired-session rollback.

## Current state

- The existing receiver is stock wacli 0.20.0, independently verified as a healthy singleton and caught up.
- The separate 0.20.0 preview binary requires an uploaded preview or fails before sending.

## Provenance (v0.28.0)

- Official GitHub stable release: [v0.28.0](https://github.com/openclaw/wacli/releases/tag/v0.28.0); valid signed tag at `60ba4e5dcc70c884b970ff3d0661cfd1553c0163`.
- ARM64 tar SHA-256 `98ecb5ac8dfd7c12cc62d4ced25e15f43feac60df3b4e654646bd23b94eadec3` matched the published checksums and the API.
- Apple Developer ID `FWJYW4S8P8` signature verified.

## Offline evidence (real binaries, synthetic data)

- Main DB migrated from schema 28 to 46: rowids, text, and media metadata retained; database integrity and FTS index retained; the old binary could read post-migration inserts.
- Unpaired session store migrated 15 to 16 and reopened by the old binary. Both reject a held lock and report the same owner PID. The candidate parses existing flags.
- Live authenticated catch-up is untested.

## Unresolved

- The upstream 0.28.0 sender can send plain text when preview preparation fails. The existing preview-required path aborts in that case. The earlier patch's code hunks apply to 0.28.0, but its documentation hunks require rebasing.
- The existing preview-required sender has yet to pass against a store migrated by 0.28.0.
- Rollback has yet to be proven for a paired session after 0.28.0 has received new messages.

## Before the bounded cutover

After those gates pass, use the [receiver maintenance runbook](RUNBOOK.md). Before changing any binary or state, take one consistent private backup of the following:

- binaries and config
- monitoring state and pending packets
- both databases, with their WAL and media set

Re-verify the official release. Switch the existing singleton during the maintenance window and verify authentication, current-process catch-up, and preserved scope, history, and collector state. If a gate fails, stop the candidate and use the previously verified rollback procedure. Preserve any messages received during the maintenance window before restoring older state.
