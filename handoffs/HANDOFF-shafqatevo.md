# WhatsApp Agent handoff for shafqatevo

This handoff covers an existing deployment and the source project. Start as an **observer**. This document does not transfer account access, acknowledgment ownership, or permission to send messages, change scope, or restart services.

## First session

1. Read the [user guide](../help/README.md), [architecture](../docs/ARCHITECTURE.md), [runbook](../docs/RUNBOOK.md), and [privacy rules](../SECURITY.md). Use the [copy-paste prompt](../docs/HANDOVER.md) if onboarding another agent.
2. In the authorized environment, locate the existing checkout, receiver and private configuration from the current operator. Verify the paths and versions without printing private configuration, account data or logs. If the environment or approved config is unavailable, do offline development only.
3. Verify the existing receiver is authenticated, is the only matching lock owner, and has current-process connection and catch-up evidence. Then run the default observer command below. Do not start a receiver to make the check pass.
4. If a batch is pending, inspect only the validated private packet, within the approved scope. If idle, wait for the owner. Record the result without reproducing private data. Never claim coverage for a failed or missed check.

```sh
# From the existing checkout, with PRIVATE_CONFIG set locally:
python3 fixed-monitor.py --config "${PRIVATE_CONFIG:?Set the approved configuration path}"
```

## Private deployment checklist

Obtain these from the current operator in an approved private location. Do not populate this file with them.

| Confirm | Why it matters |
| --- | --- |
| Authorized host, OS user, checkout and deployed revision | Source edits alone do not update the installed service. |
| Actual Python and wacli paths and versions; installed LaunchAgent and runtime paths | Avoid a second receiver, silent dependency upgrade, or interactive-shell assumptions. |
| Private config/store/monitoring locations and approved scope digest | Preserve account continuity and avoid scanning excluded conversations. |
| Existing acknowledgment owner and external scheduler | A second job can duplicate alerts or consume a batch before review. |
| Latest health, storage mode/free space, any pause or halt, and pending review | Historical process IDs and cursors are evidence, never initialization values. |
| Approved destinations, reporting rules and exceptional outbound workflow | A monitoring handoff does not inherit sending or restart authority. |

## Transfer operation without resetting it

- Confirm owner intent. Stop the prior collector schedule or otherwise prevent overlapping owner invocations. Check the pending batch and whether any alerts already went out.
- Explicitly assign one successor. Reuse the validated scope, existing store, monitoring directory and checkpoint. Start with replay or idle verification; review any pending packet in full before acknowledging its exact ID.
- Transfer any external schedule separately, verifying its target host, timezone, cadence, and one-owner behavior. Leave the existing receiver and paired device in place unless a distinct, approved service operation requires them.
- If the handoff cannot be confirmed, leave the receiver and checkpoint intact; remain an observer and report the missing prerequisite.

## Continue development

Start with [development and release](../docs/DEVELOPMENT.md). Use synthetic stores before touching the deployment. The recent receiver fixes cover bounded catch-up event ordering and deliberate capped/uncapped storage configuration; preserve their regressions. The [preview extension](../tools/wacli-preview/README.md) is separate from collection; do not assume it is installed or that a recipient has seen a rendered thumbnail.

Before a release, resolve original-code licensing, record the supported dependency/platform matrix, verify a clean install in an isolated authorized environment, and prove recovery and rollback. A passing offline suite or a pushed commit does not prove production deployment, uninterrupted history, or live rendering. See the release checklist for acceptance evidence.
