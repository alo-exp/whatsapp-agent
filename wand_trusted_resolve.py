"""Recipient resolution for Trusted Session sends (spec §5).

Resolves a free-form recipient (JID, phone number, or name) against the
local wacli store without ever guessing: zero matches are
``recipient_unknown``, several distinct JIDs are ``recipient_ambiguous``
with the full candidate list, and exactly one eligible JID resolves.

Store access goes through ``private_store.open_store_readonly`` (imported
lazily, never ``whatsapp_read``); any ``StoreError`` -- including a missing
or non-private database or ``-wal``/``-shm`` sidecar -- becomes
``RecipientError(code="store_unavailable")`` so prepare is rejected and
nothing is sent or drafted.

``Recipient.matched_fields`` is a tuple (the frozen-dataclass-friendly form
of the spec's list): non-empty, ordered by descending trust, containing
``"jid"`` for direct-JID input and ``"phone"`` for direct-phone input.
``matched_on`` is its first element, i.e. the highest-trust field in the
order alias > system_name > full_name > first_name > group_name >
chat_name > push_name > business_name.
"""
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass

# §5.3 grammar (anchored via fullmatch, case-sensitive, exactly one "@").
_DM_RE = re.compile(r"[0-9]{5,20}@s\.whatsapp\.net")
_GROUP_RE = re.compile(r"[0-9]+(-[0-9]+)?@g\.us")
# §5.2 phone classification; "." is deliberately excluded.
_PHONE_RE = re.compile(r"\+?[0-9 ()-]+")

SCAN_CAP = 50000

# Descending trust order (§4.1 / brief). "jid"/"phone" only ever appear alone.
TRUST_ORDER = ("alias", "system_name", "full_name", "first_name",
               "group_name", "chat_name", "push_name", "business_name")
_TRUST_INDEX = {name: i for i, name in enumerate(TRUST_ORDER)}

# §5.6a (owner decision, val4 F2 Option 2): in BOTH modes a name match
# is refused when its matched-field set holds ONLY self-chosen fields
# (push_name, business_name, DM chats.name): nothing is sent or drafted
# and the rejection carries that candidate so the owner can re-instruct
# by phone number, JID or saved contact name, which then proceeds with
# no further prompt. A group chats.name is NOT self-chosen (Finding 5),
# tracked internally as group_chat_name and mapped back to chat_name.
_SELF_CHOSEN = frozenset(("dm_chat_name", "push_name", "business_name"))
_PUBLIC_FIELD = {"dm_chat_name": "chat_name", "group_chat_name": "chat_name"}


class RecipientError(Exception):
    """Recipient resolution failure with a pinned ``code``.

    ``code`` is one of recipient_unknown, recipient_ambiguous,
    recipient_unsupported, recipient_invalid, recipient_unverified_name,
    left_group, store_unavailable. ``reason`` is a short machine-readable
    detail (e.g. "scan_limit", "chats_only_group") or "". ``candidates``
    is a list of {"name", "type", "jid"} dicts, populated for
    recipient_ambiguous (every candidate) and for
    recipient_unverified_name (the single candidate, also carrying its
    "matched_on" field).
    """

    def __init__(self, code, reason="", candidates=None):
        self.code = code
        self.reason = reason or ""
        self.candidates = list(candidates) if candidates else []
        super().__init__(self.reason and "%s: %s" % (code, self.reason) or code)


@dataclass(frozen=True)
class Recipient:
    jid: str
    type: str  # "dm" | "group"
    name: str
    matched_on: str
    matched_fields: tuple = ()

    def __post_init__(self):
        # Normalise any sequence to a tuple; order by descending trust so
        # matched_on is always matched_fields[0] for trusted-field sets.
        fields = tuple(_PUBLIC_FIELD.get(f, f)
                       for f in (self.matched_fields or ()))
        if fields and fields != ("jid",) and fields != ("phone",):
            fields = tuple(sorted(set(fields),
                                   key=lambda f: _TRUST_INDEX.get(f, len(TRUST_ORDER))))
        object.__setattr__(self, "matched_fields", fields)


def _norm(value):
    """§5.6 comparison form, applied identically to input and stored values."""
    return unicodedata.normalize("NFC", value).strip().casefold()


def _is_supported(jid):
    return isinstance(jid, str) and bool(_DM_RE.fullmatch(jid) or _GROUP_RE.fullmatch(jid))


def _type_of(jid):
    return "group" if jid.endswith("@g.us") else "dm"


def parse_jid(text):
    """Validate JID grammar only (§5.3); make no store lookup.

    Returns the trimmed JID. Blank/non-string input is
    ``recipient_invalid``; anything with ``@`` that is not a DM or group
    JID is ``recipient_unsupported`` (before any lookup).
    """
    if not isinstance(text, str) or not text.strip():
        raise RecipientError("recipient_invalid", "empty")
    candidate = text.strip()
    if _DM_RE.fullmatch(candidate) or _GROUP_RE.fullmatch(candidate):
        return candidate
    raise RecipientError("recipient_unsupported", "unsupported_jid")


