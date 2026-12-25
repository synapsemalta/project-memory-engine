# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: the settings the person owns live in Setup's settings.json, outside the project folder.

Once a project has an entry there, config.yaml no longer decides the owned keys (an AI working in
the project folder can't change them by editing it); without an entry nothing changes; a file that
can't be read safely gives the defaults, never config.yaml's values. Writes are checked against the
engine's own ranges, compare-and-set on a revision, atomic and private. The catch-up size follows
the setting, and discover reports it.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from test_v620_m1 import SCRIPTS


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SETTINGS = load('pm700_settings_under_test', 'memory_v70_settings.py')
CONFIG = load('pm700_config_under_test', 'memory_v65_config.py')
FEATURES = load('pm700_features_under_test', 'memory_v65_features.py')
DB = load('pm700_memory_db_under_test', 'memory_db.py')


class Folders(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(prefix='pm700-settings-')).resolve()
        self.addCleanup(shutil.rmtree, base, True)
        self.base = base
        self.data = base / 'data'
        self.data.mkdir(mode=0o700)
        self.file = self.data / 'settings.json'
        self.project = base / 'Projects' / 'Tide Notes'
        (self.project / 'project_memory').mkdir(parents=True)
        SETTINGS._CACHE.clear()

    def config(self, text):
        (self.project / 'project_memory' / 'config.yaml').write_text(text, encoding='utf-8')

    def read(self, block):
        """memory_db.read_config_block with this test's settings file."""
        module = DB._PERSON_SETTINGS[0] if DB._PERSON_SETTINGS else None
        if module is None:
            DB.read_config_block(str(self.project / 'project_memory'), 'continuity')
            module = DB._PERSON_SETTINGS[0]
        module._CACHE.clear()
        with mock.patch.object(module, 'settings_file', return_value=self.file):
            return DB.read_config_block(str(self.project / 'project_memory'), block)


class Values(Folders):
    def test_the_owned_ranges_are_the_engines_own(self):
        for name, (default, kind, low, high) in SETTINGS.OWNED.items():
            block, key = name.split('.', 1)
            with self.subTest(name=name):
                if key in CONFIG.SPECS:
                    self.assertEqual(CONFIG.SPECS[key], (default, kind, low, high))
                elif key in FEATURES.DEFAULTS:
                    self.assertEqual((default, kind), (FEATURES.DEFAULTS[key], 'bool'))
                elif key == 'enabled':
                    self.assertEqual((default, kind), (True, 'bool'))
                elif key == 'consolidation_min_checkpoints':
                    self.assertEqual((default, low, high), (3, 1, 32))
                elif key == 'consolidation_park_after_days':
                    self.assertEqual((default, low, high), (7, 0, 365))
                elif name == 'embeddings.mode':
                    self.assertEqual((default, low), ('auto', ('auto', 'off', 'required')))
                else:
                    self.fail('No engine range for ' + name)

    def test_values_outside_their_range_or_kind_are_refused(self):
        for name, value in [('continuity.checkpoint_interval_divisor', 2), ('continuity.checkpoint_interval_divisor', 11),
                            ('continuity.checkpoint_interval_divisor', '5'), ('continuity.checkpoint_interval_divisor', True),
                            ('continuity.catch_up_max_bytes', 300000), ('continuity.catch_up_max_bytes', 1024),
                            ('continuity.recovery_allowance_max_bytes', 49153), ('continuity.enabled', 'yes'),
                            ('embeddings.mode', 'on'), ('continuity.max_tool_calls_without_checkpoint', 5)]:
            with self.subTest(name=name, value=value):
                with self.assertRaises(SETTINGS.SettingsError):
                    SETTINGS.check(name, value)
        self.assertEqual(SETTINGS.check('continuity.catch_up_max_bytes', 131072), 131072)
        self.assertIs(SETTINGS.check('continuity.enabled', False), False)


class Saving(Folders):
    def test_save_is_private_atomic_and_compare_and_set(self):
        entry = SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': 4}, 0, path=self.file, now_ms=1000)
        self.assertEqual(entry['revision'], 1)
        self.assertEqual(entry['values'], {'continuity.checkpoint_interval_divisor': 4})
        info = os.lstat(self.file)
        if os.name != 'nt':      # Windows has no POSIX mode bits; Setup's data folder is the account's own
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(info.st_nlink, 1)
        saved = json.loads(self.file.read_text())
        self.assertEqual(saved['format'], 1)
        self.assertEqual(list(saved['projects']), [os.path.realpath(self.project)])
        self.assertEqual(saved['projects'][os.path.realpath(self.project)]['updated_by'], 'control_panel')
        with self.assertRaises(SETTINGS.SettingsError) as caught:
            SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': 6}, 0, path=self.file)
        self.assertEqual(caught.exception.code, 'SETTINGS_CHANGED')
        again = SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': None,
                                             'continuity.catch_up_max_bytes': 131072}, 1, path=self.file)
        self.assertEqual(again['revision'], 2)
        self.assertEqual(again['values'], {'continuity.catch_up_max_bytes': 131072})
        self.assertFalse([p for p in self.data.iterdir() if p.name.startswith('.pm-settings-')])

    def test_a_default_value_is_not_stored(self):
        entry = SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': 5}, None, path=self.file)
        self.assertEqual(entry['values'], {})

    def test_a_damaged_file_is_never_overwritten(self):
        self.file.write_text('{"format": 1, "projects": ')
        os.chmod(self.file, 0o600)
        with self.assertRaises(SETTINGS.SettingsError) as caught:
            SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': 4}, None, path=self.file)
        self.assertEqual(caught.exception.code, 'SETTINGS_UNREADABLE')
        self.assertEqual(self.file.read_text(), '{"format": 1, "projects": ')

    def test_an_unreadable_file_is_set_aside_only_by_the_person_and_kept(self):
        with self.assertRaises(SETTINGS.SettingsError) as caught:
            SETTINGS.set_aside_unreadable(path=self.file)            # no file: nothing to set aside
        self.assertEqual(caught.exception.code, 'SETTINGS_READABLE')
        SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': 4}, None, path=self.file)
        with self.assertRaises(SETTINGS.SettingsError):
            SETTINGS.set_aside_unreadable(path=self.file)            # a good file is never moved
        self.assertTrue(self.file.is_file())
        self.file.write_text('{"format": 1, "projects": ')
        os.chmod(self.file, 0o600)
        name = SETTINGS.set_aside_unreadable(path=self.file, now_ms=1793300000000, projects=[self.project, str(self.project)])
        self.assertEqual(name, 'settings.unreadable-1793300000000.json')
        self.assertEqual((self.data / name).read_text(), '{"format": 1, "projects": ')
        entry = SETTINGS.entry_for(self.project, self.file)
        self.assertEqual((entry['values'], entry['revision'], entry['updated_by']), ({}, 1, 'control_panel'),
                         'each project keeps the defaults; config.yaml never decides again')
        self.assertEqual(len(json.loads(self.file.read_text())['projects']), 1)
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)
        self.config('continuity:\n  checkpoint_interval_divisor: 9\n')
        overlaid = SETTINGS.overlay(str(self.project / 'project_memory'), 'continuity', {'checkpoint_interval_divisor': '9'}, path=self.file)
        self.assertNotIn('checkpoint_interval_divisor', overlaid)
        entry = SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': 6}, 1, path=self.file)
        self.assertEqual(entry['values'], {'continuity.checkpoint_interval_divisor': 6})

    def test_the_first_save_in_the_panel_keeps_what_the_person_saw(self):
        self.config('continuity:\n  checkpoint_interval_divisor: 4\n')
        view = SETTINGS.view(self.project, DB.read_config_file_block, path=self.file)
        self.assertEqual(view['state'], 'not_adopted')
        seen = {name: item['value'] for name, item in view['settings'].items()}
        self.assertEqual(seen['continuity.checkpoint_interval_divisor'], 4)
        self.config('continuity:\n  checkpoint_interval_divisor: 9\n  enabled: false\n')   # a chat edits config.yaml meanwhile
        entry = SETTINGS.save(self.project, {'continuity.catch_up_max_bytes': 131072}, 0, path=self.file,
                              read_block=DB.read_config_file_block, seen=seen)
        self.assertEqual(entry['values'], {'continuity.checkpoint_interval_divisor': 4, 'continuity.catch_up_max_bytes': 131072})
        other = self.base / 'Projects' / 'Other'
        (other / 'project_memory').mkdir(parents=True)
        for bad in ({'continuity.checkpoint_interval_divisor': 99}, {'nope': 1}, ['not', 'a', 'map']):
            with self.subTest(seen=bad):
                with self.assertRaises(SETTINGS.SettingsError):
                    SETTINGS.save(other, {'continuity.catch_up_max_bytes': 131072}, 0, path=self.file, seen=bad)
        self.assertIsNone(SETTINGS.entry_for(other, self.file))

    def test_the_first_change_keeps_what_config_yaml_set(self):
        self.config('continuity:\n  checkpoint_interval_divisor: 4\n  enabled: true\nembeddings:\n  mode: off\n')
        entry = SETTINGS.save(self.project, {'continuity.catch_up_max_bytes': 131072}, 0, path=self.file,
                              read_block=DB.read_config_file_block)
        self.assertEqual(entry['values'], {'continuity.checkpoint_interval_divisor': 4, 'embeddings.mode': 'off',
                                           'continuity.catch_up_max_bytes': 131072})
        self.config('continuity:\n  checkpoint_interval_divisor: 9\n')
        again = SETTINGS.save(self.project, {'continuity.catch_up_max_bytes': None}, 1, path=self.file,
                              read_block=DB.read_config_file_block)
        self.assertEqual(again['values'], {'continuity.checkpoint_interval_divisor': 4, 'embeddings.mode': 'off'},
                         'later changes never read config.yaml again')

    def test_adopt_carries_valid_config_values_once(self):
        self.config('continuity:\n  checkpoint_interval_divisor: 4\n  catch_up_max_bytes: 999999\n'
                    '  priority_checkpoint_enabled: off\n  retry_events: 2\nembeddings:\n  mode: off\n  model: x\n')
        entry = SETTINGS.adopt(self.project, DB.read_config_file_block, path=self.file, now_ms=5)
        self.assertEqual(entry['values'], {'continuity.checkpoint_interval_divisor': 4,
                                           'continuity.priority_checkpoint_enabled': False, 'embeddings.mode': 'off'})
        self.assertEqual(entry['updated_by'], 'setup_update')
        self.config('continuity:\n  checkpoint_interval_divisor: 9\n')
        self.assertEqual(SETTINGS.adopt(self.project, DB.read_config_file_block, path=self.file)['revision'], 1)

    def test_adopt_without_config_values_still_locks(self):
        entry = SETTINGS.adopt(self.project, DB.read_config_file_block, path=self.file)
        self.assertEqual((entry['values'], entry['revision']), ({}, 1))


