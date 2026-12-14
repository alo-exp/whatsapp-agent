# Development and release

## Work from a clean checkout

Use an authorized clone, Python 3.9+ and the normal Git remote. Production account files are not needed for development. Use synthetic temporary stores and stubbed network/account operations. Keep generated payloads, logs and any local deployment notes outside Git.

```sh
python3 -m unittest discover -s tests -v
python3 fixed-monitor.py --help
python3 receiver_supervisor.py --help
python3 launchagent.py --help
git diff --check
```

The [CI workflow](../.github/workflows/tests.yml) runs Python and Go jobs on Linux and macOS. Test-only Linux success does not qualify live receiver behavior. The optional preview module needs a Go 1.27+ toolchain and system Python; use the [preview build instructions](../tools/preview-payload/README.md) for its tests, race checks, vet and build. The patched wacli sender needs a separate [pinned upstream build and qualification](../tools/wacli-preview/README.md); the module's CI does not build or deploy that integration.

## Where to change things

| Change | Code | Regression tests |
| --- | --- | --- |
| Settings or scope validation | [agent_config.py](../agent_config.py), collector scope validation | [Config](../tests/test_agent_config.py), [collector](../tests/test_fixed_monitor.py) |
| Health evidence, selection, replay, acknowledgment | [fixed-monitor.py](../fixed-monitor.py) | [Collector](../tests/test_fixed_monitor.py) |
| Store safety, storage limit, retry/stop behavior | [receiver_supervisor.py](../receiver_supervisor.py) | [Supervisor](../tests/test_receiver_supervisor.py) |
| macOS service arguments and lifecycle | [launchagent.py](../launchagent.py) | [LaunchAgent](../tests/test_receiver_launchagent.py) |
| Preview payloads, bounded fetch and opt-in sends | [Preview module](../tools/preview-payload/README.md) | Go module tests and offline Python helper fixtures |

For a behavior change, demonstrate the intended failure with a synthetic test before fixing it, then rerun the targeted and full suites. For a refactor, begin with passing characterization tests. Model receiver lifecycle or time with controllable fake clocks, events and child processes. Never point regression tests at a paired account. Cover failure cases as well as success: invalid allowlist, wrong owner or batch ID, interrupted replay, changed receiver identity, storage counter failures, and uncertain send outcomes where applicable.

When touching wacli compatibility, validate the message schema (including deleted/revoked filters), rowid assumptions, doctor output, lock behavior and the connection/catch-up log contract against the exact dependency revision. Preserve the synthetic reconnect ordering regressions. If a new schema requires a migration, design it explicitly with pending replay, rollback and preserved deduplication; do not rely on starting a new cursor.

## Release and deployment checklist

1. **Source:** confirm the intended remote and branch, keep the commit scoped, run relevant checks, review every staged file and verify CI for the exact commit. Inspect full Git history before any visibility change. Before public redistribution, resolve licensing for original code, preserve third-party attribution and agree on a reporting route.
2. **Qualification:** record host/OS, interpreter, exact wacli revision, state compatibility and limits. With separate approval, use a non-production paired account to check real catch-up, reboot/login behavior, recovery and a full collect/replay/ack cycle. For send changes, verify client rendering separately from server acceptance, and only with an approved recipient.
3. **Deployment:** confirm explicit authority, identify the existing singleton job and owner, record sanitized pre-change health, preserve an owner-approved private rollback set of installed code/config and consistent checkpoint evidence, and follow the [runbook](RUNBOOK.md). Source push does not install a runtime or update an external schedule.
4. **Acceptance:** verify one authenticated receiver and current-process catch-up, unchanged approved scope and storage mode, and preserved replay. Confirm the external review job runs on the intended host, under one owner. Record what was verified and what remains untested.
5. **Rollback:** stop the affected job as approved, restore the previously qualified runtime and config, and resume that same singleton only when safe. Preserve newer session/DB data. Do not rewind checkpoints as part of a code rollback; if state compatibility is in doubt, leave it intact and escalate. Do not clear unrelated halts or create another receiver.

## Documentation upkeep

Keep [architecture](ARCHITECTURE.md) and the [reference](REFERENCE.md) in sync with changed behavior, and update [user help](../help/README.md) when a user's next action or expectation changes. Use synthetic examples; don't copy a production path, chat ID, journal, payload, or diagnostics into sample commands or issues.

## Plugin packaging contract

`tests/test_plugin_packaging.py` checks the shared `python3 -I -B` entry point, host-specific checkout resolution, `WHATSAPP_AGENT_CONFIG` forwarding, and both local marketplaces. The packaging tests need no host CLI, account data, or network.

```
python3 -B -m unittest discover -s tests -p 'test_plugin_packaging.py' -v
python3 -B -m unittest discover -s tests -p 'test_whatsapp_read.py' -v
```

For a native smoke test, use isolated host profiles and a synthetic store. Install through the local Codex marketplace and invoke `search` and `catch_up` through the app-server MCP interface. Validate the Claude manifests with `claude plugin validate <manifest> --strict`, then load the checkout via `claude --plugin-dir` and exercise both tools with a loopback model stub. Verify each tool returns an approved fixture row and omits the unapproved fixture rows.

Keep `-I` for Python isolation and `-B` to avoid bytecode writes in the plugin directory. Bump the version in both plugin manifests and their marketplace version entries together, as enforced by the packaging test.
