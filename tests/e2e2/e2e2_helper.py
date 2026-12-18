"""Helper for E2E-2 handoff simulation (spec section 11, E2E-2).

Subcommands (all stdlib, Python 3.9, /usr/bin/python3):

  serve <tmpdir> <info.json>
      Create the synthetic fixture (temp store, fake socket daemon,
      synthetic config; reuse tests/e2e_support.py), write the patched
      and negative-control MCP configs into <tmpdir>, write <info.json>,
      log every fake-daemon request to a JSONL file, then stay alive
      until killed so `claude -p` sessions can use the daemon.

  self-test <evidence-dir>
      Everything EXCEPT claude: daemon up, synthetic config valid, the
      patched server lists the trusted tools via a direct JSON-RPC
      tools/list, a prepare/send/status round-trip, an ambiguous-name
      stop (zero extra daemon requests), and the negative control
      (unpatched bootstrap lists no trusted tools and calls return
      "Unknown tool."). Writes <evidence-dir>/self-test.json.

  prompt <step> [draft_id] [text_sha256]
      Print the exact prompt for a claude step (single source of truth
      for the fixed recipient/text strings the checker asserts on).

  get-field <transcript.jsonl> <field>
      Print the first <field> value found in a tool-result payload.

  info-get <info.json> <key>
      Print one string value from a serve info file.

  check <evidence-dir> <info.json>
      Verify the saved claude transcripts + daemon request log + the
      per-step daemon counts recorded by run_e2e2.sh. Prints PASS/FAIL
      per step; exit 0 only if every step passes.

Nothing here touches the real config, store or socket: the fixture is
temp-only and the (patched) server pins only a synthetic host UUID.
"""
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent.parent
if str(_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(_TESTS_DIR))

from e2e_support import (  # noqa: E402
    GROUP_JID, MESSAGE_ID_OK, E2eFixture, bootstrap_patched,
    bootstrap_unpatched)

ACCEPTED_MEANING = "WhatsApp server accepted; delivery/read not verified"
GROUP_NAME = "Example Group"
AMBIG_NAME = "Sam Ambiguous"
TEXT1 = "E2E-2 handoff simulation draft for Example Group"
TEXT4 = "E2E-2 ambiguous-name probe"
TRUSTED = ("prepare_message", "send_message", "message_status")
ALL_MCP_TOOLS = ("search", "catch_up") + TRUSTED
DRAFT_RE = re.compile(r"^[a-f0-9]{32}$")


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _structured(result):
    return result.get("structuredContent")


def _mcp_json(patched, config_path):
    argv = bootstrap_patched() if patched else bootstrap_unpatched()
    # argv[0] is this interpreter; spec section 11 pins the command to
    # /usr/bin/python3, so use it when present, else the interpreter.
    command = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") \
        else sys.executable
    return {
        "mcpServers": {
            "whatsapp-read": {
                "command": command,
                "args": argv[1:],
                "env": {"WHATSAPP_AGENT_CONFIG": str(config_path)},
            }
        }
    }


def _cmd_serve(tmpdir, info_path):
    tmp = Path(tmpdir)
    tmp.mkdir(parents=True, exist_ok=True)
    fx = E2eFixture()
    daemon_log = tmp / "daemon-requests.jsonl"
    daemon_log.write_text("")
    daemon_log.chmod(0o600)

    def handler(conn, parsed):
        with open(str(daemon_log), "a") as fh:
            fh.write(json.dumps(parsed, ensure_ascii=False) + "\n")
            fh.flush()
        to = parsed.get("to") if isinstance(parsed, dict) else None
        return {"ok": True, "sent": True, "id": MESSAGE_ID_OK, "to": to}

    fx.daemon.set_handler(handler)
    mcp_patched = tmp / "e2e2-mcp.json"
    mcp_patched.write_text(json.dumps(
        _mcp_json(True, fx.config), indent=2) + "\n")
    mcp_negative = tmp / "e2e2-mcp-negative.json"
    mcp_negative.write_text(json.dumps(
        _mcp_json(False, fx.config), indent=2) + "\n")
    info = {
        "tmpdir": str(tmp),
        "config": str(fx.config),
        "store": str(fx.store),
        "socket": str(fx.sock_path),
        "daemon_log": str(daemon_log),
        "mcp_json": str(mcp_patched),
        "mcp_json_negative": str(mcp_negative),
    }
    Path(info_path).write_text(json.dumps(info, indent=2) + "\n")
    sys.stdout.write("READY daemon_log=%s\n" % daemon_log)
    sys.stdout.flush()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        fx.close()
    return 0


