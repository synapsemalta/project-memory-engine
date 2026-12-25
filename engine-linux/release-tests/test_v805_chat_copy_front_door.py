# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.5: the project's own copy of its chats is written when a chat really runs.

8.0.0 to 8.0.4 never kept a chat. The hook reads a format 8 store through a core that accepts format 7 at most, so
what it holds about the store are the three values of the migration record (the format, the project and the store
epoch). The copy's place check asks for the folder the store records, did not find it among those three, took every
memory for a copy made elsewhere and returned without a word. The tests of 8.0.0 handed the copy step the store's
full values, so they never met what a real hook holds.

These tests go the way a chat goes: through the hook's own entry (handle), and through the front door
(continuity_hook.py) run as its own process, exactly as the chat app's hook runs it.

With a copy that is really written two echoes had to go as well, and are tested here: the per-message look-up
leaves out what the asking chat itself said (the chat still holds it, and the message being looked up was kept a
moment before), and a search leaves out the very message it is asked with.

Made-up folders, disposable stores and made-up texts only. The person's switch lives in Setup's settings file, which
the engine finds through the computer account, not through HOME: each test gets a throwaway account folder, checks
that the settings file it writes is inside it, and so never reaches the real one.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from test_v620_m1 import SCRIPTS
import test_v650_claude_collector as collector_cases
import test_v668_hook_outcomes as outcome_cases
import test_v662_search_budget as budget_cases
from test_v675_move import MOVE
from test_v800_chat_copy import as_the_person

sys.path.insert(0, str(SCRIPTS))
import memory_db  # noqa: E402
import memory_v61_hook as hook_adapter  # noqa: E402
import memory_v80_chat_copy as chat  # noqa: E402
import memory_v80_recall as recall  # noqa: E402

# Setup's settings file exists where Setup runs. Elsewhere the switch can never be on, so there is nothing to keep.
HAS_SETTINGS = sys.platform in ('darwin', 'win32', 'linux')
ASKED = 'Please reconcile the harbour ledger before Friday'
ANSWERED = 'Done: the ledger totals now agree with the manifest'
PAINT = 'Paint the lighthouse door teal, not the grey the supplier suggested'
WHICH = 'Which colour did we choose for the lighthouse door, and why not grey?'
SAID = 'said in a chat on '


class _Account:
    """The computer account's own entry, with another home folder."""

    def __init__(self, real, home):
        self._real, self.pw_dir = real, home

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __getitem__(self, index):
        return self.pw_dir if index == 5 else self._real[index]


# The same for a process of its own (the front door): Python reads this file when it starts, because its folder is
# on PYTHONPATH. On Windows the account's folder comes from LOCALAPPDATA and no such file is needed.
SITE = ('import os, pwd\n'
        '_real = pwd.getpwuid\n'
        'class _Account:\n'
        '    def __init__(self, real): self._real, self.pw_dir = real, os.environ["PM805_ACCOUNT"]\n'
        '    def __getattr__(self, name): return getattr(self._real, name)\n'
        '    def __getitem__(self, index): return self.pw_dir if index == 5 else self._real[index]\n'
        'pwd.getpwuid = lambda uid: _Account(_real(uid))\n')


def throwaway_account(test):
    """(folder, environment for a process of its own): a throwaway computer account folder for this test."""
    home = Path(os.path.realpath(tempfile.mkdtemp(prefix='pm805-account-')))
    test.addCleanup(shutil.rmtree, home, True)
    if os.name == 'nt':
        extra = {'LOCALAPPDATA': str(home / 'AppData' / 'Local')}
        patcher = mock.patch.dict(os.environ, extra)
    else:
        import pwd
        real = pwd.getpwuid
        patcher = mock.patch.object(pwd, 'getpwuid', lambda uid: _Account(real(uid), str(home)))
        (home / 'site').mkdir()
        (home / 'site' / 'sitecustomize.py').write_text(SITE)
        extra = {'PM805_ACCOUNT': str(home), 'PYTHONPATH': str(home / 'site')}
    patcher.start()
    test.addCleanup(patcher.stop)
    return home, extra


