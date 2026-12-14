# Proposal: strict CSV through the normal Wand receiver

Status: design only. Do not deploy, modify a live launcher, run another
paired session, or move a send to a different execution context using this
proposal.

## Why and what is already supported

Stock wacli v0.20.0's existing send socket is not the strict route. It accepts
generic delegated commands, resolves recipient targets using ordinary rules,
and does not enforce Wand's per-document consent/intent, one exact registered
PN-to-LID pair or its failure evidence. Never use that socket as a legacy
fallback. The separately built strict direct candidate uses the same pinned
wacli and whatsmeow, and a quiet detached dial bounded like receiver sync.
Its direct diagnostic still exhausted the socket deadline while the normal
receiver subsequently reconnected. Exact network cause was not established;
this is not a justification for weakening confirmed login or editing a
launcher to get around an execution boundary.

A deliberately reviewed strict capability within the **normally launched,
already authenticated receiver** would avoid a second socket/session and
remove the current requirement to stop the receiver for this one operation.
This is a new capability, not something stock wacli currently supports.

## Proposed capability

1. **Dedicated and off by default.** Expose one versioned, local-only strict
   CSV operation under a separate private endpoint; neither the read-only MCP
   server nor legacy send socket can invoke it. No message/agent workflow may
   generate an approval or trigger sending. No file, TCP, broad outbound tool,
   history export, pairing, generic text sender or automatic reply route is
   added. Authentication is a pinned receiver identity and expected local
   peer, plus an operator consent delivered via a deliberately separate
   approval mechanism. If arbitrary same-user code must be excluded, use an
   operator-owned signing key or hardware approval whose signing authority is
   not available to that code; Unix file ownership alone is not that boundary.
2. **Byte and target binding at execution.** Verification happens in the
   receiver, not just caller-side. Consent binds account/session identity,
   approved scope, exact PN and independently verified LID, file digest,
   display filename, UTF-8 caption bytes, operation ID and expiration. Apply
   safe size, media, path, spreadsheet formula and signature checks. Acquire
   approved bytes with no symlink following and do not reopen a mutable path
   after verification. The receiving app holds its normal single store lock.
   Require an already confirmed, still-current authenticated receiver session;
   never initiate a new connection, re-pair, warm up with a changed recipient,
   restart or queue an operation for reconnect. Any old, mismatched or
   ambiguous identity fails closed before upload.
3. **One invocation, durable evidence.** Use one serial bounded slot on the
   receiver with rate and storage guards intact. Append the original
   authorization/recovery linkage and spend the intent before upload; no
   ordinary IPC fallback, no independent task automation or whole-operation
   retry. Route only to the approved LID, retain the logical PN for history,
   and verify expected file metadata and sender acceptance. Use the local
   journal for authenticated status polling, not repeat submission. Return
   deterministic pre-upload phase vs. uncertain send only when trusted
   evidence supports it. Keep a non-authorized client disconnect or receiver
   restart from redispatching. A remotely accepted message must still be
   checked in the authorized conversation; store failure must not cause retry.
4. **Rollout only under explicit scope.** Retain the current receiver and
   launcher until a separately approved maintenance window. Review the pinned
   source and capability manifest, qualify with synthetic fixture tests, then
   enable diagnostic-only first under the normal launcher. Deploy artifact
   provenance, a receiver/process health gate and a safe rollback plan. Any
   live delivery needs separate exact authorization and duplicate review;
   existing uncertain intents must remain intact. The direct candidate and a
   second linked session are not alternatives for getting around a block.

## Validation gates

- Simulate an already-connected receiver with fake validated credentials,
  a synthetic DM pair and upload/send spies. Good cases exercise exactly one
  upload and one invocation with exact LID plus correct logical receipt. No
  network or WhatsApp account is used in tests.
- Refuse capabilities disabled, stale/mismatched scope, signature, attacker
  socket/peer/caller, symlinks, mutations, multiple slots, expired/dead
  clients, lock or receiver health changes, missing auth or mapping,
  missing matching reverse proof, rejection at every phase and altered
  file/metadata/receipt. Assert upload count zero for each proven pre-upload
  failure. Unknown or post-upload outcome cannot be reported as pre-upload.
- Test durability and no replay across concurrent callers, client loss,
  receiver restart, software upgrade, changed caption/file name and fresh
  consent. Read status via a bounded operation-ID lookup. Inject journal I/O
  failure; never infer no upload from missing state.
- Build against the exact upstream source and run plain and FTS variants,
  race checks, module verification and normal receiver/read-only plugin
  regression tests. No generic send command receives the strict capability.
  Confirm graceful health/quiet sync/cursor/attachment persistence through
  failure paths with synthetic fixtures before proposing deployment.
