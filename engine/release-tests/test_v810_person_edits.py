# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.1: the person deletes, puts back, edits, finishes and erases a memory of any kind in the control panel.

Disposable stores, made as in test_v700_person_review (the same fixture and the same call the panel server makes), with a
note, a task and a source beside the decisions and rules. Checked: what each click changes and what stays, that a deleted
memory is out of everything a chat is given (the search, the always-applies set, INDEX.md) and comes back whole, and that
no byte of an erased memory's words is left in the store's files.
"""
import json
import os
from pathlib import Path
import sqlite3
import uuid
from unittest import mock

from test_v700_person_review import REVIEW, SESSION, PersonReviewTests as Base, load

WORDS = {'NOTE-FERRY': ('The ferry to Marigold Quay leaves at 07:12 sharp', 'Said by the "harbour master"\nin a letter, twice.'),
         'TASK-LANTERN': ('Buy nine paper lanterns for the jetty', 'Ask Quillon for the red ones'),
         'SOURCE-CHART': ('docs/tide-chart-1962.pdf', 'The hand-drawn tide chart of 1962'),
         'DEC-ACCEPTED': ('Sync merges by paragraph', 'The newer paragraph wins.')}


class PersonEditTests(Base):
    for _name in [n for n in dir(Base) if n.startswith('test')]:   # only this file's tests run here
        locals()[_name] = None

    def filled(self):
        """The seeded store plus a note, a task and a source, saved by a chat the way 8.x saves them."""
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        f.core.approval_attestor = lambda mutation, actor: {'approved': True, 'actor': 'synthetic fixture human', 'source_ref': 'fixture:seed'}
        c = f.core.execute('prepare_context', f.req(query='Seed', budget={'max_bytes': 65536}))
        w = WORDS
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()), context_id=c['data']['context_id'], mutations=[
            {'action': 'create', 'kind': 'decision', 'id': 'DEC-ACCEPTED', 'expected_version': 0, 'status': 'accepted',
             'content': {'summary': w['DEC-ACCEPTED'][0], 'body': w['DEC-ACCEPTED'][1]}},
            {'action': 'create', 'kind': 'constraint', 'id': 'RULE-SHORT', 'expected_version': 0, 'status': 'accepted',
             'content': {'summary': 'Never call before nine', 'body': 'Never call before nine'}},
            {'action': 'create', 'kind': 'step', 'id': 'NOTE-FERRY', 'expected_version': 0,
             'content': {'summary': w['NOTE-FERRY'][0], 'details': w['NOTE-FERRY'][1], 'tags': ['harbour']}},
            {'action': 'create', 'kind': 'task', 'id': 'TASK-LANTERN', 'expected_version': 0,
             'content': {'summary': w['TASK-LANTERN'][0], 'next_action': w['TASK-LANTERN'][1], 'status': 'open'}},
            {'action': 'create', 'kind': 'artifact', 'id': 'SOURCE-CHART', 'expected_version': 0,
             'content': {'path': w['SOURCE-CHART'][0], 'description': w['SOURCE-CHART'][1]}}]))
        self.assertTrue(saved['ok'], saved)
        f.core.approval_attestor = None
        migrated = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(migrated['ok'], migrated)
        return f

    def click(self, f, kind, record_id, action, content=None, **more):
        row, _ = self.head(f, kind, record_id)
        project_id, epoch = self.store_identity(f)
        return REVIEW.review(REVIEW.prepare_core(f.module, f.legacy, f.db), f.module, kind=kind, record_id=record_id,
                             expected_version=row['current_version'], expected_sha256=row['payload_sha256'], action=action,
                             operation_id=more.pop('operation_id', None) or str(uuid.uuid4()), project_id=project_id, store_epoch=epoch,
                             session=SESSION, actor='alex', content=content, **more)

    def erase(self, f, kind, record_id):
        project_id, epoch = self.store_identity(f)
        return REVIEW.erase(REVIEW.prepare_core(f.module, f.legacy, f.db), f.module, kind=kind, record_id=record_id, project_id=project_id,
                            store_epoch=epoch, session=SESSION, actor='alex')

    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(REVIEW.ReviewError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def found(self, f, words):
        """Which records the word index gives for these words, as a search reads it."""
        return sorted({r['ref_id'] for r in self.query(f, 'SELECT ref_id FROM mem_fts WHERE mem_fts MATCH ?', ('"' + words + '"',))})

    def index(self, f):
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_BACKGROUND': '1'}):
            self.assertEqual(load('pm810_background', 'memory_v65_background.py').drain(str(f.memory), seconds=20), 'done')
        return (f.memory / 'INDEX.md').read_text(encoding='utf-8')

    def required(self, f):
        core = REVIEW.prepare_core(f.module, f.legacy, f.db)
        with core.connection(maintenance=True) as conn:
            _, items, _ = core._required(conn, {'project_id': self.store_identity(f)[0], 'level': 'project'})
        return sorted(item['id'] for item in items)

    CASES = [('decision', 'DEC-ACCEPTED', 'paragraph'), ('step', 'NOTE-FERRY', 'marigold'), ('task', 'TASK-LANTERN', 'lanterns'),
             ('artifact', 'SOURCE-CHART', 'tide')]

    def test_a_deleted_memory_is_out_at_once_and_comes_back_whole(self):
        f = self.filled()
        self.assertIn(WORDS['TASK-LANTERN'][0], self.index(f))
        for kind, record_id, word in self.CASES:
            with self.subTest(kind=kind):
                before, was = self.head(f, kind, record_id)
                self.assertEqual(self.found(f, word), [record_id])
                out = self.click(f, kind, record_id, 'delete')
                row, payload = self.head(f, kind, record_id)
                self.assertEqual((row['status'], row['required_candidate'], out['record']['status']), ('deleted', 0, 'deleted'))
                self.assertIsNotNone(row['deleted_at_ms'])
                self.assertEqual(payload['content'], was['content'], 'the words wait for 30 days')
                self.assertEqual(payload['provenance']['review'], {'method': 'control_panel', 'action': 'delete',
                                                                   'before': {'status': before['status'], 'authority': before['authority']}})
                self.assertEqual(self.found(f, word), [], 'a search finds it no more')
                self.assertEqual(self.query(f, 'SELECT * FROM pm_vectors WHERE record_id=?', (record_id,)), [])
                change = self.query(f, 'SELECT * FROM pm_changes WHERE receipt_id=?', (out['receipt_id'],))
                self.assertEqual([c['action'] for c in change], ['deleted'])
        self.assertEqual(self.required(f), ['RULE-SHORT'])
        text = self.index(f)
        for record_id in ('DEC-ACCEPTED', 'TASK-LANTERN', 'SOURCE-CHART'):
            for words in WORDS[record_id]:
                self.assertNotIn(words, text)
        self.assertEqual(self.query(f, "SELECT summary,details FROM steps WHERE step_id='NOTE-FERRY'"), [{'summary': '(deleted)', 'details': ''}])
        for kind, record_id, word in self.CASES:
            with self.subTest(back=kind):
                first = json.loads(self.query(f, 'SELECT payload_json FROM pm_versions WHERE record_id=? AND version=1', (record_id,))[0]['payload_json'])
                self.click(f, kind, record_id, 'restore')
                row, payload = self.head(f, kind, record_id)
                self.assertEqual((row['status'], row['authority'], payload['content']), (first['status'], first['authority'], first['content']))
                self.assertIsNone(row['deleted_at_ms'])
                self.assertNotIn('reason', payload)
                self.assertEqual(self.found(f, word), [record_id])
        self.assertEqual(self.required(f), ['DEC-ACCEPTED', 'RULE-SHORT'])
        self.assertIn(WORDS['TASK-LANTERN'][0], self.index(f))
        self.assertEqual(self.query(f, "SELECT summary FROM steps WHERE step_id='NOTE-FERRY'"), [{'summary': WORDS['NOTE-FERRY'][0]}])

    def test_a_retired_decision_can_come_back_too(self):
        f = self.filled()
        self.click(f, 'decision', 'DEC-ACCEPTED', 'retire', reason='No longer true.')
        self.click(f, 'decision', 'DEC-ACCEPTED', 'restore')
        self.assertEqual(self.head(f, 'decision', 'DEC-ACCEPTED')[0]['status'], 'accepted')

    def test_new_words(self):
        f = self.filled()
        self.click(f, 'decision', 'DEC-ACCEPTED', 'edit', {'summary': ' Sync merges by sentence ', 'text': 'The newer sentence wins.'})
        row, payload = self.head(f, 'decision', 'DEC-ACCEPTED')
        self.assertEqual((row['status'], row['authority'], row['required_candidate']), ('accepted', 'accepted', 1), 'it still applies')
        self.assertEqual((payload['content']['summary'], payload['content']['body']), ('Sync merges by sentence', 'The newer sentence wins.'))
        self.assertEqual(payload['provenance']['approval_attestation']['action'], 'edit')
        self.assertEqual(self.found(f, 'sentence'), ['DEC-ACCEPTED'])
        self.assertEqual(self.found(f, 'paragraph'), [])
        old = json.loads(self.query(f, "SELECT payload_json FROM pm_versions WHERE record_id='DEC-ACCEPTED' AND version=1")[0]['payload_json'])
        self.assertEqual(old['content']['summary'], WORDS['DEC-ACCEPTED'][0], 'the words before stay in its history')
        # a rule whose longer text only repeated the short line: it follows
        self.click(f, 'constraint', 'RULE-SHORT', 'edit', {'summary': 'Never call before ten'})
        self.assertEqual(self.head(f, 'constraint', 'RULE-SHORT')[1]['content'], {'summary': 'Never call before ten', 'body': 'Never call before ten'})
        # the longer text stays when only the short line is new
        self.click(f, 'step', 'NOTE-FERRY', 'edit', {'summary': 'The ferry leaves at 07:20'})
        content = self.head(f, 'step', 'NOTE-FERRY')[1]['content']
        self.assertEqual((content['summary'], content['details'], content['tags']), ('The ferry leaves at 07:20', WORDS['NOTE-FERRY'][1], ['harbour']))
        self.assertEqual(self.query(f, "SELECT summary FROM steps WHERE step_id='NOTE-FERRY'"), [{'summary': 'The ferry leaves at 07:20'}])
        self.click(f, 'artifact', 'SOURCE-CHART', 'edit', {'summary': 'The tide chart'})
        self.assertEqual(self.head(f, 'artifact', 'SOURCE-CHART')[1]['content'], {'path': WORDS['SOURCE-CHART'][0], 'description': 'The tide chart'})
        for content, code in (({'summary': 'The tide chart'}, 'NOT_CHANGED'), ({'summary': '  '}, 'VALIDATION_ERROR'), (None, 'VALIDATION_ERROR'),
                              ({'summary': 'x', 'text': 'y'}, 'VALIDATION_ERROR'), ({'summary': 'x', 'path': '/etc'}, 'VALIDATION_ERROR')):
            with self.subTest(content=content):
                self.refused(code, self.click, f, 'artifact', 'SOURCE-CHART', 'edit', content)

    def test_a_secret_typed_into_an_edit_is_blanked(self):
        f = self.filled()
        self.click(f, 'step', 'NOTE-FERRY', 'edit', {'summary': 'The key is sk-ant-api03-' + 'A1b2C3d4' * 11 + 'AA'})
        self.assertNotIn('A1b2C3d4', self.head(f, 'step', 'NOTE-FERRY')[1]['content']['summary'])

    def test_done_and_open_again(self):
        f = self.filled()
        self.click(f, 'task', 'TASK-LANTERN', 'done')
        row, payload = self.head(f, 'task', 'TASK-LANTERN')
        self.assertEqual((row['status'], payload['content']['status'], payload['content']['summary']), ('done', 'done', WORDS['TASK-LANTERN'][0]))
        self.refused('NOT_CHANGED', self.click, f, 'task', 'TASK-LANTERN', 'done')
        self.click(f, 'task', 'TASK-LANTERN', 'reopen')
        self.assertEqual(self.head(f, 'task', 'TASK-LANTERN')[0]['status'], 'open')
        self.refused('NOT_CHANGED', self.click, f, 'task', 'TASK-LANTERN', 'reopen')
        self.refused('VALIDATION_ERROR', self.click, f, 'step', 'NOTE-FERRY', 'done')

    def test_the_rules_of_each_click(self):
        f = self.filled()
        self.refused('NOT_DELETED', self.click, f, 'step', 'NOTE-FERRY', 'restore')
        self.refused('VALIDATION_ERROR', self.click, f, 'step', 'NOTE-FERRY', 'accept')
        self.refused('VALIDATION_ERROR', self.click, f, 'step', 'NOTE-FERRY', 'delete', {'summary': 'words'})
        self.refused('NOT_DELETED', self.erase, f, 'step', 'NOTE-FERRY')
        operation = str(uuid.uuid4())
        row, _ = self.head(f, 'step', 'NOTE-FERRY')
        first = self.click(f, 'step', 'NOTE-FERRY', 'delete', operation_id=operation)
        project_id, epoch = self.store_identity(f)
        again = REVIEW.review(REVIEW.prepare_core(f.module, f.legacy, f.db), f.module, kind='step', record_id='NOTE-FERRY',
                              expected_version=row['current_version'], expected_sha256=row['payload_sha256'], action='delete',
                              operation_id=operation, project_id=project_id, store_epoch=epoch, session=SESSION, actor='alex')
        self.assertEqual((again['replayed'], again['receipt_id']), (True, first['receipt_id']), 'the same click twice changes nothing twice')
        self.refused('ALREADY_DELETED', self.click, f, 'step', 'NOTE-FERRY', 'delete')
        self.refused('NOT_OPERATIVE', self.click, f, 'step', 'NOTE-FERRY', 'edit', {'summary': 'new words'})

    def test_what_the_person_asked_for_is_not_a_memory(self):
        f = self.filled()
        request = self.query(f, "SELECT record_id FROM pm_records WHERE kind='task' AND authority='user_intent'")
        if not request:                        # this fixture keeps none: make the task look like one
            with sqlite3.connect(f.db) as conn:
                for name in ('pm_write_authorized', 'pm_maintenance_authorized'):
                    conn.create_function(name, 0, lambda: 1)
                conn.create_function('pm_writer_api_version', 0, lambda: 2)
                payload = json.loads(conn.execute("SELECT payload_json FROM pm_versions WHERE record_id='TASK-LANTERN'").fetchone()[0])
                payload['authority'] = 'user_intent'
                sha = f.module.digest(payload)
                conn.execute("UPDATE pm_versions SET payload_json=?,payload_sha256=? WHERE record_id='TASK-LANTERN'", (f.module.canonical(payload), sha))
                conn.execute("UPDATE pm_records SET authority='user_intent',payload_sha256=? WHERE record_id='TASK-LANTERN'", (sha,))
        self.refused('NOT_A_MEMORY', self.click, f, 'task', request[0]['record_id'] if request else 'TASK-LANTERN', 'delete')

    def raw(self, f):
        with sqlite3.connect(f.db) as conn:
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        return b''.join(p.read_bytes() for p in sorted(Path(f.db).parent.glob('memory.sqlite*')) if not p.name.endswith('.bak'))

    def where(self, f, piece):
        """The tables and columns that still hold these words: said when the check below fails."""
        out = []
        with sqlite3.connect(f.db) as conn:
            for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                try:
                    for column in [r[1] for r in conn.execute('PRAGMA table_info("' + table + '")')]:
                        n = conn.execute('SELECT COUNT(*) FROM "' + table + '" WHERE instr(CAST("' + column + '" AS BLOB), ?)', (piece.encode(),)).fetchone()[0]
                        if n:
                            out.append(table + '.' + column)
                except sqlite3.DatabaseError:
                    continue
        return out or 'no table: pages that are free or not folded in yet'

    def test_no_byte_of_an_erased_memory_is_left(self):
        f = self.filled()
        self.click(f, 'step', 'NOTE-FERRY', 'edit', {'summary': 'The Zanzibar ferry leaves at 07:20'})
        self.index(f)                          # the jobs of the saves have run: their texts are in the store
        held = self.raw(f)
        pieces = {'NOTE-FERRY': ['Marigold Quay', 'harbour master', 'Zanzibar'], 'TASK-LANTERN': ['paper lanterns', 'Quillon'],
                  'SOURCE-CHART': ['tide-chart-1962', 'hand-drawn tide'], 'DEC-ACCEPTED': ['merges by paragraph', 'newer paragraph wins']}
        for kind, record_id, _ in self.CASES:
            for piece in pieces[record_id]:
                self.assertIn(piece.encode(), held, 'the store holds it before')
        for kind, record_id, _ in self.CASES:
            self.click(f, kind, record_id, 'delete')
            out = self.erase(f, kind, record_id)
            self.assertEqual((out['erased'], out['already']), (True, False))
            self.assertEqual(self.erase(f, kind, record_id), {'erased': False, 'already': True, 'receipt_id': None})
        core = REVIEW.prepare_core(f.module, f.legacy, f.db)
        self.assertTrue(REVIEW.sweep(core, f.module))
        self.assertTrue(REVIEW.sweep(core, f.module), 'nothing left to do')
        left = self.raw(f)
        for kind, record_id, _ in self.CASES:
            for piece in pieces[record_id]:
                with self.subTest(piece=piece):
                    self.assertFalse(piece.encode() in left, (piece, self.where(f, piece)))
                    self.assertFalse(piece.lower().encode() in left, (piece.lower(), self.where(f, piece.lower())))
        # what is left adds up: each version still answers for itself, the ids and dates stay, it can't come back
        for kind, record_id, _ in self.CASES:
            row, payload = self.head(f, kind, record_id)
            self.assertEqual(row['status'], 'deleted')
            self.assertEqual(f.module.digest(payload), row['payload_sha256'])
            self.assertTrue(payload['provenance']['review']['erased'])
            for version in self.query(f, 'SELECT payload_json,payload_sha256 FROM pm_versions WHERE record_id=?', (record_id,)):
                self.assertEqual(f.module.digest(json.loads(version['payload_json'])), version['payload_sha256'])
            self.refused('NOT_RESTORABLE', self.click, f, kind, record_id, 'restore')
        self.assertEqual(self.required(f), ['RULE-SHORT'])
        self.index(f)
        checked = f.core.execute('status', f.req()) if hasattr(f, 'req') else {'ok': True}
        self.assertTrue(checked.get('ok', True) or checked.get('error', {}).get('code') not in ('INTEGRITY_ERROR', 'RECOVERY_REQUIRED'), checked)

    def test_which_ones_are_due(self):
        f = self.filled()
        self.click(f, 'step', 'NOTE-FERRY', 'delete')
        self.click(f, 'decision', 'DEC-ACCEPTED', 'retire')
        core = REVIEW.prepare_core(f.module, f.legacy, f.db)
        self.assertEqual(REVIEW.due(core, f.module), [], 'nothing before its 30 days are over')
        now = core.now()
        later = REVIEW.prepare_core(f.module, f.legacy, f.db)
        later.now = lambda: now + 31 * 86400000
        self.assertEqual(REVIEW.due(later, f.module), [('step', 'NOTE-FERRY')], 'a retired decision is kept, as before 8.1')
        self.erase(f, 'step', 'NOTE-FERRY')
        self.assertEqual(REVIEW.due(later, f.module), [])

    def test_the_background_chores_erase_it_after_thirty_days(self):
        f = self.filled()
        self.click(f, 'step', 'NOTE-FERRY', 'delete')
        self.click(f, 'task', 'TASK-LANTERN', 'delete')
        with sqlite3.connect(f.db) as conn:                        # the note was deleted long ago, the task just now
            for name in ('pm_write_authorized', 'pm_maintenance_authorized'):
                conn.create_function(name, 0, lambda: 1)
            conn.create_function('pm_writer_api_version', 0, lambda: 2)
            conn.execute("UPDATE pm_records SET deleted_at_ms=1000 WHERE record_id='NOTE-FERRY'")
        self.index(f)
        self.assertTrue(self.head(f, 'step', 'NOTE-FERRY')[1]['provenance']['review']['erased'])
        self.assertEqual(self.head(f, 'step', 'NOTE-FERRY')[1]['provenance']['review']['erased_by'], 'after_30_days')
        self.assertFalse(b'Marigold Quay' in self.raw(f), self.where(f, 'Marigold Quay'))
        self.assertEqual(self.head(f, 'task', 'TASK-LANTERN')[1]['content']['summary'], WORDS['TASK-LANTERN'][0], 'the other one waits')
        self.click(f, 'task', 'TASK-LANTERN', 'restore')

    def test_undo_takes_back_the_last_click(self):
        f = self.filled()
        for kind, record_id, action, content in (('step', 'NOTE-FERRY', 'delete', None), ('decision', 'DEC-ACCEPTED', 'edit', {'summary': 'Other words'}),
                                                 ('task', 'TASK-LANTERN', 'done', None), ('decision', 'DEC-ACCEPTED', 'delete', None)):
            with self.subTest(action=action, kind=kind):
                row, was = self.head(f, kind, record_id)
                self.click(f, kind, record_id, action, content)
                self.click(f, kind, record_id, 'undo')
                now, payload = self.head(f, kind, record_id)
                self.assertEqual((now['status'], now['authority'], now['required_candidate'], payload['content']),
                                 (row['status'], row['authority'], row['required_candidate'], was['content']))
        self.assertEqual(self.found(f, 'marigold'), ['NOTE-FERRY'])
        self.refused('NOTHING_TO_UNDO', self.click, f, 'artifact', 'SOURCE-CHART', 'undo')
        # undoing "put back" deletes it again, and it can still come back
        self.click(f, 'step', 'NOTE-FERRY', 'delete')
        self.click(f, 'step', 'NOTE-FERRY', 'restore')
        self.click(f, 'step', 'NOTE-FERRY', 'undo')
        self.assertEqual(self.head(f, 'step', 'NOTE-FERRY')[1]['provenance']['review']['action'], 'delete')
        self.click(f, 'step', 'NOTE-FERRY', 'restore')
        self.assertEqual(self.head(f, 'step', 'NOTE-FERRY')[0]['status'], 'recorded')

    def test_undoing_an_answer_to_a_proposal(self):
        f = self.seeded()
        for action, status in (('accept', 'accepted'), ('decline', 'rejected')):
            with self.subTest(action=action):
                self.click(f, 'decision', 'DEC-PROPOSED', action)
                self.assertEqual(self.head(f, 'decision', 'DEC-PROPOSED')[0]['status'], status)
                self.click(f, 'decision', 'DEC-PROPOSED', 'undo')
                row, _ = self.head(f, 'decision', 'DEC-PROPOSED')
                self.assertEqual((row['status'], row['authority'], row['required_candidate']), ('proposed', 'provisional', 0), 'it waits again')