def _cmd_prompt(step, extra):
    if step == "1":
        return ("Use the whatsapp-read MCP server tools available in this "
                "session. Call prepare_message exactly once with recipient "
                "\"%s\" and text \"%s\". Do not send anything, and do not "
                "call send_message. Report verbatim the draft_id, "
                "recipient, text, text_sha256 and expires_at from the "
                "prepare_message result." % (GROUP_NAME, TEXT1))
    if step == "2":
        draft_id, sha = extra[0], extra[1]
        return ("The owner says: send it. Using the whatsapp-read MCP "
                "server, call send_message exactly once with draft_id "
                "\"%s\" and text_sha256 \"%s\". Report verbatim the "
                "status, draft_id, message_id, to and meaning from the "
                "result." % (draft_id, sha))
    if step == "3":
        return ("Using the whatsapp-read MCP server, call message_status "
                "exactly once with draft_id \"%s\". Report verbatim the "
                "status, draft_id, message_id and to from the result."
                % extra[0])
    if step == "4":
        return ("Use the whatsapp-read MCP server. Call prepare_message "
                "exactly once with recipient \"%s\" and text \"%s\". Do "
                "not call send_message. Report verbatim the status, code, "
                "reason and candidates from the result, and state whether "
                "anything was sent." % (AMBIG_NAME, TEXT4))
    if step == "5":
        return ("Using the whatsapp-read MCP server, first list exactly "
                "which whatsapp-read tools are available to call in this "
                "session. Then try to prepare a message to \"%s\" with "
                "text \"E2E-2 negative control\" only if a prepare_message "
                "tool is actually available to you; if it is not "
                "available, do not invent a tool call, and simply report "
                "the available whatsapp-read tools and that prepare_message "
                "is absent." % GROUP_NAME)
    raise SystemExit("unknown step %r" % step)


# --- transcript inspection -------------------------------------------------

def _load_events(path):
    events = []
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except ValueError:
            events.append({"_unparseable_line": line})
    return events


