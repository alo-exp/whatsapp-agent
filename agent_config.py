"""Fail-closed configuration shared by the local receiver and collector."""
import hashlib
import json
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional


# Single definition of what the collector and the read-only MCP server may see:
# one chat identifier grammar, one exclusion predicate and one body expression.
JID_PATTERN = r'[^@\s]+@(g\.us|s\.whatsapp\.net)'
EXCLUSIONS_SQL = ('deleted_at IS NULL AND COALESCE(revoked,0)=0 '
                  'AND COALESCE(deleted_for_me,0)=0')
BODY_SQL = "COALESCE(NULLIF(display_text,''),NULLIF(text,''),media_caption,'')"


def scope_where(count):
    """SQL predicate (with `count` jid placeholders) for pinned, non-excluded rows."""
    return 'chat_jid IN (' + ','.join('?' for _ in range(count)) + ') AND ' + EXCLUSIONS_SQL


class ConfigError(ValueError):
    """A fixed, safe-to-display configuration error."""


class ScopeError(ConfigError):
    """Pinned scope validation failure with a fixed safe message."""


@dataclass(frozen=True)
class GuardedCSVReceiver:
    policy_file: Path
    policy_sha256: str
    receiver_sha256: str
    text_approval_inbox: Optional[Path] = None


@dataclass(frozen=True)
class TrustedSession:
    enabled: bool
    host_uuid_sha256: str
    journal_dir: Path
    skip_draft: bool = False


@dataclass(frozen=True)
class Settings:
    store: Path
    wacli: str
    allowlist: Path
    allowlist_sha256: str
    monitoring_dir: Path
    acknowledgment_owner: str
    storage_limit_bytes: Optional[int] = 5 * 1024 ** 3
    expected_groups: Optional[int] = None
    expected_direct_chats: Optional[int] = None
    guarded_csv_receiver: Optional[GuardedCSVReceiver] = None
    trusted_session: Optional[TrustedSession] = None
    config_source: Optional[Path] = field(default=None, compare=False)
    config_sha256: Optional[str] = field(default=None, compare=False)


def _absolute(value):
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        raise ConfigError('Configuration path invalid.')
    try:
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ConfigError('Configuration paths must be absolute.')
        return Path(os.path.normpath(str(path)))
    except (OSError, RuntimeError, ValueError):
        raise ConfigError('Configuration path invalid.') from None


def _resolved(path):
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        raise ConfigError('Configuration path invalid.') from None


def load_config(path=None, *, allow_archive_job=False):
    """Read explicit, environment-selected, or adjacent configuration.

    Relative setting paths are rejected; no store or chat scope is inferred.
    The allowlist itself is validated separately by the collector.
    """
    if path is None:
        path = os.environ.get('WHATSAPP_AGENT_CONFIG',
                              str(Path(__file__).with_name('agent-config.json')))
    try:
        config_path = Path(path).expanduser()
        raw = config_path.read_bytes()
        decoded = raw.decode("utf-8")
    except (OSError, ValueError, TypeError, RuntimeError):
        raise ConfigError('Configuration unavailable or malformed.') from None
    settings = parse_config(decoded, allow_archive_job=allow_archive_job)
    if settings.guarded_csv_receiver is not None:
        return replace(settings, config_source=config_path.absolute(), config_sha256=hashlib.sha256(raw).hexdigest())
    return settings


