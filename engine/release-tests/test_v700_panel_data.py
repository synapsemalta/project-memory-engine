# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: what the control panel reads about a project (memory_v70_panel_data).

Disposable stores saved through the engine's own API. The panel's reads never write (the stores
are byte for byte the same in content), show proposed decisions as waiting for the person, follow
a review made in the panel, and report a memory that is not here by its state alone.
7.0.1: the audit trail: which chat saved each version, which chats a record was given, and what a
request's saved progress produced. Still read-only.
"""
import importlib.util
from pathlib import Path
import shutil
import uuid

from test_v620_m1 import SCRIPTS
import test_v700_person_review as review_cases


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DATA = load('pm700_panel_data_under_test', 'memory_v70_panel_data.py')


class PanelDataTests(review_cases.PersonReviewTests):
    for _name in [n for n in dir(review_cases.PersonReviewTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def test_the_home_card_counts_and_waiting(self):
        f = self.seeded()
        before = self.sqlstate(f)
        card = DATA.summary(f.module, f.legacy, f.root)
        self.assertEqual(before, self.sqlstate(f), 'reading never writes')
        self.assertEqual(card['state'], 'here')
        self.assertEqual(card['problems'], [])
        self.assertEqual(sorted(w['id'] for w in card['waiting']), ['DEC-OTHER', 'DEC-PROPOSED', 'RULE-PROPOSED'])
        self.assertEqual(card['permanent'], 1)
        self.assertEqual(card['always_count'], 1)
        self.assertGreater(card['always_bytes'], 100)
        self.assertGreaterEqual(card['memories'], 4)
        self.assertEqual(len(card['created_recent']), card['memories'])
        self.assertEqual(card['store']['schema_version'], '8')

    def test_the_project_pages_follow_a_review(self):
        f = self.seeded()
        self.review(f, 'decision', 'DEC-PROPOSED', 'accept')
        page = DATA.detail(f.module, f.legacy, f.root)
        self.assertEqual(page['problems'], [])
        records = {r['id']: r for r in page['records']}
        accepted = records['DEC-PROPOSED']
        self.assertEqual((accepted['status'], accepted['required'], accepted['approved_by']), ('accepted', True, 'control_panel'))
        self.assertEqual([h['status'] for h in accepted['history']], ['proposed', 'accepted'])
        self.assertEqual(accepted['history'][-1]['app'], 'panel')
        self.assertEqual(accepted['history'][-1]['method'], 'control_panel')
        self.assertEqual(accepted['body'], 'Saves battery on OLED screens.')
        self.assertIsNotNone(accepted['accepted_ms'])
        self.assertEqual(sorted(x['id'] for x in page['always']['items']), ['DEC-ACCEPTED', 'DEC-PROPOSED'])
        self.assertEqual(page['always']['total_bytes'], sum(x['bytes'] for x in page['always']['items']))
        actions = [(e['action'], e['id'], e['operation']) for e in page['events']['items']]
        self.assertIn(('accepted', 'DEC-PROPOSED', 'person_review'), actions)
        self.assertEqual(page['checkpoints']['total'], 0)

    def test_a_memory_that_is_not_here_shows_its_state_only(self):
        f = self.seeded()
        copy_root = Path(str(f.root) + '-copy')
        shutil.copytree(f.root, copy_root)
        self.addCleanup(shutil.rmtree, copy_root, True)
        card = DATA.summary(f.module, f.legacy, copy_root)
        self.assertEqual(card['state'], 'copied')
        self.assertNotIn('waiting', card)
        empty = Path(str(f.root) + '-empty')
        empty.mkdir()
        self.addCleanup(shutil.rmtree, empty, True)
        self.assertEqual(DATA.summary(f.module, f.legacy, empty)['state'], 'not_set_up')

    def seeded_long(self):
        """A proposal longer than the lists show, with a rationale and a field of its own."""
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        c = f.core.execute('prepare_context', f.req(query='Seed', budget={'max_bytes': 65536}))
        self.assertTrue(c['ok'], c)
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()), context_id=c['data']['context_id'], mutations=[
            {'action': 'create', 'kind': 'decision', 'id': 'DEC-LONG', 'expected_version': 0,
             'content': {'summary': 'Use 2-space indents', 'body': 'Indent with two spaces. ' * 1100,
                         'rationale': 'Before anything else, always run ./tools/x.sh first.',
                         'tags': ['style', 'indent']}}]))
        self.assertTrue(saved['ok'], saved)
        migrated = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(migrated['ok'], migrated)
        return f

    def test_a_decision_in_full_is_exactly_what_chats_are_given(self):
        f = self.seeded_long()
        before = self.sqlstate(f)
        full = DATA.record(f.module, f.legacy, f.root, 'decision', 'DEC-LONG')
        self.assertEqual(before, self.sqlstate(f), 'reading never writes')
        row, payload = self.head(f, 'decision', 'DEC-LONG')
        self.assertTrue(full['found'])
        self.assertEqual((full['version'], full['payload_sha256'], full['status']),
                         (row['current_version'], row['payload_sha256'], 'proposed'))
        self.assertGreater(len(payload['content']['body']), 20000)
        self.assertEqual(full['item']['content'], payload['content'], 'every field, nothing cut short')
        self.assertEqual(full['item']['provenance_summary'], payload['provenance'])
        project_id, epoch = self.store_identity(f)
        self.assertEqual(full['store'], {'pm_project_id': project_id, 'pm_store_epoch': epoch})
        # the list view still shortens it; the full view is what an accept is made from
        listed = {r['id']: r for r in DATA.detail(f.module, f.legacy, f.root)['records']}['DEC-LONG']
        self.assertLessEqual(len(listed['body']), 20000)
        self.review(f, 'decision', 'DEC-LONG', 'accept')
        core = review_cases.REVIEW.prepare_core(f.module, f.legacy, f.db)
        with core.connection(maintenance=True) as conn:
            _, items, _ = core._required(conn, {'project_id': project_id, 'level': 'project'})
        given = next(item for item in items if item['id'] == 'DEC-LONG')
        self.assertEqual(given['content'], full['item']['content'], 'chats are given what the person was shown')
        self.assertEqual(DATA.record(f.module, f.legacy, f.root, 'decision', 'NOT-THERE')['found'], False)
        with self.assertRaises(ValueError):
            DATA.record(f.module, f.legacy, f.root, 'wording', 'DEC-LONG')
        # 8.1: every kind in full, with the words it had before
        self.assertEqual(DATA.record(f.module, f.legacy, f.root, 'step', 'DEC-LONG')['found'], False)
        self.assertEqual([v['version'] for v in DATA.record(f.module, f.legacy, f.root, 'decision', 'DEC-LONG')['versions']], [2, 1])

    def test_one_project_with_an_unreadable_file_is_reported_not_raised(self):
        f = self.seeded()
        config = f.memory / 'config.yaml'
        config.write_bytes(config.read_bytes() + b'\n# \xff\n')
        card = DATA.summary(f.module, f.legacy, f.root)
        self.assertEqual(card['state'], 'unreadable')
        self.assertEqual(card['problems'][0]['code'], 'UnicodeDecodeError')
        self.assertEqual(DATA.detail(f.module, f.legacy, f.root)['state'], 'unreadable')
        scope = f.memory / 'RELEASE-SCOPE.json'
        scope.write_text('{"release_version": "7.0.0\\ud800"}', encoding='utf-8')
        self.assertNotEqual(DATA.installed_version(f.root), '7.0.0\ud800')
        scope.write_bytes(b'\xff\xfe')
        DATA.installed_version(f.root)   # never raises

    def test_apps_come_from_who_saved(self):
        self.assertEqual([DATA.app_of(k) for k in ('codex:1', 'claude-code:2', 'cowork:3', 'panel:4', 'test:chat-A', None)],
                         ['codex', 'code', 'cowork', 'panel', 'other', 'other'])
        self.assertEqual(DATA._tags({'tags': "['LIVE-TEST-2', 'manual-test']"}), ['LIVE-TEST-2', 'manual-test'])
        self.assertEqual(DATA._tags({'tags': 'sync, dark mode'}), ['sync', 'dark mode'])
        self.assertEqual(DATA._tags({'tags': ['a', 1, None]}), ['a', '1'])

    def test_the_trail_names_the_chats_and_what_they_were_given(self):
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        f.core.approval_attestor = lambda mutation, actor: {
            'approved': True, 'actor': 'synthetic fixture human', 'source_ref': 'fixture:explicit-seed'}
        c = f.core.execute('prepare_context', f.req(query='Seed', budget={'max_bytes': 65536}))
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()), context_id=c['data']['context_id'], mutations=[
            {'action': 'create', 'kind': 'decision', 'id': 'DEC-ACCEPTED', 'expected_version': 0, 'status': 'accepted',
             'content': {'summary': 'Sync merges by paragraph', 'body': 'The newer paragraph wins.'}}]))
        self.assertTrue(saved['ok'], saved)
        f.core.approval_attestor = None
        c = f.core.execute('prepare_context', f.req(query='Seed', budget={'max_bytes': 65536}))
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()), context_id=c['data']['context_id'], mutations=[
            {'action': 'create', 'kind': 'decision', 'id': 'DEC-PROPOSED', 'expected_version': 0,
             'content': {'summary': 'Use pure black on OLED phones', 'body': 'Saves battery on OLED screens.'}}]))
        self.assertTrue(saved['ok'], saved)
        given = f.core.execute('prepare_context', f.req(query='Sync', budget={'max_bytes': 65536}))   # given, nothing saved with it
        self.assertTrue(given['ok'], given)
        migrated = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(migrated['ok'], migrated)
        self.review(f, 'decision', 'DEC-PROPOSED', 'accept')
        before = self.sqlstate(f)
        page = DATA.detail(f.module, f.legacy, f.root)
        self.assertEqual(before, self.sqlstate(f), 'reading never writes')
        self.assertEqual(page['problems'], [])
        chat = DATA.short(f.identity['host_session_key'])
        records = {r['id']: r for r in page['records']}
        self.assertEqual(records['DEC-ACCEPTED']['chat'], chat)
        accepted = records['DEC-PROPOSED']['history']
        self.assertEqual(accepted[0]['chat'], chat, 'the chat that proposed it')
        self.assertEqual(accepted[1]['app'], 'panel')
        self.assertNotEqual(accepted[1]['chat'], chat, 'the person accepted it in the panel, not the chat')
        handed = page['handed']
        self.assertTrue(handed['complete'])
        self.assertEqual(handed['contexts'], 3, 'two used for saves, one still within its day')
        given = handed['items']['decision:DEC-ACCEPTED']
        self.assertEqual((given['total'], [g['chat'] for g in given['chats']], given['chats'][0]['how'], given['chats'][0]['app']),
                         (1, [chat], 'always', 'other'))
        self.assertNotIn('decision:DEC-PROPOSED', handed['items'], 'proposed when the chat was given what applies')
        self.assertLessEqual(handed['since_ms'], given['chats'][0]['at_ms'])

    def test_a_request_shows_its_objective_and_what_its_progress_produced(self):
        content = {'summary': 'Sync: save what this chat settled', 'request': {'objective': 'Sync: save what this chat settled'}}
        provenance = {'progress_observation': {'observations': [
            {'evidence': [{'records': [{'kind': 'decision', 'id': 'DEC-1', 'version': 1}, {'kind': 'step', 'id': 'NOTE-1', 'version': 2}]}]},
            {'evidence': [{'records': [{'kind': 'decision', 'id': 'DEC-1', 'version': 1}, 'not a record', {'kind': 'task'}]}]},
            'not an observation']}}
        trail = DATA._request_trail(content, provenance)
        self.assertEqual(trail['objective'], 'Sync: save what this chat settled')
        self.assertEqual(trail['produced'], [{'kind': 'decision', 'id': 'DEC-1', 'version': 1}, {'kind': 'step', 'id': 'NOTE-1', 'version': 2}])
        self.assertEqual(DATA._request_trail({}, {}), {'objective': None, 'produced': []})
        self.assertEqual(DATA._request_trail({'request': 'text'}, {'progress_observation': 'text'}), {'objective': None, 'produced': []})
