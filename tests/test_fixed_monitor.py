"""Collector regressions using only synthetic chats and temporary SQLite files."""
import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_config import Settings

SOURCE = Path(__file__).resolve().parents[1] / 'fixed-monitor.py'
spec = importlib.util.spec_from_file_location('generic_fixed_monitor', SOURCE)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ALLOWED = '10001@g.us'
OTHER = '20002@g.us'


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.db = self.root / 'wacli.db'
        self.private = self.root / 'monitoring-private'
        self.now = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
        self.env = patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}, clear=True)
        self.env.start()
        with contextlib.closing(sqlite3.connect(self.db)) as c, c:
            c.execute('CREATE TABLE messages(rowid INTEGER PRIMARY KEY AUTOINCREMENT,chat_jid TEXT,msg_id TEXT,ts INTEGER,from_me INTEGER,sender_name TEXT,display_text TEXT,text TEXT,media_caption TEXT,media_type TEXT,edited_ts INTEGER DEFAULT 0,deleted_at INTEGER,revoked INTEGER DEFAULT 0,deleted_for_me INTEGER DEFAULT 0,UNIQUE(chat_jid,msg_id))')
        self.entries = [{'jid': ALLOWED, 'name': 'Synthetic group'}]
        self.scope = self.root / 'scope.json'
        self.scope.write_text(json.dumps({'entries': self.entries}))
        self.sha = hashlib.sha256(self.scope.read_bytes()).hexdigest()
        self.settings = Settings(store=self.root, wacli='/usr/local/bin/wacli',
                                 allowlist=self.scope, allowlist_sha256=self.sha,
                                 monitoring_dir=self.private,
                                 acknowledgment_owner='primary')
        self.health = lambda: {'receiver_pid': 1, 'connected_event_ms': 1}
        self.collector = m.Collector(self.db, self.private, self.entries,
                                     self.sha, self.health)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def add(self, jid, mid, text='synthetic work', ts=None, deleted=None):
        with contextlib.closing(sqlite3.connect(self.db)) as c, c:
            c.execute('INSERT INTO messages(chat_jid,msg_id,ts,from_me,text,deleted_at)VALUES(?,?,?,?,?,?)',
                      (jid, mid, self.now if ts is None else ts, 0, text, deleted))

    def collect(self, **kwargs):
        return self.collector.run(owner='primary', **kwargs)

    def packet(self, result):
        return json.loads(Path(result['packet']).read_text())

    def snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes()
                for p in self.root.rglob('*') if p.is_file()}

    def test_observer_does_not_create_any_files_or_read_database(self):
        self.add(ALLOWED, 'a')
        before = self.snapshot()
        with patch.object(m.sqlite3, 'connect', side_effect=AssertionError('observer database read')):
            result = self.collector.run()
        self.assertEqual(result['status'], 'observer_idle')
        self.assertEqual(before, self.snapshot())
        self.assertFalse(self.private.exists())

    def test_ack_requires_matching_owner_before_any_write(self):
        for owner in (None, 'other-agent'):
            with self.subTest(owner=owner):
                before = self.snapshot()
                with self.assertRaisesRegex(RuntimeError, 'owner'):
                    self.collector.run(ack='not-a-batch', owner=owner)
                self.assertEqual(before, self.snapshot())

    def test_bootstrap_scope_pending_replay_and_dedup(self):
        self.add(ALLOWED, 'a')
        self.add(OTHER, 'secret', 'MUST_NOT_LEAK')
        self.add(ALLOWED, 'deleted', 'MUST_NOT_LEAK', deleted=1)
        result = self.collect()
        packet = self.packet(result)
        self.assertEqual([x['msg_id'] for x in packet['messages']], ['a'])
        self.assertNotIn('MUST_NOT_LEAK', json.dumps(packet))
        again = self.collect()
        self.assertEqual(again['batch_id'], result['batch_id'])
        self.assertEqual(again['status'], 'pending_delivery')
        before = self.snapshot()
        observed = self.collector.run()
        self.assertEqual(observed['batch_id'], result['batch_id'])
        self.assertNotIn('messages', observed)
        self.assertEqual(before, self.snapshot())
        state = json.loads((self.private / 'state.json').read_text())
        self.assertIsNone(state['cursor'])
        self.collect(ack=result['batch_id'])
        self.assertEqual(self.collect()['message_count'], 0)

    def test_late_history_new_ids_and_cap_drain(self):
        self.add(ALLOWED, 'base')
        result = self.collect()
        self.collect(ack=result['batch_id'])
        self.add(OTHER, 'x', 'MUST_NOT_LEAK')
        self.add(ALLOWED, 'late', ts=self.now - 86400 * 30)
        self.add(ALLOWED, 'second')
        self.add(ALLOWED, 'third')
        result = self.collect(limit=2)
        packet = self.packet(result)
        self.assertEqual(len(packet['messages']), 2)
        self.assertTrue(result['has_more'])
        self.assertEqual(packet['messages'][0]['classification'], 'newly_synced_historical')
        self.assertEqual([x['rowid'] for x in packet['messages']], sorted(x['rowid'] for x in packet['messages']))
        self.assertNotIn('MUST_NOT_LEAK', json.dumps(packet))
        self.collect(ack=result['batch_id'])
        result = self.collect(limit=2)
        self.assertEqual([x['msg_id'] for x in self.packet(result)['messages']], ['third'])
        self.assertFalse(result['has_more'])

    def test_reinserted_message_id_not_delivered_twice(self):
        self.add(ALLOWED, 'a')
        result = self.collect()
        self.collect(ack=result['batch_id'])
        with contextlib.closing(sqlite3.connect(self.db)) as c, c:
            c.execute('delete from messages where msg_id=?', ('a',))
        self.add(ALLOWED, 'a')
        self.assertEqual(self.collect()['message_count'], 0)

    def test_scope_hash_tampering_rejected_before_collection(self):
        self.scope.write_text('{"entries":[]}')
        with self.assertRaisesRegex(RuntimeError, 'allowlist|Allowlist'):
            m.load_scope(self.settings)

    def test_arbitrary_nonempty_scope_with_unique_exact_jids_and_optional_counts(self):
        self.assertEqual(m.load_scope(self.settings), self.entries)
        for entries in ([], [self.entries[0], self.entries[0]],
                        [{'jid': '10001@g.us.evil', 'name': 'Invalid'}],
                        [{'jid': ALLOWED, 'name': ''}], ['invalid']):
            with self.subTest(entries=entries):
                self.scope.write_text(json.dumps({'entries': entries}))
                settings = Settings(**dict(self.settings.__dict__,
                    allowlist_sha256=hashlib.sha256(self.scope.read_bytes()).hexdigest()))
                with self.assertRaises(RuntimeError):
                    m.load_scope(settings)
        self.scope.write_text(json.dumps({'entries': self.entries}))
        mismatch = Settings(**dict(self.settings.__dict__, expected_groups=2))
        with self.assertRaises(RuntimeError):
            m.load_scope(mismatch)

    def test_health_failure_preserves_cursor_and_creates_no_packet(self):
        self.add(ALLOWED, 'a')
        calls = []
        def health():
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError('disconnected')
            return self.health()
        self.collector.health = health
        with self.assertRaises(RuntimeError):
            self.collect()
        self.assertFalse((self.private / 'state.json').exists())
        self.assertEqual(list(self.private.glob('batch*')), [])

    def test_pending_tamper_blocks_observer_replay_and_ack(self):
        self.add(ALLOWED, 'a')
        result = self.collect()
        Path(result['packet']).write_text('{}')
        before = self.snapshot()
        for kwargs in ({}, {'owner': 'primary'}, {'owner': 'primary', 'ack': result['batch_id']}):
            with self.assertRaisesRegex(RuntimeError, 'changed'):
                self.collector.run(**kwargs)
            self.assertEqual(before, self.snapshot())

    def test_missing_empty_config_and_empty_scope_stop_before_content_read(self):
        self.assertTrue(callable(getattr(m, 'load_config', None)), 'CLI configuration loading missing')
        config = self.root / 'config.json'
        for content in (None, '', '{}'):
            if content is not None:
                config.write_text(content)
            with patch.object(m.sqlite3, 'connect', side_effect=AssertionError('content read')), \
                 patch.object(m, 'receiver_health', side_effect=AssertionError('health read')), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(m.main(['--config', str(config), '--owner', 'primary']), 2)
            self.assertEqual(json.loads(output.getvalue())['status'], 'blocked')
        self.scope.write_text('{"entries": []}')
        value = dict(self.settings.__dict__,
                     allowlist_sha256=hashlib.sha256(self.scope.read_bytes()).hexdigest())
        value.pop('expected_groups'); value.pop('expected_direct_chats')
        config.write_text(json.dumps(value, default=str))
        with patch.object(m.sqlite3, 'connect', side_effect=AssertionError('content read')), \
             patch.object(m, 'receiver_health', side_effect=AssertionError('health read')), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(m.main(['--config', str(config), '--owner', 'primary']), 2)
        self.assertEqual(json.loads(output.getvalue())['status'], 'blocked')

    def test_health_uses_configured_executable_and_requires_current_connection(self):
        epoch = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
        events = self.root / 'sync-events.private.ndjson'
        connected = [{'event': 'connected', 'ts': epoch},
                     {'event': 'offline_sync_completed', 'ts': epoch + 1}]
        events.write_text('\n'.join(map(json.dumps, connected)))
        calls = []
        def output(args, **kwargs):
            calls.append(args)
            if args[0] == self.settings.wacli:
                return json.dumps({'data': {'authenticated': True, 'lock_held': True,
                                            'lock_owner_pid': 321}})
            if '-axo' in args:
                return '321 {} --store {} sync --follow --download-media\n'.format(
                    self.settings.wacli, self.root)
            return '00:01\n'
        with patch.object(m.subprocess, 'check_output', side_effect=output):
            health = m.receiver_health(self.settings)
            self.assertEqual(health['receiver_pid'], 321)
            self.assertEqual(calls[0][:3], [self.settings.wacli, '--store', str(self.root)])
            events.write_text('\n'.join(map(json.dumps, connected + [{'event': 'disconnected'}])))
            with self.assertRaises(RuntimeError):
                m.receiver_health(self.settings)

    def test_health_doctor_forces_readonly_and_removes_conflicting_environment(self):
        epoch = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
        (self.root / 'sync-events.private.ndjson').write_text('\n'.join(map(json.dumps, [
            {'event': 'connected', 'ts': epoch},
            {'event': 'offline_sync_completed', 'ts': epoch + 1}])))
        conflicts = ('WACLI_ACCOUNT', 'WACLI_EVENTS', 'WACLI_SYNC_MAX_MESSAGES',
                     'WACLI_SYNC_MAX_DB_SIZE')
        def output(args, **kwargs):
            if args[0] == self.settings.wacli:
                self.assertIn('--read-only', args)
                env = kwargs.get('env', {})
                self.assertEqual(env.get('WACLI_READONLY'), '1')
                self.assertEqual(env.get('WACLI_STORE_DIR'), str(self.root))
                for key in conflicts:
                    self.assertFalse(key in env, 'Conflicting environment selection survived cleanup')
                return json.dumps({'data': {'authenticated': True, 'lock_held': True,
                                            'lock_owner_pid': 321}})
            if '-axo' in args:
                return '321 {} --store {} sync --follow --download-media\n'.format(
                    self.settings.wacli, self.root)
            return '00:01\n'
        inherited = dict.fromkeys(conflicts, 'synthetic-conflict')
        inherited.update(WACLI_READONLY='0', WACLI_STORE_DIR='/synthetic/other-store')
        with patch.dict(os.environ, inherited), \
             patch.object(m.subprocess, 'check_output', side_effect=output):
            self.assertEqual(m.receiver_health(self.settings)['receiver_pid'], 321)

    def test_private_state_and_lock_reject_symlinks_and_shared_or_public_files(self):
        self.private.mkdir(mode=0o700)
        victim = self.root / 'synthetic-victim'
        victim.write_text(json.dumps({'scope_sha': self.sha, 'cursor': None,
                                      'seen': [], 'last_ack_utc': None}))
        victim.chmod(0o600)
        for name in ('state.json', 'LOCK'):
            path = self.private / name
            with self.subTest(node=name, kind='symlink'):
                path.symlink_to(victim)
                try:
                    before = self.snapshot()
                    with self.assertRaises(RuntimeError):
                        self.collect()
                    self.assertEqual(before, self.snapshot())
                finally:
                    for child in self.private.iterdir():
                        child.unlink()
        for mode in (0o644, 0o600):
            path = self.private / 'state.json'
            path.write_text(json.dumps({'scope_sha': self.sha, 'cursor': None,
                                        'seen': [], 'last_ack_utc': None}))
            path.chmod(mode)
            link = self.root / 'shared-state'
            if mode == 0o600:
                os.link(path, link)
            with self.subTest(kind='hardlink' if mode == 0o600 else 'permissions'):
                with self.assertRaises(RuntimeError):
                    self.collect()
            if link.exists():
                link.unlink()
            path.unlink()

    def test_atomic_write_does_not_follow_a_predictable_temporary_symlink(self):
        self.private.mkdir(mode=0o700)
        victim = self.root / 'synthetic-victim'
        victim.write_text('unchanged')
        temporary = self.private / 'state.tmp'
        temporary.symlink_to(victim)
        target = self.private / 'state.json'
        m.atomic(target, {'synthetic': True})
        self.assertEqual(victim.read_text(), 'unchanged')
        self.assertFalse(target.is_symlink())
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)


    def test_same_pid_new_connection_epoch_preserves_cursor_before_packet_write(self):
        self.add(ALLOWED, 'synthetic-new-message')
        snapshots = iter([{'receiver_pid': 321, 'connected_event_ms': 1000},
                          {'receiver_pid': 321, 'connected_event_ms': 1002}])
        self.collector.health = lambda: next(snapshots)
        with self.assertRaisesRegex(m.CollectorError, 'Receiver changed'):
            self.collect()
        self.assertFalse((self.private / 'state.json').exists())
        self.assertEqual(list(self.private.glob('batch*')), [])


