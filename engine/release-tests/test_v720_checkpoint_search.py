# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2: every checkpoint is searchable in full, labelled history.

Until 7.2 search read only the newest 200 checkpoints, three of their fields, by keywords. The checkpoint
index (memory_v72_checkpoint_index, its own file runtime/checkpoint-index.sqlite) is filled by the
background chores and read by search after the saved knowledge. Disposable fixture stores only; no real
store and no network (a stand-in search model).
"""
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import sqlite3
import sys
import time
import unittest
import uuid
from unittest import mock

from test_v620_m1 import M1Fixture, SCRIPTS
import test_saved_search as search_cases
import test_v660_phase3 as phase3
from test_v667_fixes import authorized
import test_v668_background as bg
import test_v667_fixes as fixes

sys.path.insert(0, str(SCRIPTS))
import memory_v72_checkpoint_index as index  # noqa: E402
import memory_v65_background as background  # noqa: E402
import memory_v62_search as search_module  # noqa: E402

CANARY = 'CANARY-amber-orchard-51c2'
DAY = 86400000
SAME = {'automobile': 'car', 'vehicles': 'car', 'garage': 'park', 'harbour': 'port', 'quay': 'port'}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def stand_in(texts, identity, timeout):
    """A stand-in search model: words (with a few shared meanings) hashed into 64 numbers."""
    out = []
    for text in texts:
        text = text.split('Query:', 1)[-1]
        vector = [0.0] * 64
        for word in re.findall(r'[a-z]+', text.lower()):
            word = SAME.get(word, word)
            if len(word) >= 3:
                vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 64] += 1.0
        norm = math.sqrt(sum(x * x for x in vector)) or 1.0
        out.append([x / norm for x in vector])
    return out


def stamp(ms):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(ms / 1000))


class Base(M1Fixture):
    locals().update(phase3.borrow(search_cases.SavedSearchTests, {'search_request', 'search'}))

    def store(self, *, meaning=False):
        f = self.fixture('local-direct')
        if meaning:
            config = f.memory / 'config.yaml'
            config.write_text(config.read_text(encoding='utf-8').replace('mode: off', 'mode: auto', 1), encoding='utf-8')
            f.core.provider = stand_in
        return f

    def add(self, f, payloads, *, start_ms=None, step_ms=60000, task='TASK-HIST'):
        """Test-only: checkpoints written straight into the fixture's continuity store, oldest first."""
        now = int(time.time() * 1000)
        start = now - len(payloads) * step_ms if start_ms is None else start_ms
        ids = []
        with authorized(f.memory / 'runtime/continuity.sqlite') as conn:
            for i, extra in enumerate(payloads):
                payload = {'payload_version': 3, 'project_id': f.identity['project_id'],
                           'task_run_id': f.identity['task_run_id'], 'scope': {'task_id': task},
                           'objective': 'Keep the fixture project moving', 'current_subtask': 'Routine fixture step %d' % i,
                           'exact_next_action': 'Carry on with the next fixture step', 'last_completed': 'Finished fixture step %d' % i,
                           'user_constraints': [], 'evidence': [], 'provisional_hypotheses': [], 'open_questions': [],
                           'working_files': [], 'active_task_ids': [], 'relevant_decision_ids': []}
                payload.update(extra)
                checkpoint = 'CP-' + str(uuid.uuid4())
                ts = stamp(start + i * step_ms)
                conn.execute('INSERT INTO checkpoints(checkpoint_id,host_session_key,agent_id,parent_checkpoint_id,generation,trigger,'
                             'status,payload_json,payload_sha256,last_durable_step_id,created_ts,updated_ts,idempotency_key) '
                             'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                             (checkpoint, f.identity['host_session_key'], f.identity['agent_id'], None, 1, 'semantic_change',
                              'provisional', canonical(payload), hashlib.sha256(canonical(payload).encode()).hexdigest(), None,
                              ts, ts, 'test-' + checkpoint))
                ids.append(checkpoint)
            conn.commit()
        return ids

    def drain(self, f, provider=None, seconds=8.0):
        with bg.chores_on():
            result = background.drain(f.memory, seconds=seconds, reason='test', provider=provider)
        status = json.loads((f.memory / 'runtime/background/status.json').read_text())
        return result, status

    def history(self, f, **kw):
        result = self.search(f, **kw)
        self.assertTrue(result['ok'], result)
        return result['data'].get('checkpoint_history'), result

    def index_rows(self, f, sql, args=()):
        with contextlib.closing(sqlite3.connect('file:' + str(index.path(f.memory)) + '?mode=ro', uri=True)) as conn:
            return conn.execute(sql, args).fetchall()


