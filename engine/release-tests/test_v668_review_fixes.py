# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8: what an independent review of the 6.6.8 changes found, each fixed.

1. A message whose prompt arrived while the store was busy could be lost: 6.6.8 first read
   the store (stranded notices, the chat's previous message) and only then wrote the
   message's own notice file, all inside the hook's 5 s. The file now comes first.
2. A second important message merged into an open priority marker whose request had run
   out of deliveries never got a checkpoint (and the exhausted request held every other
   automatic request back).
3. Ordinary questions and phrases counted as importance cues.
4. A link to a message of another task: an older engine still serving the connection
   refused the capture. Messages now link only within one task and store epoch.
5. One waiting message without a link was flagged as "several messages".
Disposable stores, synthetic prompts only.
"""
import contextlib
import json
import sqlite3
import subprocess
import sys
import time

import test_v620_m2_capture as capture_cases
import test_v620_m2_bootstrap as bootstrap_cases
import test_v668_priority_integration as integration
from test_v620_m1 import SCRIPTS

sys.path.insert(0, str(SCRIPTS))
import memory_v65_priority as priority  # noqa: E402

HOLDER = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
import memory_db as L, memory_v61 as V
c = V.Core(L, sys.argv[2], direct_io=True)
c._supported_durable_schema = 8; c._writer_protocol = 2; c.deadline = time.monotonic() + 60
with c.connection(write=True, maintenance=True) as conn:
    conn.pm_authorized = True
    print('held', flush=True)
    time.sleep(float(sys.argv[3]))
'''


class BusyStoreNoticeTests(capture_cases.CaptureTests):
    for _name in [n for n in vars(capture_cases.CaptureTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def hold(self, f, seconds):
        p = subprocess.Popen([sys.executable, '-B', '-c', HOLDER, str(SCRIPTS), str(f.db), str(seconds)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        line = p.stdout.readline()
        self.assertEqual(line.strip(), 'held', p.stderr.read() if p.poll() is not None else line)
        return p

    def test_a_prompt_while_another_process_writes_is_still_recorded(self):
        f = self.fixture()
        self.capture(f)
        holder = self.hold(f, 7)
        n = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})
        out = f.core.execute('request_notice', n)
        holder.wait(timeout=30)
        self.assertTrue(out['notice_persisted'], out)
        self.assertTrue(self.notice_path(f, n['notice']['event_id'], 'pending').exists())
        # The next prompt imports it first, and its own message links to it.
        newer = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})
        out = f.core.execute('request_notice', newer)
        self.assertTrue(out['ok'], out)
        rows = self.query(f, 'SELECT event_id,predecessor_event_id FROM pm_input_events ORDER BY arrival_seq')
        self.assertEqual([r['event_id'] for r in rows][-2:], [n['notice']['event_id'], newer['notice']['event_id']])
        self.assertEqual(rows[-1]['predecessor_event_id'], n['notice']['event_id'])

    def test_a_backlog_of_stranded_notices_never_delays_the_new_message(self):
        f = self.fixture()
        self.capture(f)

        def fail(name, c, d):
            if name == 'm1_notice_before_commit':
                raise OSError('injected: the store went away after the notice file was written')
        stranded = []
        for _ in range(12):
            n = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})
            f.core.fault_hook = fail
            out = f.core.execute('request_notice', n)
            f.core.fault_hook = None
            self.assertTrue(out['notice_persisted'], out)
            stranded.append(n['notice']['event_id'])
        n = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})
        out = f.core.execute('request_notice', n)
        self.assertTrue(out['ok'], out)
        self.assertTrue(out['notice_persisted'])
        imported = {r['event_id'] for r in self.query(f, 'SELECT event_id FROM pm_input_events')}
        # At most a batch of stranded notices comes in per call; the new message always does.
        self.assertIn(n['notice']['event_id'], imported)
        self.assertLessEqual(len(set(stranded) & imported), 8)
        self.assertEqual(self.query(f, 'SELECT predecessor_event_id FROM pm_input_events WHERE event_id=?',
                                    (n['notice']['event_id'],))[0]['predecessor_event_id'], stranded[-1])
        # Status brings in the rest; then everything is captured in its recorded order.
        status = self.status(f)
        self.assertEqual(status['error']['code'], 'REQUEST_CAPTURE_PENDING', status)
        for _ in range(3):
            if set(stranded) <= {r['event_id'] for r in self.query(f, 'SELECT event_id FROM pm_input_events')}:
                break
            self.status(f)
        req = self.capture_request(f, mode='no_request_change')
        self.assertEqual(set(req['pending_event_ids']), set(stranded + [n['notice']['event_id']]))
        cap = f.core.execute('request_capture', req)
        self.assertTrue(cap['ok'], cap)
        self.assertEqual((self.result(cap)['order_basis'], self.result(cap)['order_flagged']), ('recorded_chain', False))


class OrderLinkTests(bootstrap_cases.BootstrapTests):
    for _name in [n for n in vars(bootstrap_cases.BootstrapTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def test_a_message_links_only_within_its_own_task(self):
        cap = capture_cases.CaptureTests()
        f = self.fresh('local-direct')
        self.opened(f)                                    # TASK-A
        cap.capture(f)                                    # message 1, captured in TASK-A
        row = self.query(f, "SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        self.opened(f, task_id='TASK-B', scope={'project_id': f.identity2['project_id'], 'level': 'task',
                    'task_id': 'TASK-B', 'worktree_id': 'WT-main', 'branch_ref': row['branch_ref'],
                    'observed_commit': row['observed_commit']})
        n = cap.notice(f, observation={'task_run_id': f.identity['task_run_id']})
        out = f.core.execute('request_notice', n)
        self.assertTrue(out['ok'], out)
        pred = self.query(f, 'SELECT predecessor_event_id FROM pm_input_events WHERE event_id=?',
                          (n['notice']['event_id'],))[0]['predecessor_event_id']
        self.assertIsNone(pred)                           # what an older engine accepts too
        body = cap.body(f, workflow='second-task')
        body['scope']['task_id'] = 'TASK-B'
        result = f.core.execute('request_capture', cap.capture_request(f, body=body))
        self.assertTrue(result['ok'], result)
        self.assertEqual((cap.result(result)['order_basis'], cap.result(result)['order_flagged']), ('single', False))


class SingleMessageTests(capture_cases.CaptureTests):
    for _name in [n for n in vars(capture_cases.CaptureTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def test_one_waiting_message_without_a_link_is_not_flagged(self):
        f = self.fixture()
        self.capture(f)                                    # an earlier message, captured
        holder = BusyStoreNoticeTests.hold(self, f, 1.0)   # the store is busy for a moment
        n = self.notice(f, observation={'task_run_id': f.identity['task_run_id']})
        out = f.core.execute('request_notice', n)          # recorded with no link (store unreadable then)
        holder.wait(timeout=30)
        self.assertTrue(out['ok'], out)
        self.assertIsNone(self.query(f, 'SELECT predecessor_event_id FROM pm_input_events WHERE event_id=?',
                                     (n['notice']['event_id'],))[0]['predecessor_event_id'])
        cap = f.core.execute('request_capture', self.capture_request(f, mode='no_request_change'))
        self.assertTrue(cap['ok'], cap)
        self.assertEqual((self.result(cap)['order_basis'], self.result(cap)['order_flagged']), ('single', False))


class MergedMarkerTests(integration.PriorityIntegrationTests):
    for _name in [n for n in vars(integration.PriorityIntegrationTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def requests(self, f):
        return [(r['request_id'], r['state']) for r in self.query(
            f, 'SELECT request_id,state FROM pm65_checkpoint_requests ORDER BY created_ms', plane='continuity')]

    def tick(self, f, seconds):
        now = f.core.now() + seconds * 1000
        f.core.clock = lambda: now

    def test_a_second_important_message_after_an_unanswered_request_gets_its_own(self):
        f, b, helper = self.setup()
        self.saved_and_verified(f, b, helper.due(f, b))
        self.prompt(f, b, 'Decision: we decided to start a separate invoice batch.', turn='turn-b')
        self.capture(f)
        _, first = b.observe(f, tool='Read')
        self.assertEqual((first['checkpoint_due'], first['trigger_reason']), (True, 'priority_cue'), first)
        rid = first['request_created']['request_id']
        for _ in range(9):                                 # the agent never saves: the request runs out
            self.tick(f, 121)
            b.observe(f, tool='Read')
        self.assertEqual(self.requests(f)[-1], (rid, 'overdue'))
        self.tick(f, 5)
        self.prompt(f, b, 'This is important: from now on keep the backups for 30 days.', turn='turn-c')
        self.assertEqual(self.watch(f)['priority_checkpoint']['state'], 'pending')
        due = []
        for _ in range(3):
            self.tick(f, 121)
            _, data = b.observe(f, tool='Bash')
            due.append(data)
        asked = [d for d in due if d['checkpoint_due']]
        self.assertTrue(asked, self.requests(f))
        self.assertEqual(asked[0]['trigger_reason'], 'priority_cue')
        new = asked[0]['request_created']['request_id']
        self.assertNotEqual(new, rid)
        self.assertEqual(dict(self.requests(f))[rid], 'overtaken')
        self.capture(f)
        self.saved_and_verified(f, b, asked[0]['request_created'])
        self.assertEqual(self.watch(f)['priority_checkpoint']['state'], 'verified')

    def test_an_ordinary_question_right_after_a_save_ends_its_turn_normally(self):
        f, b, helper = self.setup()
        self.saved_and_verified(f, b, helper.due(f, b))
        self.prompt(f, b, 'Have we agreed on the API shape yet?', turn='turn-q')
        self.assertIsNone(self.watch(f).get('priority_checkpoint'))


class CueTests(capture_cases.CaptureTests):
    for _name in [n for n in vars(capture_cases.CaptureTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def test_ordinary_questions_and_phrases_are_not_cues(self):
        for text in ("Do you remember that function we wrote yesterday?", "Have we agreed on the API shape yet?",
                     "I decided to ask you first: what does this regex do?", "Why hasn't it deployed? The pipeline is red.",
                     "The bug is that it released the lock too early.", "Did this merged PR break the build?",
                     "What's the plan going forward with the cache?", "Which milestone is the login page in?",
                     "Is step two finished, or still running?", "the important thing is that the build passes",
                     "It's important to note the tests are flaky, but just fix the typo.",
                     "That's critical path code, be careful when you rename the variable.",
                     "We launched the server locally and got a 500.", "Keep in mind that I'm on Windows.",
                     "Scratch that typo, I meant 'colour'.", "Why do we go with option 2 here instead of option 3?"):
            with self.subTest(text=text):
                self.assertIsNone(priority.cue(text))

    def test_the_persons_own_cues_still_count(self):
        for text, code in {'Remember this: invoices are always in euro.': 'explicit',
                           'Keep this in mind for the export.': 'explicit', 'Important! Never delete the backups.': 'explicit',
                           "It's important!": 'explicit', "We've agreed the API uses snake_case.": 'decision',
                           'Decision: SQLite stays.': 'decision', 'Change of plan, we build the CLI first.': 'steer',
                           'New plan: ship the beta on Friday.': 'steer', "It's live now, thanks!": 'milestone',
                           'Ok so we decided to use Postgres. Can you set it up?': 'decision'}.items():
            with self.subTest(text=text):
                self.assertEqual(priority.cue(text), code)

    def test_long_blank_text_is_read_quickly(self):
        started = time.perf_counter()
        for text in ('\n' * 16000, ' \n' * 8000, '        \n' * 1800):
            self.assertIsNone(priority.cue(text))
        self.assertLess(time.perf_counter() - started, 0.3)
