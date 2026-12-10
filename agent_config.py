"""Fail-closed configuration shared by the local receiver and collector."""
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


class ConfigError(ValueError):
    """A fixed, safe-to-display configuration error."""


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


def load_config(path=None):
    """Read explicit, environment-selected, or adjacent configuration.

    Relative setting paths are rejected; no store or chat scope is inferred.
    The allowlist itself is validated separately by the collector.
    """
    if path is None:
        path = os.environ.get('WHATSAPP_AGENT_CONFIG',
                              str(Path(__file__).with_name('agent-config.json')))
    try:
        config_path = Path(path).expanduser()
        data = json.loads(config_path.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError, RuntimeError):
        raise ConfigError('Configuration unavailable or malformed.') from None
    required = {'store', 'wacli', 'allowlist', 'allowlist_sha256',
                'monitoring_dir', 'acknowledgment_owner'}
    optional = {'storage_limit_bytes', 'expected_groups', 'expected_direct_chats'}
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
    return Settings(store=store, wacli=wacli, allowlist=allowlist,
                    allowlist_sha256=sha.lower(), monitoring_dir=monitoring,
                    acknowledgment_owner=owner, storage_limit_bytes=budget,
                    **counts)
