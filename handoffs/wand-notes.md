# Wand Trusted Session: working notes

Owner of this file: the Claude thread "Send WhatsApp from cloud via Mac Wand".
Do not edit `handoffs/HANDOFF-shafqatevo.md`; the project coordinator owns it.
Times are UTC with Sydney time (UTC+11) in brackets.

## Pickup (read this first)

**(a) Where the live copy is.**
- Code: `alo-exp/whatsapp-agent` (public), branch `feat/wand-trusted-session`. After every push the branch is merged into `main` with `--no-ff`, so `main` carries the same commits. `main` is therefore AHEAD of the last release (v0.3.0, `ae2fd49`): it holds unreleased 0.4.0 work that has not had its release review. The marketplace pins v0.3.0 by sha, so installs are unaffected.
- Check `git status` in the Mac checkout `~/projects/whatsapp-agent` before assuming the branch is complete; at the 23:00Z handoff it was clean apart from the ignored `wand-private/`.
- Private notes and all helper artefacts (briefs, Validator/Triager/Verifier reports, launch scripts, run table, verbatim owner instructions) are **local only, untracked**, in `~/projects/whatsapp-agent/wand-private/` on the owner's Mac. The repo's `.gitignore` rule `*private*` keeps that folder out of git. This is the owner's decision (19 Dec 2026, 22:50Z [9:50 am]); they will decide later where it lives for good.

**(b) Read the thread first.** Claude Projects project `chan_01D3DkMgxpHSZJMhcZiG4wj9`, thread `cse_01MnvLn8LBVo48cwpmUc5tKz` (message id `cmsg_01D3DkMgxpHSZJMhcZiG4wj9NFdKV4zwAseQ5bHG6rqVVs`). Answers given in chat after the last push are only there.

**(c) Files to read, in order.**
1. This file: state, questions, release state.
2. `wand-private/NOTES.md` (Mac only): verbatim owner instructions, security rules, decisions with times.
3. `wand-private/runs.md` (Mac only): every helper run with role, model/effort, start/end, verdict, report file.
4. `docs/RUNBOOK.md` section on Trusted Session: how the mode is enabled, used and tested.
5. `docs/ARCHITECTURE.md` (Trusted Session part) and `SECURITY.md`: the trust model. Trusted Session trusts the local agent; it does not enforce approval against same-user shell access.
6. `CHANGELOG.md` "0.4.0 (unreleased)": what changed.
7. `wand_trusted_send.py`, `wand_trusted_resolve.py`: the send and recipient-resolution code.
8. `tests/e2e2/run_e2e2.sh` and `tests/e2e2/e2e2_helper.py`: the cloud-to-Mac simulated handoff harness.

**(d) Next concrete steps.** See "Next steps" below; it is kept current.

**(e) Rules.**
- No Fable models, for any role.
- Pi only through the launcher (`~/.local/bin/pirun`, via the templates in `wand-private/runs-20261218/T-*.sh`). Prove the served model and effort from OmniRoute logs with `wand-private/scripts/served-proof.sh <start> <end>`, never from the launcher's own label.
- No secrets in git: no `auth.json`, no key-bearing backups, no raw event logs. Run `gitleaks` before each commit.
- Nothing irreversible without the owner's card, including any real WhatsApp send, enabling `trusted_session` in the live `agent-config.json`, touching the receiver, the store or the signing key.
- Never read `~/.wand-owner-key` or `~/.wacli-pilot/session.db`; helpers never connect to `~/.wacli-pilot/.send.sock`.
- Strict TDD with an observed red for every behaviour change.
- Never force-push. On a merge conflict into `main`, stop and tell the owner.

## State (as of 2026-12-18 23:00Z [10:00 am 19 Dec])

**All work is stopped** on the owner's instruction at 22:54Z [9:54 am]: "Pls stop all work and just do this handoff". No helper is running. Nothing is waiting on a timer.

- Branch `feat/wand-trusted-session`: everything is committed and pushed, including work in progress (see the commit after `c78466d`). It is merged into `main`.
- **Known red: 4 tests fail (work in progress).** `/usr/bin/python3 -m unittest discover -s tests` gives 502 tests, 4 failures, all byte-pins for the F2 string changes:
  `test_mcp_trusted_listing.test_pinned_annotations_descriptions_and_schemas`, `test_trusted_docs.test_skip_mode_chat_name_sentence_qualified_to_dm_in_docs`, `test_trusted_docs.test_exm_instructions_pinned_substance_and_short`, `test_val2_repairs.test_off_descriptions_byte_identical_to_todays_pins`. GitHub CI on this commit will therefore be red. That is expected until step 1 below is done.
- Validation round 4 (Validator 21:55–22:22Z, Triager 22:22–22:26Z) was the first CLEAN round. It accepted two Low findings (F1, F3) and flagged F2 to the owner.
- Fixes since `ce70660` (last green CI), all now committed:
  - F1: after an accepted send, Claude tells the owner the message ID, recipient and outcome (Executor exV, 22:26–22:37Z, finished).
  - F3: runbook/plugin-guide steps for the simulated handoff (exW, 22:26–22:35Z, finished).
  - Pins and CHANGELOG follow-up (exX, 22:40–22:43Z, finished).
  - F2 "Stop and verify" in both modes (exY, 22:41:57–22:52:22Z, exit 0; 12 new tests in `tests/test_trusted_unverified_both_modes.py`; also refuses by-draft sends of drafts matched only on self-chosen names). It was not allowed to edit the pin files, so it left the 4 failures above plus exact replacement text in its report (`wand-private/runs-20261218/exY.result.md`, sections "Exact pin diffs for exX" and "CHANGELOG line").
  - exZ (pins + CHANGELOG line for F2): started 22:52:59Z, **killed 22:55:02Z** (owner stop), before it edited anything. Its brief is `wand-private/runs-20261218/exZ.md`; rerun it as is.
