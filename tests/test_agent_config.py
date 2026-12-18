"""Synthetic-only configuration contract tests."""
import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.path = self.root / 'config.json'
        self.value = {
            'store': str(self.root / 'store'),
            'wacli': '/usr/local/bin/wacli',
            'allowlist': str(self.root / 'scope.json'),
            'allowlist_sha256': 'a' * 64,
            'monitoring_dir': str(self.root / 'store' / 'monitoring-private'),
            'acknowledgment_owner': 'primary',
        }
        self.env = patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('agent_config'),
                             'Generic configuration loading is missing')
        return importlib.import_module('agent_config')

    def write(self, **changes):
        self.path.write_text(json.dumps(dict(self.value, **changes)))
        return self.path

    def test_explicit_config_has_generic_paths_and_default_budget(self):
        api = self.api()
        settings = api.load_config(self.write())
        self.assertEqual(settings.store, self.root / 'store')
        self.assertEqual(settings.allowlist, self.root / 'scope.json')
        self.assertEqual(settings.wacli, '/usr/local/bin/wacli')
        self.assertEqual(settings.storage_limit_bytes, 5 * 1024 ** 3)
        self.assertEqual(settings.acknowledgment_owner, 'primary')
        self.assertFalse(settings.allowlist.exists())

    def test_explicit_null_disables_storage_budget(self):
        self.assertIsNone(self.api().load_config(self.write(storage_limit_bytes=None)).storage_limit_bytes)

    def test_missing_empty_and_malformed_config_fail_closed(self):
        api = self.api()
        for content in (None, '', '{}', '[]', '{broken'):
            with self.subTest(content=content):
                if content is not None:
                    self.path.write_text(content)
                with self.assertRaises(api.ConfigError):
                    api.load_config(self.path)

    def test_paths_budget_digest_counts_owner_and_unknown_keys_are_strict(self):
        api = self.api()
        cases = [
            {'store': 'relative'}, {'wacli': 'wacli'}, {'allowlist': ''},
            {'monitoring_dir': str(self.root / 'elsewhere')},
            {'monitoring_dir': self.value['store']},
            {'storage_limit_bytes': True}, {'storage_limit_bytes': 0},
            {'storage_limit_bytes': 1.5}, {'allowlist_sha256': 'wrong'},
            {'acknowledgment_owner': '  '}, {'expected_groups': True},
            {'expected_direct_chats': -1}, {'unknown': 'rejected'},
        ]
        for change in cases:
            with self.subTest(change=change):
                with self.assertRaises(api.ConfigError):
                    api.load_config(self.write(**change))

    def test_explicit_path_precedes_environment_and_arbitrary_counts_work(self):
        api = self.api()
        os.environ['WHATSAPP_AGENT_CONFIG'] = str(self.root / 'absent')
        settings = api.load_config(self.write(storage_limit_bytes=4096,
                                              expected_groups=2,
                                              expected_direct_chats=0))
        self.assertEqual(settings.expected_groups, 2)
        self.assertEqual(settings.expected_direct_chats, 0)
        self.assertEqual(settings.storage_limit_bytes, 4096)
        os.environ['WHATSAPP_AGENT_CONFIG'] = str(self.path)
        self.assertEqual(api.load_config().store, settings.store)

    def test_home_paths_are_expanded(self):
        api = self.api()
        with patch.dict(os.environ, {'HOME': str(self.root)}):
            settings = api.load_config(self.write(store='~/store',
                                                  allowlist='~/scope.json',
                                                  monitoring_dir='~/store/private'))
        self.assertEqual(settings.store, self.root / 'store')

    def test_executable_symlink_keeps_configured_argv(self):
        api = self.api()
        executable = self.root / 'configured-wacli'
        executable.symlink_to('/usr/bin/true')
        settings = api.load_config(self.write(wacli=str(executable)))
        self.assertEqual(settings.wacli, str(executable))

    def test_store_symlink_is_rejected(self):
        api = self.api()
        target = self.root / 'actual-store'
        target.mkdir(mode=0o700)
        store = self.root / 'linked-store'
        store.symlink_to(target, target_is_directory=True)
        with self.assertRaises(api.ConfigError):
            api.load_config(self.write(store=str(store), monitoring_dir=str(store / 'private')))

    def test_private_paths_cannot_be_nested_in_source_checkout(self):
        api = self.api()
        source = Path(api.__file__).resolve().parent
        cases = [
            {'store': str(source / 'private-store'),
             'monitoring_dir': str(source / 'private-store' / 'monitoring')},
            {'store': str(source.parent), 'monitoring_dir': str(source / 'monitoring')},
            {'allowlist': str(source / 'private-allowlist.json')},
        ]
        for change in cases:
            with self.subTest(field=next(iter(change))):
                with self.assertRaises(api.ConfigError):
                    api.load_config(self.write(**change))
        alias = self.root / 'source-alias'
        alias.symlink_to(source, target_is_directory=True)
        with self.assertRaises(api.ConfigError):
            api.load_config(self.write(allowlist=str(alias / 'private-allowlist.json')))

    def test_monitoring_path_cannot_escape_store_through_symlink_parent(self):
        api = self.api()
        store = self.root / 'store'
        store.mkdir(mode=0o700)
        outside = self.root / 'outside'
        outside.mkdir()
        (store / 'linked').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(api.ConfigError):
            api.load_config(self.write(monitoring_dir=str(store / 'linked' / 'monitoring')))