class Reading(Folders):
    def test_without_a_file_or_an_entry_config_yaml_decides(self):
        self.config('continuity:\n  checkpoint_interval_divisor: 4\n  enabled: false\n')
        self.assertEqual(self.read('continuity'), {'checkpoint_interval_divisor': '4', 'enabled': 'false'})
        other = self.base / 'Projects' / 'Other'
        other.mkdir()
        SETTINGS.save(other, {'continuity.checkpoint_interval_divisor': 7}, None, path=self.file)
        self.assertEqual(self.read('continuity'), {'checkpoint_interval_divisor': '4', 'enabled': 'false'})

    def test_with_an_entry_config_yaml_no_longer_decides_owned_keys(self):
        self.config('continuity:\n  checkpoint_interval_divisor: 4\n  enabled: false\n  retry_events: 2\n'
                    'embeddings:\n  mode: off\n  model: qwen3-embedding:4b\n')
        SETTINGS.save(self.project, {'continuity.catch_up_max_bytes': 131072}, None, path=self.file)
        self.assertEqual(self.read('continuity'), {'retry_events': '2', 'catch_up_max_bytes': '131072'})
        self.assertEqual(self.read('embeddings'), {'model': 'qwen3-embedding:4b'})
        self.assertEqual(self.read('context_budget'), {})
        SETTINGS.save(self.project, {'continuity.enabled': False, 'embeddings.mode': 'required'}, None, path=self.file)
        self.assertEqual(self.read('continuity')['enabled'], 'false')
        self.assertEqual(self.read('embeddings'), {'model': 'qwen3-embedding:4b', 'mode': 'required'})

    @unittest.skipIf(os.name == 'nt', 'POSIX ownership, mode bits and links (Windows: test_a_damaged_file_gives_the_defaults)')
    def test_an_unsafe_or_damaged_file_gives_the_defaults(self):
        self.config('continuity:\n  checkpoint_interval_divisor: 4\n  retry_events: 2\n')
        SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': 8}, None, path=self.file)
        os.chmod(self.file, 0o666)
        self.assertEqual(self.read('continuity'), {'retry_events': '2'})
        os.chmod(self.file, 0o600)
        self.assertEqual(self.read('continuity'), {'retry_events': '2', 'checkpoint_interval_divisor': '8'})
        link = self.data / 'other.json'
        link.write_text(self.file.read_text())
        os.chmod(link, 0o600)
        os.link(link, self.data / 'third.json')
        self.file.unlink()
        os.symlink(link, self.file)
        self.assertEqual(self.read('continuity'), {'retry_events': '2'})
        self.file.unlink()
        self.file.write_text('{"format": 1, "projects": {"' + str(self.project) + '": {"values": {}, "revision": 1}}, "x": 1, "x": 2}')
        os.chmod(self.file, 0o600)
        self.assertEqual(self.read('continuity'), {'retry_events': '2'})

    def test_a_damaged_file_gives_the_defaults(self):
        """Windows too: a settings file that isn't strict JSON (here a repeated key) gives the defaults."""
        self.config('continuity:\n  checkpoint_interval_divisor: 4\n  retry_events: 2\n')
        SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': 8}, None, path=self.file)
        self.assertEqual(self.read('continuity'), {'retry_events': '2', 'checkpoint_interval_divisor': '8'})
        self.file.write_text('{"format": 1, "projects": {' + json.dumps(os.path.realpath(self.project))
                             + ': {"values": {}, "revision": 1}}, "x": 1, "x": 2}', encoding='utf-8')
        os.chmod(self.file, 0o600)
        self.assertEqual(self.read('continuity'), {'retry_events': '2'})

    def test_a_value_the_writer_never_writes_falls_back_to_its_default(self):
        self.file.write_text(json.dumps({'format': 1, 'projects': {os.path.realpath(self.project): {
            'values': {'continuity.checkpoint_interval_divisor': 99, 'continuity.checkpoint_target_bytes': 8192}, 'revision': 3}}}))
        os.chmod(self.file, 0o600)
        self.assertEqual(self.read('continuity'), {'checkpoint_target_bytes': '8192'})
        view = SETTINGS.view(self.project, DB.read_config_file_block, path=self.file)
        self.assertEqual(view['invalid'], ['continuity.checkpoint_interval_divisor'])

    def test_view_shows_sources_and_outside_edits(self):
        self.config('continuity:\n  checkpoint_interval_divisor: 4\n  enabled: false\n')
        before = SETTINGS.view(self.project, DB.read_config_file_block, path=self.file)
        self.assertEqual(before['state'], 'not_adopted')
        self.assertEqual(before['settings']['continuity.checkpoint_interval_divisor'], {
            'default': 5, 'kind': 'int', 'min': 3, 'max': 10, 'value': 4, 'source': 'config'})
        self.assertEqual(before['outside_edits'], [])
        SETTINGS.adopt(self.project, DB.read_config_file_block, path=self.file)
        self.config('continuity:\n  checkpoint_interval_divisor: 9\n  enabled: false\n')
        after = SETTINGS.view(self.project, DB.read_config_file_block, path=self.file)
        self.assertEqual(after['state'], 'locked')
        self.assertEqual(after['settings']['continuity.checkpoint_interval_divisor']['value'], 4)
        self.assertEqual(after['settings']['continuity.checkpoint_interval_divisor']['source'], 'person')
        self.assertEqual(after['settings']['continuity.enabled']['value'], False)
        self.assertEqual(after['outside_edits'], [{'name': 'continuity.checkpoint_interval_divisor', 'config_value': '9'}])

    def test_the_engine_settings_follow_the_person(self):
        """continuity_config and embed_config, the engine's own readers, see the person's values."""
        self.config('continuity:\n  enabled: false\nembeddings:\n  mode: off\n')
        module = DB._PERSON_SETTINGS[0] if DB._PERSON_SETTINGS else None
        if module is None:
            DB.read_config_block(str(self.project / 'project_memory'), 'continuity')
            module = DB._PERSON_SETTINGS[0]
        db_dir = str(self.project / 'project_memory')
        with mock.patch.object(module, 'settings_file', return_value=self.file):
            module._CACHE.clear()
            self.assertFalse(DB.continuity_config(db_dir)['enabled'])
            self.assertEqual(DB.embed_config(db_dir)['mode'], 'off')
            SETTINGS.save(self.project, {'embeddings.mode': 'required'}, None, path=self.file)
            module._CACHE.clear()
            self.assertTrue(DB.continuity_config(db_dir)['enabled'])
            self.assertEqual(DB.embed_config(db_dir)['mode'], 'required')

    def test_config_yaml_is_read_as_utf8_on_every_computer(self):
        # Every writer of config.yaml writes UTF-8; the readers named it too, except these two, which read
        # the locale's encoding (cp1252 on Windows): one accented letter there stopped the engine.
        import inspect
        for reader in (DB.read_config_file_block, DB.read_config_int):
            self.assertIn("encoding='utf-8'", inspect.getsource(reader), reader.__name__)
        self.config('# Café notes, ½ done\ncontinuity:\n  checkpoint_interval_divisor: 4\n')
        db_dir = str(self.project / 'project_memory')
        self.assertEqual(DB.read_config_file_block(db_dir, 'continuity'), {'checkpoint_interval_divisor': '4'})
        self.assertEqual(DB.read_config_int(db_dir, 'checkpoint_interval_divisor', 5), 4)


