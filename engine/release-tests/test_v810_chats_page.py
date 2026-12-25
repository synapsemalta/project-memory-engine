# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.1: the person's own page of kept chats: the list with its opening words, a search over all of them, one chat in full."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'))
import memory_db  # noqa: E402
import memory_v80_chat_copy as chat  # noqa: E402

A, B = 'claude-code:aaaaaaaa-1111-4222-8333-444444444444', 'codex:bbbbbbbb-1111-4222-8333-444444444444'


class ChatsPageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.memory = Path(os.path.realpath(temp.name)) / 'project_memory'
        (self.memory / 'runtime').mkdir(parents=True)
        for at, key, who, text in [(1000, A, 'person', '<system-reminder> a notice of the app </system-reminder>'), (2000, A, 'person', 'the menu page looks fine but people still ask for the pdf'),
                                   (3000, A, 'ai', 'The old link is in the footer. ' + 'Shall I take it away? ' * 20 + 'The awning photo is old too.'), (4000, B, 'person', 'write the december newsletter'),
                                   (5000, B, 'ai', 'Here is a draft of 58 words.')]:
            chat.add(self.memory, project_id='p', chat_key=key, who=who, text=text, redact=memory_db.redact_text, at_ms=at)

    def test_the_list_newest_first_with_the_persons_first_words(self):
        out = chat.shelf(self.memory, project_id='p')
        self.assertEqual((out['total'], [c['chat_key'] for c in out['chats']]), (2, [B, A]))
        self.assertEqual(out['chats'][0]['title'], 'write the december newsletter')
        self.assertEqual(out['chats'][0]['line'], 'Here is a draft of 58 words.')
        self.assertEqual(out['chats'][1]['title'], 'the menu page looks fine but people still ask for the pdf', 'not the app\'s own notice')
        self.assertEqual((out['chats'][1]['app'], out['chats'][1]['exchanges'], out['chats'][1]['to_ms']), ('claude-code', 3, 3000))
        self.assertLess(len(out['chats'][1]['line']), 200)

    def test_a_search_gives_the_chats_that_say_it_and_the_line(self):
        out = chat.shelf(self.memory, project_id='p', words=['awning', 'photo'])
        self.assertEqual([c['chat_key'] for c in out['chats']], [A])
        self.assertIn('awning photo', out['chats'][0]['line'])
        self.assertEqual((out['chats'][0]['exchange'], out['chats'][0]['times']), (3, 1))
        self.assertEqual(chat.shelf(self.memory, project_id='p', words=['newsletter', 'awning']), {'chats': [], 'total': 0})

    def test_one_chat_in_full_and_older_messages(self):
        out = chat.transcript(self.memory, project_id='p', chat_key=A)
        self.assertEqual([(i['who'], i['notice']) for i in out['items']], [('person', True), ('person', False), ('ai', False)])
        self.assertTrue(out['items'][2]['text'].endswith('The awning photo is old too.'), 'in full')
        self.assertFalse(out['more'])
        last = chat.transcript(self.memory, project_id='p', chat_key=A, limit=1)
        self.assertEqual(([i['exchange'] for i in last['items']], last['more'], last['exchanges']), ([3], True, 3))
        older = chat.transcript(self.memory, project_id='p', chat_key=A, limit=5, before=3)
        self.assertEqual([i['exchange'] for i in older['items']], [1, 2])

    def test_nothing_of_another_project_or_an_unknown_chat(self):
        for call in (lambda: chat.shelf(self.memory, project_id='other'), lambda: chat.transcript(self.memory, project_id='other', chat_key=A)):
            with self.assertRaises(chat.Unavailable):
                call()
        self.assertIsNone(chat.transcript(self.memory, project_id='p', chat_key='codex:nobody'))


if __name__ == '__main__':
    unittest.main()