class ReceiverHealthOrderTests(unittest.TestCase):
    """Connection evidence tests never contact a receiver or real account."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.settings = Settings(store=self.root, wacli='/usr/local/bin/wacli',
                                 allowlist=self.root / 'synthetic-scope.json',
                                 allowlist_sha256='a' * 64,
                                 monitoring_dir=self.root / 'monitoring-private',
                                 acknowledgment_owner='primary')
        self.current = datetime.datetime(2030, 1, 1, tzinfo=datetime.timezone.utc)
        self.current_ms = int(self.current.timestamp() * 1000)
        self.epoch = self.current_ms - 5000
        current = self.current
        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return current if tz is not None else current.replace(tzinfo=None)
        self.clock = patch.object(m.datetime, 'datetime', Clock)
        self.environment = patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}, clear=True)
        self.clock.start()
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
        self.clock.stop()
        self.tmp.cleanup()

    def event(self, kind, offset=0):
        return {'event': kind, 'ts': self.epoch + offset}

    def health(self, records):
        (self.root / 'sync-events.private.ndjson').write_text('\n'.join(
            record if isinstance(record, str) else json.dumps(record) for record in records))
        def output(args, **kwargs):
            if args[0] == self.settings.wacli:
                return json.dumps({'data': {'authenticated': True, 'lock_held': True,
                                            'lock_owner_pid': 321}})
            if '-axo' in args:
                return '321 {} --store {} sync --follow --download-media\n'.format(
                    self.settings.wacli, self.root)
            if '-p' in args:
                return '01:00\n'
            self.fail('Unexpected external command in synthetic health fixture')
        with patch.object(m.subprocess, 'check_output', side_effect=output):
            return m.receiver_health(self.settings)

    def test_same_process_reconnect_accepts_adjacent_reverse_completion(self):
        result = self.health([self.event('disconnected', -1214),
                              self.event('reconnecting', -1212),
                              self.event('offline_sync_completed', -2),
                              self.event('connected')])
        self.assertEqual(result['receiver_pid'], 321)
        self.assertEqual(result['connected_event_ms'], self.epoch)
        self.assertEqual(result['offline_sync_completed_ms'], self.epoch - 2)

    def test_current_reconnect_accepts_one_ms_writer_order_inversion(self):
        result = self.health([self.event('disconnected', -1042),
                              self.event('reconnecting', -1041),
                              self.event('offline_sync_completed', 1),
                              self.event('connected')])
        self.assertEqual(result['connected_event_ms'], self.epoch)
        self.assertEqual(result['offline_sync_completed_ms'], self.epoch + 1)

    def test_normal_and_equal_timestamp_pairs_remain_healthy(self):
        for records in ([self.event('connected'), self.event('offline_sync_completed', 2)],
                        [self.event('connected'), self.event('offline_sync_completed')],
                        [self.event('reconnecting', -10), self.event('offline_sync_completed'),
                         self.event('connected')]):
            with self.subTest(order=[item['event'] for item in records]):
                self.assertEqual(self.health(records)['receiver_pid'], 321)

    def test_reverse_pair_has_explicit_conservative_250ms_ceiling(self):
        accepted = [self.event('reconnecting', -1000),
                    self.event('offline_sync_completed', -250), self.event('connected')]
        self.assertEqual(self.health(accepted)['offline_sync_completed_ms'], self.epoch - 250)
        with self.assertRaises(m.CollectorError):
            self.health([self.event('reconnecting', -1000),
                         self.event('offline_sync_completed', -251), self.event('connected')])

    def test_reverse_pair_requires_a_current_reconnect_attempt(self):
        for prefix in ([], [self.event('disconnected', -10)]):
            with self.subTest(boundary=bool(prefix)):
                with self.assertRaises(m.CollectorError):
                    self.health(prefix + [self.event('offline_sync_completed', -2),
                                          self.event('connected')])

    def test_no_completion_crosses_a_terminal_or_reconnecting_boundary(self):
        terminal = ('disconnected', 'logged_out', 'temporary_ban', 'stream_replaced',
                    'connect_failure', 'client_outdated', 'stale_connection', 'stale',
                    'reconnecting', 'stopped', 'stopping')
        for kind in terminal:
            with self.subTest(event=kind):
                with self.assertRaises(m.CollectorError):
                    self.health([self.event('reconnecting', -20),
                                 self.event('offline_sync_completed', -10),
                                 self.event(kind, -5), self.event('connected')])

    def test_old_epoch_catchup_is_not_reused_and_latest_disconnect_blocks(self):
        normal = [self.event('connected'), self.event('offline_sync_completed', 2)]
        reverse = [self.event('reconnecting', -10),
                   self.event('offline_sync_completed', -2), self.event('connected')]
        for records in (normal, reverse):
            for last in ('connected', 'disconnected', 'reconnecting'):
                with self.subTest(previous=records[0]['event'], latest=last):
                    with self.assertRaises(m.CollectorError):
                        self.health(records + [self.event(last, 10)])

    def test_reverse_adjacency_cannot_bridge_unknown_or_malformed_records(self):
        for record in ('{broken', '', [], {'event': 'unrelated', 'ts': self.epoch - 1}):
            with self.subTest(record_type=type(record).__name__):
                with self.assertRaises(m.CollectorError):
                    self.health([self.event('reconnecting', -10),
                                 self.event('offline_sync_completed', -2), record,
                                 self.event('connected')])

    def test_relevant_malformed_nonfinite_and_nonpositive_timestamps_fail_closed(self):
        for invalid in (None, True, '123', [], float('nan'), float('inf'),
                        float('-inf'), 0, -1):
            for kind in ('connected', 'offline_sync_completed'):
                records = [self.event('connected'), self.event('offline_sync_completed', 2)]
                records[0 if kind == 'connected' else 1]['ts'] = invalid
                with self.subTest(event=kind, value_type=type(invalid).__name__):
                    with self.assertRaises(m.CollectorError):
                        self.health(records)
            with self.subTest(event='reconnecting', value_type=type(invalid).__name__):
                with self.assertRaises(m.CollectorError):
                    self.health([{'event': 'reconnecting', 'ts': invalid},
                                 self.event('offline_sync_completed', -2), self.event('connected')])

    def test_nonmonotonic_connection_evidence_fails_closed(self):
        cases = [
            [self.event('connected'), self.event('offline_sync_completed', -1)],
            [self.event('reconnecting', -10), self.event('offline_sync_completed', 2),
             self.event('connected')],
            [self.event('reconnecting', -1), self.event('offline_sync_completed', -2),
             self.event('connected')],
            [self.event('disconnected', -9), self.event('reconnecting', -10),
             self.event('offline_sync_completed', -2), self.event('connected')],
        ]
        for index, records in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(m.CollectorError):
                    self.health(records)

    def test_prior_process_evidence_cannot_satisfy_current_owner(self):
        too_old = self.current_ms - 120000
        floor = self.current_ms - 63000  # Existing start-time tolerance: 60s etime + 3s.
        cases = [
            [{'event': 'connected', 'ts': too_old},
             {'event': 'offline_sync_completed', 'ts': too_old + 2}],
            [{'event': 'reconnecting', 'ts': too_old},
             self.event('offline_sync_completed', -2), self.event('connected')],
            [{'event': 'reconnecting', 'ts': floor - 2},
             {'event': 'offline_sync_completed', 'ts': floor - 1},
             {'event': 'connected', 'ts': floor + 1}],
        ]
        for index, records in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(m.CollectorError):
                    self.health(records)


    def test_normal_completion_does_not_require_global_writer_timestamp_order(self):
        result = self.health([self.event('connected'), self.event('unrelated', -10),
                              self.event('offline_sync_completed', 2),
                              self.event('offline_sync_completed', 1)])
        self.assertEqual(result['offline_sync_completed_ms'], self.epoch + 1)


if __name__ == '__main__':
    unittest.main()
