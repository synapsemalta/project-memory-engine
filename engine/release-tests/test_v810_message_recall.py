# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.1.0: fewer and better matches with every message (memory_v80_recall, memory_v80_chat_copy, the checkpoint index).

A text is judged by its best passage and that passage is shown; the everyday words of any request make no match; a
question about a fact may be asked in plain words; a checkpoint saved a moment ago counts; what a chat said before its
room was cleared up comes back to it; the app's own blocks around a message are not the person's words; a large
project's search by meaning picks its candidates by the vectors' signs. Earlier chats can be added to the copy with
their own dates. Disposable stores and made-up texts only.
"""
import contextlib
import hashlib
import math
import os
import random
import re
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_v620_m1 import SCRIPTS
import test_v720_checkpoint_search as history_cases
from test_v667_fixes import authorized
from test_v800_chat_copy import as_the_person

sys.path.insert(0, str(SCRIPTS))
import memory_db  # noqa: E402
import memory_v61_hook as hook_adapter  # noqa: E402
import memory_v62_search as search  # noqa: E402
import memory_v72_checkpoint_index as index  # noqa: E402
import memory_v80_chat_copy as chat  # noqa: E402
import memory_v80_recall as recall  # noqa: E402

REMINDER = '<system-reminder>\nThe file ledger.py was changed.\n</system-reminder>'


class TheirOwnWords(unittest.TestCase):
    """What the person wrote, without the blocks a chat app puts around it."""

    def test_the_apps_blocks_go_from_the_front_and_the_end_only(self):
        for given, wanted in (
                ('Paint the door teal', 'Paint the door teal'),
                (REMINDER + '\n\nPaint the door teal', 'Paint the door teal'),
                (REMINDER + REMINDER + '\nPaint it\n' + REMINDER, 'Paint it'),
                ('<ide_opened_file>/work/ledger.py</ide_opened_file> rename it', 'rename it'),
                ('<ci-monitor-event kind="failed">job 4</ci-monitor-event>', ''),
                (REMINDER, ''), ('', ''), (None, ''),
                ('Why does <system-reminder>x</system-reminder> show up here?', 'Why does <system-reminder>x</system-reminder> show up here?'),
                ('<system-reminder> never closed', '<system-reminder> never closed'),
                ('<command-name>/loop</command-name>\n<command-message>loop</command-message>\n<command-args>check the build</command-args>', '/loop check the build'),
                ('<command-name>/model</command-name>\n<command-message>model</command-message>\n<command-args></command-args>', ''),
                ('# Files mentioned by the user:\n\n## a.png: /work/a.png\n\n## My request for Codex:\nMake it blue\n', 'Make it blue'),
                ('<in-app-browser-context source="x">\n# In app browser:\n- a\n</in-app-browser-context>\n\n## My request for Codex:\nMake it blue', 'Make it blue'),
                ('# Files pasted by the user:\n\n## "a list"\n\n## My request:\nSort it\nby name', 'Sort it\nby name'),
                ('# My own notes\nPaint it', '# My own notes\nPaint it'),
                ('<table><tr><td>1</td></tr></table>', '<table><tr><td>1</td></tr></table>')):
            with self.subTest(given=given):
                self.assertEqual(chat.persons_words(given), wanted)


class WhatIsAsked(unittest.TestCase):
    def asked(self, message):
        return recall._Asked(message, index)

    def test_one_word_of_each_family_and_the_short_names(self):
        asked = self.asked('Which meeting moved, and to which day did the meetings move in my CV for D1?')
        self.assertEqual(asked.words.count('moved') + asked.words.count('move'), 1)
        self.assertEqual(asked.words.count('meeting') + asked.words.count('meetings'), 1)
        self.assertIn('cv', asked.words); self.assertIn('d1', asked.words)
        self.assertNotIn('ok', self.asked('OK SHIP IT NOW PLEASE').telling)

    def test_requests_of_everyday_words_ask_nothing(self):
        for message in ('yes go on', 'make the heading a bit bigger', 'run the tests again please', 'show me the diff',
                        'fix the failing test', 'summarise your last answer in one line', 'undo that last edit'):
            with self.subTest(message=message):
                self.assertFalse(self.asked(message).worth_a_look() and self.asked(message).fact)
                self.assertLess(len(self.asked(message).telling), 2)

    def test_a_question_about_a_fact_is_known_by_its_form(self):
        for message, fact in (('What is the test code word?', True), ('how many pages did it have', True), ('When did we move it', True),
                              ('Do you remember the colour?', True), ('How do I sort a list', False), ('Rename the lighthouse door', False),
                              ('is there a faster way to do this', False)):
            with self.subTest(message=message):
                self.assertEqual(self.asked(message).fact, fact)


class InAnyLanguage(unittest.TestCase):
    """Until 8.0.5 a word was cut at every letter that is not plain English, so it was never found."""

    def test_words_in_any_alphabet(self):
        for text, words in (('Das Café an der Überfahrt', ['das', 'cafe', 'der', 'uberfahrt']), ('Ключ от сарая', ['ключ', 'сарая']),
                            ('Il-ħobż jinxtara minn Ħal Għaxaq', ['ħobz', 'jinxtara', 'minn', 'ħal', 'għaxaq']),
                            ('Cafe\u0301 au lait', ['cafe', 'lait']), ('Où est la clé ?', ['est', 'cle'])):
            with self.subTest(text=text):
                self.assertEqual(index.terms(text), words)
                self.assertEqual(search._terms(text), words)

    def test_plain_english_is_cut_as_before(self):
        for text in ('Which meeting moved, and to which day? It\'s in my CV-2 for D1_x (50%).', 'don’t — “quote” … done', ''):
            self.assertEqual(index.words_in(text), re.findall(r'[0-9a-z_]+', text.lower()))

    def test_the_notes_of_a_task_are_scored_by_them(self):
        self.assertEqual(search._score(search._terms('Was kostet die Überfahrt?'), 'Die Überfahrt kostet 12 Euro'), 3)
        self.assertEqual(search._score(search._terms('uberfahrt'), 'Die Überfahrt kostet 12 Euro'), 1)

    def test_kept_chats_are_found_by_them(self):
        with tempfile.TemporaryDirectory() as folder:
            memory = Path(os.path.realpath(folder)) / 'project_memory'
            (memory / 'runtime').mkdir(parents=True)
            around = 'Remarks about the ferry timetable. ' * 20
            for n, text in enumerate((around + 'Die Überfahrt kostet 12 Euro. ' + around, REMINDER + '\n\nКлюч от сарая под горшком')):
                chat.add(memory, project_id='p', chat_key='codex:' + str(n), who='person', text=text, redact=memory_db.redact_text)
            for asked, found in ((['überfahrt'], 'codex:0'), (['uberfahrt', 'euro'], 'codex:0'), (['ключ', 'сарая'], 'codex:1')):
                with self.subTest(asked=asked):
                    self.assertEqual(len(chat.search(memory, asked, 5, project_id='p')), 1)
                    shelf = chat.shelf(memory, project_id='p', words=asked)
                    self.assertEqual([item['chat_key'] for item in shelf['chats']], [found])
                    self.assertIn('Überfahrt' if found == 'codex:0' else 'Ключ', shelf['chats'][0]['line'])


class LookUp(history_cases.Base):
    for _name in [n for n in dir(history_cases.Base) if n.startswith('test')]:
        locals()[_name] = None

    FILLER = [{'evidence': ['Remark %d about the ferry timetable and the crossing' % n, 'The parser suite passed in run %d' % n],
               'last_completed': 'Checked the ferry prices, sheet %d' % n} for n in range(30)]

    def with_notes(self, *payloads):
        f = self.store()
        ids = self.add(f, self.FILLER + list(payloads))
        self.drain(f)
        return f, ids[len(self.FILLER):]

    def lines(self, f, message, **kw):
        out = recall.for_message(f.memory, message, seconds=5, **kw)
        return [line for line in (out['text'] or '').split('\n') if line.startswith('- ')], out

    def test_a_fact_asked_for_in_plain_words_is_found_and_a_request_with_the_same_words_is_not(self):
        f, (code, moved) = self.with_notes({'evidence': ['The test code word is COPPER WREN 12']},
                                           {'evidence': ['The review meeting moved to Thursday']})
        lines, _ = self.lines(f, 'What is the test code word?')
        self.assertTrue(any(code in line and 'COPPER WREN 12' in line for line in lines), lines)
        lines, _ = self.lines(f, 'I told you a meeting got moved. Which meeting was it and which day did it move to?')
        self.assertTrue(any(moved in line and 'Thursday' in line for line in lines), lines)
        for message in ('test the code of that word again', 'move the day of the next step'):
            lines, out = self.lines(f, message)
            self.assertEqual(lines, [], out['text'])

    def test_the_best_passage_is_shown_and_not_the_beginning(self):
        long = ('Opening remarks about the ferry timetable. ' * 12 + 'The lighthouse door is painted teal. The hinges are brass. '
                + 'Closing remarks about the crossing. ' * 12)
        f, (found,) = self.with_notes({'evidence': [long]})
        lines, _ = self.lines(f, 'Which colour is the lighthouse door painted?')
        line = next(line for line in lines if found in line)
        self.assertIn('The lighthouse door is painted teal. The hinges are brass.', line)
        self.assertIn('… ', line)
        self.assertLessEqual(len(line), recall.HISTORY_SNIPPET_CHARS + 120)

    def test_words_far_apart_in_a_long_text_make_no_match(self):
        far = 'The harbour wall was repaired. ' + 'Remarks on the ferry timetable. ' * 40 + 'Someone baked a cake.'
        f, (near, away) = self.with_notes({'evidence': ['The harbour cafe sells rhubarb cake']}, {'notes': [far]})
        lines, _ = self.lines(f, 'order the rhubarb cake for the harbour cafe')
        self.assertTrue(any(near in line for line in lines), lines)
        self.assertFalse(any(away in line for line in lines), lines)

    def test_a_message_in_another_language_finds_what_was_saved_in_it(self):
        f, (crossing, key, field) = self.with_notes({'evidence': ['Die Überfahrt zur Insel kostet für Schüler zwölf Euro']},
                                                    {'evidence': ['Ключ от сарая лежит под синим горшком']},
                                                    {'evidence': ['L-għalqa ta’ Ħal Għaxaq tinħadem minn Ġużeppi']})
        for message, found in (('Was kostet die Überfahrt für Schüler?', crossing), ('Где лежит ключ от сарая?', key),
                               ('Min jaħdem l-għalqa ta’ Ħal Għaxaq?', field)):
            with self.subTest(message=message):
                lines, out = self.lines(f, message)
                self.assertTrue(any(found in line for line in lines), out['text'])

    def test_a_question_is_told_which_of_its_words_nothing_holds(self):
        f, _ = self.with_notes({'evidence': ['The workshop price for the lighthouse group is 400']})
        _, out = self.lines(f, 'What workshop price did we agree for the lighthouse group with Zanzibar?')
        self.assertIn('Words of the message that none of these hold: agree, zanzibar.', out['text'])
        self.assertTrue(out['text'].endswith(recall.FOOTER))
        _, out = self.lines(f, 'Send the workshop price to the lighthouse group in Zanzibar')
        self.assertIsNotNone(out['text']); self.assertNotIn('none of these hold', out['text'])
        self.assertTrue(all('holds' not in what for what in out['shown']))

    def test_a_checkpoint_the_index_has_not_read_yet_counts_too(self):
        f, _ = self.with_notes()
        fresh, = self.add(f, [{'evidence': ['The lighthouse door is painted teal']}], start_ms=int(time.time() * 1000) + 5000)
        lines, out = self.lines(f, 'Which colour is the lighthouse door?')
        self.assertTrue(any(fresh in line and 'teal' in line for line in lines), out)
        # not to the chat that saved it a moment ago: that chat still holds it
        own = f.identity['host_session_key']
        lines, _ = self.lines(f, 'Which colour is the lighthouse door?', asking_chat=own)
        self.assertEqual(lines, [])
        # but again once its room was cleared up after that
        with mock.patch.object(recall, '_cleared_at', return_value=int(time.time() * 1000) + 60000):
            lines, _ = self.lines(f, 'Which colour is the lighthouse door?', asking_chat=own)
        self.assertTrue(any(fresh in line for line in lines), lines)

    def test_when_a_chats_room_was_last_cleared_up(self):
        f, _ = self.with_notes()
        own = f.identity['host_session_key']
        self.assertIsNone(recall._cleared_at(f.memory, None))
        self.assertIsNone(recall._cleared_at(f.memory, own))
        with contextlib.closing(sqlite3.connect(':memory:')) as made:
            made.execute('CREATE TABLE pm65_watch (watch_key TEXT, host_session_key TEXT)')
            made.execute('CREATE TABLE pm65_compaction_episodes (watch_key TEXT, created_ms INTEGER)')
            made.executemany('INSERT INTO pm65_watch VALUES (?,?)', [('a', own), ('b', 'codex:other')])
            made.executemany('INSERT INTO pm65_compaction_episodes VALUES (?,?)', [('a', 100), ('a', 300), ('b', 900)])

            class Kept:                       # the look-up closes what it opened
                def execute(self, *a): return made.execute(*a)
                def close(self): pass
            with mock.patch.object(recall, '_read_only', return_value=Kept()):
                self.assertEqual(recall._cleared_at(f.memory, own), 300)
                self.assertEqual(recall._cleared_at(f.memory, 'codex:other'), 900)

    def test_a_chat_gets_back_what_it_said_before_its_room_was_cleared_up(self):
        f, _ = self.with_notes()
        project, own = f.identity['project_id'], 'codex:the-asking-chat'
        for number in range(12):
            chat.add(f.memory, project_id=project, chat_key='codex:earlier', who='person', redact=memory_db.redact_text,
                     text='The ferry timetable changes, remark %d about the crossing' % number, at_ms=1780000000000 + number * 1000)
        for at, text in ((1790000000000, 'Paint the lighthouse door teal, not grey'), (1790000900000, 'The lighthouse door also gets a teal frame')):
            chat.add(f.memory, project_id=project, chat_key=own, who='person', text=text, redact=memory_db.redact_text, at_ms=at)
        question = 'Which colour did we choose for the lighthouse door?'
        lines, _ = self.lines(f, question, chat_copy=True, asking_chat=own)
        self.assertEqual(lines, [], 'it still holds both')
        with mock.patch.object(recall, '_cleared_at', return_value=1790000500000):
            lines, _ = self.lines(f, question, chat_copy=True, asking_chat=own)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn('teal, not grey', lines[0])

    def test_only_the_persons_words_of_a_kept_message_match_or_are_shown(self):
        f, _ = self.with_notes()
        project = f.identity['project_id']
        for number in range(12):
            chat.add(f.memory, project_id=project, chat_key='codex:earlier', who='person', redact=memory_db.redact_text,
                     text='The ferry timetable changes, remark %d about the crossing' % number, at_ms=1780000000000 + number * 1000)
        # kept by an earlier version, with the app's block still around the words
        chat.add(f.memory, project_id=project, chat_key='claude-code:one', who='person', redact=memory_db.redact_text, at_ms=1790000000000,
                 text='<system-reminder>The marmalade invoice is open in the editor</system-reminder>\nPaint the lighthouse door teal')
        lines, _ = self.lines(f, 'Which colour is the lighthouse door?', chat_copy=True)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn('Paint the lighthouse door teal', lines[0]); self.assertNotIn('marmalade', lines[0])
        lines, _ = self.lines(f, 'Where is the marmalade invoice?', chat_copy=True)
        self.assertEqual(lines, [])
        found = chat.search(f.memory, ['marmalade', 'invoice'], 5, project_id=project)
        self.assertEqual(found, [], 'the block is not something that was said')
        self.assertEqual([item['text'] for item in chat.search(f.memory, ['lighthouse'], 5, project_id=project)], ['Paint the lighthouse door teal'])


class TheHook(unittest.TestCase):
    """The hook keeps and looks up what the person wrote, not what the app put around it."""

    def test_an_apps_block_is_neither_kept_nor_looked_up(self):
        kept, looked = [], []

        class Copy:
            persons_words = staticmethod(chat.persons_words)
            @staticmethod
            def add(memory, **kw): kept.append(kw['text']); return {'state': 'kept'}
        source = (SCRIPTS / 'memory_v61_hook.py').read_text(encoding='utf-8')
        self.assertIn("persons_words(text)", source); self.assertIn("persons_words(prompt)", source)
        self.assertEqual(chat.persons_words(REMINDER + 'Paint it'), 'Paint it')
        self.assertTrue(callable(hook_adapter._keep_chat)); self.assertEqual((kept, looked), ([], []))


def signed_model(texts, identity, timeout):
    """A stand-in search model with numbers of both signs: every word gives 256 fixed ones, a text the sum of them."""
    out = []
    for text in texts:
        vector = [0.0] * 256
        for word in re.findall(r'[a-z]{3,}', text.split('Query:', 1)[-1].lower()):
            bits = int(hashlib.sha256(word.encode()).hexdigest(), 16)
            for place in range(256):
                vector[place] += 1.0 if bits >> place & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in vector)) or 1.0
        out.append([x / norm for x in vector])
    return out


class BySigns(history_cases.Base):
    """A large project's search by meaning: the candidates by their signs, then compared in full."""
    for _name in [n for n in dir(history_cases.Base) if n.startswith('test')]:
        locals()[_name] = None

    def vectors(self, f):
        return self.index_rows(f, 'SELECT text_id, vector FROM vectors ORDER BY text_id')

    def ready(self, count=40):
        f = self.store(meaning=True)
        words = ['lantern', 'harbour', 'ledger', 'juniper', 'cobalt', 'rhubarb', 'walnut', 'pebble', 'copper', 'meadow']
        rng = random.Random(3)
        ids = self.add(f, [{'evidence': [' '.join(rng.sample(words, 4)) + ' note %d' % n]} for n in range(count)])
        for _ in range(4):
            _, status = self.drain(f, provider=signed_model)
            if status['checkpoint_search']['meaning'] == 'ready':
                break
        self.assertEqual(status['checkpoint_search']['meaning'], 'ready', status)
        return f, ids

    def test_one_bit_a_number(self):
        self.assertEqual(index.signs(bytes([128, 255, 127, 0, 200, 1, 2, 3])), bytes([0b11001000]))
        self.assertEqual(len(index.signs(bytes(1024))), 128)
        self.assertEqual([index._ones(n) for n in (0, 1, 255, 2 ** 80)], [0, 1, 8, 1])

    def test_every_vector_has_its_signs_and_they_go_with_it(self):
        f, ids = self.ready()
        vectors = self.vectors(f)
        signs = dict(self.index_rows(f, 'SELECT text_id, sign FROM signs'))
        self.assertEqual(signs, {text_id: index.signs(vector) for text_id, vector in vectors})
        with authorized(f.memory / 'runtime/continuity.sqlite') as conn:
            conn.execute('DELETE FROM checkpoints WHERE checkpoint_id=?', (ids[0],)); conn.commit()
        self.drain(f, provider=signed_model)
        left = {row[0] for row in self.index_rows(f, 'SELECT text_id FROM vectors')}
        self.assertEqual({row[0] for row in self.index_rows(f, 'SELECT text_id FROM signs')}, left)
        self.assertLess(len(left), len(vectors))

    def test_an_index_from_before_gets_its_signs_without_asking_the_model(self):
        f, _ = self.ready()
        with contextlib.closing(sqlite3.connect(str(index.path(f.memory)))) as conn:
            conn.execute('DROP TABLE signs'); conn.commit()
        reader = index.Index.open_read(f.memory)
        try:
            self.assertIsNone(reader.signed(None), 'an older file is read as it is')
        finally:
            reader.close()

        def refused(texts, identity, timeout):
            raise AssertionError('asked the model again')
        self.add(f, [{'evidence': ['One more note without a word of its own']}])
        self.drain(f)
        rows = self.index_rows(f, 'SELECT COUNT(*) FROM signs')[0][0]
        self.assertGreaterEqual(rows, len(self.vectors(f)) - 3)
        self.assertGreater(rows, 0)

    def test_the_likely_ones_first_gives_the_same_best_matches(self):
        f, _ = self.ready(60)
        core = f.module.Core(f.core.L, str(f.db)); core.provider = signed_model
        core.embedding_config = core.L.embed_config(str(core.directory))
        identity = core._provider_identity()
        reader = index.Index.open_read(f.memory)
        try:
            key = index.model_key(identity)
            for text in ('lantern harbour ledger', 'copper meadow', 'walnut pebble juniper cobalt'):
                query = index.Query(signed_model([text], identity, 5)[0])
                every, scanned, total = index.closest(reader, query, key, 0.3, time.monotonic() + 30)
                self.assertEqual(scanned, total)
                with mock.patch.object(index, 'SIGN_ABOVE', 5), mock.patch.object(index, 'SIGN_CANDIDATES', 30):
                    some, scanned, total_ = index.closest(reader, query, key, 0.3, time.monotonic() + 30)
                self.assertEqual((scanned, total_), (total, total))
                self.assertLessEqual(len(some), 30)
                self.assertEqual(some[:3], every[:3], text)
            # a model without negative numbers: its signs say nothing, so every vector is compared
            flat = index.Query([abs(x) for x in signed_model(['lantern'], identity, 5)[0]])
            with mock.patch.object(index, 'SIGN_ABOVE', 5), mock.patch.object(index, 'SIGN_CANDIDATES', 1):
                self.assertGreater(len(index.closest(reader, flat, key, -1.0, time.monotonic() + 30)[0]), 1)
        finally:
            reader.close()


