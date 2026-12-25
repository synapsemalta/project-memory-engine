# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.5.0 Windows build (W36): the watcher's facts always hold the chat of the hook call.

a hosted test run (#20261103.5, 3 Nov 2026): test_v750_watch_engine's facts test saw an empty chat list on Windows. The
facts file gives its collection 50 ms; on Windows a read of the continuity store first takes the store's exclusive
lock (there is no shared read there), and waiting for it can use up the whole budget before the first row, so no chat
was read at all. The Windows engine now reads the chat of the hook call first and always, even past the budget; the
other chats still stop at it. This file is in the Windows package only (tools/mac/windows_fixes_750.py adds it with
the fix); the Mac engine is unchanged.

Plain SQLite tables with the columns the facts read and a stand-in core, so these checks run on any system.
Synthetic chats only.
"""
import contextlib
import importlib.util
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from test_v620_m1 import SCRIPTS

spec = importlib.util.spec_from_file_location('pm750_w36_facts', SCRIPTS / 'memory_v75_watch_facts.py')
facts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(facts)

NOW = 1_800_000_000_000
THIS = 'codex:w36-this-chat'
OTHERS = ('codex:w36-newer-chat', 'claude-code:w36-older-chat')


def store():
    """The continuity tables the facts read; the hook's own chat is not the most recently updated one."""
    conn = sqlite3.connect(':memory:')
    conn.executescript(
        'CREATE TABLE pm65_watch(watch_key TEXT, host_session_key TEXT, task_run_id TEXT, state_json TEXT,'
        ' updated_ms INTEGER);'
        'CREATE TABLE pm65_checkpoint_requests(watch_key TEXT, state TEXT, created_ms INTEGER);'
        'CREATE TABLE pm65_recovery_ledger(watch_key TEXT, state TEXT, allowance_json TEXT, charged_bytes INTEGER,'
        ' created_ms INTEGER);'
        'CREATE TABLE checkpoints(host_session_key TEXT, payload_json TEXT, created_ts TEXT);'
        'CREATE TABLE pm65_consolidation_passes(state TEXT, updated_ms INTEGER, host_session_key TEXT);'
        'CREATE TABLE pm65_consolidation_items(field TEXT, disposition TEXT, updated_ms INTEGER);')
    for age, key in ((0, OTHERS[0]), (1000, THIS), (2000, OTHERS[1])):
        conn.execute('INSERT INTO pm65_watch VALUES (?,?,?,?,?)',
                     ('WATCH-' + key, key, 'RUN-' + key, '{"recovery_due": true}', NOW - age))
    return conn


class StandInCore:
    """Only what collect() uses: the continuity store here; the durable one is refused (named as missing)."""

    def __init__(self, conn, directory):
        self.conn, self.directory = conn, directory

    def now(self):
        return NOW

    @contextlib.contextmanager
    def connection(self, *, plane='durable', maintenance=False):
        if plane != 'continuity':
            raise RuntimeError('not in this test')
        yield self.conn


class HookChatFirst(unittest.TestCase):
    def setUp(self):
        self.conn = store()
        self.addCleanup(self.conn.close)

    def chats(self, deadline, first):
        return [c['chat'] for c in facts._chats(None, self.conn, NOW, deadline, first).values()]

    def test_past_the_budget_the_hook_chat_is_still_read_and_only_it(self):
        self.assertEqual(self.chats(time.monotonic() - 1, THIS), [facts.digest(THIS)])

    def test_within_the_budget_every_chat_is_read_the_hook_chat_first(self):
        expected = [facts.digest(k) for k in (THIS, OTHERS[0], OTHERS[1])]
        self.assertEqual(self.chats(time.monotonic() + 60, THIS), expected)

    def test_without_a_hook_chat_the_newest_chat_still_counts(self):
        self.assertEqual(self.chats(time.monotonic() - 1, None), [facts.digest(OTHERS[0])])

    def test_collect_past_its_budget_keeps_the_hook_chat_and_says_it_ran_out_of_time(self):
        with tempfile.TemporaryDirectory() as folder:
            out = facts.collect(StandInCore(self.conn, Path(folder)), 'SessionStart', THIS, budget_s=-1)
        self.assertEqual([c['chat'] for c in out['chats']], [facts.digest(THIS)])
        self.assertTrue(out['chats'][0]['recovery_due'])
        self.assertIn({'part': 'time', 'code': 'over_budget'}, out['missing'])
        self.assertIn('durable', [m['part'] for m in out['missing']])
        self.assertEqual(out['event']['chat'], facts.digest(THIS))


if __name__ == '__main__':
    unittest.main()
