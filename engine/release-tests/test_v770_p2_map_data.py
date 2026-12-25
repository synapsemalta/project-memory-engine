# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7: Nearby by meaning and Check for clashes for one memory, for the control panel's memory map.

memory_v77_map_data compares the meaning fingerprints the project's search already keeps (pm_vectors); no model runs.
A real store saved through the engine's own API checks the queries, the read connections and that reading never
writes (its fingerprints are written here directly, as real ones need the search model). A stand-in store with the
same tables checks the ordering, the floor, the limit, the provider chosen, and the look-alike finder aimed at one
memory.
"""
import contextlib
import json
import math
import sqlite3
import struct
import time
import unittest

from test_v620_m1 import SCRIPTS
import test_v700_person_review as review_cases


def load():
    import importlib.util
    import sys
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location('pm770_map_data_under_test', SCRIPTS / 'memory_v77_map_data.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MAP = load()


def unit(*values):
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


def blob(values):
    return struct.pack('<%df' % len(values), *values)


class RealStoreTests(review_cases.PersonReviewTests):
    for _name in [n for n in dir(review_cases.PersonReviewTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def fingerprints(self, f, vectors, provider='provider-a'):
        """Fingerprints written straight into the disposable store (real ones need the search model)."""
        with contextlib.closing(sqlite3.connect(str(f.db))) as c:
            # the store's writer guard, as other fixtures that write a table directly register it
            c.create_function('pm_writer_api_version', 0, lambda: 2)
            c.create_function('pm_write_authorized', 0, lambda: 1)
            c.create_function('pm_maintenance_authorized', 0, lambda: 1)
            for (kind, rid), values in vectors.items():
                version = c.execute('SELECT current_version FROM pm_records WHERE kind=? AND record_id=?', (kind, rid)).fetchone()[0]
                c.execute('INSERT INTO pm_vectors(kind,record_id,record_version,provider_fingerprint,model_id,model_revision,'
                          'input_sha256,dimension,encoding,vector,job_id,created_at_ms) VALUES (?,?,?,?,?,NULL,?,?,?,?,?,?)',
                          (kind, rid, version, provider, 'test-model', 'a' * 64, len(values), 'f32le', blob(values),
                           'job-' + rid, int(time.time() * 1000)))
            c.commit()

    def test_nearby_reads_the_kept_fingerprints_and_never_writes(self):
        f = self.seeded()
        self.fingerprints(f, {('decision', 'DEC-PROPOSED'): unit(1, 0, 0, .1), ('decision', 'DEC-ACCEPTED'): unit(.9, .3, 0, 0),
                              ('constraint', 'RULE-PROPOSED'): unit(.5, 1, 0, 0)})
        before = self.sqlstate(f)
        out = MAP.nearby(f.module, f.legacy, f.root, 'decision', 'DEC-PROPOSED')
        self.assertEqual(before, self.sqlstate(f), 'reading never writes')
        self.assertEqual((out['state'], out['found'], out['fingerprint']), ('here', True, True))
        self.assertEqual([x['id'] for x in out['nearby']], ['DEC-ACCEPTED', 'RULE-PROPOSED'], 'closest first, never itself')
        self.assertEqual(out['nearby'][0]['summary'], 'Sync merges by paragraph')
        self.assertTrue(1 >= out['nearby'][0]['score'] > out['nearby'][1]['score'] >= MAP.NEARBY_FLOOR)
        self.assertEqual(out['compared'], 2)
        # a memory with no fingerprint is said to have none; one that is not there is not found
        none = MAP.nearby(f.module, f.legacy, f.root, 'decision', 'DEC-OTHER')
        self.assertEqual((none['found'], none['fingerprint'], none['nearby']), (True, False, []))
        self.assertFalse(MAP.nearby(f.module, f.legacy, f.root, 'decision', 'DEC-NOPE')['found'])
        with self.assertRaises(ValueError):
            MAP.nearby(f.module, f.legacy, f.root, 'pm_records', 'DEC-PROPOSED')

    def test_a_retired_memory_is_never_called_near(self):
        f = self.seeded()
        self.fingerprints(f, {('decision', 'DEC-PROPOSED'): unit(1, 0), ('decision', 'DEC-ACCEPTED'): unit(1, .1),
                              ('decision', 'DEC-OTHER'): unit(1, .2)})
        self.review(f, 'decision', 'DEC-ACCEPTED', 'retire', reason='No longer true')
        out = MAP.nearby(f.module, f.legacy, f.root, 'decision', 'DEC-PROPOSED')
        self.assertEqual([x['id'] for x in out['nearby']], ['DEC-OTHER'], 'a retired one has a new version and is deleted')


class StandIn:
    """The tables nearby() reads, in memory."""

    def __init__(self, records, vectors):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            'CREATE TABLE pm_records(kind,record_id,current_version,status,authority,deleted_at_ms,updated_at_ms);'
            'CREATE TABLE pm_versions(kind,record_id,version,payload_json);'
            'CREATE TABLE pm_vectors(kind,record_id,record_version,provider_fingerprint,dimension,vector,created_at_ms,model_id);')
        for i, record in enumerate(records):
            kind, rid, summary, status = record[:4]
            authority = record[4] if len(record) > 4 else 'agent'
            deleted = 1 if status == 'deleted' else None
            self.conn.execute('INSERT INTO pm_records VALUES (?,?,?,?,?,?,?)', (kind, rid, 1, status, authority, deleted, i))
            self.conn.execute('INSERT INTO pm_versions VALUES (?,?,1,?)', (kind, rid, json.dumps({'content': {'summary': summary}})))
        for key, values in vectors.items():
            kind, rid = key[:2]
            provider = key[2] if len(key) > 2 else 'provider-a'
            self.conn.execute('INSERT INTO pm_vectors VALUES (?,?,1,?,?,?,0,\'qwen3-embedding:0.6b\')', (kind, rid, provider, len(values), blob(values)))

    def __call__(self, V, L, root, clock=None):
        return self

    def durable(self):
        return contextlib.nullcontext(self.conn)


class StandInTests(unittest.TestCase):
    def run_with(self, records, vectors, kind, rid):
        data = MAP.panel_data()
        original = data.Reader, data.where
        data.Reader, data.where = StandIn(records, vectors), lambda root: ('here', None)
        try:
            return MAP.nearby(None, None, '/nowhere', kind, rid)
        finally:
            data.Reader, data.where = original

    def test_closest_first_at_most_eight_and_nothing_too_far(self):
        records = [('decision', 'DEC-ME', 'Ship one release at a time', 'accepted')]
        records += [('step', 'NOTE-%02d' % i, 'Note %d' % i, 'active') for i in range(12)]
        vectors = {('decision', 'DEC-ME'): unit(1, 0)}
        for i in range(12):           # NOTE-00 is the closest; the last ones point away
            angle = i * math.pi / 22
            vectors[('step', 'NOTE-%02d' % i)] = [math.cos(angle), math.sin(angle)]
        out = self.run_with(records, vectors, 'decision', 'DEC-ME')
        ids = [x['id'] for x in out['nearby']]
        self.assertEqual(ids, ['NOTE-%02d' % i for i in range(8)], 'the eight closest, closest first')
        self.assertTrue(all(a['score'] >= b['score'] for a, b in zip(out['nearby'], out['nearby'][1:])))
        far = self.run_with(records, {('decision', 'DEC-ME'): unit(1, 0), ('step', 'NOTE-00'): unit(0, 1)}, 'decision', 'DEC-ME')
        self.assertEqual(far['nearby'], [], 'nothing in common: nothing listed')

    def test_requests_retired_memories_other_sizes_and_other_providers_are_left_out(self):
        records = [('decision', 'DEC-ME', 'Use tabs', 'accepted'), ('task', 'REQ-1', 'Asked by the person', 'active', 'user_intent'),
                   ('decision', 'DEC-GONE', 'Use tabs', 'deleted'), ('step', 'NOTE-WIDE', 'Wider fingerprint', 'active'),
                   ('step', 'NOTE-OLD', 'Old model', 'active'), ('step', 'NOTE-OK', 'Indent with tabs', 'active'),
                   ('step', 'NOTE-OK2', 'Tabs in files', 'active')]
        vectors = {('decision', 'DEC-ME'): unit(1, .1), ('task', 'REQ-1'): unit(1, .1), ('decision', 'DEC-GONE'): unit(1, .1),
                   ('step', 'NOTE-WIDE'): unit(1, .1, 0), ('step', 'NOTE-OLD', 'provider-old'): unit(1, .1),
                   ('step', 'NOTE-OK'): unit(1, .2), ('step', 'NOTE-OK2'): unit(1, .3)}
        out = self.run_with(records, vectors, 'decision', 'DEC-ME')
        self.assertEqual([x['id'] for x in out['nearby']], ['NOTE-OK', 'NOTE-OK2'])

    def test_the_provider_most_memories_have_wins(self):
        records = [('decision', 'DEC-ME', 'Use tabs', 'accepted'), ('step', 'NOTE-A', 'A', 'active'), ('step', 'NOTE-B', 'B', 'active'),
                   ('step', 'NOTE-C', 'C', 'active')]
        vectors = {('decision', 'DEC-ME', 'old'): unit(1, 0), ('decision', 'DEC-ME', 'new'): unit(0, 1),
                   ('step', 'NOTE-A', 'new'): unit(0, 1), ('step', 'NOTE-B', 'new'): unit(.1, 1), ('step', 'NOTE-C', 'old'): unit(1, 0)}
        out = self.run_with(records, vectors, 'decision', 'DEC-ME')
        self.assertEqual([x['id'] for x in out['nearby']], ['NOTE-A', 'NOTE-B'])

    def test_check_for_clashes_aims_the_look_alike_finder_at_one_memory(self):
        records = [('decision', 'DEC-ME', 'Use pure black on phones', 'accepted'),
                   ('decision', 'DEC-NOT', 'Never use pure black on phones', 'proposed'),
                   ('decision', 'DEC-SAME', 'Use pure black on phones', 'accepted'),
                   ('constraint', 'RULE-OLD', 'Never use pure black on phones', 'superseded'),
                   ('step', 'NOTE-NOT', 'Never use pure black on phones', 'active'),
                   ('decision', 'DEC-FAR', 'Sync merges by paragraph', 'accepted')]
        vectors = {('decision', 'DEC-ME'): unit(1, .1, 0), ('decision', 'DEC-NOT'): unit(1, .2, 0),
                   ('decision', 'DEC-SAME'): unit(1, .1, .01), ('constraint', 'RULE-OLD'): unit(1, .2, 0),
                   ('step', 'NOTE-NOT'): unit(1, .2, 0), ('decision', 'DEC-FAR'): unit(0, 0, 1)}
        out = self.run_with(records, vectors, 'decision', 'DEC-ME')
        found = {p['b']['id']: p for p in out['clashes']}
        self.assertEqual(sorted(found), ['DEC-NOT', 'DEC-SAME'], 'decisions and rules that apply or wait, never a note or an old one')
        self.assertEqual((found['DEC-NOT']['kind'], found['DEC-NOT']['why']), ('clash', ['one_says_not']))
        self.assertEqual(found['DEC-SAME']['kind'], 'duplicate')
        self.assertEqual(out['clashes'][0]['kind'], 'clash', 'clashes first')
        self.assertTrue(all(p['a']['id'] == 'DEC-ME' for p in out['clashes']))
        self.assertNotIn('DEC-FAR', json.dumps(out['clashes']))

    def test_a_fingerprint_that_cannot_be_read_is_skipped(self):
        records = [('decision', 'DEC-ME', 'Use tabs', 'accepted'), ('step', 'NOTE-BAD', 'Bad', 'active'), ('step', 'NOTE-OK', 'Tabs', 'active')]
        data = MAP.panel_data()
        original = data.Reader, data.where
        stand_in = StandIn(records, {('decision', 'DEC-ME'): unit(1, 0), ('step', 'NOTE-OK'): unit(1, .1)})
        stand_in.conn.execute('INSERT INTO pm_vectors VALUES (?,?,1,?,?,?,0,\'qwen3-embedding:0.6b\')', ('step', 'NOTE-BAD', 'provider-a', 2, b'\x00\x00\x00'))
        stand_in.conn.execute('INSERT INTO pm_vectors VALUES (?,?,1,?,?,?,0,\'qwen3-embedding:0.6b\')', ('step', 'NOTE-BAD', 'provider-a', 2, blob([0.0, 0.0])))
        data.Reader, data.where = stand_in, lambda root: ('here', None)
        try:
            out = MAP.nearby(None, None, '/nowhere', 'decision', 'DEC-ME')
        finally:
            data.Reader, data.where = original
        self.assertEqual([x['id'] for x in out['nearby']], ['NOTE-OK'])

    def test_a_memory_that_is_not_here_is_reported_by_its_state(self):
        data = MAP.panel_data()
        original = data.where
        data.where = lambda root: ('copied', None)
        try:
            out = MAP.nearby(None, None, '/nowhere', 'decision', 'DEC-ME')
        finally:
            data.where = original
        self.assertEqual((out['state'], out['found'], out['nearby']), ('copied', False, []))


if __name__ == '__main__':
    unittest.main()
