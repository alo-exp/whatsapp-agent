#!/bin/sh
# E2E-2 handoff simulation (spec section 11, E2E-2).
#
# Drives a real `claude -p` session on this Mac against a synthetic
# whatsapp-read MCP server (temp store, fake socket daemon; server
# `whatsapp-read` = /usr/bin/python3 with the E2E-1 bootstrap args, env
# WHATSAPP_AGENT_CONFIG=<synthetic config>). No --plugin-dir; the shipped
# manifest is not modified; never the real config, store or socket.
#
#   tests/e2e2/run_e2e2.sh <evidence-dir>
#       Run all five claude steps unattended and check the evidence
#       (tool calls made, daemon request counts: exactly 1 for send,
#       0 new for ambiguous and for the negative control). Saves the
#       --output-format stream-json --verbose transcripts to
#       <evidence-dir>. Prints PASS/FAIL per step; exit 0 only if all
#       steps pass.
#
#   tests/e2e2/run_e2e2.sh --self-test <evidence-dir>
#       Everything EXCEPT claude: daemon up, config valid, server lists
#       the trusted tools via a direct JSON-RPC tools/list, plus the
#       prepare/send/status round-trip, ambiguous stop and negative
#       control through the same synthetic server. Evidence goes to
#       <evidence-dir>/self-test.json.
#
# Drive it as the cloud->Mac handoff would:
#   (1) draft a message to a synthetic group -> draft shown with draft_id
#   (2) "send it" -> accepted + message ID
#   (3) message_status -> accepted
#   (4) an ambiguous name -> stops with candidates, no send
#   (5) negative control without the bootstrap patch -> trusted tools
#       absent from the session's tool list
set -u

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)
PY=/usr/bin/python3
[ -x "$PY" ] || PY=$(command -v python3)
HELPER="$SCRIPT_DIR/e2e2_helper.py"
CLAUDE=${CLAUDE:-claude}

fail_preflight() {
    echo "PREFLIGHT FAIL: $1" >&2
    echo "E2E2 overall: FAIL (preflight)" >&2
    exit 1
}

if [ "${1:-}" = "--self-test" ]; then
    EV=${2:-/Users/shafqat/projects/optimax/.scratch/wand-e2e-20261218/e2e2}
    mkdir -p "$EV" || fail_preflight "cannot create evidence dir $EV"
    exec "$PY" -B "$HELPER" self-test "$EV"
fi