class TrustedSessionConfigTests(unittest.TestCase):
    """Spec section 3.1-3.2 / T0: optional trusted_session block."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.path = self.root / 'config.json'
        self.value = {
            'store': str(self.root / 'store'),
            'wacli': '/usr/local/bin/wacli',
            'allowlist': str(self.root / 'scope.json'),
            'allowlist_sha256': 'a' * 64,
            'monitoring_dir': str(self.root / 'store' / 'monitoring-private'),
            'acknowledgment_owner': 'primary',
        }

    def tearDown(self):
        self.tmp.cleanup()

    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('agent_config'),
                             'Generic configuration loading is missing')
        return importlib.import_module('agent_config')

    def block(self, **over):
        block = {'enabled': True, 'host_uuid_sha256': 'b' * 64,
                 'journal_dir': str(self.root / 'store' / 'trusted-journal')}
        block.update(over)
        return block

    def write(self, trusted='ABSENT', **changes):
        value = dict(self.value, **changes)
        if trusted != 'ABSENT':
            value['trusted_session'] = trusted
        self.path.write_text(json.dumps(value))
        return self.path

    def test_absent_block_defaults_none_and_existing_config_loads(self):
        settings = self.api().load_config(self.write())
        self.assertIsNone(settings.trusted_session)

    def test_valid_block_parses_with_skip_draft_default_false(self):
        settings = self.api().load_config(self.write(self.block()))
        trusted = settings.trusted_session
        self.assertIsNotNone(trusted)
        self.assertIs(trusted.enabled, True)
        self.assertEqual(trusted.host_uuid_sha256, 'b' * 64)
        self.assertEqual(trusted.journal_dir, self.root / 'store' / 'trusted-journal')
        self.assertIs(trusted.skip_draft, False)

    def test_skip_draft_true_parses(self):
        settings = self.api().load_config(self.write(self.block(skip_draft=True)))
        self.assertIs(settings.trusted_session.skip_draft, True)

    def test_enabled_false_loads(self):
        settings = self.api().load_config(self.write(self.block(enabled=False)))
        self.assertIs(settings.trusted_session.enabled, False)

    def test_journal_dir_subdirectory_inside_store_accepted(self):
        for journal in (self.root / 'store' / 'trusted-journal',
                        self.root / 'store' / 'nested' / 'journal',
                        self.root / 'elsewhere' / 'trusted-journal'):
            with self.subTest(journal=str(journal)):
                settings = self.api().load_config(
                    self.write(self.block(journal_dir=str(journal))))
                self.assertEqual(settings.trusted_session.journal_dir, journal)

    def test_extra_subkey_rejected(self):
        with self.assertRaises(self.api().ConfigError):
            self.api().load_config(self.write(self.block(unexpected=True)))

    def test_wrong_types_rejected(self):
        api = self.api()
        cases = [
            self.block(enabled=1), self.block(enabled='true'), self.block(enabled=None),
            self.block(host_uuid_sha256='B' * 64), self.block(host_uuid_sha256='b' * 63),
            self.block(host_uuid_sha256='g' * 64), self.block(host_uuid_sha256=7),
            self.block(skip_draft=1), self.block(skip_draft='yes'),
            self.block(journal_dir='relative/journal'), self.block(journal_dir=7),
            self.block(journal_dir=''),
            'not-a-dict', ['enabled'], None, 42,
        ]
        for block in cases:
            with self.subTest(block=repr(block)[:60]):
                with self.assertRaises(api.ConfigError):
                    api.load_config(self.write(block))

    def test_missing_required_subkey_rejected(self):
        api = self.api()
        for missing in ('enabled', 'host_uuid_sha256', 'journal_dir'):
            with self.subTest(missing=missing):
                block = self.block()
                del block[missing]
                with self.assertRaises(api.ConfigError):
                    api.load_config(self.write(block))

    def test_journal_dir_inside_source_tree_rejected(self):
        api = self.api()
        source = Path(api.__file__).resolve().parent
        for journal in (source, source / 'trusted-journal', source / 'deep' / 'journal'):
            with self.subTest(journal=str(journal)):
                with self.assertRaises(api.ConfigError):
                    api.load_config(self.write(self.block(journal_dir=str(journal))))

    def test_journal_dir_equal_to_store_rejected_directly_and_via_symlink(self):
        api = self.api()
        store = self.root / 'store'
        store.mkdir(mode=0o700)
        with self.assertRaises(api.ConfigError):
            api.load_config(self.write(self.block(journal_dir=str(store))))
        alias = self.root / 'store-alias'
        alias.symlink_to(store, target_is_directory=True)
        with self.assertRaises(api.ConfigError):
            api.load_config(self.write(self.block(journal_dir=str(alias))))


if __name__ == '__main__':
    unittest.main()