class CatchUp(unittest.TestCase):
    def test_the_catch_up_size_follows_the_setting(self):
        requests = load('pm700_requests_under_test', 'memory_v62_requests.py')

        class Control:
            def __init__(self, raw, operation):
                self.f = type('F', (), {'operation': operation})()
                self.c = type('C', (), {'directory': '/nowhere', 'L': type('L', (), {
                    'read_config_block': staticmethod(lambda d, b: dict(raw))})()})()
        self.assertEqual(requests.smart_budget_ceiling(Control({}, 'prepare_context')), 262144)
        self.assertEqual(requests.smart_budget_ceiling(Control({'catch_up_max_bytes': '131072'}, 'prepare_context')), 131072)
        self.assertEqual(requests.smart_budget_ceiling(Control({'catch_up_max_bytes': '131072'}, 'resume_task')), 131072)
        self.assertEqual(requests.smart_budget_ceiling(Control({'catch_up_max_bytes': '999999'}, 'prepare_context')), 262144)
        self.assertEqual(requests.smart_budget_ceiling(Control({'catch_up_max_bytes': '131072'}, 'search_memory')), 65536)
        note = requests.smart_budget_note('prepare_context', 16000, 70000, None, 131072)
        self.assertEqual(note['ceiling_bytes'], 131072)
        self.assertIn('up to 131,072 bytes', note['message'])


