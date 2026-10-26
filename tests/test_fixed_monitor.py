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


if __name__ == '__main__':
    unittest.main()
