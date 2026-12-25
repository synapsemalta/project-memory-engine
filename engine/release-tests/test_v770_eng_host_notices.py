# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: Claude Code's own notices are not the person's messages (disposable stores, made-up texts only).

Claude Code hands some of its own notices to the prompt hook as if the person had typed them: a background command
or agent that finished, a monitor's event. Each became a pending input notice "marked important (mid turn)" with a
priority checkpoint request, sorted by hand as no request change. Now a prompt made only of Claude Code's
<task-notification> blocks records no input notice and asks for no checkpoint: the chat's lifecycle records it as a
host notice that changes no request. A prompt with anything else in it (the person's own words) is recorded exactly as
before.
"""
import json
import unittest

from test_v620_m1 import SCRIPTS
import test_v650_claude_collector as collector_cases
import test_v620_m2_capture as capture_cases
from memory_v65_adapter_claude_code import host_notice, normalise_hook

BACKGROUND = ('<task-notification>\n<task-id>b1x9</task-id>\n<tool-use-id>toolu_fixture</tool-use-id>\n'
              '<output-file>/tmp/fixture/b1x9.output</output-file>\n<status>completed</status>\n'
              '<summary>Background command "fixture build" completed (exit code 0)</summary>\n</task-notification>')
MONITOR = ('<task-notification>\n<task-id>m7q2</task-id>\n<summary>Monitor event: "fixture watch"</summary>\n'
           '<event>a fixture line appeared</event>\n</task-notification>')
# Another agent's message to this chat (made-up text; Claude Code's own closing paragraph shortened).
HANDBACK = ('Another Claude session sent a message:\n<agent-message from="a0fixture12345">\n[Subagent hand-back] The text '
            'below is the final report of a subagent.\nMade-up report: the fixture build passed.\n</agent-message>\n\n'
            'That "other Claude session" is an agent working inside this same session (made-up closing paragraph).')
PEER = ('Another Claude session sent a message:\n<agent-message from="a0fixture67890">\nMade-up note from one agent to '
        'another.\n</agent-message>')
AGENT = ('<task-notification>\n<task-id>a5k1</task-id>\n<tool-use-id>toolu_agent</tool-use-id>\n<status>completed</status>\n'
         '<summary>Agent "fixture review" completed</summary>\n<note>made-up note</note>\n<result>made-up result</result>\n'
         '<usage>12 tool uses</usage>\n</task-notification>')


class HostNoticeShapeTests(unittest.TestCase):
    def test_claude_codes_own_notices_are_recognised(self):
        for prompt in (BACKGROUND, MONITOR, AGENT, BACKGROUND + '\n' + MONITOR, '\n ' + AGENT + ' \n',
                       BACKGROUND + '\n' + HANDBACK):
            self.assertEqual(host_notice(prompt), 'task_notification', prompt[:40])
        for prompt in (HANDBACK, PEER, HANDBACK + '\n\n' + PEER, PEER + '\n' + MONITOR):
            self.assertEqual(host_notice(prompt), 'agent_message', prompt[:40])

    def test_anything_with_the_persons_words_is_theirs(self):
        for prompt in ('Thanks, now ' + BACKGROUND, BACKGROUND + ' and please run it again',
                       BACKGROUND.replace('<task-id>b1x9</task-id>\n', ''),
                       BACKGROUND.replace('<summary>', '<note>').replace('</summary>', '</note>'),
                       '<task-notification></task-notification>',
                       '<task-notification><task-id>x</task-id><summary>a</summary><task-notification>',
                       'Please look at <task-notification> in the docs', '', None, 42, 'x' * 300000,
                       'Can you check this? ' + HANDBACK, HANDBACK + '\nThanks, and now please carry on.',
                       PEER.replace('<agent-message from="a0fixture67890">', '<agent-message>'),
                       'Another Claude session sent a message: hello'):
            self.assertIsNone(host_notice(prompt), str(prompt)[:40])

    def test_the_normalised_hook_carries_a_closed_kind_and_no_cue(self):
        event = {'session_id': 'claude-fixture', 'hook_event_name': 'UserPromptSubmit',
                 'prompt': 'This is important: ' + BACKGROUND}
        self.assertNotIn('host_notice', normalise_hook(event))
        self.assertEqual(normalise_hook(event)['priority_cue'], 'explicit')
        out = normalise_hook(dict(event, prompt=BACKGROUND + '\n' + MONITOR))
        self.assertEqual(out['host_notice'], 'task_notification')
        self.assertNotIn('priority_cue', out)
        self.assertNotIn('fixture build', json.dumps(out))


class HostNoticeHookTests(collector_cases.ClaudeWiringTests):
    # 7.8.0: each test runs with the engine's patient clock (ClaudeWiringTests.setUp, patient_engine), so a slower test
    # machine cannot fail a hook here for want of time alone ("Request deadline exhausted").
    for _name in [n for n in dir(collector_cases.ClaudeWiringTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def state(self, f):
        return json.loads(self.query(f, 'SELECT state_json FROM pm65_watch', plane='continuity')[0]['state_json'])

    def pending(self, f):
        return self.query(f, "SELECT event_id FROM pm_input_events WHERE state='pending'")

    def prompt(self, f, text):
        return self.command(f, 'UserPromptSubmit', prompt=text, tool_name=None, tool_response=None)

    def test_a_notice_mid_turn_records_no_input_and_asks_for_no_checkpoint(self):
        f = self.fresh(); self.sample(f, 10000)
        self.command(f, tool_use_id='busy-1')            # the turn is running: a prompt now arrives "mid turn"
        before = len(self.query(f, 'SELECT * FROM pm_input_events'))
        out = self.prompt(f, BACKGROUND)
        self.assertEqual((out['memory_state'], out['host_notice']), ('host_notice', 'task_notification'))
        self.assertIsNone(out['notice_result'])
        self.assertNotIn('CAPTURE REQUIRED', out['message'] or '')
        self.assertNotIn('marked important', out['message'] or '')
        self.assertEqual(len(self.query(f, 'SELECT * FROM pm_input_events')), before, 'no input notice')
        state = self.state(f)
        self.assertNotIn('priority_checkpoint', state)
        self.assertEqual((state['host_notices']['count'], state['host_notices']['classified']), (1, 'no_request_change'))
        rows = self.query(f, "SELECT metadata_json FROM pm65_host_observations WHERE event_name='UserPromptSubmit'",
                          plane='continuity')
        self.assertEqual(json.loads(rows[-1]['metadata_json'])['host_notice'], 'task_notification')
        self.assertNotIn('fixture build', json.dumps(state))
        status = capture_cases.CaptureTests().status(f)
        self.assertEqual(status['data']['pending_event_ids'], [])
        # A monitor event and a subagent's hand-back the same way; the person's next message is recorded and marked
        # as before.
        self.prompt(f, MONITOR)
        out = self.prompt(f, HANDBACK)
        self.assertEqual((out['memory_state'], out['host_notice']), ('host_notice', 'agent_message'))
        self.assertEqual(self.state(f)['host_notices']['count'], 3)
        self.assertEqual(self.pending(f), [])
        out = self.prompt(f, 'Now update the fixture page, this is important.')
        self.assertIn('CAPTURE REQUIRED', out['message'])
        self.assertEqual(len(self.pending(f)), 1)
        self.assertEqual(self.state(f)['priority_checkpoint']['cue'], 'explicit')

    def test_a_message_that_quotes_a_notice_is_the_persons(self):
        f = self.fresh(); self.sample(f, 10000)
        out = self.prompt(f, 'What does this mean?\n' + BACKGROUND)
        self.assertIn('CAPTURE REQUIRED', out['message'])
        self.assertEqual(len(self.pending(f)), 1)
        self.assertNotIn('host_notices', self.state(f))

    def test_the_hook_outcome_code(self):
        hook = (SCRIPTS / 'continuity_hook.py')
        import importlib.util
        spec = importlib.util.spec_from_file_location('pm770_continuity_hook', hook)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        module._OUTCOME.clear()
        module._record_outcome('UserPromptSubmit', {'memory_state': 'host_notice', 'message': None}, None)
        self.assertEqual(module._OUTCOME, {'code': 'prompt_host_notice', 'output': 'none'})


if __name__ == '__main__':
    unittest.main()