def _check_deadline(deadline):
    if deadline is not None and time.monotonic() > deadline:
        raise RecipientError("store_unavailable", "deadline")


def _open_store(store_path, deadline):
    """Open via private_store (lazily imported); map every failure closed."""
    try:
        import private_store
    except Exception:
        raise RecipientError("store_unavailable", "store_module_unavailable") from None
    try:
        return private_store.open_store_readonly(store_path, deadline=deadline)
    except private_store.StoreError:
        raise RecipientError("store_unavailable", "store_unavailable") from None
    except RecipientError:
        raise
    except Exception:
        raise RecipientError("store_unavailable", "store_unavailable") from None


def _display_name(conn, jid):
    """Best human-readable name for a candidate, or "" if none is stored."""
    if _type_of(jid) == "group":
        row = conn.execute("SELECT name FROM groups WHERE jid=?", (jid,)).fetchone()
        if row is not None:
            value = _nonblank(row[0])
            if value:
                return value
    else:
        row = conn.execute(
            "SELECT full_name, system_name, first_name, push_name, business_name "
            "FROM contacts WHERE jid=?", (jid,)).fetchone()
        if row is not None:
            for value in row:
                found = _nonblank(value)
                if found:
                    return found
    row = conn.execute("SELECT name FROM chats WHERE jid=?", (jid,)).fetchone()
    if row is not None:
        return _nonblank(row[0]) or ""
    return ""


