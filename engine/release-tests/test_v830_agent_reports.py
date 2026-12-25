# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: what another AI writes to a chat is never the person's own words (disposable stores, made-up texts only).

A helper agent's report, and a message from another chat, reach the prompt hook of Claude Code like a message of the
person. 7.7.0 knew the form with a line in front ("Another Claude session sent a message:"). While a chat is at work the
same report arrives as the bare block, and that was recorded as a message of the person: it held up the next save until it
was sorted, and with the chat copy on it was kept, and later shown, as something the person had said.
"""
import json
import unittest

import test_v650_claude_collector as collector_cases
import test_v770_eng_host_notices as notices
import test_v800_chat_copy as copy_cases
from memory_v65_adapter_claude_code import host_notice
import memory_db
import memory_v80_chat_copy as chat
import memory_v80_recall as recall

REPORT = ('<agent-message from="a0fixture12345">\n[Subagent hand-back] The text below is the final report of a subagent.\n'
          'The lighthouse door was painted crimson in 1999, says the made-up report.\n</agent-message>')
OTHER_CHAT = ('<cross-session-message from="a0fixture67890" from-name="Made-up chat">\nThe harbour ledger is ready, says a '
              'made-up chat.\n</cross-session-message>')
LINE = 'Another Claude session sent a message:\n'
AFTER = ('\n\nThis came from another Claude session, not typed by your user (made-up closing paragraph).')
LONG = '<agent-message from="a0fixture12345">\n[Subagent hand-back] ' + 'The crimson lighthouse door is described at length. ' * 400
NOTE = '<system-reminder>\nA made-up note of the app.\n</system-reminder>'


class ShapeTests(unittest.TestCase):
    def test_every_form_of_it_is_the_apps(self):
        for prompt in (REPORT, OTHER_CHAT, '\n' + REPORT + '\n', LINE + REPORT, LINE + OTHER_CHAT + AFTER, REPORT + '\n\n' + OTHER_CHAT,
                       NOTE + '\n' + REPORT, REPORT + '\n' + NOTE, LINE.replace(':', ' while you were working:') + REPORT,
                       REPORT + '\n' + notices.MONITOR, notices.HANDBACK, notices.PEER):
            self.assertEqual(host_notice(prompt), 'agent_message', prompt[:60])
            self.assertEqual(chat.persons_words(prompt), '', prompt[:60])
        self.assertEqual(host_notice(notices.BACKGROUND + '\n' + REPORT), 'task_notification')

    def test_what_a_person_writes_stays_theirs(self):
        for prompt in ('Is this right? ' + REPORT, REPORT + '\nThanks, please go on.', NOTE, NOTE + '\nPlease go on.',
                       REPORT + '\nGo on with that.\n' + REPORT, REPORT.replace(' from="a0fixture12345"', ''),
                       'What does <agent-message from="a1"> mean in my log?', '<agent-message from="a1"> what is this?'):
            self.assertIsNone(host_notice(prompt), prompt[:60])
        said = chat.persons_words
        self.assertEqual(said('What does <agent-message from="a1"> mean in my log?'), 'What does <agent-message from="a1"> mean in my log?')
        self.assertEqual(said('<agent-message from="a1"> what is this?'), '<agent-message from="a1"> what is this?')
        self.assertIn('Is this right?', said('Is this right? ' + REPORT))
        self.assertEqual(said(REPORT + '\nThanks, please go on.'), 'Thanks, please go on.')
        self.assertEqual(said(LINE + OTHER_CHAT + AFTER + '\nThanks, please go on.'), 'Thanks, please go on.')
        self.assertEqual(said(LONG[:chat.MAX_CHARS]), '', 'one that was cut when it was kept')


class HookTests(notices.HostNoticeHookTests):
    for _name in [n for n in dir(notices.HostNoticeHookTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def test_a_report_while_the_chat_works_holds_up_nothing(self):
        f = self.fresh(); self.sample(f, 10000)
        self.command(f, tool_use_id='busy-1')
        for number, prompt in enumerate((REPORT, OTHER_CHAT, NOTE + '\n' + REPORT), 1):
            out = self.prompt(f, prompt)
            self.assertEqual((out['memory_state'], out['host_notice']), ('host_notice', 'agent_message'))
            self.assertEqual(self.state(f)['host_notices']['count'], number)
        self.assertEqual(self.pending(f), [])
        out = self.prompt(f, 'Is this right?\n' + REPORT)
        self.assertIn('CAPTURE REQUIRED', out['message'])
        self.assertEqual(len(self.pending(f)), 1)


class KeptBeforeTests(copy_cases.SearchTierTests):
    """A copy that kept such reports before 8.3.0: they stay in the file, and are never again shown as the person's words."""
    for _name in [n for n in dir(copy_cases.SearchTierTests) if n.startswith('test')]:
        locals()[_name] = None

    def kept(self):
        f = self.with_copy()
        for number, text in enumerate((REPORT, LONG, 'My aunt wants the crimson lighthouse door back')):
            chat.add(f.memory, project_id=f.identity['project_id'], chat_key=copy_cases.CHAT, who='person', text=text,
                     redact=memory_db.redact_text, at_ms=1790001000000 + number * 60000)
        return f

    def test_a_search_and_the_look_up_leave_them_out(self):
        f = self.kept()
        shown = self.search(f, query='crimson lighthouse door')['data']['chat_history']['items']
        self.assertIn('My aunt wants', json.dumps(shown))
        self.assertNotIn('Subagent hand-back', json.dumps(shown))
        self.assertNotIn('described at length', json.dumps(shown))
        found = chat.search(f.memory, ['crimson', 'lighthouse'], 8, project_id=f.identity['project_id'])
        self.assertEqual(found[0]['text'], 'My aunt wants the crimson lighthouse door back')
        self.assertFalse([row for row in found if 'agent' in row['text'] or not row['text']])
        for number in range(12):                    # other talk, so that the words asked about are rare in this copy
            chat.add(f.memory, project_id=f.identity['project_id'], chat_key='codex:other-talk', who='person', redact=memory_db.redact_text,
                     text='Made-up line %d about the ferry, the bakery and the weather' % number, at_ms=1789000000000 + number * 60000)
        text = recall.for_message(str(f.memory), 'Who wanted the crimson lighthouse door back?', max_bytes=1500, core=f.core, chat_copy=True)['text']
        self.assertIn('My aunt wants', text)
        self.assertNotIn('hand-back', text)
        self.assertNotIn('1999', text)

    def test_his_page_marks_them_and_a_read_names_the_app(self):
        f = self.kept(); project = f.identity['project_id']
        items = chat.transcript(f.memory, project_id=project, chat_key=copy_cases.CHAT)['items']
        self.assertEqual([item['notice'] for item in items], [False, False, False, True, True, False])
        around = chat.read(f.memory, items[4]['exchange'], project_id=project, around=1)
        self.assertEqual([row['who'] for row in around], ['app', 'app', 'person'])

    def test_bringing_in_earlier_chats_leaves_them_out(self):
        f = self.with_copy()
        out = chat.bring_in(f.memory, project_id=f.identity['project_id'], chat_key='claude-code:an-earlier-chat', redact=memory_db.redact_text,
                            items=[(1780000000000, 'person', REPORT), (1780000060000, 'person', 'Is the ferry late?')])
        self.assertEqual(out['kept'], 1)


if __name__ == '__main__':
    unittest.main()
