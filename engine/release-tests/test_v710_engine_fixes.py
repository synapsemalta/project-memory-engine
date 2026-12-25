# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.1: the engine fixes and the stand-in old writer's own checks.

E6  when Project Memory Setup's own hooks run, status lists only the events Setup registered;
E7  quick housekeeping after a save embeds a new request's summary first;
T1  the U10 concurrency matrix keeps its report out of the folders above the engine;
T2  the stand-in for the 6.2.0 checkpoint-04 writer differs from today's engine in exactly the two checks it says.
Disposable stores and copies only.
"""
import difflib
import importlib.util
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from test_v620_m1 import M1Fixture, SCRIPTS
import test_v620_m2_actions_r3 as actions_r3
import test_v660_phase3 as phase3

ROOT = SCRIPTS.parents[2]
# pmsetup.integrations.EVENTS in Project Memory Setup: the events its own hooks register
SETUP_EVENTS = {'codex': ['SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'PostCompact'],
                'claude-code': ['SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact']}


def load(path):
    spec = importlib.util.spec_from_file_location('pm710_' + uuid.uuid4().hex, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RegisteredEventsTests(unittest.TestCase):
    """E6."""

    def test_every_copy_of_the_hook_is_the_same(self):
        copies = [p for p in ROOT.rglob('continuity_hook.py') if 'release-tests' not in p.parts]
        self.assertGreaterEqual(len(copies), 7)
        self.assertEqual(len({p.read_bytes() for p in copies}), 1, copies)

    def test_setups_list_narrows_what_status_reports_in_the_manifests_order(self):
        hook = load(SCRIPTS / 'continuity_hook.py')
        for host, events in SETUP_EVENTS.items():
            manifest = hook.HOOK_CAPABILITIES_BY_HOST[host]
            with self.subTest(host=host), mock.patch.dict(os.environ, {'PROJECT_MEMORY_REGISTERED_EVENTS': ','.join(events)}):
                reported = hook._reported_capabilities(host)
                self.assertEqual(list(reported), [e for e in manifest if e in events])
                self.assertNotIn('SubagentStart', reported)
                self.assertLess(len(reported), len(manifest))

    def test_the_list_never_adds_an_event_and_a_useless_one_leaves_the_manifest(self):
        hook = load(SCRIPTS / 'continuity_hook.py')
        manifest = hook.HOOK_CAPABILITIES_BY_HOST['codex']
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('PROJECT_MEMORY_REGISTERED_EVENTS', None)
            self.assertEqual(hook._reported_capabilities('codex'), manifest)          # a plugin's own hooks: as before
        for raw, expected in (('', manifest), ('Interrupt,Nonsense', manifest), (' , ', manifest),
                              ('Stop, Interrupt', ('Stop',))):
            with self.subTest(raw=raw), mock.patch.dict(os.environ, {'PROJECT_MEMORY_REGISTERED_EVENTS': raw}):
                self.assertEqual(hook._reported_capabilities('codex'), expected)
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_REGISTERED_EVENTS': 'Stop'}):
            self.assertIsNone(hook._reported_capabilities('cowork'))                  # no hooks there at all

    def test_the_helper_and_the_heartbeat_are_given_the_narrowed_list(self):
        hook = load(SCRIPTS / 'continuity_hook.py')
        calls = []

        def run(args, **kw):
            calls.append((args, kw['env']))
            return mock.Mock(returncode=0, stdout='{}', stderr='')

        events = SETUP_EVENTS['claude-code']
        narrowed = ','.join(e for e in hook.HOOK_CAPABILITIES_BY_HOST['claude-code'] if e in events)
        with mock.patch.object(hook.subprocess, 'run', run), \
                mock.patch.dict(os.environ, {'PROJECT_MEMORY_REGISTERED_EVENTS': ','.join(events)}):
            hook._run('helper.py', 'memory.sqlite', ['continuity_status'], 'claude-code')
            hook._record_adapter_heartbeat('helper.py', 'memory.sqlite', {'hook_event_name': 'Stop', 'session_id': 's-1'}, 'claude-code')
        self.assertEqual([env['PROJECT_MEMORY_HOOK_CAPABILITIES'] for _, env in calls], [narrowed, narrowed])
        args = calls[1][0]
        self.assertEqual(args[args.index('--capabilities') + 1], narrowed)


class SummaryFirstTests(M1Fixture):
    """E7: on a machine where the INDEX job alone outlasts the default second, the request summary still
    gets its search entry, because it now goes first."""
    locals().update(phase3.borrow(phase3.PastRequestsTier))

    def test_the_request_summary_is_embedded_first_within_the_default_time(self):
        f = self.provider_fixture()
        claimed = []

        def busy(name, core, details):
            if name == 'job_claimed':
                claimed.append(details['job']['kind'])
                if details['job']['kind'] != 'embedding':
                    time.sleep(1.5)

        f.core.fault_hook = busy
        try:
            with mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''}):
                req, out = self.capture(f)
        finally:
            f.core.fault_hook = None
        self.assertTrue(out['ok'], out)
        rid = req['structured_request']['active_request_id']
        self.assertEqual(claimed[:1], ['embedding'], claimed)
        self.assertEqual(len(self.query(f, "SELECT * FROM pm_vectors WHERE kind='task' AND record_id=?", (rid,))), 1)
        # the INDEX job is not lost: it ran in the time left, or waits for the next save as before
        states = {r['state'] for r in self.query(f, "SELECT state FROM pm_jobs WHERE receipt_id=? AND kind='projection_refresh'",
                                                    (out['receipt_id'],))}
        self.assertTrue(states and states <= {'succeeded', 'queued', 'retry_wait', 'running', 'obsolete'}, states)


class U10ReportTests(unittest.TestCase):
    """T1."""

    def report(self, env):
        with mock.patch.dict(os.environ, env):
            if 'PM_M3_U10_REPORT' not in env:
                os.environ.pop('PM_M3_U10_REPORT', None)
            return load(Path(__file__).with_name('test_v620_m3_u10.py')).REPORT

    def test_the_report_goes_to_a_temporary_folder_unless_named(self):
        report = self.report({})
        self.assertTrue(report.is_relative_to(Path(tempfile.gettempdir())), report)
        self.assertNotEqual(report, Path(__file__).resolve().parents[3] / 'evidence/u10-draft.json')
        named = Path(tempfile.gettempdir()) / 'named-u10' / 'report.json'
        self.assertEqual(self.report({'PM_M3_U10_REPORT': str(named)}), named)


class StandInWriterTests(unittest.TestCase):
    """T2: the stand-in is what its label says, and nothing more."""

    def test_the_stand_in_differs_from_todays_engine_in_exactly_the_two_checks(self):
        root = actions_r3.stand_in_scripts()
        today = (SCRIPTS / 'memory_v62_actions.py').read_text(encoding='utf-8').splitlines()
        stand_in = (root / 'memory_v62_actions.py').read_text(encoding='utf-8').splitlines()
        changed = [line for line in difflib.unified_diff(today, stand_in, lineterm='', n=0)
                   if line[:1] in '+-' and not line.startswith(('+++', '---'))]
        removed = [x[1:] for x in changed if x.startswith('-')]
        added = [x[1:] for x in changed if x.startswith('+')]
        self.assertEqual((len(removed), len(added)), (2, 2), changed)
        expected = []
        for line in removed:
            hits = [(t, o) for t, o in actions_r3.STAND_IN_CHECKS if t in line]
            self.assertEqual(len(hits), 1, line)
            expected.append(line.replace(*hits[0]))
        self.assertEqual(sorted(added), sorted(expected))
        others = {p.name for p in root.iterdir() if p.is_file()} - {'memory_v62_actions.py'}
        for name in others:
            self.assertEqual((root / name).read_bytes(), (SCRIPTS / name).read_bytes(), name)
        self.assertIn('Not evidence about genuine 6.2.0 data', (root.parent / 'STAND-IN.txt').read_text(encoding='utf-8'))

    def test_the_originals_still_need_the_genuine_sources(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('PM620_ORIGINAL04_SCRIPTS', None)
            case = actions_r3.ReplayOutcomeTests()
            with self.assertRaises(unittest.SkipTest):
                case.historical('local-direct')


if __name__ == '__main__':
    unittest.main(verbosity=2)