class WindowsBusyFiles(Folders):
    """7.0.0 Windows build: replacing settings.json waits out a file that is busy for a moment on Windows
    (antivirus, a chat reading it) on the engine's own schedule; anything else raises at once, and other
    systems never wait."""

    def test_a_busy_file_is_waited_out_on_windows_only(self):
        calls, pauses = [], []

        def replace(source, target):
            calls.append((source, target))
            if len(calls) < 3:
                raise PermissionError(13, 'The process cannot access the file because it is being used by another process')
        with mock.patch.object(SETTINGS.os, 'replace', replace):
            SETTINGS._replace('a', 'b', windows=True, sleep=pauses.append)
            self.assertEqual((len(calls), pauses), (3, [0.025, 0.050]))
            calls.clear(); pauses.clear()
            with self.assertRaises(PermissionError):
                SETTINGS._replace('a', 'b', windows=False, sleep=pauses.append)
            self.assertEqual((len(calls), pauses), (1, []), 'other systems: no wait')

        def always_busy(source, target):
            calls.append(source)
            raise PermissionError(13, 'busy')
        calls.clear()
        with mock.patch.object(SETTINGS.os, 'replace', always_busy), self.assertRaises(PermissionError):
            SETTINGS._replace('a', 'b', windows=True, sleep=pauses.append)
        self.assertEqual((len(calls), pauses), (8, list(SETTINGS._BUSY_DELAYS)))

        def gone(source, target):
            raise FileNotFoundError(2, 'gone')
        pauses.clear()
        with mock.patch.object(SETTINGS.os, 'replace', gone), self.assertRaises(FileNotFoundError):
            SETTINGS._replace('a', 'b', windows=True, sleep=pauses.append)
        self.assertEqual(pauses, [], 'only a busy file is waited for')

    def test_saving_and_setting_aside_go_through_the_wait(self):
        import inspect
        self.assertIn('_replace(temp, path)', inspect.getsource(SETTINGS._atomic_write))
        self.assertIn('_replace(path, aside)', inspect.getsource(SETTINGS.set_aside_unreadable))
        self.assertNotIn('os.replace(', inspect.getsource(SETTINGS._atomic_write) + inspect.getsource(SETTINGS.set_aside_unreadable))

    @unittest.skipUnless(os.name == 'nt', 'Windows file sharing')
    def test_a_save_on_windows_waits_for_a_reader_to_finish(self):
        import threading
        SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': 4}, None, path=self.file)
        reader = open(self.file, 'rb')        # a chat reading the file just as the panel replaces it
        threading.Timer(0.3, reader.close).start()
        try:
            entry = SETTINGS.save(self.project, {'continuity.checkpoint_interval_divisor': 6}, 1, path=self.file)
        finally:
            reader.close()
        self.assertEqual(entry['revision'], 2)
        saved = json.loads(self.file.read_text(encoding='utf-8'))['projects'][os.path.realpath(self.project)]
        self.assertEqual((saved['revision'], saved['values']), (2, {'continuity.checkpoint_interval_divisor': 6}))


if __name__ == '__main__':
    unittest.main()
