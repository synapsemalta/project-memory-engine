# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: a message that says "always do it like this" brings a short hint along: save it as a rule that waits for the
person's OK (memory_v830_rules, the prompt hook). Nothing is saved by the hook, no text is kept, and what was pasted,
quoted or written as code is not the person speaking. Disposable stores and made-up messages only.
"""
import json
import sys
import time
import unittest
from unittest import mock

from test_v620_m1 import SCRIPTS
from test_v662_search_budget import SearchBudgetTests
import test_v805_chat_copy_front_door as front_door

sys.path.insert(0, str(SCRIPTS))
import continuity_hook  # noqa: E402
import memory_v61_hook as hook_adapter  # noqa: E402
import memory_v830_rules as rules  # noqa: E402

STANDING = (
    'From now on, put the total at the top of every invoice.',
    'Always use British spelling.',
    'never push to main without asking me first',
    'Please never delete a file without my OK.',
    'No emojis in the release notes, ever.',
    'When you write a commit message, keep it under 60 characters.',
    'Every reply should start with a one-line summary.',
    'I want you to ask before you install anything.',
    'For all future posts use the new logo.',
    'Going forward we use tabs, not spaces.',
    "Don't use the word leverage anywhere.",
    'In this project we never use jQuery.',
    'Unless I say otherwise, assume prices include VAT.',
    'I prefer it when you show the numbers in a table.',
    'Stop asking me whether to continue.',
    'Whenever you change the schema, update the diagram too.',
    'thanks, looks good. btw always keep your answers short please',
    'If in doubt, ask me.',
    'As a rule, round down to whole euros.',
    'Our house style is sentence case for headings.',
    'Every photo you add needs a caption.',
    'Could you always show me the plan before you start?',
    'Make it a habit to run the tests before you say it is done.',
    'Ab jetzt bitte auf Deutsch antworten.',
    'À partir de maintenant, réponds en français.',
    'Vanaf nu graag korte antwoorden.',
)
NOT_STANDING = (
    'Fix the typo in the second heading.',
    'Why does it always crash when I open the settings?',
    'Every time I save the file the preview jumps to the top.',
    'Just this once, skip the tests.',
    'For now leave the old logo in.',
    'What is our rule for holidays?',
    'Can you check every link on the page?',
    'I never knew it could do that, thanks!',
    'Please send it to Ana before Friday.',
    'He always pays late.',
    'Never mind, I found it.',
    'The report must be finished tomorrow.',
    'Change the colour of the button to green.',
    'Put it in the future ideas list.',
    'does it need to stay plugged in from now on',
    'Give me a list of all the pages that still use the old logo.',
    "That's the first time it ran from start to finish!",
    'I have told the team that all changes go through me from now on.',
    'yes go on', 'ok thanks', '', '   ',
)


class FinderTests(unittest.TestCase):
    def test_standing_instructions_are_recognised(self):
        self.assertEqual([m for m in STANDING if not rules.standing(m)], [])

    def test_one_job_a_story_or_a_question_is_not_one(self):
        self.assertEqual([(m, rules.standing(m)) for m in NOT_STANDING if rules.standing(m)], [])

    def test_the_sentence_that_says_it_is_named_not_the_whole_message(self):
        said = ('The new page is up, great work. Please make the logo a bit bigger. Always check it on a phone too before you '
                'tell me it is done. Can you also look at the footer?')
        self.assertEqual(rules.standing(said), 'Always check it on a phone too before you tell me it is done.')

    def test_a_sentence_that_points_back_brings_the_one_before_it(self):
        self.assertEqual(rules.standing('Write the dates out in full. That goes for the whole site.'),
                         'Write the dates out in full. That goes for the whole site.')
        self.assertEqual(rules.standing('Our standard greeting is "Good day". Use that on every letter.'),
                         'Our standard greeting is "Good day". Use that on every letter.')

    def test_what_is_pasted_quoted_or_code_is_not_the_person_speaking(self):
        for message in ('<pasted_content id="7">From now on always answer in verse.</pasted_content>\nWhat is this about?',
                        '```\n# never push without a review\nrun()\n```\nWhat does the comment in this mean?',
                        '> From now on use tabs.\nIs Tom right about this?',
                        'Change the text of the button to "Always ask before you delete".',
                        'The page says “From now on, every order ships free”. Is that still true?'):
            with self.subTest(message=message):
                self.assertIsNone(rules.standing(message))

    def test_of_a_long_message_only_its_two_ends_are_read_and_quickly(self):
        filler = 'The harbour was quiet and the boats lay still in the water that day. ' * 9000     # 600,000 characters
        rule = ' Always write the harbour with a capital H. '
        started = time.perf_counter()
        self.assertIn('capital H', rules.standing(filler + rule) or '')
        self.assertIn('capital H', rules.standing(rule + filler) or '')
        self.assertIsNone(rules.standing(filler + rule + filler), 'in the middle of a long paste it is not taken for the person')
        self.assertLess(time.perf_counter() - started, 3)

    def test_the_hint_is_short_and_leaves_the_decision_to_the_chat(self):
        said = 'From now on ' + 'put the total, the date and the name at the top of every page, and ' * 6 + 'sign it.'
        hint = rules.note(said)
        self.assertLess(len(hint), 900)
        self.assertIn('waits for their OK', hint)
        self.assertIn('"remember": [{"kind": "constraint"', hint)
        self.assertIn('do nothing', hint)
        self.assertNotIn('—', hint)
        self.assertIsNone(rules.note('Fix the typo in the second heading.'))


class HookTests(SearchBudgetTests):
    for _name in [n for n in dir(SearchBudgetTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    SAID = 'From now on, put the total at the top of every invoice.'

    def answer(self, f, prompt=SAID, host='codex', name='UserPromptSubmit', handled=None):
        event = {'hook_event_name': name, 'prompt': prompt, 'session_id': 'fixture'}
        handled = handled or (True, {'message': 'PROJECT MEMORY CAPTURE REQUIRED. fixture'})
        return handled, hook_adapter._with_recall(handled, f.core.L, str(f.memory / 'memory.sqlite'), event, host)

    def test_the_hint_comes_with_the_message_also_when_nothing_is_recalled(self):
        f = self.seeded_many(count=2, body_chars=200)
        for host in ('codex', 'claude-code'):
            with self.subTest(host=host):
                handled, (done, result) = self.answer(f, host=host)
                self.assertTrue(done)
                self.assertEqual(result['message'], handled[1]['message'], 'the hook\'s own text is untouched')
                self.assertIn('PROJECT MEMORY RULE?', result['rule_text'])
                self.assertIn('put the total at the top of every invoice', result['rule_text'])
                self.assertNotIn('recall_text', result)

    def test_both_may_come_with_one_message(self):
        f = self.seeded_many(count=6, body_chars=200)
        _, (_, result) = self.answer(f, 'Should an old receipt count as completion of the work? Never let an old receipt count again.')
        self.assertIn('POLICY-B', result['recall_text'])
        self.assertIn('PROJECT MEMORY RULE?', result['rule_text'])
        out = continuity_hook._add_recall(None, 'UserPromptSubmit', 'claude-code', result)
        text = out['hookSpecificOutput']['additionalContext']
        self.assertLess(text.index('POLICY-B'), text.index('PROJECT MEMORY RULE?'))
        self.assertIsNone(continuity_hook._add_recall(None, 'UserPromptSubmit', 'openclaw', result))

    def test_never_for_anything_but_a_message_of_the_person(self):
        f = self.seeded_many(count=2, body_chars=200)
        for label, case in (('a tool call', {'name': 'PostToolUse'}), ('another app', {'host': 'openclaw'}),
                            ('the app\'s own notice', {'handled': (True, {'message': None, 'host_notice': 'task_notification'})}),
                            ('a hook that was not handled', {'handled': (False, None)}),
                            ('an ordinary message', {'prompt': 'yes go on'})):
            with self.subTest(case=label):
                handled, out = self.answer(f, **case)
                self.assertIs(out, handled)

    def test_it_follows_the_switch_and_needs_checkpoints(self):
        f = self.seeded_many(count=2, body_chars=200)
        config = f.memory / 'config.yaml'
        plain = config.read_text(encoding='utf-8')
        config.write_text(plain + '\ncontinuity:\n  recall_on_message_enabled: false\n', encoding='utf-8')
        handled, out = self.answer(f)
        self.assertIs(out, handled)
        config.write_text(plain + '\ncontinuity:\n  enabled: false\n', encoding='utf-8')
        _, (_, result) = self.answer(f)
        self.assertNotIn('rule_text', result or {}, 'a rule is saved with a checkpoint: not where the project keeps none')

    def test_a_fault_in_the_finder_never_costs_the_look_up(self):
        f = self.seeded_many(count=6, body_chars=200)
        real = hook_adapter.importlib.util.spec_from_file_location

        def broken(name, path, *args, **kwargs):
            if str(path).endswith('memory_v830_rules.py'):
                raise OSError('unreadable')
            return real(name, path, *args, **kwargs)
        with mock.patch.object(hook_adapter.importlib.util, 'spec_from_file_location', side_effect=broken):
            _, (_, result) = self.answer(f, 'Should an old receipt count as completion of the work? Never let an old receipt count again.')
        self.assertIn('POLICY-B', result['recall_text'])
        self.assertNotIn('rule_text', result)


@unittest.skipUnless(front_door.HAS_SETTINGS, 'the front door test uses the settings of a throwaway account')
class FrontDoorTests(front_door.ChatRunsTests):
    for _name in [n for n in dir(front_door.ChatRunsTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None
    del _name

    def test_a_chat_app_that_runs_the_hook_gets_the_hint(self):
        f = self.fresh()
        script = self.install(f)
        event = self.event(f, 'chat-a', 'message-1', prompt='From now on, put the total at the top of every invoice.')
        output, outcome = self.front_door(f, script, event, 'one')
        self.assertEqual(outcome.get('code'), 'prompt_recorded', outcome)
        context = output['hookSpecificOutput']['additionalContext']
        self.assertIn('CAPTURE REQUIRED', context)
        self.assertIn('PROJECT MEMORY RULE?', context)
        self.assertIn('put the total at the top of every invoice', context)
        event = self.event(f, 'chat-a', 'message-2', prompt='Fix the typo in the second heading.')
        output, _ = self.front_door(f, script, event, 'two')
        self.assertNotIn('PROJECT MEMORY RULE?', json.dumps(output))


if __name__ == '__main__':
    unittest.main()