def _nonblank(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except (UnicodeDecodeError, ValueError):
            return ""
    return str(value).strip()


def _eligibility(conn, jid):
    """§5.4 eligibility for a grammar-valid JID.

    Returns (type, display_name) when eligible; otherwise raises the
    specific RecipientError (left_group / recipient_unsupported for a
    chats-only group / recipient_unknown).
    """
    typ = _type_of(jid)
    if typ == "group":
        row = conn.execute("SELECT left_at FROM groups WHERE jid=?", (jid,)).fetchone()
        if row is not None:
            if row[0] is not None:
                raise RecipientError("left_group", "left_group")
            return typ, _display_name(conn, jid)
        chat = conn.execute("SELECT 1 FROM chats WHERE jid=?", (jid,)).fetchone()
        if chat is not None:
            raise RecipientError("recipient_unsupported", "chats_only_group")
        raise RecipientError("recipient_unknown", "unknown")
    row = conn.execute("SELECT 1 FROM contacts WHERE jid=?", (jid,)).fetchone()
    if row is not None:
        return typ, _display_name(conn, jid)
    row = conn.execute(
        "SELECT 1 FROM chats WHERE jid=? AND kind='dm'", (jid,)).fetchone()
    if row is not None:
        return typ, _display_name(conn, jid)
    raise RecipientError("recipient_unknown", "unknown")


def _eligible_or_none(conn, jid):
    """(type, display) if grammar-valid and eligible, else None (§5.4)."""
    if not _is_supported(jid):
        return None
    try:
        return _eligibility(conn, jid)
    except RecipientError:
        return None


def _finish(conn, found):
    """Turn {jid: matched_fields} into a Recipient or the §5.7 outcome.

    ``found`` maps distinct JIDs to their matched-field tuple. Eligibility
    (§5.4) has already been applied by the caller. A unique match made
    only on self-chosen fields is refused in both modes (§5.6a).
    """
    if not found:
        raise RecipientError("recipient_unknown", "unknown")
    if len(found) > 1:
        candidates = []
        for jid in sorted(found):
            typ = _type_of(jid)
            candidates.append({"name": _display_name(conn, jid),
                               "type": typ, "jid": jid})
        raise RecipientError("recipient_ambiguous", "ambiguous", candidates)
    jid = next(iter(found))
    raw_fields = found[jid]
    fields = tuple(dict.fromkeys(_PUBLIC_FIELD.get(f, f) for f in raw_fields))
    if set(raw_fields) <= _SELF_CHOSEN:
        candidate = {"name": _display_name(conn, jid), "type": _type_of(jid),
                     "jid": jid, "matched_on": fields[0]}
        raise RecipientError("recipient_unverified_name", "unverified_name",
                             [candidate])
    recipient = Recipient(jid=jid, type=_type_of(jid), name=_display_name(conn, jid),
                          matched_on=fields[0], matched_fields=fields)
    return recipient


def _resolve_jid_path(store_path, jid, deadline):
    conn = _open_store(store_path, deadline)
    try:
        _check_deadline(deadline)
        typ, name = _eligibility(conn, jid)
        return Recipient(jid=jid, type=typ, name=name,
                         matched_on="jid", matched_fields=("jid",))
    except RecipientError:
        raise
    except (sqlite3.Error, OverflowError, ValueError, TypeError):
        raise RecipientError("store_unavailable", "store_unavailable") from None
    finally:
        _close(conn)


def _close(conn):
    try:
        conn.close()
    except Exception:
        pass


def _digits(text):
    return "".join(ch for ch in text if "0" <= ch <= "9")


def _resolve_phone(store_path, digits, deadline):
    conn = _open_store(store_path, deadline)
    try:
        _check_deadline(deadline)
        found = {}
        # Direct candidate first (§5.5), then contacts.phone matches.
        direct = digits + "@s.whatsapp.net"
        if _eligible_or_none(conn, direct) is not None:
            found[direct] = ("phone",)
        rows = conn.execute("SELECT jid, phone FROM contacts").fetchall()
        for jid, phone in rows:
            if phone is None or not _is_supported(jid) or _type_of(jid) != "dm":
                continue
            if _digits(_nonblank(phone)) == digits and jid not in found:
                if _eligible_or_none(conn, jid) is not None:
                    found[jid] = ("phone",)
        return _finish(conn, found)
    except RecipientError:
        raise
    except (sqlite3.Error, OverflowError, ValueError, TypeError):
        raise RecipientError("store_unavailable", "store_unavailable") from None
    finally:
        _close(conn)


def _resolve_name(store_path, target_text, deadline):
    target = _norm(target_text)
    conn = _open_store(store_path, deadline)
    try:
        _check_deadline(deadline)
        matches = {}
        counted = [0]

        def consider(jid, field, value):
            if value is None or not isinstance(jid, str) or not jid:
                return
            if isinstance(value, bytes):
                try:
                    value = value.decode("utf-8")
                except (UnicodeDecodeError, ValueError):
                    return
            normed = _norm(str(value))
            if not normed:
                return
            counted[0] += 1
            if counted[0] > SCAN_CAP:
                raise RecipientError("recipient_unknown", "scan_limit")
            if counted[0] % 1000 == 0:
                _check_deadline(deadline)
            if normed == target:
                matches.setdefault(jid, set()).add(field)

        # §5.6 sources. Eligibility (§5.4) is applied to matches below.
        for jid, name in conn.execute(
                "SELECT jid, name FROM groups WHERE left_at IS NULL"):
            consider(jid, "group_name", name)
        for jid, kind, name in conn.execute(
                "SELECT jid, kind, name FROM chats WHERE kind IN ('dm', 'group')"):
            consider(jid, "dm_chat_name" if kind == "dm" else "group_chat_name",
                     name)
        contact_fields = ("full_name", "first_name", "push_name",
                          "business_name", "system_name")
        for row in conn.execute(
                "SELECT jid, full_name, first_name, push_name, business_name, "
                "system_name FROM contacts"):
            jid = row[0]
            if not isinstance(jid, str) or _type_of(jid) != "dm":
                continue
            for field, value in zip(contact_fields, row[1:]):
                consider(jid, field, value)
        for jid, alias in conn.execute(
                "SELECT a.jid, a.alias FROM contact_aliases a "
                "JOIN contacts c ON c.jid = a.jid"):
            if not isinstance(jid, str) or _type_of(jid) != "dm":
                continue
            consider(jid, "alias", alias)

        # Every candidate JID must pass §5.3 + §5.4 before it counts.
        found = {}
        for jid, fields in matches.items():
            if _eligible_or_none(conn, jid) is None:
                continue
            ordered = tuple(sorted(
                fields,
                key=lambda f: _TRUST_INDEX.get(
                    _PUBLIC_FIELD.get(f, f), len(TRUST_ORDER))))
            found[jid] = ordered
        return _finish(conn, found)
    except RecipientError:
        raise
    except (sqlite3.Error, OverflowError, ValueError, TypeError):
        raise RecipientError("store_unavailable", "store_unavailable") from None
    finally:
        _close(conn)


def resolve(store_path, recipient, *, skip_draft=False, deadline=None):
    """Resolve ``recipient`` (JID, phone, or name) to a single Recipient.

    Classification follows §5.2 after trimming: containing "@" means JID,
    a phone-shaped string with 8-15 digits means phone, anything else is a
    name. The §5.6a unverified-name refusal applies in both modes;
    ``skip_draft`` is still accepted but no longer scopes it.
    ``deadline`` is an optional time.monotonic() deadline; once passed,
    resolution fails closed as store_unavailable.
    """
    if not isinstance(recipient, str) or not recipient.strip():
        raise RecipientError("recipient_invalid", "empty")
    text = recipient.strip()
    if "@" in text:
        jid = parse_jid(text)
        _check_deadline(deadline)
        return _resolve_jid_path(store_path, jid, deadline)
    if _PHONE_RE.fullmatch(text):
        digits = _digits(text)
        if 8 <= len(digits) <= 15:
            _check_deadline(deadline)
            return _resolve_phone(store_path, digits, deadline)
    _check_deadline(deadline)
    return _resolve_name(store_path, text, deadline)


def check_eligible(store_path, jid, *, deadline=None):
    """Re-run §5.3/§5.4 eligibility for ``jid`` (used again at send time)."""
    parsed = parse_jid(jid)
    _check_deadline(deadline)
    return _resolve_jid_path(store_path, parsed, deadline)