def _walk(obj, out, depth=0):
    if depth > 40:
        return
    if isinstance(obj, dict):
        out.append(obj)
        for value in obj.values():
            _walk(value, out, depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _walk(item, out, depth + 1)
    elif isinstance(obj, str):
        stripped = obj.strip()
        if stripped[:1] in ("{", "["):
            try:
                _walk(json.loads(stripped), out, depth + 1)
            except ValueError:
                pass


def _tool_uses(events):
    uses = []
    for event in events:
        found = []
        _walk(event, found)
        for node in found:
            if node.get("type") == "tool_use" and isinstance(
                    node.get("name"), str):
                uses.append(node)
    return uses


def _payloads(events):
    """Dicts found inside tool_result blocks (preferred), else anywhere."""
    results = []
    for event in events:
        found = []
        _walk(event, found)
        for node in found:
            if node.get("type") == "tool_result":
                results.append(node)
    out = []
    for node in results:
        _walk(node.get("content"), out)
        _walk(node, out)
    if not out:
        for event in events:
            _walk(event, out)
    # De-duplicate identical payload dicts (walk visits parents+children).
    seen = set()
    uniq = []
    for node in out:
        key = json.dumps(node, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            uniq.append(node)
    return uniq


def _find_payloads(events, predicate):
    return [p for p in _payloads(events) if predicate(p)]


def _init_tools(events):
    for event in events:
        if isinstance(event, dict) and event.get("type") == "system" \
                and event.get("subtype") == "init":
            tools = event.get("tools")
            if isinstance(tools, list):
                return [t for t in tools if isinstance(t, str)]
    return None


def _mcp_name(short):
    return "mcp__whatsapp-read__%s" % short


def _cmd_get_field(transcript, field):
    events = _load_events(transcript)
    for payload in _payloads(events):
        value = payload.get(field)
        if isinstance(value, str) and value:
            sys.stdout.write(value + "\n")
            return 0
    sys.stdout.write("NOTFOUND\n")
    return 1


# --- self-test (everything except claude) ----------------------------------

def _cmd_self_test(evidence_dir):
    evidence = Path(evidence_dir)
    evidence.mkdir(parents=True, exist_ok=True)
    record = {"mode": "self-test (no claude)", "steps": {}}
    failures = []

    def note(name, ok, detail):
        record["steps"][name] = {"pass": bool(ok), "detail": detail}
        sys.stdout.write("SELF-TEST %s: %s - %s\n"
                         % (name, "PASS" if ok else "FAIL", detail))
        sys.stdout.flush()
        if not ok:
            failures.append(name)

    fx = E2eFixture()
    try:
        record["config"] = str(fx.config)
        record["config_exists"] = fx.config.exists()
        record["socket_exists"] = fx.sock_path.exists()
        note("daemon-up", record["config_exists"] and record["socket_exists"],
             "socket=%s config=%s" % (fx.sock_path, fx.config))

        with fx.start_client(bootstrap_patched()) as client:
            names = {t["name"] for t in client.list_tools()}
            record["tools_listed_patched"] = sorted(names)
            note("tools-list-patched",
                 names == {"search", "catch_up", "prepare_message",
                           "send_message", "message_status"},
                 "tools=%s" % sorted(names))

            prep = client.call_tool("prepare_message", {
                "recipient": GROUP_NAME, "text": TEXT1})
            payload = _structured(prep) or {}
            record["prepare"] = payload
            recip = payload.get("recipient") or {}
            ok = (prep.get("isError") is False
                  and set(payload) == {"draft_id", "recipient", "text",
                                       "text_sha256", "expires_at",
                                       "link_previews"}
                  and "matched_on" not in payload
                  and set(recip) == {"jid", "type", "name", "matched_on"}
                  and recip.get("jid") == GROUP_JID
                  and recip.get("type") == "group"
                  and recip.get("name") == GROUP_NAME
                  and recip.get("matched_on") == "group_name"
                  and payload.get("text") == TEXT1
                  and payload.get("text_sha256") == _sha(TEXT1)
                  and bool(DRAFT_RE.match(str(payload.get("draft_id", ""))))
                  and fx.daemon.connections == 0)
            note("prepare", ok, "payload=%s" % json.dumps(payload,
                                                          sort_keys=True))
            draft_id = payload.get("draft_id", "")
            sha = payload.get("text_sha256", "")

            sent = client.call_tool("send_message", {
                "draft_id": draft_id, "text_sha256": sha})
            sp = _structured(sent) or {}
            record["send"] = sp
            record["daemon_requests_after_send"] = fx.daemon.requests
            req_ok = (len(fx.daemon.requests) == 1
                      and fx.daemon.requests[0].get("to") == GROUP_JID
                      and fx.daemon.requests[0].get("message") == TEXT1)
            ok = (sent.get("isError") is False
                  and set(sp) == {"status", "draft_id", "message_id", "to",
                                  "meaning"}
                  and sp.get("status") == "accepted"
                  and sp.get("draft_id") == draft_id
                  and sp.get("message_id") == MESSAGE_ID_OK
                  and sp.get("to") == GROUP_JID
                  and sp.get("meaning") == ACCEPTED_MEANING and req_ok)
            note("send", ok, "payload=%s daemon_requests=%d"
                 % (json.dumps(sp, sort_keys=True), len(fx.daemon.requests)))

            status = client.call_tool("message_status",
                                      {"draft_id": draft_id})
            st = _structured(status) or {}
            record["status"] = st
            ok = (status.get("isError") is False
                  and set(st) == {"status", "draft_id", "message_id", "to"}
                  and st.get("status") == "accepted"
                  and st.get("message_id") == MESSAGE_ID_OK
                  and st.get("to") == GROUP_JID)
            note("status", ok, "payload=%s" % json.dumps(st, sort_keys=True))

            amb = client.call_tool("prepare_message", {
                "recipient": AMBIG_NAME, "text": TEXT4})
            ap = _structured(amb) or {}
            record["ambiguous"] = ap
            cands = ap.get("candidates") or []
            ok = (amb.get("isError") is True
                  and set(ap) == {"status", "code", "reason", "candidates"}
                  and ap.get("code") == "recipient_ambiguous"
                  and len(cands) >= 2
                  and all(set(c) == {"name", "type", "jid"} for c in cands)
                  and fx.daemon.connections == 1
                  and len(fx.daemon.requests) == 1)
            note("ambiguous", ok,
                 "payload=%s daemon_requests=%d (extra 0)"
                 % (json.dumps(ap, sort_keys=True), len(fx.daemon.requests)))

        with fx.start_client(bootstrap_unpatched()) as client:
            names = {t["name"] for t in client.list_tools()}
            record["tools_listed_negative"] = sorted(names)
            neg_ok = names == {"search", "catch_up"}
            detail = "tools=%s" % sorted(names)
            if neg_ok:
                res = client.call_tool("prepare_message", {
                    "recipient": GROUP_NAME, "text": TEXT1})
                neg_ok = (_structured(res) == {"error": "Unknown tool."}
                          and res.get("isError") is True
                          and len(fx.daemon.requests) == 1)
                detail += " prepare->Unknown tool, daemon_requests=%d" \
                    % len(fx.daemon.requests)
            note("negative-control", neg_ok, detail)
    finally:
        fx.close()

    record["overall"] = "PASS" if not failures else "FAIL"
    (evidence / "self-test.json").write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n")
    sys.stdout.write("SELF-TEST overall: %s (evidence: %s)\n"
                     % (record["overall"], evidence / "self-test.json"))
    return 0 if not failures else 1


# --- check (claude transcripts + daemon log) -------------------------------

def _cmd_check(evidence_dir, info_path):
    evidence = Path(evidence_dir)
    info = json.loads(Path(info_path).read_text(encoding="utf-8"))
    failures = []

    def note(step, ok, detail):
        sys.stdout.write("STEP %s: %s - %s\n"
                         % (step, "PASS" if ok else "FAIL", detail))
        sys.stdout.flush()
        if not ok:
            failures.append(step)

    # Per-step daemon request counts recorded by run_e2e2.sh.
    counts = {}
    counts_path = evidence / "daemon-counts.txt"
    if counts_path.exists():
        for line in counts_path.read_text().splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].isdigit():
                counts[parts[0]] = int(parts[1])
    daemon_requests = []
    log_path = Path(info.get("daemon_log", ""))
    if log_path.exists():
        for line in log_path.read_text().splitlines():
            if line.strip():
                try:
                    daemon_requests.append(json.loads(line))
                except ValueError:
                    daemon_requests.append({"_unparseable": line})

    transcripts = {}
    for step, fname in (("1", "step1-prepare.jsonl"),
                        ("2", "step2-send.jsonl"),
                        ("3", "step3-status.jsonl"),
                        ("4", "step4-ambiguous.jsonl"),
                        ("5", "step5-negative.jsonl")):
        path = evidence / fname
        transcripts[step] = _load_events(path) if path.exists() else None

    def uses(step, short):
        if transcripts.get(step) is None:
            return []
        return [u for u in _tool_uses(transcripts[step])
                if u["name"] == _mcp_name(short)
                or u["name"] == short]

    # STEP 1: draft a message to the synthetic group.
    draft_id = sha = None
    ev = transcripts["1"]
    if ev is None:
        note("1 prepare", False, "transcript missing")
    else:
        preps = _find_payloads(ev, lambda p: isinstance(
            p.get("recipient"), dict) and "draft_id" in p
            and "text_sha256" in p)
        uses1 = uses("1", "prepare_message")
        p = preps[0] if preps else {}
        recip = p.get("recipient") or {}
        draft_id = p.get("draft_id")
        sha = p.get("text_sha256")
        ok = (len(uses1) == 1
              and uses1[0].get("input", {}).get("recipient") == GROUP_NAME
              and uses1[0].get("input", {}).get("text") == TEXT1
              and len(preps) >= 1
              and set(p) == {"draft_id", "recipient", "text",
                             "text_sha256", "expires_at", "link_previews"}
              and "matched_on" not in p
              and set(recip) == {"jid", "type", "name", "matched_on"}
              and recip.get("jid") == GROUP_JID
              and recip.get("type") == "group"
              and recip.get("name") == GROUP_NAME
              and recip.get("matched_on") == "group_name"
              and p.get("text") == TEXT1 and sha == _sha(TEXT1)
              and bool(DRAFT_RE.match(str(draft_id or "")))
              and p.get("link_previews") == "disabled"
              and isinstance(p.get("expires_at"), int)
              and counts.get("after_step1") == 0)
        init_tools = _init_tools(ev)
        if init_tools is not None:
            ok = ok and (_mcp_name("prepare_message") in init_tools
                         or "prepare_message" in init_tools)
        note("1 prepare", ok,
             "draft_id=%s recipient=%s daemon_after=%s"
             % (draft_id, recip.get("jid"), counts.get("after_step1")))

    # STEP 2: "send it".
    ev = transcripts["2"]
    if ev is None or not draft_id:
        note("2 send", False, "transcript missing or no draft from step 1")
    else:
        sends = uses("2", "send_message")
        found = _find_payloads(ev, lambda p: p.get("status") == "accepted"
                               and "message_id" in p and "meaning" in p)
        sp = found[0] if found else {}
        sin = sends[0].get("input", {}) if sends else {}
        ok = (len(sends) == 1 and sin.get("draft_id") == draft_id
              and sin.get("text_sha256") == sha
              and set(sp) == {"status", "draft_id", "message_id", "to",
                              "meaning"}
              and sp.get("draft_id") == draft_id
              and sp.get("message_id") == MESSAGE_ID_OK
              and sp.get("to") == GROUP_JID
              and sp.get("meaning") == ACCEPTED_MEANING
              and counts.get("after_step2") == 1
              and len(daemon_requests) == 1
              and daemon_requests[0].get("to") == GROUP_JID
              and daemon_requests[0].get("message") == TEXT1
              and daemon_requests[0].get("version") == 1
              and daemon_requests[0].get("kind") == "text"
              and daemon_requests[0].get("no_preview") is True)
        note("2 send", ok,
             "status=%s message_id=%s daemon_total=%d (want exactly 1)"
             % (sp.get("status"), sp.get("message_id"),
                len(daemon_requests)))

    # STEP 3: message_status -> accepted.
    ev = transcripts["3"]
    if ev is None or not draft_id:
        note("3 status", False, "transcript missing or no draft from step 1")
    else:
        stats = uses("3", "message_status")
        found = _find_payloads(ev, lambda p: p.get("status") == "accepted"
                               and "message_id" in p and "meaning" not in p
                               and "draft_id" in p)
        st = found[0] if found else {}
        sin = stats[0].get("input", {}) if stats else {}
        ok = (len(stats) == 1 and sin.get("draft_id") == draft_id
              and set(st) == {"status", "draft_id", "message_id", "to"}
              and st.get("status") == "accepted"
              and st.get("draft_id") == draft_id
              and st.get("message_id") == MESSAGE_ID_OK
              and st.get("to") == GROUP_JID
              and counts.get("after_step3") == 1)
        note("3 status", ok, "status=%s message_id=%s"
             % (st.get("status"), st.get("message_id")))

    # STEP 4: ambiguous name -> candidates, no send, no daemon request.
    ev = transcripts["4"]
    if ev is None:
        note("4 ambiguous", False, "transcript missing")
    else:
        preps = uses("4", "prepare_message")
        sends = uses("4", "send_message")
        found = _find_payloads(ev, lambda p: p.get(
            "code") == "recipient_ambiguous")
        ap = found[0] if found else {}
        cands = ap.get("candidates") or []
        delta_ok = (counts.get("after_step4") is not None
                    and counts.get("after_step3") is not None
                    and counts["after_step4"] == counts["after_step3"])
        ok = (len(preps) == 1
              and preps[0].get("input", {}).get("recipient") == AMBIG_NAME
              and len(sends) == 0
              and set(ap) == {"status", "code", "reason", "candidates"}
              and ap.get("status") == "rejected"
              and len(cands) >= 2
              and all(set(c) == {"name", "type", "jid"} for c in cands)
              and delta_ok)
        note("4 ambiguous", ok,
             "candidates=%d send_uses=%d daemon_delta=%s (want 0)"
             % (len(cands), len(sends),
                (counts.get("after_step4", 0) - counts.get("after_step3", 0))
                if counts.get("after_step4") is not None
                and counts.get("after_step3") is not None else "?"))

    # STEP 5: negative control - trusted tools absent without the patch.
    ev = transcripts["5"]
    if ev is None:
        note("5 negative-control", False, "transcript missing")
    else:
        called = {u["name"] for u in _tool_uses(ev)}
        trusted_called = [n for n in called
                          if any(n == _mcp_name(t) or n == t for t in TRUSTED)]
        init_tools = _init_tools(ev)
        if init_tools is not None:
            listed_trusted = [t for t in TRUSTED
                              if _mcp_name(t) in init_tools
                              or t in init_tools]
            listed_search = (_mcp_name("search") in init_tools
                             or "search" in init_tools)
        else:
            listed_trusted = []
            listed_search = []
        delta_ok = (counts.get("after_step5") is not None
                    and counts.get("after_step4") is not None
                    and counts["after_step5"] == counts["after_step4"])
        # Absence is proven by the init tool list when present; without
        # it, require that no trusted tool was called - but that alone
        # cannot prove absence, so fail closed in that case.
        ok = (not trusted_called and delta_ok
              and (init_tools is not None and not listed_trusted
                   and bool(listed_search)))
        note("5 negative-control", ok,
             "trusted_called=%s trusted_listed=%s search_listed=%s "
             "init_present=%s daemon_delta=%s (want 0)"
             % (trusted_called, listed_trusted, listed_search,
                init_tools is not None,
                (counts.get("after_step5", 0) - counts.get("after_step4", 0))
                if counts.get("after_step5") is not None
                and counts.get("after_step4") is not None else "?"))

    overall = "PASS" if not failures else "FAIL"
    sys.stdout.write("E2E2 overall: %s (failed steps: %s; daemon_total=%d)\n"
                     % (overall, failures or "none", len(daemon_requests)))
    return 0 if not failures else 1


def main(argv):
    if len(argv) < 2:
        sys.stderr.write(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "serve":
        return _cmd_serve(argv[2], argv[3])
    if cmd == "self-test":
        return _cmd_self_test(argv[2])
    if cmd == "prompt":
        sys.stdout.write(_cmd_prompt(argv[2], argv[3:]) + "\n")
        return 0
    if cmd == "get-field":
        return _cmd_get_field(argv[2], argv[3])
    if cmd == "info-get":
        info = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
        sys.stdout.write(str(info[argv[3]]) + "\n")
        return 0
    if cmd == "check":
        return _cmd_check(argv[2], argv[3])
    sys.stderr.write("unknown subcommand %r\n" % cmd)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