class EarlierChats(unittest.TestCase):
    """Earlier messages added to the copy afterwards, with their own dates."""
    PROJECT, KEY = 'project-a', 'claude-code:one'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.memory = Path(os.path.realpath(temp.name)) / 'project_memory'
        (self.memory / 'runtime').mkdir(parents=True)

    def bring(self, items, key=None, **kw):
        return chat.bring_in(self.memory, project_id=self.PROJECT, chat_key=key or self.KEY, items=items, redact=memory_db.redact_text, **kw)

    def add(self, text, at_ms, who='person', key=None):
        return chat.add(self.memory, project_id=self.PROJECT, chat_key=key or self.KEY, who=who, text=text, redact=memory_db.redact_text, at_ms=at_ms)

    def test_they_are_read_in_the_order_they_were_said(self):
        self.add('The door is done', 1790000000000)
        self.assertEqual(self.bring([(1780000000000, 'person', 'Paint the door teal'), (1780000060000, 'ai', 'Painted the door teal'),
                                     (1780000120000, 'person', REMINDER)]), {'kept': 2, 'already': 0, 'left': 0})
        status = chat.status(self.memory, project_id=self.PROJECT)
        self.assertEqual((status['chats'], status['exchanges'], status['from_ms'], status['to_ms']), (1, 3, 1780000000000, 1790000000000))
        found = chat.search(self.memory, ['paint'], 5, project_id=self.PROJECT)
        around = chat.read(self.memory, found[0]['exchange'], project_id=self.PROJECT, around=2)
        self.assertEqual([item['text'] for item in around], ['Paint the door teal', 'Painted the door teal', 'The door is done'])
        shelf = chat.shelf(self.memory, project_id=self.PROJECT)
        self.assertEqual(shelf['chats'][0]['title'], 'Paint the door teal')
        page = chat.transcript(self.memory, project_id=self.PROJECT, chat_key=self.KEY, limit=2)
        self.assertEqual([item['text'] for item in page['items']], ['Painted the door teal', 'The door is done'])
        older = chat.transcript(self.memory, project_id=self.PROJECT, chat_key=self.KEY, limit=2, before=page['items'][0]['exchange'])
        self.assertEqual([item['text'] for item in older['items']], ['Paint the door teal'])

    def test_what_the_copy_already_holds_is_not_kept_twice(self):
        self.add('Paint the door teal', 1780000000000)
        items = [(1780000020000, 'person', 'Paint the door teal'), (1780000060000, 'ai', 'Painted'), (1781000000000, 'person', 'Paint the door teal')]
        self.assertEqual(self.bring(items), {'kept': 2, 'already': 1, 'left': 0})
        self.assertEqual(self.bring(items), {'kept': 0, 'already': 3, 'left': 0}, 'asked for twice: nothing new')

    def test_a_message_kept_before_with_the_apps_text_around_it_is_the_same_message(self):
        self.add(REMINDER + '\n\nPaint the door teal', 1780000000000)
        self.assertEqual(self.bring([(1780000020000, 'person', REMINDER + '\n\nPaint the door teal'), (1780000060000, 'ai', 'Painted')]), {'kept': 1, 'already': 1, 'left': 0})
        shelf = chat.shelf(self.memory, project_id=self.PROJECT)['chats'][0]
        self.assertEqual((shelf['title'], shelf['exchanges']), ('Paint the door teal', 2))

    def forget(self, **what):
        return chat.forget(self.memory, project_id=self.PROJECT, **what)

    def raw(self):
        return b''.join(p.read_bytes() for p in (self.memory / 'runtime').glob(chat.NAME + '*'))

    def test_a_chat_the_person_forgot_is_not_brought_back(self):
        items = [(1780000000000, 'person', 'Paint the door teal'), (1780000060000, 'ai', 'Painted the door')]
        self.bring(items)
        self.bring([(1780000100000, 'person', 'Where is the tide chart?')], key='claude-code:two')
        self.assertEqual(self.forget(chat_key=self.KEY), 2)
        self.assertEqual(self.bring(items), {'kept': 0, 'already': 0, 'left': 0, 'forgotten': 2})
        self.assertEqual(self.bring([(1770000000000, 'person', 'An older line of it')])['forgotten'], 1, 'said in it before it was forgotten')
        self.assertEqual(self.bring(items, key='claude-code:began-as-its-copy')['forgotten'], 2)
        self.assertEqual(self.bring([(1780000000000, 'person', 'Another remark')], key='claude-code:three')['kept'], 1)
        later = int(time.time() * 1000) + 60000
        self.assertEqual(self.bring(items + [(later, 'person', 'Paint the gate red')]), {'kept': 1, 'already': 0, 'left': 0, 'forgotten': 2})
        self.assertEqual(self.add('Said live, from then on', later + 1000)['state'], 'kept')

    def test_a_message_the_person_forgot_is_not_brought_back(self):
        items = [(1780000000000, 'person', 'Paint the door teal'), (1780000060000, 'ai', 'Painted'), (1780900000000, 'person', 'Paint the door teal')]
        self.bring(items)
        page = chat.transcript(self.memory, project_id=self.PROJECT, chat_key=self.KEY)
        self.assertEqual(self.forget(exchanges=[page['items'][0]['exchange']]), 1)
        self.assertEqual(self.bring(items), {'kept': 0, 'already': 2, 'left': 0, 'forgotten': 1}, 'only that one: the same words of another day stay')
        with contextlib.closing(sqlite3.connect(chat.path(self.memory))) as conn:
            marks = conn.execute('SELECT * FROM forgotten').fetchall()
        self.assertEqual([(who, at_ms, len(mark)) for who, mark, at_ms in marks], [('person', 1780000000000, 4)], 'a mark, and no words')

    def test_forgetting_everything_keeps_the_marks_of_what_was_forgotten_one_by_one(self):
        items = [(1780000000000, 'person', 'Paint the pelican teal'), (1780000060000, 'ai', 'Painted')]
        other = [(1780000100000, 'person', 'Where is the pelican chart?')]
        self.bring(items); self.bring(other, key='claude-code:two')
        self.forget(chat_key=self.KEY)
        self.assertIn(b'pelican', self.raw())
        self.assertEqual(self.forget(everything=True), 1)
        self.assertNotIn(b'pelican', self.raw())
        self.assertFalse(chat.status(self.memory, project_id=self.PROJECT)['present'])
        self.assertEqual(self.bring(items)['forgotten'], 2)
        self.assertEqual(self.bring(other, key='claude-code:two')['kept'], 1, 'the person asked for the earlier chats again')

    def test_a_message_kept_before_with_the_apps_text_around_it_stays_forgotten(self):
        said = 'Paint the door teal. ' + 'And the gate, and the fence. ' * 400
        self.add(REMINDER + '\n\n' + said, 1780000000000)
        self.assertEqual(self.forget(exchanges=[1]), 1)
        self.assertEqual(self.bring([(1780000020000, 'person', REMINDER + '\n\n' + said)]), {'kept': 0, 'already': 0, 'left': 0, 'forgotten': 1})

    def test_a_copy_from_before_there_were_marks(self):
        self.add('Paint the door teal', 1780000000000)
        with contextlib.closing(sqlite3.connect(chat.path(self.memory))) as conn:
            conn.execute('DROP TABLE forgotten'); conn.commit()
        self.assertEqual(chat.status(self.memory, project_id=self.PROJECT)['exchanges'], 1)
        self.assertEqual(len(chat.search(self.memory, ['door'], 5, project_id=self.PROJECT)), 1)
        self.assertEqual(self.forget(exchanges=[1]), 1)
        self.assertEqual(self.bring([(1780000000000, 'person', 'Paint the door teal')])['forgotten'], 1)

    def test_which_chats_saved_in_a_memory(self):
        self.assertEqual(chat.chats_that_saved_here(self.memory), set())
        for file, sql in (('memory.sqlite', 'CREATE TABLE pm_task_runs(host_session_key TEXT)'), ('runtime/continuity.sqlite', 'CREATE TABLE checkpoints(host_session_key TEXT)')):
            with contextlib.closing(sqlite3.connect(str(self.memory / file))) as conn:
                conn.execute(sql); table = 'pm_task_runs' if 'task_runs' in sql else 'checkpoints'
                conn.executemany('INSERT INTO ' + table + ' VALUES (?)', [('codex:' + table,), ('codex:both',), (None,), ('no-app',)]); conn.commit()
        self.assertEqual(chat.chats_that_saved_here(self.memory), {'codex:pm_task_runs', 'codex:checkpoints', 'codex:both'})

    def test_the_newest_message_of_the_asking_chat_is_the_newest_by_its_date(self):
        self.add('Which colour is the lighthouse door?', 1790000000000)
        self.bring([(1780000000000, 'person', 'The lighthouse door is teal')])
        texts = [item['text'] for item in chat.search(self.memory, ['lighthouse', 'door'], 5, project_id=self.PROJECT, asked_by=self.KEY)]
        self.assertEqual(texts, ['The lighthouse door is teal'])

    def test_secrets_are_blanked_and_nothing_goes_past_the_cap(self):
        secret = 'sk-' + 'A1b2C3d4E5f6G7h8I9j0K1l2'
        self.bring([(1780000000000, 'person', 'The staging key is ' + secret)])
        raw = b''.join(p.read_bytes() for p in (self.memory / 'runtime').glob(chat.NAME + '*'))
        self.assertNotIn(secret.encode(), raw)
        rng = random.Random(5)
        big = [(1780000100000 + n * 1000, 'ai', ''.join(rng.choice('abcdefghij klmnopqrst') for _ in range(7000))) for n in range(400)]
        out = self.bring(big, cap_mb=1)
        self.assertGreater(out['left'], 0); self.assertGreater(out['kept'], 0); self.assertEqual(out['kept'] + out['left'], 400)
        self.assertEqual(chat.status(self.memory, project_id=self.PROJECT)['from_ms'], 1780000000000, 'the older ones stayed')

    def test_another_projects_copy_is_never_written(self):
        self.add('hello', 1780000000000)
        with self.assertRaises(chat.Unavailable):
            chat.bring_in(self.memory, project_id='project-b', chat_key=self.KEY, items=[(1, 'person', 'x')], redact=memory_db.redact_text)


if __name__ == '__main__':
    unittest.main()