def parse_config(raw, *, allow_archive_job=False):
    """Validate a previously acquired settings snapshot without reopening it."""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise ConfigError('Configuration unavailable or malformed.') from None
    required = {'store', 'wacli', 'allowlist', 'allowlist_sha256',
                'monitoring_dir', 'acknowledgment_owner'}
    optional = {'storage_limit_bytes', 'expected_groups', 'expected_direct_chats', 'guarded_csv_receiver', 'trusted_session'}
    if isinstance(data, dict) and 'archive_job_only' in data:
        if not allow_archive_job or data['archive_job_only'] is not True:
            raise ConfigError('Archive-job configuration cannot be used here.')
        optional.add('archive_job_only')
    if not isinstance(data, dict) or not required <= data.keys() or data.keys() - required - optional:
        raise ConfigError('Configuration fields invalid.')
    store = _absolute(data['store'])
    wacli = str(_absolute(data['wacli']))
    allowlist = _absolute(data['allowlist'])
    monitoring = _absolute(data['monitoring_dir'])
    if store.is_symlink():
        raise ConfigError('Private store must not be a symlink.')
    real_store, real_monitoring = _resolved(store), _resolved(monitoring)
    if real_store == real_monitoring or real_store not in real_monitoring.parents:
        raise ConfigError('Monitoring directory must be inside the private store.')
    source = Path(__file__).resolve().parent
    for private_path in (store, monitoring, allowlist):
        if any(candidate == source or source in candidate.parents
               for candidate in (private_path, _resolved(private_path))):
            raise ConfigError('Private data paths must be outside the source directory.')
    budget = data.get('storage_limit_bytes', 5 * 1024 ** 3)
    if budget is not None and (type(budget) is not int or budget <= 0):
        raise ConfigError('Storage budget must be a positive integer or null.')
    sha = data['allowlist_sha256']
    if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', sha):
        raise ConfigError('Allowlist digest invalid.')
    owner = data['acknowledgment_owner']
    if not isinstance(owner, str) or not owner.strip() or owner != owner.strip():
        raise ConfigError('Acknowledgment owner invalid.')
    counts = {}
    for key in ('expected_groups', 'expected_direct_chats'):
        value = data.get(key)
        if key in data and (type(value) is not int or value < 0):
            raise ConfigError('Expected scope counts must be nonnegative integers.')
        counts[key] = value
    guarded = None
    if 'guarded_csv_receiver' in data:
        value = data['guarded_csv_receiver']
        keys = {'policy_file', 'policy_sha256', 'receiver_sha256'}
        if (not isinstance(value, dict) or not keys <= value.keys()
                or value.keys() - keys - {"text_approval_inbox"}
                or any(not isinstance(value[k], str) or not re.fullmatch(r'[0-9a-f]{64}', value[k])
                       for k in ('policy_sha256', 'receiver_sha256'))
                or data.get('archive_job_only')):
            raise ConfigError('Invalid guarded receiver configuration.')
        policy = _absolute(value['policy_file'])
        if source in _resolved(policy).parents or _resolved(policy) == source:
            raise ConfigError('Guarded policy must be outside the source directory.')
        inbox = _absolute(value["text_approval_inbox"]) if "text_approval_inbox" in value else None
        if inbox is not None:
            real_inbox = _resolved(inbox)
            if (real_inbox in (source, real_store) or source in real_inbox.parents
                    or real_store in real_inbox.parents):
                raise ConfigError("Owner approval inbox must be outside the source directory and paired store.")
        guarded = GuardedCSVReceiver(policy, value['policy_sha256'], value['receiver_sha256'], inbox)
    trusted = None
    if 'trusted_session' in data:
        value = data['trusted_session']
        tkeys = {'enabled', 'host_uuid_sha256', 'journal_dir'}
        if (not isinstance(value, dict) or not tkeys <= value.keys()
                or value.keys() - tkeys - {'skip_draft'}
                or type(value['enabled']) is not bool
                or not isinstance(value['host_uuid_sha256'], str)
                or not re.fullmatch(r'[0-9a-f]{64}', value['host_uuid_sha256'])
                or ('skip_draft' in value and type(value['skip_draft']) is not bool)):
            raise ConfigError('Invalid trusted session configuration.')
        journal_dir = _absolute(value['journal_dir'])
        real_journal = _resolved(journal_dir)
        if real_journal == source or source in real_journal.parents:
            raise ConfigError('Trusted journal must be outside the source directory.')
        if real_journal == real_store:
            raise ConfigError('Trusted journal must not equal the store directory.')
        trusted = TrustedSession(value['enabled'], value['host_uuid_sha256'], journal_dir,
                                 value.get('skip_draft', False))
    return Settings(store=store, wacli=wacli, allowlist=allowlist,
                    allowlist_sha256=sha.lower(), monitoring_dir=monitoring,
                    acknowledgment_owner=owner, storage_limit_bytes=budget, guarded_csv_receiver=guarded,
                    trusted_session=trusted,
                    **counts)

def load_scope(settings):
    """Validate pinned bytes and exact, unique, nonempty chat identifiers."""
    try:
        raw = settings.allowlist.read_bytes()
    except OSError:
        raise ScopeError('Allowlist unavailable.') from None
    return parse_scope(settings, raw)


def parse_scope(settings, raw):
    """Validate previously acquired pinned scope bytes without reopening them."""
    if hashlib.sha256(raw).hexdigest() != settings.allowlist_sha256:
        raise ScopeError('Pinned allowlist changed; explicit scope review required.')
    try:
        data = json.loads(raw)
        entries = data['entries']
        if not isinstance(entries, list) or not entries:
            raise ValueError
        jids = set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError
            jid, name = entry.get('jid'), entry.get('name')
            if (not isinstance(jid, str) or
                not re.fullmatch(JID_PATTERN, jid) or
                jid in jids or not isinstance(name, str) or not name.strip()):
                raise ValueError
            jids.add(jid)
    except (ValueError, TypeError, KeyError):
        raise ScopeError('Allowlist entries invalid or empty.') from None
    groups = sum(jid.endswith('@g.us') for jid in jids)
    direct = sum(jid.endswith('@s.whatsapp.net') for jid in jids)
    if ((settings.expected_groups is not None and groups != settings.expected_groups) or
        (settings.expected_direct_chats is not None and direct != settings.expected_direct_chats)):
        raise ScopeError('Allowlist counts differ from configured scope.')
    return entries
