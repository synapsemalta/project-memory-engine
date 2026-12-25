# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.2: the control panel's numbers are counted in the store, not in the list it loads.

The panel's server sends a project's records with a load limit: every decision and rule, and the newest other
records up to MAX_NOTES (memory_v70_panel_data.records). A count made over that list falls short in a large
project. summary() and detail() now carry "counts": how many memories the store holds, how many were loaded, and
the ones the limit left out by kind and status. Read-only, as everything in this module.
"""
import time
import uuid

import test_v700_person_review as review_cases
from test_v700_panel_data import DATA


class PanelCountsTests(review_cases.PersonReviewTests):
    for _name in [n for n in dir(review_cases.PersonReviewTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def save(self, f, mutations):
        context = f.core.execute('prepare_context', f.req(query='Seed', budget={'max_bytes': 65536}))
        self.assertTrue(context['ok'], context)
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()),
                                                      context_id=context['data']['context_id'], mutations=mutations))
        self.assertTrue(saved['ok'], saved)

    def large(self):
        """Two decisions, then five older notes, then four newer records (two notes, an open task, a source)."""
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        self.save(f, [{'action': 'create', 'kind': 'decision', 'id': f'DEC-{i}', 'expected_version': 0,
                       'content': {'summary': f'Decision {i}', 'body': 'Why.'}} for i in range(2)])
        time.sleep(0.02)
        self.save(f, [{'action': 'create', 'kind': 'step', 'id': f'OLD-{i}', 'expected_version': 0,
                       'content': {'summary': f'An older note {i}'}} for i in range(5)])
        time.sleep(0.02)
        self.save(f, [{'action': 'create', 'kind': 'step', 'id': f'NEW-{i}', 'expected_version': 0,
                       'content': {'summary': f'A newer note {i}'}} for i in range(2)]
                  + [{'action': 'create', 'kind': 'task', 'id': 'TASK-OPEN', 'expected_version': 0,
                      'content': {'summary': 'Still to do', 'status': 'pending'}},
                     {'action': 'create', 'kind': 'artifact', 'id': 'ART-1', 'expected_version': 0,
                      'content': {'path': 'docs/plan.md', 'description': 'The plan'}}])
        migrated = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(migrated['ok'], migrated)
        return f

    def limit(self, value):
        before = DATA.MAX_NOTES
        self.addCleanup(setattr, DATA, 'MAX_NOTES', before)
        DATA.MAX_NOTES = value

    def in_store(self, f):
        """Every memory in the store (a request is not one), read with plain SQL."""
        return self.query(f, "SELECT kind,record_id,status,updated_at_ms FROM pm_records WHERE kind IN "
                             "('decision','constraint','step','task','artifact') AND NOT (kind='task' AND authority='user_intent')")

    def test_under_the_limit_nothing_is_left_out(self):
        f = self.large()
        before = self.sqlstate(f)
        page = DATA.detail(f.module, f.legacy, f.root)
        card = DATA.summary(f.module, f.legacy, f.root)
        self.assertEqual(before, self.sqlstate(f), 'reading never writes')
        self.assertEqual(page['problems'], [])
        rows = self.in_store(f)
        self.assertEqual(len(rows), 11)
        self.assertEqual(page['counts'], {'records': 11, 'loaded': 11, 'omitted': [], 'omitted_before_ms': None})
        self.assertEqual(card['counts'], page['counts'])
        self.assertEqual(card['memories'], 11)

    def test_the_records_the_load_limit_leaves_out_are_still_counted(self):
        f = self.large()
        self.limit(4)
        before = self.sqlstate(f)
        page = DATA.detail(f.module, f.legacy, f.root)
        card = DATA.summary(f.module, f.legacy, f.root)
        self.assertEqual(before, self.sqlstate(f), 'reading never writes')
        self.assertEqual(page['problems'], [])
        rows = self.in_store(f)
        loaded = [r for r in page['records'] if not r['request']]
        # every decision, and the four newest other records
        self.assertEqual(sorted(r['id'] for r in loaded), ['ART-1', 'DEC-0', 'DEC-1', 'NEW-0', 'NEW-1', 'TASK-OPEN'])
        counts = page['counts']
        self.assertEqual((counts['records'], counts['loaded']), (len(rows), 6))
        old = [r for r in rows if r['record_id'].startswith('OLD-')]
        self.assertEqual(len({r['status'] for r in old}), 1)
        self.assertEqual(counts['omitted'], [{'kind': 'step', 'status': old[0]['status'], 'n': 5}])
        self.assertEqual(counts['omitted_before_ms'], max(r['updated_at_ms'] for r in old))
        # none of the loaded notes is older than the ones left out, so their status holds from that moment on
        self.assertLessEqual(counts['omitted_before_ms'], min(r['updated_ms'] for r in loaded if r['kind'] != 'decision'))
        self.assertEqual(card['counts'], counts)
        self.assertEqual(card['memories'], len(rows), 'the card counts what the list leaves out')
        self.assertEqual(len(card['created_recent']), 6, 'dates are known only for the loaded ones')

    def test_a_request_is_not_counted_as_a_memory(self):
        f = self.large()
        self.limit(1)
        page = DATA.detail(f.module, f.legacy, f.root)
        requests = self.query(f, "SELECT COUNT(*) AS n FROM pm_records WHERE kind='task' AND authority='user_intent'")[0]['n']
        memories = len(self.in_store(f))
        self.assertEqual(page['counts']['records'], memories)
        self.assertEqual(page['counts']['loaded'] + sum(g['n'] for g in page['counts']['omitted']), memories)
        self.assertEqual(len([r for r in page['records'] if r['request']]), requests)

    def test_a_part_that_cannot_be_read_leaves_the_counts_out_not_the_page(self):
        f = self.large()
        original = DATA.Reader.counts
        self.addCleanup(setattr, DATA.Reader, 'counts', original)

        def broken(self, records):
            raise RuntimeError('no counts today')
        DATA.Reader.counts = broken
        page = DATA.detail(f.module, f.legacy, f.root)
        self.assertIsNone(page['counts'])
        self.assertEqual([p['part'] for p in page['problems']], ['counts'])
        self.assertEqual(len([r for r in page['records'] if not r['request']]), 11)
        card = DATA.summary(f.module, f.legacy, f.root)
        self.assertIsNone(card['counts'])
        self.assertEqual(card['memories'], 11)
