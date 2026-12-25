# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: a project's own copy of what was said in its chats (memory_v80_chat_copy, the hooks).

Kept: the person's messages and the AI's final replies, from the hooks, only when the person switched it on for the
project. Secrets are blanked and long texts cut before anything is written; the file is the project's own (mode 0600,
a .gitignore beside it), refuses another project, trims its oldest wording at the cap and really forgets. Made-up
folders and disposable stores only.
"""
import os
import random
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_v620_m1 import SCRIPTS
from test_v662_search_budget import SearchBudgetTests

sys.path.insert(0, str(SCRIPTS))
import memory_db  # noqa: E402
import memory_v61_hook as hook_adapter  # noqa: E402
import memory_v80_chat_copy as chat  # noqa: E402

PROJECT = 'project-a'


def as_the_person(test, f, **values):
    """Settings only the person changes, saved the way Setup saves them (its settings file, here a throwaway one),
    for this fixture's project."""
    legacy = f.core.L
    legacy.read_config_block(str(f.memory), 'continuity')            # loads the settings layer
    module = legacy._PERSON_SETTINGS[0]
    folder = tempfile.mkdtemp(prefix='pm800-person-')
    test.addCleanup(__import__('shutil').rmtree, folder, True)
    file = Path(folder) / 'settings.json'
    module.save(str(f.memory.parent), {'continuity.' + key: value for key, value in values.items()}, None,
                by='setup_update', path=file, read_block=legacy.read_config_file_block)
    module._CACHE.clear()
    patcher = mock.patch.object(module, 'settings_file', return_value=file)
    patcher.start()
    test.addCleanup(patcher.stop)
    test.addCleanup(module._CACHE.clear)
CHAT = 'codex:11111111-2222-4333-8444-555555555555'


class CopyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.memory = Path(os.path.realpath(temp.name)) / 'project_memory'
        (self.memory / 'runtime').mkdir(parents=True)

    def add(self, text, who='person', chat_key=CHAT, **kw):
        return chat.add(self.memory, project_id=kw.pop('project_id', PROJECT), chat_key=chat_key, who=who, text=text,
                        redact=memory_db.redact_text, **kw)

    def find(self, *words, limit=5):
        return chat.search(self.memory, list(words), limit, project_id=PROJECT)

    def raw(self):
        return b''.join(p.read_bytes() for p in sorted((self.memory / 'runtime').glob(chat.NAME + '*')))

    def test_a_message_and_a_reply_are_kept_and_found_by_their_words(self):
        self.assertEqual(self.add('Please reconcile the harbour ledger before Friday', at_ms=1790000000000)['state'], 'kept')
        self.assertEqual(self.add('Done: the ledger totals now agree with the manifest', who='ai', at_ms=1790000060000)['state'], 'kept')
        found = self.find('ledger', 'harbour')
        self.assertEqual([(item['who'], item['app'], item['said']) for item in found[:1]], [('person', 'codex', '21 Sep 2026')])
        self.assertEqual({item['who'] for item in self.find('ledger')}, {'person', 'ai'})
        self.assertEqual(found[0]['text'], 'Please reconcile the harbour ledger before Friday')
        self.assertNotIn('full_text', found[0])
        self.assertEqual(self.find('zebra'), [])
        status = chat.status(self.memory, project_id=PROJECT)
        self.assertEqual((status['present'], status['chats'], status['exchanges'], status['near_cap']), (True, 1, 2, False))
        self.assertEqual((status['from_ms'], status['to_ms'], status['cap_bytes']), (1790000000000, 1790000060000, 500 * 1024 * 1024))
        whole = chat.read(self.memory, found[0]['exchange'], project_id=PROJECT)
        self.assertEqual([item['who'] for item in whole], ['person', 'ai'])

    @unittest.skipIf(os.name == 'nt', 'file modes are checked on Unix only')
    def test_the_file_is_private_and_git_never_picks_it_up(self):
        ignore = self.memory / 'runtime' / '.gitignore'
        ignore.write_text('scratch.txt')
        self.add('Keep the quarterly figures out of the newsletter')
        self.assertEqual(stat.S_IMODE(os.stat(chat.path(self.memory)).st_mode), 0o600)
        lines = ignore.read_text().splitlines()
        self.assertEqual(lines[0], 'scratch.txt')
        self.assertTrue(set(chat.GITIGNORE_LINES) <= set(lines))
        self.add('Another message')
        self.assertEqual(ignore.read_text().splitlines(), lines, 'written once')

    def test_a_long_text_keeps_its_start_and_a_note_of_its_length(self):
        long = 'opening words of the long paste ' + 'x' * 20000 + ' the very end zanzibar'
        out = self.add(long)
        self.assertEqual((out['chars'], out['kept_chars']), (len(long), chat.MAX_CHARS))
        found = self.find('opening', 'paste')
        self.assertEqual((found[0]['chars'], found[0]['cut_at'], found[0]['truncated']), (len(long), 8000, True))
        self.assertEqual(self.find('zanzibar'), [], 'the part past the cut is not kept')

    def test_secrets_are_blanked_before_anything_is_written(self):
        secret = 'sk-' + 'A1b2C3d4E5f6G7h8I9j0K1l2'
        out = self.add('Use the key ' + secret + ' for the staging server and keep the cobalt fixture')
        self.assertGreaterEqual(out['blanked'], 1)
        text = chat.read(self.memory, self.find('cobalt', 'fixture')[0]['exchange'], project_id=PROJECT)[0]['text']
        self.assertIn('[REDACTED]', text); self.assertNotIn(secret, text)
        self.assertNotIn(secret.encode(), self.raw()); self.assertNotIn(secret.lower().encode(), self.raw())

    def test_the_same_reply_twice_in_a_row_is_kept_once(self):
        self.assertEqual(self.add('The build passes now', who='ai')['state'], 'kept')
        self.assertEqual(self.add('The build passes now', who='ai')['state'], 'already_kept')
        self.assertEqual(self.add('thanks')['state'], 'kept')
        self.assertEqual(self.add('The build passes now', who='ai')['state'], 'kept', 'said again later: kept again')
        self.assertEqual(chat.status(self.memory, project_id=PROJECT)['exchanges'], 3)
        for nothing in ('', '   ', None, 7):
            self.assertEqual(chat.add(self.memory, project_id=PROJECT, chat_key=CHAT, who='person', text=nothing,
                                      redact=memory_db.redact_text)['state'], 'nothing')
        self.assertEqual(self.add('x', who='tool')['state'], 'nothing')

    def test_another_projects_copy_is_never_written_or_read(self):
        self.add('The orchard budget is 400 crates')
        with self.assertRaises(chat.Unavailable) as refused:
            self.add('something else', project_id='project-b')
        self.assertEqual(refused.exception.code, 'OTHER_PROJECT')
        with self.assertRaises(chat.Unavailable):
            chat.search(self.memory, ['orchard'], 5, project_id='project-b')
        self.assertEqual(chat.status(self.memory, project_id='project-b')['state'], 'OTHER_PROJECT')
        self.assertEqual(chat.status(self.memory, project_id=PROJECT)['exchanges'], 1)

    @unittest.skipIf(os.name == 'nt', 'links are refused on Unix here')
    def test_a_link_in_place_of_the_file_is_refused(self):
        elsewhere = self.memory.parent / 'elsewhere.sqlite'
        elsewhere.write_bytes(b'')
        os.symlink(elsewhere, chat.path(self.memory))
        with self.assertRaises(chat.Unavailable):
            self.add('hello there friend')
        self.assertEqual(elsewhere.read_bytes(), b'')
        self.assertEqual(chat.search(self.memory, ['hello'], 5, project_id=PROJECT), [])

    def test_at_the_cap_the_oldest_wording_goes_first(self):
        rng = random.Random(7)
        def filler(tag):
            return tag + ' ' + ' '.join('%08x' % rng.getrandbits(32) for _ in range(850))
        for number in range(260):
            out = self.add(filler('entry%03d marker' % number), at_ms=1790000000000 + number * 1000, cap_mb=1)
        status = chat.status(self.memory, project_id=PROJECT, cap_mb=1)
        self.assertLess(status['exchanges'], 260)
        self.assertGreater(out['trimmed'] + (260 - status['exchanges']), 0)
        self.assertEqual(self.find('entry000'), [], 'the oldest went')
        self.assertTrue(self.find('entry259'), 'the newest stays')
        self.assertLessEqual(status['bytes'], 3 * 1024 * 1024)
        self.assertTrue(status['near_cap'])

    def test_forgetting_one_exchange_removes_its_text_and_its_words(self):
        self.add('The harbour ledger password hint is quokkazanzibar tide tables')
        self.add('Nothing special in this one about tide tables')
        self.assertIn(b'quokkazanzibar', self.raw(), 'the word index holds the word before it is forgotten')
        target = self.find('quokkazanzibar')[0]['exchange']
        self.assertEqual(chat.forget(self.memory, project_id=PROJECT, exchanges=[target]), 1)
        self.assertEqual(self.find('quokkazanzibar'), [])
        self.assertIsNone(chat.read(self.memory, target, project_id=PROJECT))
        self.assertNotIn(b'quokkazanzibar', self.raw(), 'nothing of it is left in the file')
        self.assertEqual(len(self.find('tide', 'tables')), 1)

    def test_forgetting_a_chat_or_everything(self):
        self.add('first chat talks about pelicans', chat_key=CHAT)
        self.add('second chat talks about pelicans too', chat_key='claude-code:99999999-2222-4333-8444-555555555555')
        listed = chat.chats(self.memory, project_id=PROJECT)
        self.assertEqual([(item['app'], item['exchanges']) for item in listed], [('claude-code', 1), ('codex', 1)])
        self.assertEqual(set(listed[0]), {'chat_key', 'app', 'from', 'to', 'from_ms', 'to_ms', 'exchanges'})
        self.assertEqual(chat.forget(self.memory, project_id=PROJECT, chat_key=CHAT), 1)
        self.assertEqual([item['app'] for item in self.find('pelicans')], ['claude-code'])
        self.assertEqual(chat.status(self.memory, project_id=PROJECT)['chats'], 1)
        self.assertIn(b'pelican', self.raw())
        self.assertEqual(chat.forget(self.memory, project_id=PROJECT, everything=True), 1)
        self.assertNotIn(b'pelican', self.raw(), 'no word is left; the file only says which chat was forgotten before')
        self.assertEqual(chat.status(self.memory, project_id=PROJECT)['present'], False)
        self.assertEqual(chat.forget(self.memory, project_id=PROJECT, everything=True), 0)
        self.assertEqual(self.add('a fresh start after forgetting')['state'], 'kept')

    def test_forgetting_everything_takes_the_file_along(self):
        self.add('first chat talks about pelicans')
        self.assertEqual(chat.forget(self.memory, project_id=PROJECT, everything=True), 1)
        self.assertEqual([name for name in os.listdir(os.path.dirname(chat.path(self.memory))) if name.startswith(chat.NAME)], [])
        self.assertEqual(chat.status(self.memory, project_id=PROJECT)['present'], False)