- Prepared but never launched: Verifier brief `wand-private/runs-20261218/v10v.md` (rechecks exV–exZ).
- Not yet done: the 4 pins, Verifier rechecks, validation round 5.

## Next steps

1. Relaunch exZ from its brief (same model/effort/launcher, new run id). Acceptance: full suite 0 failures, self-test PASS, only the 3 pin test files and `CHANGELOG.md` changed.
2. Commit, gitleaks, push, merge into `main` (`--no-ff`, fresh origin clone), check CI is green.
3. Launch the Verifier (`v10v.md`, after updating it if exZ's rerun has a new id). Send each verdict (performed / non-performance, ladder, rung, run, time) to the coordinator for the rung tally.
4. Validation round 5 plus Triager (must be clean: two clean rounds in a row end the loop).
5. Review ladder (six Ember rungs, a Triager per rung), then the external release review.
6. Live simulated Remote Control handoff with a synthetic transport (the real socket untouched).
7. Ask the owner, on a card, to approve one real test send with the exact recipient and text, and separately to enable `trusted_session` in the live config.
8. Release v0.4.0: tag and GitHub release after green CI on merged `main`; marketplace PR; reinstall the plugin.

## Questions for the owner

This is the only canonical list. Any other copy is a pointer here.

### Waiting

None right now. The next ones (real test send; enabling the live config) are asked only after steps 1–6 above.

### Answered

1. **Approval flow for sends** (cards 18 Dec, about 11:33–14:48Z). Options offered: signing key on another device, on an iPhone/iPad, under a separate macOS user, or a phone reply. **Answer, 14:58Z [1:58 am 19 Dec]:** none of them; build an explicit Trusted Session mode where the owner's instruction is the approval. Off by default, scoped to the owner's local setup; read-only and signed modes preserved. Applied: yes, this is the 0.4.0 work.
2. **Stranger-chosen profile name (F2)**, card text: "When you dictate a send to a name, and the only match is a WhatsApp profile or business name that the other person chose themselves (not one saved in your contacts), should Wand send it or stop?" Option 2 (recommended): stop and say "recipient not verified", show the chat's name, number and matched field, then send with no further prompt once the owner names the person by phone number or saved contact name. Option 1: send to the single match straight away. **Answer, 22:41Z [9:41 am]: Option 2, "Stop and verify", in both modes.** Applied: code and tests committed (exY); the 4 pin tests and the CHANGELOG line are still to do (Next step 1).
3. **Where private artefacts go** (card 22:48Z). Options: (1, recommended) public-safe notes in this repo, private artefacts in the private `agents-env` repo; (2) everything in this public repo; (3) make this repo private. **Answer, 22:50Z [9:50 am]:** private info stays in the local Wand checkout, untracked, for now; to be handled properly later. Applied: yes, `wand-private/` (ignored by `*private*`).
4. **Process corrections** (21:21Z [8:21 am]): a Triager on every round, a Verifier rechecks every fix, Ember on plain Pi, release gets both the review ladder and the external review. Applied: yes, from round 3 on.

## Working folders outside git

| Folder | What it holds | Copied back how | Rebuild |
|---|---|---|---|
| `~/projects/optimax/.scratch/wand-e2e-20261218` | Launch dir: briefs, launch scripts, sandboxes, reports, raw event logs | `wand-private/scripts/sync-artefacts.sh` copies the text files (no `*.events.jsonl`) into `wand-private/runs-20261218/` | Recreate the dir and copy the `T-*.sh`, `*.sb` and brief files back from `wand-private/runs-20261218/` |
| `…/wand-e2e-20261218/prof`, `…/profE` | Pi profiles: `auth.json`, `models.json` (holds an API key), sessions | **Never copied** (keys). Only `settings.json` is copied, to `wand-private/runs-20261218/pi-profile-templates/{prof,profE}.settings.json` | Copy an existing working Pi profile dir, then replace `settings.json` with the template |
| `~/projects/optimax/live-test-076/c4run/ladder/extract.py` | Report extractor that every launch template passes to `pirun --report` (no secrets) | `sync-artefacts.sh` copies it to `wand-private/scripts/ext/extract.py` | Copy it back to that path, or point `--report` in the templates at the copy |
| `~/.local/state/pirun/slots/` | Launcher slot locks | Not needed | Recreated by `pirun` |
| `~/.omniroute/storage.sqlite` | Served-model proof (`call_logs`) | Queried read-only by `served-proof.sh` | Managed by OmniRoute; not rebuilt by us |
| `~/.wacli-pilot/` | Live WhatsApp store, receiver socket, session | **Never copied; never read by helpers** | Owner-only |
| `~/projects/whatsapp-agent/wand-private/` | Private notes and artefacts (see above) | It is the copy | Re-run `sync-artefacts.sh`; `gen-runs.py` rebuilds `runs.md` |

## Release state

- Reviewed: validation rounds 1–4 with Triagers (reports in `wand-private/runs-20261218/val*.findings.md`, `val*tri.triage.md`); round 4 clean.
- Still needs: the 4 pin updates (Next step 1), Verifier rechecks of exV–exZ, round 5 clean, review ladder, external release review. Proof will be the report files named in `wand-private/runs.md`.
- Needs the owner's approval: one real test send (exact recipient and text) and enabling `trusted_session` in the live config. Neither has been asked yet.