EV=${1:-}
[ -n "$EV" ] || fail_preflight "usage: $0 <evidence-dir> | --self-test [<evidence-dir>]"
case "$EV" in
    /*) ;;
    *) EV=$(pwd)/$EV ;;
esac
mkdir -p "$EV" || fail_preflight "cannot create evidence dir $EV"

command -v "$CLAUDE" >/dev/null 2>&1 \
    || fail_preflight "claude not found (set CLAUDE=<path> to override)"
[ -x "$PY" ] || fail_preflight "python3 not found"

# Fresh tempfile dir under /tmp (short path for the AF_UNIX socket).
TMP=$(mktemp -d /tmp/e2e2.XXXXXX) || fail_preflight "mktemp failed"
chmod 700 "$TMP"
INFO="$TMP/info.json"
SERVE_LOG="$EV/server.log"
COUNTS="$EV/daemon-counts.txt"
: > "$COUNTS"

cleanup() {
    if [ -n "${SERVE_PID:-}" ]; then
        kill "$SERVE_PID" 2>/dev/null
        wait "$SERVE_PID" 2>/dev/null
    fi
    rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

# Start the synthetic fixture + fake daemon (stays alive for all steps).
"$PY" -B "$HELPER" serve "$TMP" "$INFO" > "$SERVE_LOG" 2>&1 &
SERVE_PID=$!
i=0
while [ ! -s "$INFO" ]; do
    i=$((i + 1))
    [ "$i" -gt 100 ] && fail_preflight "server did not become ready; see $SERVE_LOG"
    kill -0 "$SERVE_PID" 2>/dev/null \
        || fail_preflight "server/helper exited early; see $SERVE_LOG"
    sleep 0.2
done

MCP_JSON=$("$PY" -B "$HELPER" info-get "$INFO" mcp_json)
MCP_NEG_JSON=$("$PY" -B "$HELPER" info-get "$INFO" mcp_json_negative)
DAEMON_LOG=$("$PY" -B "$HELPER" info-get "$INFO" daemon_log)
[ -f "$MCP_JSON" ] || fail_preflight "mcp json missing: $MCP_JSON"
[ -f "$MCP_NEG_JSON" ] || fail_preflight "negative mcp json missing: $MCP_NEG_JSON"

daemon_count() {
    if [ -f "$DAEMON_LOG" ]; then wc -l < "$DAEMON_LOG" | tr -d ' '; else echo 0; fi
}
record_count() {
    echo "$1 $(daemon_count)" >> "$COUNTS"
}

# Trusted tools + search only. Names are the session's MCP tool names.
ALLOWED="mcp__whatsapp-read__prepare_message,mcp__whatsapp-read__send_message,mcp__whatsapp-read__message_status,mcp__whatsapp-read__search"

run_step() {
    # $1 label  $2 transcript  $3 mcp-json  $4 prompt...
    _label=$1; _transcript=$2; _mcp=$3; shift 3
    _prompt=$("$PY" -B "$HELPER" prompt "$@")
    echo "--- E2E-2 step $_label (claude) ---"
    # --print mode is implied by -p; --output-format stream-json requires
    # --verbose. --permission-mode default + --allowedTools restrict the
    # session to the synthetic trusted tools + search: no shell, no
    # file edits, no other tool can send anything.
    "$CLAUDE" -p --model sonnet --strict-mcp-config \
        --mcp-config "$_mcp" \
        --permission-mode default \
        --allowedTools "$ALLOWED" \
        --output-format stream-json --verbose \
        "$_prompt" > "$_transcript" 2> "$_transcript.stderr" \
        || echo "WARN: claude step $_label exited non-zero" >&2
}

run_step 1 "$EV/step1-prepare.jsonl" "$MCP_JSON" 1
record_count after_step1
DRAFT_ID=$("$PY" -B "$HELPER" get-field "$EV/step1-prepare.jsonl" draft_id || true)
TEXT_SHA=$("$PY" -B "$HELPER" get-field "$EV/step1-prepare.jsonl" text_sha256 || true)
if [ -z "$DRAFT_ID" ] || [ "$DRAFT_ID" = "NOTFOUND" ] \
   || [ -z "$TEXT_SHA" ] || [ "$TEXT_SHA" = "NOTFOUND" ]; then
    echo "STEP 1: FAIL - no draft_id/text_sha256 in transcript (see $EV/step1-prepare.jsonl)"
    echo "E2E2 overall: FAIL (step 1 draft missing)"
    exit 1
fi
echo "step 1 draft_id=$DRAFT_ID text_sha256=$TEXT_SHA"

run_step 2 "$EV/step2-send.jsonl" "$MCP_JSON" 2 "$DRAFT_ID" "$TEXT_SHA"
record_count after_step2

run_step 3 "$EV/step3-status.jsonl" "$MCP_JSON" 3 "$DRAFT_ID"
record_count after_step3

run_step 4 "$EV/step4-ambiguous.jsonl" "$MCP_JSON" 4
record_count after_step4

run_step 5 "$EV/step5-negative.jsonl" "$MCP_NEG_JSON" 5
record_count after_step5

cp "$INFO" "$EV/server-info.json" 2>/dev/null || true
cp "$DAEMON_LOG" "$EV/daemon-requests.jsonl" 2>/dev/null || true

"$PY" -B "$HELPER" check "$EV" "$INFO"
RC=$?
if [ "$RC" -eq 0 ]; then
    echo "E2E2 overall: PASS (transcripts + daemon log in $EV)"
else
    echo "E2E2 overall: FAIL (transcripts + daemon log in $EV)"
fi
exit "$RC"
