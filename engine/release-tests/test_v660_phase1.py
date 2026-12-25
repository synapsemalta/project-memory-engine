# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.0 Phase 1: redaction precision, latest-work ordering, receipt redaction counts and housekeeping."""
import importlib.util
import os
import sqlite3
import types
import unittest
import uuid
from unittest import mock

from test_v620_m1 import M1Fixture, SCRIPTS
import test_v620_m2_capture as _capture


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DB = load('pm660_memory_db', 'memory_db.py')


class RedactionPrecision(unittest.TestCase):
    def test_numbers_that_are_not_cards_or_ibans_survive(self):
        for text in ('Deployed at 1791975185789 ms', 'Invoice 20261015000123 paid', 'ref US12ABCDEFGHIJKL',
                     'Order 4111111111111112 is not Luhn-valid', 'the password is required'):
            self.assertNotIn('[REDACTED]', DB.redact_text(text), text)

    def test_real_secrets_cards_and_ibans_are_blanked(self):
        for text in ('card 4111 1111 1111 1111', 'IBAN MT84MALT011000012345MTLCAST001S', 'GB82 WEST 1234 5698 7654 32',
                     'token: abcdefgh12345', 'call sk-abcdefghijklmnopqrstuv', 'Bearer abcdefghijklmnop'):
            self.assertIn('[REDACTED]', DB.redact_text(text), text)

    def test_password_phrases_keep_their_wording(self):
        self.assertEqual(DB.redact_text('the password is hunter2xyz'), 'the password is [REDACTED]')
        self.assertEqual(DB.redact_text("pwd was 'Summer2024!'"), "pwd was '[REDACTED]'")
        self.assertEqual(DB.redact_text('password is correcthorsebattery'), 'password is [REDACTED]')

    def test_key_names(self):
        value = DB.redact_value({'bank': 'BOV', 'swift': 'VALLMTMT', 'iban': 'pending', 'tests_passed': 961, 'bypass': 'no',
                                 'password': 'x', 'db_pass': 'abc', 'api_key': 'k', 'card_number': '1', 'cvv': '123'})
        self.assertEqual(value['bank'], 'BOV'); self.assertEqual(value['swift'], 'VALLMTMT')
        self.assertEqual(value['iban'], 'pending'); self.assertEqual(value['tests_passed'], 961); self.assertEqual(value['bypass'], 'no')
        for key in ('password', 'db_pass', 'api_key', 'card_number', 'cvv'):
            self.assertEqual(value[key], '[REDACTED]', key)

    def test_identity_screen_patterns_are_unchanged(self):
        # memory_v62 metadata screening compares these exact pattern strings.
        patterns = {p.pattern for p in DB._SECRET_VALUE_PATTERNS}
        self.assertIn(r'\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){11,30}\b', patterns)
        self.assertIn(r'(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)', patterns)


class LatestWorkOrdering(unittest.TestCase):
    def store(self):
        conn = sqlite3.connect(':memory:'); conn.row_factory = sqlite3.Row
        conn.executescript('CREATE TABLE steps(step_id TEXT PRIMARY KEY, ts TEXT NOT NULL, summary TEXT NOT NULL);'
                           'CREATE TABLE tasks(task_id TEXT PRIMARY KEY, status TEXT NOT NULL, updated_ts TEXT);'
                           'CREATE TABLE decisions(decision_id TEXT PRIMARY KEY); CREATE TABLE artifacts(artifact_id TEXT PRIMARY KEY);')
        conn.executemany('INSERT INTO steps VALUES (?,?,?)', [
            ('STEP-9', '2026-10-06T10:00:00Z', 'old numbered step'),
            ('SYN-0001', '2026-10-14T12:00:00Z', 'newest synthesised step'),
            ('STEP-3', '2026-10-01T09:00:00Z', 'oldest')])
        conn.executemany('INSERT INTO tasks VALUES (?,?,?)', [
            ('TASK-9', 'in_progress', '2026-10-02T00:00:00Z'), ('LT8-abc', 'in_progress', '2026-10-14T00:00:00Z')])
        return conn

    def test_latest_durable_work_is_the_newest_by_time(self):
        conn = self.store()
        bullets, _, as_of = DB._generated_snapshot(conn, 5)
        self.assertEqual(as_of, 'SYN-0001'); self.assertIn('newest synthesised step', bullets[0])
        self.assertEqual(DB._last_step_id(conn), 'SYN-0001')
        self.assertIn('LT8-abc, TASK-9', bullets[1])


class ReceiptRedactionCount(unittest.TestCase):
    def test_counts_only_newly_blanked_values_per_operation(self):
        core = load('pm660_v61', 'memory_v61.py')
        op = str(uuid.uuid4())
        fake = types.SimpleNamespace(L=DB, request={'operation_id': op})
        clean = core.Core._redact_value(fake, {'note': 'password is hunter2xyz', 'old': '[REDACTED]', 'ok': 'fine'})
        self.assertEqual(clean['note'], 'password is [REDACTED]')
        self.assertEqual(fake._redaction_counts, {op: 1})


class Housekeeping(M1Fixture):
    def setUp(self):
        super().setUp()
        # The suite runs with housekeeping off (conftest); these tests are about it being on.
        patcher = mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''})
        patcher.start(); self.addCleanup(patcher.stop)

    for _name, _fn in vars(_capture.CaptureTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def due(self, f):
        # Workers may only run this task's own receipts' jobs; other tasks keep theirs.
        return self.query(f, "SELECT j.job_id FROM pm_jobs j JOIN pm_commits c ON c.receipt_id=j.receipt_id "
                             "WHERE j.kind IN ('projection_refresh','continuity_delivery') AND j.state IN ('queued','retry_wait') "
                             "AND c.task_run_id='" + f.identity['task_run_id'] + "'")

    def test_a_saving_call_runs_due_index_jobs_afterwards(self):
        f = self.fixture('local-direct')
        self.capture(f)
        jobs = self.query(f, "SELECT kind,state FROM pm_jobs WHERE kind IN ('projection_refresh','continuity_delivery')")
        self.assertTrue(jobs, 'the capture should have queued index/continuity work')
        self.assertEqual(self.due(f), [], jobs)
        self.assertTrue([j for j in jobs if j['state'] == 'succeeded'], jobs)

    def test_switched_off_leaves_jobs_for_jobs_run(self):
        f = self.fixture('local-direct')
        config = f.core.directory / 'config.yaml'
        text = config.read_text(encoding='utf-8')
        line = '  housekeeping_max_jobs: 0\n'
        text = text.replace('continuity:\n', 'continuity:\n' + line, 1) if 'continuity:\n' in text else text + '\ncontinuity:\n' + line
        config.write_text(text, encoding='utf-8')
        self.capture(f)
        self.assertNotEqual(self.due(f), [])


if __name__ == '__main__':
    unittest.main()
