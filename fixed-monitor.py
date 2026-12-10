"""Read-only WhatsApp snapshot collector with one cooperative durable owner.

No --owner means observation only. The owner label coordinates processes under
one OS account; it is not an authentication or security boundary. A pending
packet is acknowledged only after its external review has completed.
"""
import argparse
from contextlib import closing
import datetime
import fcntl
import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import uuid
from pathlib import Path

from agent_config import ConfigError, load_config


class CollectorError(RuntimeError):
    """A fixed, safe-to-display collection error."""


def timestamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def _check_file_stat(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
        stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise CollectorError('Private collector file invalid.')


def _check_existing_file(path):
    try:
        _check_file_stat(path.lstat())
        return True
    except FileNotFoundError:
        return False
    except OSError:
        raise CollectorError('Private collector file unavailable.') from None


def _open_private(path, flags):
    _check_existing_file(path)
    descriptor = None
    try:
        descriptor = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        _check_file_stat(os.fstat(descriptor))
        return descriptor
    except (OSError, CollectorError):
        if descriptor is not None:
            os.close(descriptor)
        raise CollectorError('Private collector file invalid.') from None


def _read_private(path):
    with os.fdopen(_open_private(path, os.O_RDONLY), 'rb') as handle:
        return handle.read()


def atomic(path, data):
    _check_existing_file(path)
    descriptor, name = tempfile.mkstemp(prefix='.' + path.name + '.', suffix='.tmp', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


def load_scope(settings):
    """Validate pinned bytes and exact, unique, nonempty chat identifiers."""
    try:
        raw = settings.allowlist.read_bytes()
    except OSError:
        raise CollectorError('Allowlist unavailable.') from None
    if digest(raw) != settings.allowlist_sha256:
        raise CollectorError('Pinned allowlist changed; explicit scope review required.')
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
                not re.fullmatch(r'[^@\s]+@(g\.us|s\.whatsapp\.net)', jid) or
                jid in jids or not isinstance(name, str) or not name.strip()):
                raise ValueError
            jids.add(jid)
    except (ValueError, TypeError, KeyError):
        raise CollectorError('Allowlist entries invalid or empty.') from None
    groups = sum(jid.endswith('@g.us') for jid in jids)
    direct = sum(jid.endswith('@s.whatsapp.net') for jid in jids)
    if ((settings.expected_groups is not None and groups != settings.expected_groups) or
        (settings.expected_direct_chats is not None and direct != settings.expected_direct_chats)):
        raise CollectorError('Allowlist counts differ from configured scope.')
    return entries


def _valid_event_ms(value):
    try:
        return type(value) in (int, float) and math.isfinite(value) and value > 0
    except OverflowError:
        return False


def receiver_health(settings):
    """Require authenticated continuous ownership and catch-up for this process."""
    store = settings.store
    if (store / 'PAUSED-FOR-RESTART').exists():
        raise CollectorError('User restart pause is active.')
    if store.is_symlink() or store.stat().st_mode & 0o777 != 0o700:
        raise CollectorError('Private store permissions changed.')
    try:
        environment = os.environ.copy()
        for key in ('WACLI_READONLY', 'WACLI_ACCOUNT', 'WACLI_EVENTS',
                    'WACLI_SYNC_MAX_MESSAGES', 'WACLI_SYNC_MAX_DB_SIZE'):
            environment.pop(key, None)
        environment.update(WACLI_STORE_DIR=str(store), WACLI_READONLY='1')
        doctor = json.loads(subprocess.check_output(
            [settings.wacli, '--store', str(store), '--read-only', '--json', 'doctor'],
            env=environment, stdin=subprocess.DEVNULL,
            text=True, stderr=subprocess.DEVNULL, timeout=30))['data']
        if (not doctor.get('authenticated') or doctor.get('session_revoked') or
            not doctor.get('lock_held')):
            raise CollectorError('Authenticated live store owner absent.')
        owners = []
        for line in subprocess.check_output(
                ['/bin/ps', '-axo', 'pid=,command='], text=True, timeout=10).splitlines():
            parts = line.split(None, 1)
            if len(parts) != 2:
                continue
            command = parts[1]
            if (command.startswith(settings.wacli + ' ') and
                ' --store ' + str(store) + ' ' in command):
                owners.append(parts)
        if (len(owners) != 1 or int(owners[0][0]) != doctor.get('lock_owner_pid') or
            'sync --follow --download-media' not in owners[0][1]):
            raise CollectorError('Exactly one continuous receiver is required.')
        connected, epoch, last_offline = False, None, None
        reconnect_start, candidate, reverse_start, terminal_ts = None, None, None, None
        terminal = {'disconnected', 'logged_out', 'temporary_ban', 'stream_replaced',
                    'connect_failure', 'client_outdated', 'stale_connection', 'stale',
                    'reconnecting', 'stopped', 'stopping'}
        with (store / 'sync-events.private.ndjson').open(encoding='utf-8') as events:
            for line in events:
                try:
                    event = json.loads(line)
                except ValueError:
                    candidate = None
                    continue
                if not isinstance(event, dict):
                    candidate = None
                    continue
                kind, event_ms = event.get('event'), event.get('ts')
                if not isinstance(kind, str) or (kind not in terminal and
                        kind not in ('connected', 'offline_sync_completed')):
                    candidate = None
                    continue
                valid_ms = _valid_event_ms(event_ms)
                if kind in terminal:
                    connected, epoch, last_offline = False, None, None
                    candidate, reverse_start = None, None
                    reconnect_start = (event_ms if kind == 'reconnecting' and valid_ms and
                                       (terminal_ts is None or event_ms >= terminal_ts) else None)
                    terminal_ts = event_ms if valid_ms else None
                elif not valid_ms:
                    connected, epoch, last_offline = False, None, None
                    reconnect_start, candidate, reverse_start = None, None, None
                elif kind == 'connected':
                    # SDK callbacks can finish catch-up before Connected. This is a
                    # conservative policy ceiling, not an upstream timing guarantee:
                    # only an adjacent pair in an explicit reconnect attempt qualifies.
                    reverse_start = (reconnect_start if candidate is not None and
                                     reconnect_start is not None and
                                     reconnect_start <= min(candidate, event_ms) and
                                     # The producer timestamps before serializing writes.
                                     # Live replay logged completion first with a +1 ms stamp.
                                     -1 <= event_ms - candidate <= 250 else None)
                    connected, epoch = True, event_ms
                    last_offline = candidate if reverse_start is not None else None
                    reconnect_start, candidate = None, None
                elif connected:
                    last_offline, candidate, reverse_start = event_ms, None, None
                else:
                    candidate = (event_ms if reconnect_start is not None and
                                 event_ms >= reconnect_start else None)
        if (not connected or not _valid_event_ms(epoch) or not _valid_event_ms(last_offline) or
            (last_offline < epoch and reverse_start is None)):
            raise CollectorError('Latest connection/offline catch-up evidence incomplete.')
        elapsed = subprocess.check_output(
            ['/bin/ps', '-p', owners[0][0], '-o', 'etime='], text=True, timeout=10).strip()
        days, clock = elapsed.split('-', 1) if '-' in elapsed else ('0', elapsed)
        seconds = int(days) * 86400 + sum(
            int(value) * 60 ** index for index, value in enumerate(reversed(clock.split(':'))))
        started = datetime.datetime.now(datetime.timezone.utc).timestamp() - seconds
        evidence_times = (epoch, last_offline) + ((reverse_start,) if reverse_start is not None else ())
        if any(event_ms / 1000 < started - 3 for event_ms in evidence_times):
            raise CollectorError('Connection event belongs to an earlier receiver process.')
        heartbeat_path = store / 'HEARTBEAT'
        heartbeat = heartbeat_path.read_text().strip() if heartbeat_path.exists() else None
    except CollectorError:
        raise
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        raise CollectorError('Receiver health evidence unavailable or invalid.') from None
    return {'receiver_pid': int(owners[0][0]), 'authenticated': True,
            'connected_event_ms': epoch, 'offline_sync_completed_ms': last_offline,
            'last_observed_activity': heartbeat, 'quiet_period_does_not_expire_scope': True}


class Collector:
    def __init__(self, db, private, entries, scope_sha, health,
                 acknowledgment_owner='primary'):
        self.db, self.private = Path(db), Path(private)
        self.entries, self.scope_sha, self.health = entries, scope_sha, health
        self.acknowledgment_owner = acknowledgment_owner
        self.jids = {entry['jid'] for entry in entries}
        self.names = {entry['jid']: entry['name'] for entry in entries}
        if not self.jids:
            raise CollectorError('Allowlist entries invalid or empty.')

    def _check_private(self):
        info = self.private.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or
            stat.S_IMODE(info.st_mode) != 0o700):
            raise CollectorError('Private collector directory must be mode 700 without symlinks.')

    def _state(self):
        path = self.private / 'state.json'
        state = json.loads(_read_private(path)) if _check_existing_file(path) else {
            'scope_sha': self.scope_sha, 'cursor': None, 'seen': [], 'last_ack_utc': None}
        if state['scope_sha'] != self.scope_sha:
            raise CollectorError('Cursor scope differs from pinned allowlist.')
        return state

    def _pending(self, state, health=None):
        pending = state['pending']
        if not re.fullmatch(r'batch-[0-9a-f]{32}\.json', pending['file']):
            raise CollectorError('Pending packet path invalid.')
        path = self.private / pending['file']
        raw = _read_private(path)
        if digest(raw) != pending['sha']:
            raise CollectorError('Pending packet changed.')
        packet = json.loads(raw)
        if any(message['chat_jid'] not in self.jids for message in packet['messages']):
            raise CollectorError('Packet contains out-of-scope chat.')
        metadata = {'status': 'pending_delivery', 'batch_id': pending['id'],
                    'packet': str(path), 'message_count': len(packet['messages']),
                    'has_more': packet['has_more'], 'health': health}
        return packet, metadata

    def run(self, limit=200, hours=24, ack=None, owner=None):
        if type(limit) is not int or type(hours) is not int or not 1 <= limit <= 200 or not 1 <= hours <= 168:
            raise ValueError('Limit 1..200 and bootstrap window 1..168 hours required.')
        if owner != self.acknowledgment_owner:
            if ack is not None:
                raise CollectorError('Acknowledgment requires the configured owner.')
            health = self.health()
            if not self.private.exists():
                return {'status': 'observer_idle', 'message_count': 0, 'health': health}
            self._check_private()
            state = self._state()
            if state.get('pending'):
                return self._pending(state, health)[1]
            return {'status': 'observer_idle', 'message_count': 0, 'health': health}
        os.umask(0o077)
        self.private.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._check_private()
        _check_existing_file(self.private / 'state.json')
        with os.fdopen(_open_private(self.private / 'LOCK', os.O_RDWR | os.O_CREAT), 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path, state = self.private / 'state.json', self._state()
            if ack is not None:
                pending = state.get('pending')
                if not pending or pending['id'] != ack:
                    raise CollectorError('Acknowledgment does not match the pending batch.')
                packet, _ = self._pending(state)
                seen = set(state['seen'])
                seen.update(message['chat_jid'] + '\0' + message['msg_id']
                            for message in packet['messages'])
                state.update({'cursor': pending['cursor_after'], 'seen': sorted(seen),
                              'last_ack_utc': pending['collected_at_utc']})
                state.pop('pending')
                atomic(path, state)
                return {'status': 'acknowledged', 'batch_id': ack,
                        'cursor': state['cursor'], 'message_count': len(packet['messages'])}
            health = self.health()
            if state.get('pending'):
                return self._pending(state, health)[1]
            with closing(sqlite3.connect(self.db.resolve().as_uri() + '?mode=ro', uri=True)) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute('PRAGMA query_only=ON')
                connection.execute('BEGIN')
                maximum = connection.execute('select coalesce(max(rowid),0) from messages').fetchone()[0]
                placeholders, jids = ','.join('?' for _ in self.jids), sorted(self.jids)
                columns = ("rowid,chat_jid,msg_id,ts,from_me,sender_name,"
                           "COALESCE(NULLIF(display_text,''),NULLIF(text,''),media_caption,'') AS body,"
                           "media_type,edited_ts")
                scope = (f'chat_jid IN ({placeholders}) AND deleted_at IS NULL '
                         'AND COALESCE(revoked,0)=0 AND COALESCE(deleted_for_me,0)=0')
                first = state['cursor'] is None
                cutoff = int(datetime.datetime.now(datetime.timezone.utc).timestamp() - hours * 3600)
                if first:
                    total = connection.execute(
                        f'select count(*) from messages where {scope} AND ts>=? AND rowid<=?',
                        (*jids, cutoff, maximum)).fetchone()[0]
                    sql = (f'SELECT * FROM (SELECT {columns},ROW_NUMBER() OVER('
                           f'PARTITION BY chat_jid ORDER BY ts DESC,rowid DESC) AS rank '
                           f'FROM messages WHERE {scope} AND ts>=? AND rowid<=?) '
                           'WHERE rank<=10 ORDER BY ts DESC,rowid DESC LIMIT ?')
                    rows = connection.execute(sql, (*jids, cutoff, maximum, limit)).fetchall()
                    after, more = maximum, False
                else:
                    rows = connection.execute(
                        f'SELECT {columns} FROM messages WHERE {scope} '
                        'AND rowid>? AND rowid<=? ORDER BY rowid ASC LIMIT ?',
                        (*jids, state['cursor'], maximum, limit)).fetchall()
                    after = rows[-1]['rowid'] if rows else maximum
                    more = bool(connection.execute(
                        f'SELECT 1 FROM messages WHERE {scope} AND rowid>? AND rowid<=? LIMIT 1',
                        (*jids, after, maximum)).fetchone())
                    total = None
                    if not more:
                        after = maximum
            messages, seen = [], set(state['seen'])
            for row in rows:
                if row['chat_jid'] + '\0' + row['msg_id'] in seen:
                    continue
                if first:
                    kind = 'baseline_recent'
                else:
                    previous = int(datetime.datetime.fromisoformat(state['last_ack_utc']).timestamp())
                    kind = 'newly_synced_historical' if row['ts'] < previous else 'new_since_previous_check'
                body = row['body'] or ''
                messages.append({'chat_jid': row['chat_jid'], 'chat_name': self.names[row['chat_jid']],
                                 'msg_id': row['msg_id'], 'rowid': row['rowid'],
                                 'sent_at_utc': datetime.datetime.fromtimestamp(row['ts'], datetime.timezone.utc).isoformat(),
                                 'from_me': bool(row['from_me']), 'sender_name': row['sender_name'],
                                 'text': body[:2000], 'text_truncated': len(body) > 2000,
                                 'media_type': row['media_type'], 'classification': kind})
            second = self.health()
            if (second['receiver_pid'] != health['receiver_pid'] or
                second.get('connected_event_ms') != health.get('connected_event_ms')):
                raise CollectorError('Receiver changed during collection; cursor preserved.')
            if not messages:
                state.update({'cursor': after, 'last_ack_utc': timestamp()})
                atomic(path, state)
                return {'status': 'no_new_messages', 'message_count': 0,
                        'cursor': after, 'has_more': more, 'health': second}
            batch_id, collected = uuid.uuid4().hex, timestamp()
            filename = 'batch-' + batch_id + '.json'
            packet = {'batch_id': batch_id, 'scope_sha': self.scope_sha,
                      'collected_at_utc': collected, 'initial_baseline': first,
                      'baseline_window_hours': hours if first else None,
                      'baseline_matching_messages': total,
                      'baseline_bounded_sample': bool(first and total > len(messages)),
                      'baseline_per_chat_limit': 10 if first else None,
                      'cursor_before': state['cursor'], 'cursor_after': after,
                      'has_more': more, 'health': second, 'messages': messages}
            atomic(self.private / filename, packet)
            state['pending'] = {'id': batch_id, 'file': filename,
                                'sha': digest(_read_private(self.private / filename)),
                                'cursor_after': after, 'collected_at_utc': collected}
            atomic(path, state)
            return {'status': 'collected', 'batch_id': batch_id,
                    'packet': str(self.private / filename), 'message_count': len(messages),
                    'initial_baseline': first, 'has_more': more, 'health': second}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--owner', help='Configured durable consumer label; omitted means observation only')
    parser.add_argument('--limit', type=int, default=200)
    parser.add_argument('--bootstrap-lookback-hours', type=int, default=24)
    parser.add_argument('--ack', help='Acknowledge a pending batch only after external review')
    args = parser.parse_args(argv)
    try:
        settings = load_config(args.config)
        entries = load_scope(settings)
        result = Collector(settings.store / 'wacli.db', settings.monitoring_dir, entries,
                           settings.allowlist_sha256, lambda: receiver_health(settings),
                           acknowledgment_owner=settings.acknowledgment_owner).run(
                               args.limit, args.bootstrap_lookback_hours, args.ack, args.owner)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ConfigError, CollectorError) as error:
        reason = str(error)
    except Exception:
        reason = 'Collector operation blocked; local evidence unavailable or invalid.'
    print(json.dumps({'status': 'blocked', 'reason': reason, 'message_content_returned': False}))
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
