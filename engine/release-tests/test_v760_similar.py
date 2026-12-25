# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: look-alike and possibly clashing decisions and rules, for the control panel. No language model.

The finder compares the meaning fingerprints the project's search already keeps (pm_vectors). A stand-in store with
the same tables holds the records and their fingerprints here (real fingerprints need the search model).
"""
import contextlib
import json
import math
import sqlite3
import struct
import unittest

from test_v620_m1 import SCRIPTS


def load():
    import importlib.util
    import sys
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location('pm760_panel_data', SCRIPTS / 'memory_v70_panel_data.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


data = load()


def unit(*values):
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


class StandIn:
    def __init__(self, records, vectors):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            'CREATE TABLE pm_records(kind,record_id,current_version,status,deleted_at_ms,updated_at_ms);'
            'CREATE TABLE pm_versions(kind,record_id,version,payload_json);'
            'CREATE TABLE pm_vectors(kind,record_id,record_version,provider_fingerprint,dimension,vector,model_id);')
        for i, (kind, rid, summary, status) in enumerate(records):
            self.conn.execute('INSERT INTO pm_records VALUES (?,?,?,?,NULL,?)', (kind, rid, 1, status, i))
            self.conn.execute('INSERT INTO pm_versions VALUES (?,?,1,?)',
                              (kind, rid, json.dumps({'content': {'summary': summary}})))
        for (kind, rid), values in vectors.items():
            self.conn.execute('INSERT INTO pm_vectors VALUES (?,?,1,?,?,?,\'qwen3-embedding:0.6b\')',
                              (kind, rid, 'provider-a', len(values), struct.pack('<%df' % len(values), *values)))

    def __call__(self, V, L, root, clock=None):
        return self

    def durable(self):
        return contextlib.nullcontext(self.conn)


class SimilarTests(unittest.TestCase):
    def run_with(self, records, vectors):
        original = data.Reader
        data.Reader = StandIn(records, vectors)
        try:
            return data.similar(None, None, '/nowhere')
        finally:
            data.Reader = original

    def test_look_alikes_clashes_and_records_without_a_fingerprint(self):
        records = [('constraint', 'RULE-A', 'Shared links expire after 30 days', 'accepted'),
                   ('constraint', 'RULE-B', 'Shared links expire after 30 days unless renewed', 'accepted'),
                   ('constraint', 'RULE-C', 'Shared links expire after 90 days', 'accepted'),
                   ('decision', 'DEC-D', 'Never use pure black on phones', 'accepted'),
                   ('decision', 'DEC-E', 'Use pure black on phones', 'proposed'),
                   ('decision', 'DEC-F', 'Sync merges by paragraph', 'accepted')]
        vectors = {('constraint', 'RULE-A'): unit(1, 0, 0, .02), ('constraint', 'RULE-B'): unit(1, 0, 0, .05),
                   ('constraint', 'RULE-C'): unit(1, .3, 0, 0), ('decision', 'DEC-D'): unit(0, 1, .2, 0),
                   ('decision', 'DEC-E'): unit(0, 1, .25, 0)}
        out = self.run_with(records, vectors)
        self.assertEqual((out['checked'], out['missing'], out['records']), (5, 1, 6))
        found = {(p['a']['id'], p['b']['id']): p for p in out['pairs']}
        dup = found.get(('RULE-A', 'RULE-B')) or found.get(('RULE-B', 'RULE-A'))
        self.assertEqual(dup['kind'], 'duplicate')
        black = found.get(('DEC-D', 'DEC-E')) or found.get(('DEC-E', 'DEC-D'))
        self.assertEqual((black['kind'], black['why']), ('clash', ['one_says_not']))
        days = [p for k, p in found.items() if 'RULE-C' in k]
        self.assertTrue(days and all(p['kind'] == 'clash' and 'different_numbers' in p['why'] for p in days))
        self.assertEqual(out['pairs'][0]['kind'], 'clash', 'clashes first')
        self.assertNotIn('DEC-F', json.dumps(out['pairs']), 'no fingerprint: counted, not compared')

    def test_nothing_alike_gives_nothing(self):
        records = [('decision', 'DEC-1', 'Ship on Fridays', 'accepted'), ('decision', 'DEC-2', 'Use tabs', 'accepted')]
        vectors = {('decision', 'DEC-1'): unit(1, 0), ('decision', 'DEC-2'): unit(0, 1)}
        self.assertEqual(self.run_with(records, vectors)['pairs'], [])


if __name__ == '__main__':
    unittest.main()