class PureParts(unittest.TestCase):
    def test_every_text_field_in_a_fixed_order_and_no_paths_or_ids(self):
        payload = {'objective': ' Ship the lantern ', 'current_subtask': 'Check the wick', 'exact_next_action': 'Light it',
                   'last_completed': 'Bought oil', 'user_constraints': ['No candles', '', 7], 'evidence': ['Oil in the shed',
                   {'summary': 'Wick is cotton', 'path': 'a.txt'}, {'path': 'only/a/path.txt'}],
                   'provisional_hypotheses': ['Maybe brass'], 'open_questions': ['Which shed?'], 'notes': ['Ask about glass'],
                   'test_state': ['two of three pass'], 'working_files': [{'path': 'lantern.py'}],
                   'active_task_ids': ['TASK-1'], 'relevant_decision_ids': ['DEC-1']}
        got = index.extract(payload)
        self.assertEqual([field for field, _, _ in got],
                         ['user_constraints', 'last_completed', 'evidence', 'evidence', 'objective', 'current_subtask',
                          'exact_next_action', 'open_questions', 'provisional_hypotheses', 'notes', 'test_state'])
        texts = [text for _, _, text in got]
        self.assertIn('Ship the lantern', texts); self.assertIn('Wick is cotton', texts)
        for left_out in ('lantern.py', 'TASK-1', 'DEC-1', 'only/a/path.txt', 'a.txt'):
            self.assertNotIn(left_out, texts)

    def test_case_and_spacing_make_no_new_entry(self):
        self.assertEqual(index.text_key('Keep  the Wording'), index.text_key('keep the wording'))
        self.assertNotEqual(index.text_key('keep the wording'), index.text_key('keep the wordings'))
        self.assertEqual(len(index.text_key('x')), 16)

    def test_one_byte_numbers_keep_the_same_order(self):
        rng = random.Random(7)
        vectors = [[rng.gauss(0, 1) for _ in range(256)] for _ in range(300)]
        query = index.Query([rng.gauss(0, 1) for _ in range(256)])
        exact, small = [], []
        for i, vector in enumerate(vectors):
            for encoding, out in (('f32le', exact), ('int8', small)):
                data, scale, norm, bsum = index.pack(vector, encoding)
                out.append((query.cosine(encoding, data, scale, norm, bsum), i))
            self.assertEqual(len(index.pack(vector, 'int8')[0]), 256)          # 1 byte per number
            self.assertEqual(len(index.pack(vector, 'f32le')[0]), 1024)
        for (a, _), (b, _) in zip(exact, small):
            self.assertAlmostEqual(a, b, delta=0.02)
        top = lambda pairs: {i for _, i in sorted(pairs, reverse=True)[:10]}
        self.assertGreaterEqual(len(top(exact) & top(small)), 9)

    def test_only_a_service_on_this_computer_gets_checkpoint_text(self):
        for endpoint, local in (('http://localhost:11434', True), ('http://127.0.0.1:11434', True), ('http://[::1]:11434', True),
                                ('http://127.0.0.2:8080', True), ('http://192.168.1.20:11434', False),
                                ('https://embed.example.com', False), ('not a url', False), ('', False), (None, False)):
            with self.subTest(endpoint=endpoint):
                self.assertIs(index.local_endpoint(endpoint), local)


