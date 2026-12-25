# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: the hand-over pack (memory_v77_handover), a readable document of one project's memory.

Disposable stores saved through the engine's own API (checkpoints written straight into the fixture's continuity
store, as the checkpoint search tests do). Checked: the sections and what each holds, that reading never writes,
that nothing internal reaches the document (record, task and checkpoint IDs, hashes, folder paths, the store's
identity), the privacy check (found, listed, taken out unless kept, the same thing found again has the same id),
the sections the person picks, safe Markdown and a standalone HTML page, and a memory that is not here.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import time
import unittest
import uuid

from test_v620_m1 import SCRIPTS
from test_v667_fixes import authorized
import test_v700_person_review as review_cases


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HANDOVER = load('pm770_handover_under_test', 'memory_v77_handover.py')
DAY = 86400000
EMAIL = 'robin.vale@example.org'
PHONE = '+44 1632 960123'
SHA = hashlib.sha256(b'a fixture').hexdigest()
UUID_TEXT = '6f1c2a9e-1111-4222-8333-444455556666'


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def stamp(ms):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(ms / 1000))


class HandOverTests(review_cases.PersonReviewTests):
    for _name in [n for n in dir(review_cases.PersonReviewTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def save(self, f, mutations, *, accepted=False):
        if accepted:
            f.core.approval_attestor = lambda mutation, actor: {
                'approved': True, 'actor': 'synthetic fixture human', 'source_ref': 'fixture:explicit-seed'}
        c = f.core.execute('prepare_context', f.req(query='Seed', budget={'max_bytes': 65536}))
        self.assertTrue(c['ok'], c)
        saved = f.core.execute('commit_memory', f.req(operation_id=str(uuid.uuid4()), context_id=c['data']['context_id'],
                                                      mutations=mutations))
        f.core.approval_attestor = None
        self.assertTrue(saved['ok'], saved)

    def checkpoint(self, f, host, payload, *, ago_ms):
        checkpoint = 'CP-' + str(uuid.uuid4())
        body = {'payload_version': 3, 'project_id': f.identity['project_id'], 'task_run_id': f.identity['task_run_id'],
                'scope': {'task_id': 'TASK-SEED'}, 'objective': '', 'current_subtask': '', 'exact_next_action': '',
                'last_completed': '', 'user_constraints': [], 'evidence': [], 'provisional_hypotheses': [],
                'open_questions': [], 'working_files': ['/Users/alex/Projects/Lantern Works/src/app.py'],
                'active_task_ids': ['TASK-SEED'], 'relevant_decision_ids': ['DEC-ACCEPTED']}
        body.update(payload)
        ts = stamp(int(time.time() * 1000) - ago_ms)
        with authorized(f.memory / 'runtime/continuity.sqlite') as conn:
            conn.execute('INSERT INTO checkpoints(checkpoint_id,host_session_key,agent_id,parent_checkpoint_id,generation,trigger,'
                         'status,payload_json,payload_sha256,last_durable_step_id,created_ts,updated_ts,idempotency_key) '
                         'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (checkpoint, host, 'root', None, 1, 'semantic_change', 'provisional', canonical(body),
                          hashlib.sha256(canonical(body).encode()).hexdigest(), None, ts, ts, 'test-' + checkpoint))
            conn.commit()
        return checkpoint

    def project(self):
        """The person-review fixture's records (three proposals, one accepted decision) and more: accepted decisions
        and rules on topics, text with IDs, hashes, paths and things that look private, tasks, a note, and four chats'
        checkpoints. Saved before the store moves to the current schema, as the fixture does."""
        f = self.fixture('local-direct', migrate=False, open_task=False)
        f.open_task('TASK-SEED')
        self.save(f, [
            {'action': 'create', 'kind': 'decision', 'id': 'DEC-PROPOSED', 'expected_version': 0,
             'content': {'summary': 'Use pure black on OLED phones', 'body': 'Saves battery on OLED screens.'}},
            {'action': 'create', 'kind': 'constraint', 'id': 'RULE-PROPOSED', 'expected_version': 0,
             'content': {'summary': 'Shared links expire after 30 days', 'body': 'Unless renewed.'}},
            {'action': 'create', 'kind': 'decision', 'id': 'DEC-OTHER', 'expected_version': 0,
             'content': {'summary': 'Add a diary study', 'body': 'Two weeks of short daily notes.'}}])
        self.save(f, [
            {'action': 'create', 'kind': 'decision', 'id': 'DEC-ACCEPTED', 'expected_version': 0, 'status': 'accepted',
             'content': {'summary': 'Sync merges by paragraph', 'body': 'The newer paragraph wins.'}},
            {'action': 'create', 'kind': 'decision', 'id': 'DEC-THEME-2', 'expected_version': 0, 'status': 'accepted',
             'content': {'summary': 'Dark mode follows the system', 'tags': ['dark-mode'],
                         'body': 'Replaces DEC-ACCEPTED for themes. Notes in /Users/alex/Projects/Lantern Works/notes.md, '
                                 'see ~/drafts/theme.md and C:\\Users\\alex\\theme.txt. Run ' + UUID_TEXT + ', hash ' + SHA + '.',
                         'rationale': 'Ask ' + EMAIL + ' before changing it.'}},
            {'action': 'create', 'kind': 'constraint', 'id': 'RULE-SUPPORT-1', 'expected_version': 0, 'status': 'accepted',
             'content': {'summary': 'Support answers within one day', 'tags': ['support'],
                         'body': 'Call the desk on ' + PHONE + ' or write to ' + EMAIL + '. Refunds go to account number 40338812.'}},
            {'action': 'create', 'kind': 'constraint', 'id': 'RULE-ESCAPE-1', 'expected_version': 0, 'status': 'accepted',
             'content': {'summary': 'Never ship <b>bold</b> & *stars* in titles', 'tags': ['support'],
                         'body': '# not a heading\n- not a list\nCard on file: 4242 4242 4242 4242.'}},
        ], accepted=True)
        self.save(f, [
            {'action': 'create', 'kind': 'task', 'id': 'TASK-OPEN-1', 'expected_version': 0, 'status': 'active',
             'content': {'summary': 'Write the onboarding guide'}},
            {'action': 'create', 'kind': 'task', 'id': 'TASK-DONE-1', 'expected_version': 0, 'status': 'done',
             'content': {'summary': 'Move the help pages under TASK-OPEN-1'}},
            {'action': 'create', 'kind': 'step', 'id': 'NOTE-SEED-1', 'expected_version': 0,
             'content': {'summary': 'Checked the sync timing', 'details': 'It runs every 30 seconds.'}},
        ])
        migrated = f.core.execute('migrate_project', f.m1_request)
        self.assertTrue(migrated['ok'], migrated)
        self.checkpoint(f, 'codex:chat-one', {'objective': 'Plan the lantern gallery opening',
                                              'last_completed': 'Finished the floor plan',
                                              'current_subtask': 'Choose the lighting',
                                              'exact_next_action': 'Ask about the lighting budget',
                                              'open_questions': ['Should the gallery open on Sundays?', 'Who signs off on ' + EMAIL + '?']},
                        ago_ms=2 * 3600000)
        self.checkpoint(f, 'codex:chat-one', {'objective': 'An older step of the same chat',
                                              'open_questions': ['An old question, answered since']}, ago_ms=5 * 3600000)
        self.checkpoint(f, 'claude-code:chat-two', {'objective': 'Tidy the support pages',
                                                    'last_completed': 'Merged the FAQ into one page',
                                                    'exact_next_action': 'Check the links',
                                                    'open_questions': ['Should the gallery open on sundays?']},
                        ago_ms=DAY)
        self.checkpoint(f, 'cowork:chat-three', {'objective': 'Long ago work', 'open_questions': ['Too old to list']},
                        ago_ms=45 * DAY)
        return f

    def build(self, f, **kw):
        return HANDOVER.build(f.module, f.legacy, f.root, name='Lantern Works', **kw)

    # ------------------------------------------------------------ what goes in
    def test_every_section_holds_what_it_says_and_reading_never_writes(self):
        f = self.project()
        before = self.sqlstate(f)
        pack = self.build(f)
        self.assertEqual(before, self.sqlstate(f), 'reading never writes')
        self.assertEqual(pack['state'], 'here')
        self.assertEqual(pack['problems'], [])
        self.assertEqual([s['id'] for s in pack['sections']], ['decisions', 'rules', 'open', 'progress', 'apps'])
        self.assertTrue(all(s['picked'] for s in pack['sections']))
        counts = {s['id']: s['count'] for s in pack['sections']}
        self.assertEqual((counts['decisions'], counts['rules']), (2, 2))
        sections = {s['id']: s for s in pack['doc']['sections']}
        titles = lambda key: [e['title'] for g in sections[key]['groups'] for e in g['entries']]  # noqa: E731
        self.assertEqual(sorted(titles('decisions')), ['Dark mode follows the system', 'Sync merges by paragraph'])
        # grouped by topic, the biggest first; a record with no topic goes under Other
        self.assertEqual([g['title'] for g in sections['decisions']['groups']], ['Dark mode', 'Other'])
        self.assertEqual([g['title'] for g in sections['rules']['groups']], ['Support'])
        # open questions: the three proposals, then the questions the newest checkpoint of each recent chat noted (once)
        groups = {g['title']: [e['title'] for e in g['entries']] for g in sections['open']['groups']}
        self.assertEqual(sorted(groups['Waiting for an OK']), ['Add a diary study', 'Shared links expire after 30 days',
                                                                'Use pure black on OLED phones'])
        noted = groups['Noted in recent work']
        self.assertEqual(noted[0], 'Should the gallery open on Sundays?')
        self.assertEqual(len(noted), 2, noted)
        self.assertNotIn('An old question, answered since', noted)
        self.assertNotIn('Too old to list', noted)
        self.assertEqual(counts['open'], 5)
        # recent progress: the newest checkpoint of each chat of the last 30 days, newest first, then the tasks
        groups = {g['title']: g['entries'] for g in sections['progress']['groups']}
        lately = groups['Lately in chats']
        self.assertEqual([e['title'] for e in lately], ['Plan the lantern gallery opening', 'Tidy the support pages'])
        self.assertEqual(lately[0]['lines'], [['Done', 'Finished the floor plan'], ['Working on', 'Choose the lighting'],
                                              ['Next', 'Ask about the lighting budget']])
        self.assertRegex(lately[0]['meta'], r'^\d{1,2} [A-Z][a-z]{2} \d{4} at \d\d:\d\d · Codex$')
        self.assertEqual([e['title'] for e in groups['Still to do']], ['Write the onboarding guide'])
        self.assertEqual([e['title'] for e in groups['Done lately']], ['Move the help pages under “Write the onboarding guide”'])
        # which app saved what: the records' own app, and each app's checkpoints
        table = sections['apps']['table']
        rows = {r[0]: r for r in table['rows']}
        self.assertEqual(sorted(rows), ['Another app', 'Claude Code', 'Claude Cowork', 'Codex'])
        self.assertEqual(rows['Codex'][table['head'].index('Checkpoints')], '2')
        self.assertEqual(rows['Another app'][table['head'].index('Decisions')], '2')
        self.assertEqual(rows['Another app'][table['head'].index('Waiting for an OK')], '3')
        self.assertIn('In this pack: Decisions (2) · Rules (2) · Open questions (5) · Recent progress (4) · Which app saved what',
                      pack['markdown'])

    def test_nothing_internal_reaches_the_document(self):
        f = self.project()
        pack = self.build(f)
        project_id, epoch = self.store_identity(f)
        checkpoints = [r['checkpoint_id'] for r in self.query(f, 'SELECT checkpoint_id FROM checkpoints', plane='continuity')]
        records = [r['record_id'] for r in self.query(f, 'SELECT record_id FROM pm_records')]
        for name, text in (('markdown', pack['markdown']), ('html', pack['html']), ('doc', json.dumps(pack['doc'], ensure_ascii=False))):
            for internal in [project_id, epoch, str(f.root), UUID_TEXT, SHA, '/Users/', 'C:\\', '~/', 'TASK-SEED',
                             'chat-one', 'claude-code:', 'payload'] + checkpoints + records:
                self.assertNotIn(internal, text, name + ' carries ' + internal)
            self.assertIsNone(re.search(r'\b[0-9a-f]{32,}\b', text), name)
        body = next(e for s in pack['doc']['sections'] for g in s.get('groups', []) for e in g['entries']
                    if e['title'] == 'Dark mode follows the system')['text']
        # a record of this memory becomes its summary; a path keeps its last part; any other reference is named so
        self.assertTrue(body.startswith('Replaces “Sync merges by paragraph” for themes.'), body)
        self.assertIn('notes.md', body)
        self.assertIn('theme.md and theme.txt', body)
        self.assertIn('Run (internal reference), hash (internal reference).', body)
        self.assertGreaterEqual(pack['left_out']['paths'], 3)
        self.assertGreaterEqual(pack['left_out']['references'], 4)
        self.assertEqual(pack['left_out']['total'], pack['left_out']['paths'] + pack['left_out']['references'])

    def test_the_privacy_check_lists_and_takes_out_unless_kept(self):
        f = self.project()
        pack = self.build(f)
        found = {p['kind']: p for p in pack['privacy']}
        self.assertEqual(sorted(found), ['account', 'email', 'phone'], pack['privacy'])
        email = found['email']
        self.assertEqual((email['label'], email['shown'], email['places'], email['kept']), ('Email address', EMAIL, 3, False))
        self.assertTrue(email['where'].startswith('Decisions: Dark mode follows the system') or email['where'].startswith('Rules: '),
                        email['where'])
        self.assertEqual(found['phone']['shown'], PHONE)
        self.assertEqual(found['account']['shown'], '•••• 8812')
        for text in (pack['markdown'], pack['html']):
            for value in (EMAIL, PHONE, '40338812', '4242 4242'):
                self.assertNotIn(value, text)
            self.assertIn('[email removed]', text)
            self.assertIn('[phone number removed]', text)
            self.assertIn('[account number removed]', text)
            self.assertIn('[secret removed]', text)     # the card number the engine blanked when it was saved
        self.assertEqual(pack['removed'], 5)
        self.assertIn('5 things that looked private were taken out.', pack['markdown'])
        # kept: that one stays everywhere, the rest still goes; the same finding has the same id every time
        again = self.build(f, keep=[email['id'], 'not-an-id', 7])
        self.assertEqual([p['id'] for p in again['privacy']], [p['id'] for p in pack['privacy']])
        self.assertTrue({p['kind']: p for p in again['privacy']}['email']['kept'])
        self.assertEqual(again['markdown'].count(EMAIL), 3)
        self.assertNotIn(PHONE, again['markdown'])
        self.assertEqual(again['removed'], 2)

    def test_the_sections_picked_and_safe_files(self):
        f = self.project()
        pack = self.build(f, sections=['rules', 'apps', 'unknown'])
        self.assertEqual([s['id'] for s in pack['doc']['sections']], ['rules', 'apps'])
        self.assertEqual([s['id'] for s in pack['sections'] if s['picked']], ['rules', 'apps'])
        self.assertIn('## Rules', pack['markdown'])
        self.assertNotIn('## Decisions', pack['markdown'])
        self.assertNotIn('Plan the lantern gallery opening', pack['markdown'])
        # only the picked sections are checked: the email in a decision's rationale is not listed now
        self.assertEqual(sorted(p['kind'] for p in pack['privacy']), ['account', 'email', 'phone'])
        self.assertEqual(next(p for p in pack['privacy'] if p['kind'] == 'email')['places'], 1)
        page = pack['html']
        self.assertTrue(page.startswith('<!doctype html>'))
        for absent in ('<script', 'src=', 'href=', '@import', 'url('):
            self.assertNotIn(absent, page.lower())
        self.assertIn('@media print', page)
        self.assertIn('<title>Lantern Works: hand-over pack</title>', page)
        self.assertIn('Never ship &lt;b&gt;bold&lt;/b&gt; &amp; *stars* in titles', page)
        self.assertIn('Never ship \\<b\\>bold\\</b\\> & \\*stars\\* in titles', pack['markdown'])
        self.assertIn('\\# not a heading  \n\\- not a list', pack['markdown'])
        self.assertEqual(pack['file_name'], 'Lantern Works hand-over pack')
        none = self.build(f, sections=[])
        self.assertEqual(none['doc']['sections'], [])
        self.assertIn('No sections were picked.', none['markdown'])
        self.assertEqual(none['privacy'], [])

    def test_a_memory_that_is_not_here_shows_its_state_only(self):
        f = self.seeded()
        copy_root = Path(str(f.root) + '-copy')
        shutil.copytree(f.root, copy_root)
        self.addCleanup(shutil.rmtree, copy_root, True)
        pack = HANDOVER.build(f.module, f.legacy, copy_root)
        self.assertEqual(pack['state'], 'copied')
        self.assertNotIn('markdown', pack)
        empty = Path(str(f.root) + '-empty')
        empty.mkdir()
        self.addCleanup(shutil.rmtree, empty, True)
        self.assertEqual(HANDOVER.build(f.module, f.legacy, empty)['state'], 'not_set_up')


class ScanTests(unittest.TestCase):
    def kinds(self, text):
        return [(text[a:b], kind) for a, b, kind in HANDOVER.scan(text)]

    def test_what_looks_private_is_found(self):
        self.assertEqual(self.kinds('Write to jane.doe@example.com or call +44 1632 960123.'),
                         [('jane.doe@example.com', 'email'), ('+44 1632 960123', 'phone')])
        self.assertEqual(self.kinds('Phone: 2123 4567. Office (020) 7946 0958, desk 555-123-4567, home 079 1234 5678'),
                         [('2123 4567', 'phone'), ('(020) 7946 0958', 'phone'), ('555-123-4567', 'phone'), ('079 1234 5678', 'phone')])
        self.assertEqual(self.kinds('Card 4242 4242 4242 4242, IBAN GB82 WEST 1234 5698 7654 32, account no. 12345678'),
                         [('4242 4242 4242 4242', 'card'), ('GB82 WEST 1234 5698 7654 32', 'account'), ('12345678', 'account')])
        secrets = ['password: Hunter2024', 'token=abcdefghijklmnop12', 'Bearer abcdefghijklmnopqrstu',
                   'sk-abcdefghijklmnopqrstuvwxyz123', 'ghp_abcdefghijklmnopqrstuvwxyz1234', 'AKIAABCDEFGHIJKLMNOP',
                   'https://user:pa55word@db.example.com/x', 'Abc123Def456Ghi789Jkl012Mno345Pqr678']
        for text in secrets:
            with self.subTest(text=text):
                self.assertEqual([k for _, k in self.kinds(text)], ['secret'])
        self.assertEqual(self.kinds('password: Hunter2024.'), [('Hunter2024', 'secret')])

    def test_ordinary_numbers_and_words_are_not(self):
        for text in ('Sizes 16 32 64 128 256 and 2026-11-05, 05/11/2026 and 7.6.0', 'Reach it on 192.168.1.20 at 14:30',
                     '65,536 bytes, about 14,490 tokens, 1,000,000 in all', 'A timestamp 1730812345678 and a count 1000000',
                     'Take into account 30 days and account for 2026', 'Use the password manager; the token expired',
                     'https://docs.example.com/Guides/GettingStarted/Install2024ABCdef', 'ProjectMemoryPanelSearchServerFactory',
                     'Card ending 4242 4242 4242 4241 fails its check digits'):
            with self.subTest(text=text):
                self.assertEqual(self.kinds(text), [])

    def test_the_same_thing_has_the_same_id(self):
        self.assertEqual(HANDOVER.finding_id('phone', '+44 1632 960123'), HANDOVER.finding_id('phone', '+441632960123'))
        self.assertEqual(HANDOVER.finding_id('email', 'Jane@Example.com'), HANDOVER.finding_id('email', 'jane@example.com'))
        self.assertNotEqual(HANDOVER.finding_id('email', 'jane@example.com'), HANDOVER.finding_id('email', 'june@example.com'))
        self.assertRegex(HANDOVER.finding_id('secret', 'x'), r'^[0-9a-f]{12}$')

    def test_a_file_name_safe_everywhere(self):
        self.assertEqual(HANDOVER.file_name('Tide: Notes/2*'), 'Tide Notes 2 hand-over pack')
        self.assertEqual(HANDOVER.file_name('  ..  '), 'Project hand-over pack')
        self.assertEqual(HANDOVER.file_name('CON?'), 'CON hand-over pack')


if __name__ == '__main__':
    unittest.main()