class HookTests(SearchBudgetTests):
    for _name in [n for n in dir(SearchBudgetTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    SESSION = '11111111-2222-4333-8444-555555555555'

    def keep(self, f, event, host='codex', handled=(True, None)):
        store = __import__('sqlite3').connect('file:' + str(f.memory / 'memory.sqlite') + '?mode=ro', uri=True)
        try:
            meta = dict(store.execute('SELECT key,value FROM meta'))      # the store's own facts, as the hook reads them
        finally:
            store.close()
        self.assertEqual(meta['pm_project_id'], f.identity['project_id'])
        hook_adapter._keep_chat(handled, f.core.L, f.module, str(f.memory / 'memory.sqlite'), event, host, meta)

    def event(self, name, **fields):
        return dict({'hook_event_name': name, 'session_id': self.SESSION}, **fields)

    def switched_on(self, f):
        as_the_person(self, f, chat_copy_enabled=True, chat_copy_asked=True)

    def test_the_projects_own_config_file_can_never_switch_it_on(self):
        # A chat working in the project folder can edit config.yaml; keeping what is said is the person's choice.
        f = self.seeded_many(count=2, body_chars=200)
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  chat_copy_enabled: true\n  chat_copy_asked: true\n')
        self.keep(f, self.event('UserPromptSubmit', prompt='Please reconcile the harbour ledger'))
        self.assertFalse(os.path.exists(chat.path(f.memory)))
        block = f.core.L.read_config_block(str(f.memory), 'continuity')
        self.assertNotIn('chat_copy_enabled', block); self.assertNotIn('chat_copy_asked', block)
        module = f.core.L._PERSON_SETTINGS[0]
        self.assertEqual(module.carried(str(f.memory.parent), f.core.L.read_config_file_block).get('continuity.chat_copy_enabled'), None)
        self.assertEqual(module.PERSON_ONLY, {'continuity.chat_copy_enabled', 'continuity.chat_copy_asked'})

    def kept(self, f):
        return chat.status(f.memory, project_id=f.identity['project_id'])

    def test_nothing_is_kept_until_the_person_switched_it_on(self):
        f = self.seeded_many(count=2, body_chars=200)
        self.keep(f, self.event('UserPromptSubmit', prompt='Please reconcile the harbour ledger'))
        self.keep(f, self.event('Stop', last_assistant_message='The ledger agrees now'))
        self.assertFalse(os.path.exists(chat.path(f.memory)))
        self.assertEqual(self.kept(f)['present'], False)

    def test_the_persons_message_and_the_final_reply_are_kept_once_it_is_on(self):
        f = self.seeded_many(count=2, body_chars=200); self.switched_on(f)
        self.keep(f, self.event('UserPromptSubmit', prompt='Please reconcile the harbour ledger'))
        self.keep(f, self.event('Stop', last_assistant_message='The ledger agrees now'))
        self.keep(f, self.event('Stop', last_assistant_message='The ledger agrees now'))       # the stop hook fired again
        found = chat.search(f.memory, ['ledger'], 5, project_id=f.identity['project_id'])
        self.assertEqual(sorted((item['who'], item['app']) for item in found), [('ai', 'codex'), ('person', 'codex')])
        self.assertEqual(self.kept(f)['exchanges'], 2)

    def test_what_is_never_kept(self):
        f = self.seeded_many(count=2, body_chars=200); self.switched_on(f)
        cases = (
            ('the app\'s own notice', self.event('UserPromptSubmit', prompt='<task-notification>x</task-notification>'), 'claude-code',
             (True, {'message': None, 'host_notice': 'task_notification'})),
            ('a helper agent', self.event('UserPromptSubmit', prompt='Search the docs for pelicans', agent_id='helper-1'), 'codex', (True, None)),
            ('a helper agent\'s reply', self.event('Stop', last_assistant_message='Found three pages', agent_id='helper-1'), 'codex', (True, None)),
            ('tool output', self.event('PostToolUse', tool_response={'text': 'file contents'}, prompt='x', last_assistant_message='y'),
             'codex', (True, None)),
            ('an app whose events carry no text', self.event('UserPromptSubmit', prompt='hello pelicans'), 'openclaw', (True, None)),
            ('a stop without a reply', self.event('Stop'), 'codex', (True, None)),
            ('a hook that was not handled', self.event('UserPromptSubmit', prompt='hello pelicans'), 'codex', (False, None)),
            ('an event without a chat', {'hook_event_name': 'UserPromptSubmit', 'prompt': 'hello pelicans'}, 'codex', (True, None)))
        for label, event, host, handled in cases:
            with self.subTest(case=label):
                self.keep(f, event, host, handled)
                self.assertEqual(self.kept(f)['exchanges'], 0)

    def test_a_failure_to_keep_never_reaches_the_hook(self):
        f = self.seeded_many(count=2, body_chars=200); self.switched_on(f)
        with mock.patch.object(hook_adapter.importlib.util, 'spec_from_file_location', side_effect=OSError('unreadable')):
            self.keep(f, self.event('UserPromptSubmit', prompt='hello pelicans'))
        (f.memory / 'runtime' / chat.NAME).write_bytes(b'not a database at all, forty bytes of text....')
        self.keep(f, self.event('UserPromptSubmit', prompt='hello pelicans'))        # no exception


class SearchTierTests(SearchBudgetTests):
    """The chat copy in a search reply (the last tier, in the room that is left) and in the per-message look-up."""
    for _name in [n for n in dir(SearchBudgetTests) if n.startswith('test')]:
        locals()[_name] = None

    def with_copy(self, switched_on=True):
        f = self.seeded_many(count=2, body_chars=200)
        if switched_on:
            as_the_person(self, f, chat_copy_enabled=True, chat_copy_asked=True)
        project = f.identity['project_id']
        for number, (who, text) in enumerate((
                ('person', 'Paint the lighthouse door teal, not the grey the supplier suggested'),
                ('ai', 'Understood: teal for the lighthouse door. I turned down grey because it clashes with the railings.'),
                ('person', 'Thanks. Next topic: the ferry timetable'))):
            chat.add(f.memory, project_id=project, chat_key=CHAT, who=who, text=text, redact=memory_db.redact_text,
                     at_ms=1790000000000 + number * 60000)
        return f

    def test_a_search_shows_what_was_said_as_the_last_tier(self):
        f = self.with_copy()
        result = self.search(f, query='lighthouse door colour teal grey')
        self.assertTrue(result['ok'], result.get('error'))
        tier = result['data']['chat_history']
        self.assertEqual(tier['authority'], 'history')
        self.assertIn('not rules', tier['about'])
        self.assertEqual(tier['reach'], {'exchanges': 3, 'chats': 1, 'from': '21 Sep 2026'})
        self.assertEqual([(item['who'], item['said'], item['app']) for item in tier['items']],
                         [('person', '21 Sep 2026', 'codex'), ('ai', '21 Sep 2026', 'codex')])
        self.assertTrue(all(set(item) == {'text', 'truncated', 'said', 'who', 'app', 'exchange'} for item in tier['items']))
        self.assertIn('Paint the lighthouse door teal', tier['items'][0]['text'])
        self.assertLessEqual(self.size(result), result['data']['search_budget']['max_bytes'])

    def test_a_project_with_a_copy_is_told_when_nothing_was_said_about_it(self):
        f = self.with_copy()
        tier = self.search(f, query='submarine cable invoice')['data']['chat_history']
        self.assertEqual((tier['items'], tier['note'], tier['reach']['exchanges']), ([], 'Nothing in the kept chats holds these words.', 3))

    def test_no_tier_when_it_is_switched_off_or_there_is_no_copy(self):
        f = self.with_copy(switched_on=False)
        data = self.search(f, query='lighthouse door colour teal grey')['data']
        self.assertNotIn('chat_history', data, 'switched off: the copy that is there is not read')
        whole = self.search(f, query='lighthouse door', chat_exchange=1)['data']
        self.assertEqual(whole['chat_exchange'], {'state': 'switched_off'})
        g = self.seeded_many(count=2, body_chars=200)
        as_the_person(self, g, chat_copy_enabled=True, chat_copy_asked=True)
        self.assertNotIn('chat_history', self.search(g, query='lighthouse door colour teal grey')['data'])

    def test_a_small_budget_trims_the_chat_tier_first_and_never_the_rules(self):
        f = self.with_copy()
        result = self.search(f, query='lighthouse door colour teal grey', budget={'max_bytes': 4096})
        self.assertTrue(result['ok'], result.get('error'))
        data = result['data']
        self.assertEqual({item['id'] for item in data['required']}, {'POLICY-A', 'POLICY-B'})
        shown = (data.get('chat_history') or {}).get('items') or []
        self.assertLess(len(shown), 2)

    def test_one_exchange_can_be_read_in_full_with_its_neighbours(self):
        f = self.with_copy()
        first = self.search(f, query='lighthouse door colour teal grey')['data']['chat_history']['items'][1]
        whole = self.search(f, query='lighthouse door', chat_exchange=first['exchange'])['data']['chat_exchange']
        self.assertEqual((whole['state'], whole['authority'], whole['exchange']), ('found', 'history', first['exchange']))
        self.assertEqual([item['who'] for item in whole['items']], ['person', 'ai', 'person'])
        self.assertIn('clashes with the railings', whole['items'][1]['text'])
        missing = self.search(f, query='lighthouse door', chat_exchange=9999)['data']['chat_exchange']
        self.assertEqual(missing, {'state': 'not_found', 'exchange': 9999})
        refused = self.search(f, query='lighthouse door', chat_exchange='1')
        self.assertFalse(refused['ok'])

    def test_a_copy_of_another_project_never_reaches_a_reply(self):
        f = self.with_copy()
        import sqlite3
        with sqlite3.connect(chat.path(f.memory)) as raw:          # the test's own made-up copy
            raw.execute("UPDATE meta SET value='someone-else' WHERE key='project_id'")
        result = self.search(f, query='lighthouse door colour teal grey')
        self.assertTrue(result['ok'], result.get('error'))
        self.assertNotIn('items', {k: v for k, v in (result['data'].get('chat_history') or {}).items() if v})
        self.assertNotIn('lighthouse door teal', str(result['data'].get('chat_history')))

    def test_the_per_message_look_up_shows_it_only_when_the_project_keeps_a_copy(self):
        import memory_v80_recall as recall
        f = self.with_copy()
        message = 'Which colour did we choose for the lighthouse door, and why not grey?'
        without = recall.for_message(f.memory, message)
        self.assertEqual([item for item in without['shown'] if item['kind'] == 'chat'], [])
        out = recall.for_message(f.memory, message, chat_copy=True)
        said = [item for item in out['shown'] if item['kind'] == 'chat']
        self.assertEqual({item['who'] for item in said}, {'person', 'ai'})
        self.assertIn('- said in a chat on 21 Sep 2026 (you, exchange ', out['text'])
        self.assertIn('(the AI, exchange ', out['text'])
        self.assertLessEqual(len(out['text'].encode()), recall.MAX_BYTES)


if __name__ == '__main__':
    unittest.main()