class CheckpointSearchTests(Base):
    def test_every_checkpoint_and_every_field_is_found_as_history_beyond_the_notes_reach(self):
        f = self.store()
        old = self.add(f, [{'open_questions': ['Should the heron gallery open on Sundays?'],
                            'objective': 'Plan the heron gallery opening', 'notes': [CANARY]}],
                       start_ms=int(time.time() * 1000) - 40 * DAY)
        self.add(f, [{} for _ in range(205)])          # newer ones: the notes tier reads only the newest 200
        result, status = self.drain(f)
        self.assertEqual(result, 'done', status)
        part = status['checkpoint_search']
        self.assertEqual((part['state'], part['checkpoints'], part['added']), ('ready', 206, 206), part)
        raw = (f.memory / 'runtime/background/status.json').read_text()
        self.assertNotIn(CANARY, raw); self.assertNotIn('heron', raw)
        tier, result = self.history(f, query='heron gallery Sundays', intent='auto')
        notes = result['data'].get('provisional_notes') or {}
        self.assertFalse(any('heron' in item['note'] for item in notes.get('items', [])), 'the notes tier cannot reach it')
        self.assertEqual(tier['authority'], 'history'); self.assertIn('History only', tier['about'])
        found = [item for item in tier['items'] if 'heron' in item['text']]
        self.assertTrue(found, tier)
        kinds = {item['kind'] for item in found}
        self.assertTrue(kinds & {'open question', 'objective'}, kinds)
        for item in found:
            self.assertEqual(item['checkpoint_id'], old[0]); self.assertEqual(item['task_id'], 'TASK-HIST')
            self.assertRegex(item['saved'], r'^\d{4}-\d{2}-\d{2}$'); self.assertEqual(item['matched'], 'words')
        self.assertEqual(tier['reach']['checkpoints'], 206); self.assertEqual(tier['reach']['of'], 206)
        self.assertEqual(tier['state'], 'ready')
        self.assertNotIn(old[0], {x['id'] for x in result['data']['relevant'] + result['data']['required']})

    def test_a_repeated_text_is_one_entry_with_its_first_and_last_dates(self):
        f = self.store()
        start = int(time.time() * 1000) - 9 * DAY
        self.add(f, [{'open_questions': ['Always quote the  Saffron tariff in euros?']} for _ in range(3)], start_ms=start, step_ms=3 * DAY)
        self.drain(f)
        rows = self.index_rows(f, "SELECT t.occurrences FROM texts t JOIN bodies b ON b.rowid=t.text_id WHERE b.body LIKE '%Saffron%'")
        self.assertEqual(rows, [(3,)])
        tier, _ = self.history(f, query='saffron tariff euros', intent='auto')
        item = next(item for item in tier['items'] if 'Saffron' in item['text'])
        self.assertEqual(item['checkpoints'], 3); self.assertEqual(item['kind'], 'open question')
        self.assertLess(item['first_saved'], item['saved'])

    def test_it_is_built_newest_first_in_steps_and_a_quiet_step_does_nothing(self):
        f = self.store()
        ids = self.add(f, [{'notes': ['Cobalt step %d' % i]} for i in range(250)])
        read = index._read_payloads

        def first_batch_only(core, chunk):
            index.MIN_STEP_SECONDS = 1e9            # this step's time is used up after its first batch
            return read(core, chunk)
        with mock.patch.object(index, 'READ_BATCH', 50), mock.patch.object(index, 'MIN_STEP_SECONDS', 0.0), \
                mock.patch.object(index, '_read_payloads', first_batch_only):
            out = index.sync(self.reader(f), f.memory, seconds=30)
        self.assertEqual((out['state'], out['added'], out['again_soon']), ('building', 50, True), out)
        indexed = {row[0] for row in self.index_rows(f, 'SELECT checkpoint_id FROM sources')}
        self.assertEqual(indexed, set(ids[-50:]), 'the newest first')
        tier, _ = self.history(f, query='cobalt step', intent='auto')
        self.assertEqual(tier['state'], 'building'); self.assertIn('being prepared', tier['note'])
        out = index.sync(self.reader(f), f.memory, seconds=30)
        self.assertEqual((out['state'], out['added']), ('ready', 200), out)
        out = index.sync(self.reader(f), f.memory, seconds=30)
        self.assertEqual((out['state'], out['added'], out['removed']), ('ready', 0, 0), out)
        tier, _ = self.history(f, query='cobalt step', intent='auto')
        self.assertEqual(tier['state'], 'ready'); self.assertNotIn('note', tier)

    def test_meaning_comes_from_the_projects_model_at_one_byte_per_number(self):
        f = self.store(meaning=True)
        self.add(f, [{'evidence': ['The car park closes at nine'], 'objective': 'Plan the evening opening'}])
        result, status = self.drain(f, provider=stand_in)
        part = status['checkpoint_search']
        self.assertEqual(part['meaning'], 'ready', part); self.assertGreater(part['vectors_added'], 0); self.assertEqual(part['vectors_left'], 0)
        rows = self.index_rows(f, 'SELECT dimension, encoding, length(vector) FROM vectors')
        self.assertTrue(rows and all(row == (64, 'int8', 64) for row in rows), rows)
        tier, _ = self.history(f, query='automobile garage overnight', intent='conceptual')
        found = [item for item in tier['items'] if 'car park' in item['text']]
        self.assertTrue(found, tier); self.assertEqual(found[0]['matched'], 'meaning')
        self.assertEqual(tier['semantic_status'], 'available'); self.assertEqual(tier['matching'], 'words and meaning')
        self.assertEqual(tier['reach']['by_meaning'], tier['reach']['texts'])

    def test_no_model_load_and_no_checkpoint_text_to_another_computer(self):
        f = self.store()
        config = f.memory / 'config.yaml'
        config.write_text('embeddings:\n  mode: auto\n', encoding='utf-8')
        self.add(f, [{'evidence': ['Indigo shelf note']}])
        with mock.patch.object(background, '_model_state', lambda core: 'cold'):
            result, status = self.drain(f)
        self.assertEqual(status['checkpoint_search']['meaning'], 'model_not_loaded', status)
        self.assertEqual(status['checkpoint_search']['vectors_left'], self.index_rows(f, 'SELECT COUNT(*) FROM texts')[0][0])
        self.assertEqual(self.index_rows(f, 'SELECT COUNT(*) FROM vectors')[0][0], 0)
        config.write_text('embeddings:\n  mode: auto\n  endpoint: "http://192.0.2.10:11434"\n', encoding='utf-8')
        sent = []
        import memory_db
        with mock.patch.object(memory_db, 'embed_texts', lambda texts, *a, **k: sent.extend(texts)), \
                mock.patch.object(background, '_model_state', lambda core: 'warm'):
            result, status = self.drain(f)
        self.assertEqual(status['checkpoint_search']['meaning'], 'not_local', status)
        self.assertFalse([text for text in sent if 'Indigo' in text], 'checkpoint text went to another computer')

    def test_a_checkpoint_gone_from_the_store_is_never_shown_and_leaves_at_the_next_step(self):
        f = self.store()
        gone = self.add(f, [{'notes': ['Juniper crate went to Leeds']}])
        self.drain(f)
        with authorized(f.memory / 'runtime/continuity.sqlite') as conn:
            conn.execute('DELETE FROM checkpoints WHERE checkpoint_id=?', (gone[0],)); conn.commit()
        tier, _ = self.history(f, query='juniper crate leeds', intent='auto')
        self.assertEqual([item for item in tier['items'] if item['checkpoint_id'] == gone[0]], [])
        result, status = self.drain(f)
        self.assertEqual(status['checkpoint_search']['removed'], 1)
        self.assertEqual(self.index_rows(f, "SELECT COUNT(*) FROM bodies WHERE body LIKE '%Juniper%'"), [(0,)])
        self.assertEqual(self.index_rows(f, 'SELECT COUNT(*) FROM sources WHERE checkpoint_id=?', (gone[0],)), [(0,)])

    def test_a_damaged_or_foreign_index_is_started_again(self):
        f = self.store()
        self.add(f, [{'notes': ['Mulberry gate code changed']}])
        self.drain(f)
        with contextlib.closing(sqlite3.connect(str(index.path(f.memory)))) as conn:
            conn.execute("UPDATE meta SET value='another-project' WHERE key='project_id'"); conn.commit()
        tier, _ = self.history(f, query='mulberry gate code', intent='auto')
        self.assertEqual(tier['state'], 'not_ready'); self.assertIn('being prepared', tier['note'])
        result, status = self.drain(f)
        self.assertEqual(status['checkpoint_search']['added'], 1, status)
        for name in ('-wal', '-shm'):
            with contextlib.suppress(FileNotFoundError):
                os.remove(str(index.path(f.memory)) + name)
        Path(index.path(f.memory)).write_bytes(b'not a database' * 100)
        tier, _ = self.history(f, query='mulberry gate code', intent='auto')
        self.assertEqual(tier['items'], []); self.assertIn(tier['state'], ('unavailable', 'not_ready'))
        result, status = self.drain(f)
        self.assertEqual(status['checkpoint_search']['state'], 'ready', status)
        tier, _ = self.history(f, query='mulberry gate code', intent='auto')
        self.assertTrue([item for item in tier['items'] if 'Mulberry' in item['text']])

    def test_switched_off_or_no_items_wanted(self):
        f = self.store()
        self.add(f, [{'evidence': ['Fennel order arrives Tuesday']}])
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  checkpoint_search_enabled: false\n')
        result, status = self.drain(f)
        self.assertEqual(status['checkpoint_search']['state'], 'switched_off')
        self.assertFalse(os.path.exists(index.path(f.memory)))
        tier, _ = self.history(f, query='fennel order tuesday', intent='auto')
        self.assertIsNone(tier)
        text = (f.memory / 'config.yaml').read_text(encoding='utf-8').replace('checkpoint_search_enabled: false', 'search_history_max_items: 0')
        (f.memory / 'config.yaml').write_text(text, encoding='utf-8')
        self.drain(f)
        tier, _ = self.history(f, query='fennel order tuesday', intent='auto')
        self.assertIsNone(tier)

    def test_a_tight_budget_trims_unrelated_notes_before_history_and_history_says_what_it_left_out(self):
        f = self.store()
        self.add(f, [{'notes': ['Topaz lamp note %d is about the topaz lamp wiring' % i]} for i in range(8)])
        self.drain(f)
        full, result = self.history(f, query='topaz lamp wiring', intent='auto')
        self.assertGreaterEqual(len(full['items']), 4)
        notes = result['data']['provisional_notes']
        self.assertEqual(notes['matching'], 'recent_unmatched')   # shown only because nothing matched
        needed = len(canonical(result).encode()) + 1800          # the engine's own measure of a reply
        tight, result = self.history(f, query='topaz lamp wiring', intent='auto', budget={'max_bytes': max(2048, needed - 300)})
        self.assertEqual(len(tight['items']), len(full['items']), 'the unrelated recent notes give way first')
        trimmed = result['data'].get('provisional_notes')
        self.assertTrue(trimmed is None or len(trimmed['items']) < len(notes['items']), trimmed)
        # Tighter: history gives way too, and says the budget that shows all of it again.
        notes_bytes = len(canonical({'provisional_notes': notes}).encode())
        tighter, result = self.history(f, query='topaz lamp wiring', intent='auto',
                                       budget={'max_bytes': max(2048, needed - notes_bytes - 600)})
        self.assertLess(len(tighter['items']), len(full['items']))
        self.assertEqual(len(tighter['items']) + tighter['omitted_for_size'], len(full['items']))
        again = tighter['retry_with']['budget']['max_bytes']
        self.assertGreaterEqual(again, needed - 1024); self.assertLessEqual(again, 65536)
        back, _ = self.history(f, query='topaz lamp wiring', intent='auto', budget={'max_bytes': again})
        self.assertEqual(len(back['items']), len(full['items'])); self.assertEqual(back['omitted_for_size'], 0)
        self.assertNotIn('retry_with', back)

    def test_backups_and_move_leave_the_index_out(self):
        move = (SCRIPTS / 'memory_v67_move.py').read_text(encoding='utf-8')
        self.assertNotIn('checkpoint-index', move)
        self.assertIn("'memory/runtime/continuity.sqlite'", move)

    def test_status_and_the_panel_say_how_far_back_it_reaches(self):
        f = self.store()
        self.add(f, [{'evidence': ['Sage notebook %d' % i]} for i in range(3)])
        self.drain(f)
        from memory_v65_health_report import checkpoint_search_part
        part = checkpoint_search_part(self.reader(f))
        self.assertEqual(part['state'], 'ready'); self.assertEqual(part['checkpoints_indexed'], 3)
        self.assertIn('Checkpoint search: all 3 checkpoints (from ', part['line'])
        self.assertIn('search by meaning is off', part['line']); self.assertIn('Its index takes ', part['line'])
        self.assertNotIn('Sage', json.dumps(part))
        data = f.module.load_module('pm720_test_panel', 'memory_v70_panel_data.py')
        page = data.detail(f.module, f.core.L, f.memory.parent)
        self.assertEqual(page['checkpoint_search']['state'], 'ready', page.get('problems'))
        self.assertEqual(page['checkpoint_search']['checkpoints_indexed'], 3)
        self.assertGreater(page['checkpoint_search']['bytes'], 0)

    def reader(self, f):
        review = f.module.load_module('pm720_test_review', 'memory_v70_person_review.py')
        core = review.prepare_core(f.module, f.core.L, f.db, seconds=20)
        core.request = {k: f.identity[k] for k in ('project_id', 'store_epoch')}
        return core