def switched_on(test, f, home, *roots):
    """The person's switch for these project folders, saved the way Setup saves it, in the throwaway account."""
    legacy = f.core.L
    legacy.read_config_block(str(f.memory), 'continuity')            # loads the settings layer
    module = legacy._PERSON_SETTINGS[0]
    module._CACHE.clear()
    file = module.settings_file()
    test.assertIsNotNone(file)
    test.assertIn(home, Path(file).parents, 'the settings file of the throwaway account, never the real one')
    Path(file).parent.mkdir(parents=True, exist_ok=True)
    for root in roots or (f.memory.parent,):
        module.save(str(root), {'continuity.chat_copy_enabled': True, 'continuity.chat_copy_asked': True}, None,
                    by='setup_update', path=file, read_block=legacy.read_config_file_block)
    module._CACHE.clear()
    test.addCleanup(module._CACHE.clear)


@unittest.skipUnless(HAS_SETTINGS, 'the switch lives in Setup\'s settings file, which exists only where Setup runs')
class ChatRunsTests(outcome_cases.HookOutcomeTests):
    for _name in [n for n in dir(outcome_cases.HookOutcomeTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None
    del _name

    def setUp(self):
        self.enterContext(collector_cases.patient_engine())    # room for a slower test machine, as the other hook tests
        super().setUp()
        patcher = mock.patch.dict(os.environ, {'MEMORY_DIRECT_IO': '1'})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.home, self.extra = throwaway_account(self)

    # ---- the hook's own entry, in this process
    def hook(self, f, event, root=None):
        root = Path(root or f.db.parent.parent)
        with mock.patch.dict(os.environ, {'MEMORY_DIRECT_IO': '1', 'PROJECT_MEMORY_TASK_RUN_ID': ''}):
            handled, out = f.hook.handle(str(root), str(root / 'project_memory' / 'memory.sqlite'),
                                         str(SCRIPTS / 'memory_db.py'), event, 'codex')
        self.assertTrue(handled, out)
        return out

    def says(self, f, text, chat_id='chat-a', number=1):
        return self.hook(f, self.event(f, chat_id, 'message-%d' % number, prompt=text))

    def replies(self, f, text, chat_id='chat-a', number=1):
        event = self.event(f, chat_id, 'message-%d' % number, hook_event_name='Stop', last_assistant_message=text)
        del event['prompt']
        return self.hook(f, event)

    def kept(self, f, root=None):
        memory = Path(root) / 'project_memory' if root else f.memory
        return chat.status(memory, project_id=f.identity['project_id'])

    def other_talk(self, f, lines=10, chat_key='codex:an-earlier-chat'):
        """Kept lines about other things, so that the words asked about are rare in the copy (in a copy of two or
        three lines every word is common and the look-up, rightly, adds nothing)."""
        for number in range(lines):
            chat.add(f.memory, project_id=f.identity['project_id'], chat_key=chat_key, who='person' if number % 2 == 0 else 'ai',
                     text='The ferry timetable changes on the first of March, remark %d about the crossing' % number,
                     redact=memory_db.redact_text, at_ms=1780000000000 + number * 1000)

    def lines(self, f, *words):
        found = chat.search(f.memory, list(words), 9, project_id=f.identity['project_id'])
        return sorted((item['who'], item['app'], item['text']) for item in found)

    def what_a_real_hook_holds(self, f):
        """The values handle() has for a format 8 store (the migration record's three), and a core as handle() has
        it once the event was handled."""
        root = f.db.parent.parent
        core = f.module.Core(f.core.L, str(f.db))
        core._supported_durable_schema = 8; core._supported_continuity_schema = 3; core._writer_protocol = 2
        record = json.loads((f.memory / 'runtime' / 'migration-v8.json').read_text())
        three = {'schema_version': '8', 'pm_project_id': record['project_id'], 'pm_store_epoch': record['store_epoch']}
        self.assertEqual(three['pm_project_id'], f.identity['project_id'])
        return root, core, three

    def test_a_message_and_the_final_reply_are_kept_when_a_chat_runs(self):
        f = self.fresh(); switched_on(self, f, self.home)
        out = self.says(f, ASKED)
        self.assertIn('CAPTURE REQUIRED', out['message'])
        self.assertTrue((f.memory / 'runtime' / chat.NAME).is_file(), 'the hook itself wrote the copy')
        self.assertEqual(self.kept(f)['exchanges'], 1)
        self.replies(f, ANSWERED)
        self.replies(f, ANSWERED)                                   # the stop hook fired again: kept once
        self.assertEqual((self.kept(f)['exchanges'], self.kept(f)['chats']), (2, 1))
        self.assertEqual(self.lines(f, 'ledger'), [('ai', 'codex', ANSWERED), ('person', 'codex', ASKED)])

    def test_the_values_a_real_hook_holds_are_enough(self):
        # The fault, at the step it was in: the three values and the hook's core, exactly what handle() passes on.
        f = self.fresh(); switched_on(self, f, self.home)
        root, core, three = self.what_a_real_hook_holds(f)
        self.assertNotIn('pm_store_path', three)
        event = self.event(f, 'chat-a', 'message-1', prompt=ASKED)
        hook_adapter._keep_chat((True, None), f.core.L, f.module, str(f.db), event, 'codex', three, core)
        self.assertEqual(self.kept(f)['exchanges'], 1)

    def test_nothing_is_kept_until_the_person_switched_it_on(self):
        f = self.fresh()
        self.says(f, ASKED)
        self.replies(f, ANSWERED)
        self.assertFalse(os.path.exists(chat.path(f.memory)))
        self.assertEqual(self.kept(f)['present'], False)

    def test_the_hook_answers_the_same_with_the_copy_on_and_off(self):
        answers = []
        for on in (False, True):
            f = self.fresh()
            if on:
                switched_on(self, f, self.home)
            out = self.says(f, ASKED)
            answers.append((sorted(out), out['message'].startswith('PROJECT MEMORY CAPTURE REQUIRED'),
                            out['operation_result']['ok'], out.get('recall_text')))
        self.assertEqual(answers[0], answers[1])
        self.assertEqual(answers[1][1:], (True, True, None))

    def test_a_copy_that_cannot_be_written_never_reaches_the_hook(self):
        f = self.fresh(); switched_on(self, f, self.home)
        (f.memory / 'runtime').mkdir(exist_ok=True)
        (f.memory / 'runtime' / chat.NAME).write_bytes(b'not a database at all, forty bytes of text....')
        out = self.says(f, ASKED)
        self.assertIn('CAPTURE REQUIRED', out['message'])
        self.assertTrue(out['operation_result']['ok'])

    def test_a_memory_that_does_not_save_here_keeps_no_chat(self):
        # The store's own values decide, read through the hook's core: a copy made elsewhere and a memory that was
        # moved out keep nothing, although the switch is on for their folders and the hook holds only three values.
        f = self.fresh()
        root, core, three = self.what_a_real_hook_holds(f)
        base = Path(tempfile.mkdtemp(prefix='pm805-place-')).resolve()
        self.addCleanup(shutil.rmtree, base, True)
        copy_root = base / 'Website Redesign'
        switched_on(self, f, self.home, root)
        event = self.event(f, 'chat-a', 'message-1', prompt=ASKED)

        def keep(at, text, holder):
            store = str(Path(at) / 'project_memory' / 'memory.sqlite')
            hook_adapter._keep_chat((True, None), f.core.L, f.module, store, dict(event, prompt=text), 'codex', three, holder)

        keep(root, ASKED, core)
        self.assertEqual(self.kept(f)['exchanges'], 1, 'here it saves, so it keeps')
        shutil.copytree(root, copy_root)
        switched_on(self, f, self.home, copy_root)
        copied = f.module.Core(f.core.L, str(copy_root / 'project_memory' / 'memory.sqlite'))
        copied._supported_durable_schema = 8; copied._supported_continuity_schema = 3; copied._writer_protocol = 2
        keep(copy_root, 'A copied folder said something about the ledger', copied)
        self.assertEqual(self.kept(f, copy_root)['exchanges'], 1, 'a copy made elsewhere: nothing added')
        (base / 'usb-stick').mkdir()
        MOVE.move_out(root, base / 'usb-stick' / 'Website Redesign')
        keep(root, 'After the move somebody mentioned the ledger', core)
        self.assertEqual(self.kept(f)['exchanges'], 1, 'moved out: read-only, and so is its chat copy')
        MOVE.cancel_move_out(root)
        keep(root, 'Back at home the ledger is mentioned again', core)
        self.assertEqual(self.kept(f)['exchanges'], 2, 'at home again: kept again')

    def test_when_the_store_cannot_be_read_the_small_files_decide(self):
        f = self.fresh()
        root, core, three = self.what_a_real_hook_holds(f)
        base = Path(tempfile.mkdtemp(prefix='pm805-files-')).resolve()
        self.addCleanup(shutil.rmtree, base, True)
        copy_root = base / 'Website Redesign'
        switched_on(self, f, self.home, root)
        event = self.event(f, 'chat-a', 'message-1', prompt=ASKED)
        with mock.patch.object(core, 'connection', side_effect=OSError('the store is busy')):
            before = core.deadline
            hook_adapter._keep_chat((True, None), f.core.L, f.module, str(f.db), event, 'codex', three, core)
            self.assertEqual(core.deadline, before, 'the core keeps its own time limit')
        self.assertEqual(self.kept(f)['exchanges'], 1, 'the files say it is at home: kept')
        hook_adapter._keep_chat((True, None), f.core.L, f.module, str(f.db), dict(event, prompt=ANSWERED), 'codex', three, None)
        self.assertEqual(self.kept(f)['exchanges'], 2, 'without a core the files decide as well')
        shutil.copytree(root, copy_root)
        switched_on(self, f, self.home, copy_root)
        store = str(copy_root / 'project_memory' / 'memory.sqlite')
        hook_adapter._keep_chat((True, None), f.core.L, f.module, store, dict(event, prompt=PAINT), 'codex', three, None)
        self.assertEqual(self.kept(f, copy_root)['exchanges'], 2, 'the files say it is a copy made elsewhere: nothing added')

    # ---- what was said comes back, and never as an echo
    def recall_of(self, out):
        return out.get('recall_text') or ''

    def test_a_message_never_comes_back_as_its_own_memory(self):
        f = self.fresh(); switched_on(self, f, self.home)
        out = self.says(f, PAINT)
        self.assertEqual(self.kept(f)['exchanges'], 1)
        self.assertNotIn(SAID, self.recall_of(out), 'the message just typed is not a memory of itself')
        self.replies(f, 'Understood: teal for the lighthouse door. I turned down grey because it clashes with the railings.')
        out = self.says(f, WHICH, number=2)
        self.assertNotIn(SAID, self.recall_of(out), 'what this same chat said is still in front of it')
        self.assertEqual(self.kept(f)['exchanges'], 3)

    def test_another_chat_gets_what_was_said(self):
        f = self.fresh(); switched_on(self, f, self.home)
        self.other_talk(f)
        self.says(f, PAINT)
        self.replies(f, 'Understood: teal for the lighthouse door. I turned down grey because it clashes with the railings.')
        out = self.says(f, WHICH, chat_id='chat-b')
        text = self.recall_of(out)
        self.assertIn('PROJECT MEMORY RECALL', text)
        self.assertIn('- ' + SAID, text)
        self.assertIn('(you, exchange ', text)
        self.assertIn('lighthouse door teal', text)
        self.assertNotIn(WHICH, text, 'and still not its own message')
        self.assertLessEqual(len(text.encode()), recall.MAX_BYTES)
        self.assertEqual(self.kept(f)['exchanges'], 13, 'and the asking message is kept as well, after its look-up')

    def test_a_message_is_looked_up_before_it_is_kept(self):
        # So that it is neither found nor counted in its own look-up: in a young copy one more line that holds the
        # asked words makes them look common, and what another chat said about them would fall under the bar.
        f = self.fresh(); switched_on(self, f, self.home)
        order = []
        look_up, keep = f.hook._with_recall, f.hook._keep_chat
        with mock.patch.object(f.hook, '_with_recall', side_effect=lambda *a, **k: (order.append('look-up'), look_up(*a, **k))[1]), \
                mock.patch.object(f.hook, '_keep_chat', side_effect=lambda *a, **k: (order.append('keep'), keep(*a, **k))[1]):
            self.says(f, PAINT)
        self.assertEqual(order, ['look-up', 'keep'])
        self.assertEqual(self.kept(f)['exchanges'], 1)

    def test_the_look_up_alone_leaves_out_only_the_asking_chat(self):
        f = self.fresh(); switched_on(self, f, self.home)
        project = f.identity['project_id']
        self.other_talk(f, lines=200)
        for number in range(15):                 # the asking chat said a lot about it: more than the look-up looks at
            chat.add(f.memory, project_id=project, chat_key='codex:chat-a', who='person' if number % 2 == 0 else 'ai',
                     text='The lighthouse door colour again, teal or grey, note %d' % number, redact=memory_db.redact_text,
                     at_ms=1790000000000 + number * 1000)
        chat.add(f.memory, project_id=project, chat_key='codex:chat-b', who='person', text=PAINT,
                 redact=memory_db.redact_text, at_ms=1789000000000)
        everyone = recall.for_message(f.memory, WHICH, chat_copy=True)
        self.assertTrue([item for item in everyone['shown'] if item['kind'] == 'chat'])
        mine_left_out = recall.for_message(f.memory, WHICH, chat_copy=True, asking_chat='codex:chat-a')
        said = [item for item in mine_left_out['shown'] if item['kind'] == 'chat']
        self.assertEqual(len(said), 1, 'the one line of the other chat is found behind fifteen of its own')
        self.assertIn('lighthouse door teal', mine_left_out['text'])
        self.assertNotIn('note ', mine_left_out['text'])
        nobody = recall.for_message(f.memory, WHICH, chat_copy=True, asking_chat='codex:a-chat-that-kept-nothing')
        self.assertEqual(len([item for item in nobody['shown'] if item['kind'] == 'chat']),
                         len([item for item in everyone['shown'] if item['kind'] == 'chat']))

    # ---- the front door as its own process
    def front_door(self, f, script, event, tag):
        outcome = f.memory / ('outcome-' + tag + '.json')
        clean = {k: v for k, v in os.environ.items() if not k.startswith('PROJECT_MEMORY_')}
        clean.update(MEMORY_DIRECT_IO='1', PROJECT_MEMORY_HOOK_OUTCOME_FILE=str(outcome), PROJECT_MEMORY_BACKGROUND='0',
                     **self.extra)
        done = subprocess.run([sys.executable, '-B', str(script), '--host', 'codex'], input=json.dumps(event).encode(),
                              cwd=event['cwd'], env=clean, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        output = json.loads(done.stdout) if done.stdout.strip() else None
        return output, (json.loads(outcome.read_text()) if outcome.is_file() else {})

    def test_the_front_door_keeps_a_chat_as_its_own_process(self):
        f = self.fresh(); switched_on(self, f, self.home)
        self.other_talk(f)
        script = self.install(f)
        output, outcome = self.front_door(f, script, self.event(f, 'chat-a', 'message-1', prompt=PAINT), 'one')
        self.assertEqual(outcome.get('code'), 'prompt_recorded', outcome)
        context = output['hookSpecificOutput']['additionalContext']
        self.assertIn('CAPTURE REQUIRED', context)
        self.assertNotIn(SAID, context)
        self.assertEqual(self.kept(f)['exchanges'], 11, 'kept by the front door, as the chat app runs it')
        stop = self.event(f, 'chat-a', 'message-1', hook_event_name='Stop',
                          last_assistant_message='Understood: teal for the lighthouse door, grey clashes with the railings.')
        del stop['prompt']
        self.front_door(f, script, stop, 'two')
        self.assertEqual(self.kept(f)['exchanges'], 12)
        self.assertEqual({who for who, _, _ in self.lines(f, 'lighthouse')}, {'person', 'ai'})
        output, _ = self.front_door(f, script, self.event(f, 'chat-b', 'message-2', prompt=WHICH), 'three')
        context = output['hookSpecificOutput']['additionalContext']
        self.assertIn('PROJECT MEMORY RECALL', context)
        self.assertIn('- ' + SAID, context)
        self.assertIn('lighthouse door teal', context)
        self.assertEqual(self.kept(f)['exchanges'], 13)

    def test_the_front_door_keeps_nothing_while_it_is_switched_off(self):
        f = self.fresh()
        script = self.install(f)
        _, outcome = self.front_door(f, script, self.event(f, 'chat-a', 'message-1', prompt=PAINT), 'one')
        self.assertEqual(outcome.get('code'), 'prompt_recorded', outcome)
        self.assertFalse(os.path.exists(chat.path(f.memory)))


class AskedWithTests(budget_cases.SearchBudgetTests):
    """A search does not hand back the very message it is asked with."""
    for _name in [n for n in dir(budget_cases.SearchBudgetTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None
    del _name

    ASKER = 'codex:the-asking-chat'
    OTHER = 'claude-code:another-chat'
    BRASS = 'Earlier in this chat: the lighthouse door gets brass hinges'

    def with_chats(self):
        f = self.seeded_many(count=2, body_chars=200)
        as_the_person(self, f, chat_copy_enabled=True, chat_copy_asked=True)
        said = ((self.OTHER, 'person', PAINT),
                (self.OTHER, 'ai', 'Understood: teal for the lighthouse door, grey clashes with the railings.'),
                (self.ASKER, 'person', self.BRASS),
                (self.ASKER, 'ai', 'Noted: brass hinges for the lighthouse door.'),
                (self.ASKER, 'person', WHICH))
        for number, (key, who, text) in enumerate(said):
            chat.add(f.memory, project_id=f.identity['project_id'], chat_key=key, who=who, text=text,
                     redact=memory_db.redact_text, at_ms=1790000000000 + number * 60000)
        return f

    def said(self, f, asker):
        f.identity2['host_session_key'] = asker
        result = self.search(f, query=WHICH)
        self.assertTrue(result['ok'], result.get('error'))
        return result['data']['chat_history']

    def test_the_message_a_search_is_asked_with_is_not_among_its_results(self):
        f = self.with_chats()
        tier = self.said(f, self.ASKER)
        texts = [item['text'] for item in tier['items']]
        self.assertNotIn(WHICH, texts)
        self.assertIn(PAINT, texts)
        self.assertIn(self.BRASS, texts, 'what the asking chat said before stays: a search is asked for it')
        self.assertEqual(tier['reach']['exchanges'], 5, 'the reach still counts every kept line')

    def test_asked_from_another_chat_the_same_line_is_a_result_like_any_other(self):
        f = self.with_chats()
        self.assertIn(WHICH, [item['text'] for item in self.said(f, self.OTHER)['items']])
        self.assertIn(WHICH, [item['text'] for item in self.said(f, 'cowork:a-chat-without-hooks')['items']])

    def test_the_copy_itself_leaves_out_only_the_newest_message_of_the_person(self):
        f = self.with_chats()
        project = f.identity['project_id']
        words = ['lighthouse', 'door']
        everything = chat.search(f.memory, words, 9, project_id=project)
        self.assertEqual(len(everything), 5)
        asked = chat.search(f.memory, words, 9, project_id=project, asked_by=self.ASKER)
        self.assertEqual([item['text'] for item in everything if item not in asked], [WHICH])
        chat.add(f.memory, project_id=project, chat_key=self.ASKER, who='ai', text='Teal, because grey clashes: the lighthouse door.',
                 redact=memory_db.redact_text, at_ms=1790000400000)
        asked = chat.search(f.memory, words, 9, project_id=project, asked_by=self.ASKER)
        self.assertEqual(len(asked), 5, 'the reply that followed is a result; the question before it still is not')
        self.assertNotIn(WHICH, [item['text'] for item in asked])


if __name__ == '__main__':
    unittest.main()