class HistoryRoomTests(Base):
    """7.2 (a probe on a sample project): a 16,000-byte search there had no room left for history at all,
    and nothing said so. History keeps room for its first results, and a history left out says so."""

    def room_store(self):
        f = self.store()
        # Notes that match by keywords (last_completed is a notes field) and history beyond them (other fields).
        self.add(f, [{'last_completed': 'Saffron kiln check %d passed after the saffron glaze test' % i,
                      'notes': ['Saffron glaze batch %d needs the slow kiln curve' % i],
                      'open_questions': ['Does saffron glaze %d crack in the kiln?' % i]} for i in range(6)])
        self.drain(f)
        return f

    def test_history_keeps_room_for_its_first_results_when_the_notes_compete(self):
        f = self.room_store()
        full, result = self.history(f, query='saffron glaze kiln', intent='auto')
        notes = result['data']['provisional_notes']
        self.assertEqual(notes['matching'], 'keywords'); self.assertGreaterEqual(len(notes['items']), 3)
        self.assertGreaterEqual(len(full['items']), 4)
        needed = len(canonical(result).encode()) + 1800
        notes_bytes = len(canonical({'provisional_notes': notes}).encode())
        history_bytes = len(canonical({'checkpoint_history': full}).encode())
        # Room for about half the notes and none of history, had the notes been fitted first as before.
        budget = max(2048, needed - history_bytes - notes_bytes // 2)
        tier, result = self.history(f, query='saffron glaze kiln', intent='auto', budget={'max_bytes': budget})
        self.assertIsNotNone(tier, 'history must not vanish')
        self.assertGreaterEqual(len(tier['items']), search_module.HISTORY_SHARE, tier)
        self.assertEqual(len(tier['items']) + tier['omitted_for_size'], len(full['items']))
        fitted = result['data'].get('provisional_notes')
        self.assertTrue(fitted is None or fitted['omitted_for_size'] > 0, fitted)
        self.assertLessEqual(len(canonical(result).encode()), budget)

    def test_a_note_trimmed_for_size_still_comes_as_history(self):
        f = self.store()
        self.add(f, [{'last_completed': 'Walnut ledger reconciliation finished for the spring audit'}])
        self.drain(f)
        query = 'walnut ledger reconciliation'
        full, result = self.history(f, query=query, intent='auto', budget={'max_bytes': 65536})
        notes = result['data']['provisional_notes']
        self.assertEqual((notes['matching'], len(notes['items'])), ('keywords', 1))
        self.assertFalse([i for i in full['items'] if 'Walnut' in i['text']], 'shown as a note, so not again as history')
        needed = len(canonical(result).encode()) + 1800
        note_bytes = len(canonical(notes['items'][0]).encode())
        tier, small = self.history(f, query=query, intent='auto', budget={'max_bytes': needed - note_bytes + 60})
        fitted = small['data'].get('provisional_notes')
        self.assertFalse(fitted and fitted['items'], fitted)
        self.assertTrue([i for i in tier['items'] if 'Walnut' in i['text']], tier)

    def test_a_note_shown_is_left_out_of_history_and_one_checkpoint_gives_two_at_most(self):
        f = self.room_store()
        full, result = self.history(f, query='saffron kiln check passed', intent='auto', budget={'max_bytes': 65536})
        shown = {' '.join(item['note'].casefold().split()) for item in result['data']['provisional_notes']['items']}
        self.assertTrue(shown)
        self.assertFalse([item for item in full['items'] if ' '.join(item['text'].casefold().split()) in shown], full)
        counts = {}
        for item in full['items']:
            counts[item['checkpoint_id']] = counts.get(item['checkpoint_id'], 0) + 1
        self.assertLessEqual(max(counts.values()), search_module.HISTORY_PER_CHECKPOINT)
        self.assertEqual(search_module.HISTORY_PER_CHECKPOINT, index.PER_CHECKPOINT)

    def test_the_pure_rules_for_leaving_out(self):
        tier = {'authority': 'history', 'items': [
            {'text': 'Alpha  ONE', 'checkpoint_id': 'CP-1'}, {'text': 'beta two', 'checkpoint_id': 'CP-2'},
            {'text': 'gamma three', 'checkpoint_id': 'CP-1'}, {'text': 'delta four', 'checkpoint_id': 'CP-1'},
            {'text': 'epsilon five', 'checkpoint_id': 'CP-3'}]}
        keywords = {'matching': 'keywords', 'items': [{'note': 'alpha one'}]}
        left = search_module.leave_out_shown(tier, keywords, 6)
        self.assertEqual([i['text'] for i in left['items']], ['beta two', 'gamma three', 'delta four', 'epsilon five'])
        self.assertEqual([i['text'] for i in search_module.leave_out_shown(tier, None, 6)['items']],
                         ['Alpha  ONE', 'beta two', 'gamma three', 'epsilon five'])    # two from one checkpoint at most
        recent = {'matching': 'recent_unmatched', 'items': [{'note': 'alpha one'}]}
        self.assertEqual(len(search_module.leave_out_shown(tier, recent, 6)['items']), 4)
        self.assertEqual(len(search_module.leave_out_shown(tier, keywords, 2)['items']), 2)
        self.assertEqual(tier['items'][0]['text'], 'Alpha  ONE')                             # the tier itself is unchanged

    def test_a_history_with_no_room_says_how_many_matched_and_the_budget_that_shows_them(self):
        f = self.room_store()
        full, result = self.history(f, query='saffron glaze kiln', intent='auto')
        needed = len(canonical(result).encode()) + 1800
        seen = None
        for budget in range(needed, 2048, -48):
            tier, small = self.history(f, query='saffron glaze kiln', intent='auto', budget={'max_bytes': budget})
            self.assertLessEqual(len(canonical(small).encode()) + 1800, max(budget, 2048) + 2400)
            if tier is not None and not tier['items']:
                seen = (budget, tier)
                break
        self.assertIsNotNone(seen, 'a reply with no room for history results must say so while it can')
        budget, tier = seen
        self.assertEqual(tier['omitted_for_size'], len(full['items']))
        self.assertEqual(tier['authority'], 'history')
        self.assertIn('did not fit', tier['left_out'])
        again = tier.get('retry_with', {}).get('budget', {}).get('max_bytes')
        self.assertIsNotNone(again, tier)
        back, _ = self.history(f, query='saffron glaze kiln', intent='auto', budget={'max_bytes': again})
        self.assertEqual(len(back['items']), len(full['items']))


class Control:
    """What search() reads from a search call (as the engine's search tiers give it)."""


class FakeLegacy:
    """memory_db as _model_loaded_now uses it: a model that is loaded, then unloaded."""

    def __init__(self, states):
        import threading
        self.states, self._EMBED_LOCK, self._EMBED_SEEN, self.asked = list(states), threading.Lock(), {}, 0

    def _embed_key(self, endpoint, model):
        return (endpoint, model)

    def embedding_model_state(self, endpoint, model):
        self.asked += 1
        return (self.states.pop(0) if self.states else 'cold'), {}


@bg.inherited_tests_off
class ReviewFixTests(CheckpointSearchTests):
    """The independent review of 7.2 (FINDINGS-6.6.8 "7.2.0"): findings 1, 6, 7, 8, 9, 10 and 11."""

    def control(self, f):
        c = Control()
        c.c = self.reader(f)
        c.c.deadline = time.monotonic() + 30
        c.v, c.r = f.module, dict(c.c.request)
        c.query_vector, c.query_provider, c.query_semantic = None, None, 'not_requested'
        return c

    def test_one_odd_checkpoint_never_stops_the_rest(self):
        f = self.store()
        ids = self.add(f, [{'evidence': ['Quartz ledger entry %d' % i]} for i in range(5)])
        with authorized(f.memory / 'runtime/continuity.sqlite') as conn:   # an old NaN: no strict JSON form, no hash check
            raw = conn.execute('SELECT payload_json FROM checkpoints WHERE checkpoint_id=?', (ids[4],)).fetchone()[0]
            conn.execute('UPDATE checkpoints SET payload_json=? WHERE checkpoint_id=?', (raw[:-1] + ',"test_state":{"x":NaN}}', ids[4]))
            conn.commit()
        real = index.extract

        def odd(payload):
            if 'Quartz ledger entry 3' in json.dumps(payload):
                raise KeyError('odd checkpoint')
            return real(payload)
        with mock.patch.object(index, 'extract', odd):
            out = index.sync(self.reader(f), f.memory, seconds=30)
        self.assertEqual((out['state'], out['added']), ('ready', 3), out)
        states = dict(self.index_rows(f, 'SELECT checkpoint_id, state FROM sources'))
        self.assertEqual((states[ids[4]], states[ids[3]], states[ids[0]]), ('unverified', 'unverified', 'indexed'))
        again = index.sync(self.reader(f), f.memory, seconds=30)
        self.assertEqual((again['state'], again['added'], again['removed']), ('ready', 0, 0), again)
        tier = index.search(self.control(f), 'quartz ledger entry', 6)
        self.assertEqual(tier['state'], 'ready', tier)
        self.assertEqual({item['text'] for item in tier['items'] if item['kind'] == 'evidence'},
                         {'Quartz ledger entry %d' % i for i in range(3)})

    def test_a_search_sees_one_index_while_the_clean_up_changes_it(self):
        f = self.store()
        self.add(f, [{'evidence': ['Basalt quarry permit %d' % i]} for i in range(4)])
        index.sync(self.reader(f), f.memory, seconds=30)
        real = index._existing

        def cleaned_meanwhile(core, checkpoint_ids):
            with contextlib.closing(sqlite3.connect(index.path(f.memory), isolation_level=None)) as conn:
                conn.execute('BEGIN IMMEDIATE')
                conn.execute('DELETE FROM texts'); conn.execute('DELETE FROM bodies'); conn.execute('DELETE FROM occurrences')
                conn.execute('COMMIT')
            return real(core, checkpoint_ids)
        with mock.patch.object(index, '_existing', cleaned_meanwhile):
            tier = index.search(self.control(f), 'basalt quarry permit', 6)
        self.assertNotEqual(tier['state'], 'unavailable', tier)
        self.assertTrue(any('Basalt quarry permit' in item['text'] for item in tier['items']), tier)

    def test_windows_paths_and_odd_names_open_read_only(self):
        import ntpath
        with mock.patch.object(index.os, 'path', ntpath):
            self.assertEqual(index._uri('C:\\Users\\a b\\Proj #1\\project_memory\\runtime\\checkpoint-index.sqlite'),
                             'file:C%3A%5CUsers%5Ca%20b%5CProj%20%231%5Cproject_memory%5Cruntime%5Ccheckpoint-index.sqlite?mode=ro')
            long_form = index._uri('\\\\?\\C:\\very\\long\\checkpoint-index.sqlite')
            unc = index._uri('\\\\server\\share\\p\\checkpoint-index.sqlite')
        for uri in (long_form, unc):
            self.assertTrue(uri.startswith('file:%5C%5C') and '//' not in uri, uri)   # no host part SQLite would refuse
        f = self.store()
        self.add(f, [{'evidence': ['Cobalt mural sketch']}])
        index.sync(self.reader(f), f.memory, seconds=30)
        # A real folder whose name holds what a file: address treats specially. Windows allows each of these in a name
        # except '?' (WinError 123, a hosted test run); its one path '?' (the \\?\ form) is checked with the address above.
        name = 'odd %23 #& name' if os.name == 'nt' else 'odd %23 #?& name'
        odd = Path(self.temp.name if hasattr(self, 'temp') else f.memory.parent) / name / 'project_memory'
        (odd / 'runtime').mkdir(parents=True)
        import shutil
        shutil.copy2(index.path(f.memory), index.path(odd))
        opened = index.Index.open_read(odd)
        try:
            self.assertEqual(opened.conn.execute('SELECT COUNT(*) FROM sources').fetchone()[0], 1)
        finally:
            opened.close()

    def test_vectors_stop_when_the_model_unloads_meanwhile(self):
        f = self.store()
        self.add(f, [{'evidence': ['Tide gauge reading %d' % i], 'notes': ['Harbour log %d' % i]} for i in range(6)])
        index.sync(self.reader(f), f.memory, seconds=30)
        reader = self.reader(f)
        handle = index.Index.open_write(f.memory, reader.request['project_id'], reader.request['store_epoch'])
        calls = []
        fake = mock.Mock(spec=['provider', 'embedding_config', 'L', '_provider_identity', '_provider_embed', 'deadline'])
        fake.provider = None
        fake.embedding_config = {'mode': 'auto', 'endpoint': 'http://127.0.0.1:11434', 'model': 'qwen3-embedding:0.6b'}
        fake.L = FakeLegacy(['warm', 'cold'])
        fake._provider_identity = lambda: {'model_id': 'qwen3-embedding:0.6b', 'dimension': 64}
        fake._provider_embed = lambda bodies, identity: calls.append(len(bodies)) or stand_in(bodies, identity, 1)
        out = {'vectors_added': 0}
        try:
            state = index._fill_vectors(fake, handle, out, lambda: 30.0, True)
        finally:
            handle.close()
        self.assertEqual(state, 'model_not_loaded', out)
        self.assertEqual(len(calls), 1, 'one batch while loaded; none after it unloaded')
        self.assertEqual(fake.L.asked, 2)
        self.assertGreater(out['vectors_left'], 0)

    def test_a_text_the_model_cannot_embed_is_skipped_not_asked_forever(self):
        f = self.store(meaning=True)
        self.add(f, [{'evidence': ['Ordinary saffron delivery %d' % i]} for i in range(3)] +
                 [{'evidence': ['poison pill text for the model']}])
        asked = []

        def model(texts, identity, timeout):
            asked.extend(texts)
            return [[float('nan')] * 64 if 'poison' in text else vector for text, vector in zip(texts, stand_in(texts, identity, timeout))]
        result, status = self.drain(f, provider=model)
        part = status['checkpoint_search']
        self.assertEqual((part['meaning'], part['vectors_left'], part['vectors_skipped']), ('ready', 0, 1), part)
        self.assertEqual(len(self.index_rows(f, 'SELECT * FROM vector_skips')), 1)
        before = sum('poison' in text for text in asked)
        self.drain(f, provider=model)
        self.assertEqual(sum('poison' in text for text in asked), before, 'never asked again')

    def test_removing_many_gone_checkpoints_is_bounded_in_time(self):
        f = self.store()
        ids = self.add(f, [{'evidence': ['Granite step %d' % i]} for i in range(6)])
        index.sync(self.reader(f), f.memory, seconds=30)
        with authorized(f.memory / 'runtime/continuity.sqlite') as conn:
            conn.executemany('DELETE FROM checkpoints WHERE checkpoint_id=?', [(cid,) for cid in ids[:4]])
            conn.commit()
        real = index.Index._drop_occurrences

        def then_out_of_time(self_, conn, checkpoint_ids):
            index.MIN_STEP_SECONDS = 1e9
            return real(self_, conn, checkpoint_ids)
        with mock.patch.object(index, 'READ_BATCH', 1), mock.patch.object(index, 'MIN_STEP_SECONDS', 0.0), \
                mock.patch.object(index.Index, '_drop_occurrences', then_out_of_time):
            out = index.sync(self.reader(f), f.memory, seconds=30)
        self.assertEqual((out['state'], out['removed'], out['again_soon']), ('building', 1, True), out)
        tier = index.search(self.control(f), 'granite step', 6)
        self.assertEqual({item['text'] for item in tier['items'] if item['kind'] == 'evidence'}, {'Granite step 4', 'Granite step 5'})
        out = index.sync(self.reader(f), f.memory, seconds=30)
        self.assertEqual((out['state'], out['removed']), ('ready', 3), out)

    def test_when_the_chores_cannot_run_it_says_so(self):
        f = self.store()
        self.add(f, [{'evidence': ['Juniper crate count']}])
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  background_chores_enabled: false\n')
        tier = index.search(self.control(f), 'juniper crate', 6)
        self.assertEqual((tier['state'], tier['blocked'], tier['note']), ('blocked', 'chores_off', index.BLOCKED['chores_off']))
        tier, _ = self.history(f, query='juniper crate count', intent='auto')
        self.assertEqual(tier['state'], 'blocked', tier)
        from memory_v65_health_report import checkpoint_search_part
        part = checkpoint_search_part(self.reader(f))
        self.assertEqual((part['state'], part['reason']), ('blocked', 'chores_off'), part)
        self.assertIn('cannot be prepared', part['line'])
        data = f.module.load_module('pm720_test_panel_blocked', 'memory_v70_panel_data.py')
        page = data.detail(f.module, f.core.L, f.memory.parent)
        self.assertEqual((page['checkpoint_search']['state'], page['checkpoint_search']['reason']), ('blocked', 'chores_off'))
        # Chores on (the default): "being prepared", as before.
        text = (f.memory / 'config.yaml').read_text(encoding='utf-8').replace('background_chores_enabled: false', 'background_chores_enabled: true')
        (f.memory / 'config.yaml').write_text(text, encoding='utf-8')
        tier = index.search(self.control(f), 'juniper crate', 6)
        self.assertEqual((tier['state'], tier['note']), ('not_ready', index.NOT_READY))

    def test_an_index_of_another_store_is_not_counted(self):
        f = self.store()
        self.add(f, [{'evidence': ['Walnut shelf %d' % i]} for i in range(3)])
        index.sync(self.reader(f), f.memory, seconds=30)
        with contextlib.closing(sqlite3.connect(index.path(f.memory), isolation_level=None)) as conn:
            conn.execute("UPDATE meta SET value='another-epoch' WHERE key='store_epoch'")
        from memory_v65_health_report import checkpoint_search_part
        self.assertEqual(checkpoint_search_part(self.reader(f))['state'], 'not_ready')
        data = f.module.load_module('pm720_test_panel_foreign', 'memory_v70_panel_data.py')
        self.assertEqual(data.detail(f.module, f.core.L, f.memory.parent)['checkpoint_search']['state'], 'not_ready')
        out = index.sync(self.reader(f), f.memory, seconds=30)         # started again by the chores
        self.assertEqual((out['state'], out['added']), ('ready', 3), out)
        self.assertEqual(checkpoint_search_part(self.reader(f))['state'], 'ready')

    def test_a_text_held_twice_by_one_checkpoint_counts_one_checkpoint(self):
        f = self.store()
        self.add(f, [{'evidence': ['Indigo kiln firing schedule'], 'notes': ['Indigo kiln firing schedule']}])
        index.sync(self.reader(f), f.memory, seconds=30)
        tier = index.search(self.control(f), 'indigo kiln firing', 6)
        found = [item for item in tier['items'] if item['text'] == 'Indigo kiln firing schedule']
        self.assertEqual([item['checkpoints'] for item in found], [1], tier)
        names = {row[0] for row in self.index_rows(f, "SELECT name FROM sqlite_master WHERE type IN ('index','table')")}
        self.assertTrue({'vectors_text', 'vector_skips'} <= names)


@bg.inherited_tests_off
class CleanupTests(fixes.CloseLeftRequestTests):
    """The 90-day clean-up (maintenance "cleanup", confirmed by the person) through API 2."""
    locals().update(phase3.borrow(Base, {'add', 'drain', 'history', 'index_rows', 'search', 'search_request'}))

    def test_the_cleanup_removes_pruned_checkpoints_from_search_and_says_so(self):
        f, _ = self.completion_fixture('local-direct'); chat = self.second_chat(f)
        old = self.add(f, [{'notes': ['Walnut ledger closed in March']}], start_ms=int(time.time() * 1000) - 120 * DAY)
        self.add(f, [{'notes': ['Walnut ledger reopened']}])
        self.drain(f)
        tier, _ = self.history(f, query='walnut ledger', intent='auto')
        self.assertIn(old[0], {item['checkpoint_id'] for item in tier['items']})
        out = f.core.execute('maintenance', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
            **f.identity2, 'task_run_id': f.identity['task_run_id'], 'context_generation': f.identity['context_generation'],
            'active_request_ref': chat['ref'], 'context_id': chat['context_id'], 'action': 'cleanup', 'confirmed': True, 'limit': 10})
        self.assertTrue(out['ok'], out)
        cleaned = out['follow_up']['continuity_cleanup']
        self.assertGreaterEqual(cleaned['pruned_checkpoints'], 1)
        self.assertEqual(cleaned['checkpoint_search']['state'], 'done'); self.assertEqual(cleaned['checkpoint_search']['checkpoints_removed'], 1)
        tier, _ = self.history(f, query='walnut ledger', intent='auto')
        self.assertNotIn(old[0], {item['checkpoint_id'] for item in tier['items']})
        self.assertFalse([t for t in (item['text'] for item in tier['items']) if 'March' in t])
        self.assertEqual(self.index_rows(f, 'SELECT COUNT(*) FROM sources WHERE checkpoint_id=?', (old[0],))[0][0], 0)


if __name__ == '__main__':
    unittest.main()
