# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Disposable-store regressions. Synthetic confirmation is never native proof."""
import copy
import json
import secrets
import uuid
import subprocess
import sys
from pathlib import Path

from test_v620_m1 import M1Fixture
from test_v620_m2_full_recovery import FullRecoveryTests
from test_v621_mcp_input import MCPInputTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_promotion_services import PromotionServiceTests
from test_v620_m2_source_commit import SourceCommitTests

def fresh_value(prefix):
    # Alphabetic chunks avoid accidentally generating a credit-card-shaped value
    # that the unchanged sensitive-content filter correctly redacts/refuses.
    return prefix+'-'.join(''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz') for _ in range(6)) for _ in range(5))


class RecoveryDetails(M1Fixture):
    for _name, _fn in vars(FullRecoveryTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def saved_detail(self):
        f = self.fresh_captured('local-direct')
        value = fresh_value('isolated-working-detail-')
        request = self.checkpoint_request(f)
        request['payload']['notes'] = [value]
        request['payload']['open_questions'] = ['Verify this provisional detail before promotion.']
        result = f.core.execute('checkpoint_task', request)
        self.assertTrue(result['ok'])
        return f, value, result

    def has_detail(self, response, value):
        # Do not print private values or whole positive recovery responses.
        return value in json.dumps(response, ensure_ascii=False)

    def test_resume_returns_complete_provisional_working_details_without_granting_authority(self):
        f, value, cp = self.saved_detail()
        before = self.sqlstate(f)
        out = f.core.execute('resume_task', self.resume_request(f))
        self.assertTrue(self.has_detail(out, value), 'Saved note omitted by supported inspection')
        self.assertFalse(out['data']['current_input_confirmed'])
        self.assertFalse(out['data']['mutation_ready'])
        self.assertFalse(out['data']['checkpoint']['used_as_current_intent'])
        self.assertEqual(out['data']['checkpoint']['payload_sha256'], cp['data']['payload_sha256'])
        self.assertEqual(before, self.sqlstate(f))

    def test_confirmed_prepare_returns_same_generation_details(self):
        f, value, _ = self.saved_detail()
        self.adapter(f)
        out = f.core.execute('prepare_context', self.prepare_request(f))
        self.assertTrue(out['ok'])
        self.assertTrue(self.has_detail(out, value), 'Prepared context omitted checkpoint note')
        self.assertTrue(out['data']['checkpoint']['details_complete'])

    def test_reset_retains_details_but_old_context_and_promotion_authority_stay_revoked(self):
        f, value, _ = self.saved_detail()
        ready = self.ready(f)
        reset = f.core.execute('context_reset', self.reset_request(f))
        self.assertTrue(reset['ok'])
        f.identity['context_generation'] = reset['data']['context_generation']
        self.assertIsNotNone(self.context(f, ready['data']['context_id'])['revoked_at_ms'])
        for operation, request in [('resume_task', self.resume_request(f)),
                                   ('prepare_context', self.prepare_request(f))]:
            out = f.core.execute(operation, request)
            self.assertTrue(out['ok'])
            self.assertTrue(self.has_detail(out, value), 'Compaction-era detail omitted')
            cp = out['data']['checkpoint']
            self.assertEqual(cp['reason'], 'old_context_generation')
            self.assertTrue(cp['support_eligible'])
            self.assertTrue(cp['promotion_requires_rebind'])
            self.assertFalse(cp['used_as_current_intent'])

    def test_pending_input_does_not_disclose_prior_working_details_as_current_support(self):
        f, value, _ = self.saved_detail()
        CaptureTests().observe(f)
        out = f.core.execute('resume_task', self.resume_request(f))
        self.assertEqual(out['error']['code'], 'REQUEST_CAPTURE_PENDING')
        self.assertFalse(self.has_detail(out, value))
        self.assertFalse(out['data']['checkpoint'].get('support_eligible',False))

    def test_revised_request_returns_old_notes_only_as_labelled_prior_intent_support(self):
        # A live test: a continuation captured as a revision lost every
        # working note after compaction. The notes now return, labelled as history.
        f, value, _ = self.saved_detail()
        self.steer(f, 'revise')
        self.adapter(f)
        out = f.core.execute('prepare_context', self.prepare_request(f))
        self.assertTrue(out['ok'], out.get('error'))
        self.assertTrue(self.has_detail(out, value))
        cp = out['data']['checkpoint']
        self.assertEqual(cp['reason'], 'prior_intent_provisional_support')
        self.assertTrue(cp['intent_revised_since_checkpoint'])
        self.assertFalse(cp['compatible'])
        self.assertTrue(cp['promotion_requires_rebind'])
        self.assertFalse(cp['used_as_current_intent'])
        self.assertIn('the current request governs', cp['guidance'])

    def test_different_request_does_not_inherit_old_checkpoint_notes(self):
        f, value, _ = self.saved_detail()
        _, replaced = self.steer(f, 'replace', body=CaptureTests().body(f, workflow='replacement'), select_new=True)
        selected = replaced['data']['persisted_operation_result']['selected_request_id']
        self.assertNotEqual(selected, f.active_request_id)
        f.active_request_id = selected
        self.adapter(f)
        out = f.core.execute('prepare_context', self.prepare_request(f))
        self.assertTrue(out['ok'], out.get('error'))
        self.assertFalse(self.has_detail(out, value))
        self.assertEqual(out['data'].get('checkpoint',{}).get('reason'), 'stale_request_binding')

    def test_no_change_message_keeps_same_intent_notes_as_provisional_support(self):
        # A live test: any later message withheld the notes after compaction.
        f, value, _ = self.saved_detail()
        self.steer(f, 'no_request_change')
        self.adapter(f)
        out = f.core.execute('prepare_context', self.prepare_request(f))
        self.assertTrue(out['ok'], out.get('error'))
        self.assertTrue(self.has_detail(out, value), 'Same-intent notes withheld after a no-change message')
        cp = out['data']['checkpoint']
        self.assertEqual(cp['reason'], 'same_intent_provisional_support')
        self.assertTrue(cp['newer_input_since_checkpoint'])
        self.assertTrue(cp['promotion_requires_rebind'])
        self.assertFalse(cp['used_as_current_intent'])
        self.assertFalse(cp['approval_reused'])

    def test_complete_note_budget_refuses_without_registering_a_context(self):
        f, _, _ = self.saved_detail()
        request = self.checkpoint_request(f)
        request['payload']['notes'] = ['bounded-detail-' + ('q' * 22000)]
        self.assertTrue(f.core.execute('checkpoint_task', request)['ok'])
        self.adapter(f)
        before = self.query(f, 'SELECT * FROM pm_contexts')
        # 6.7.4: the smart budget gives an ordinary preparation its must-haves past the budget;
        # a guarded recovery read keeps this refusal, and the details are never silently omitted.
        f.core.pm65_recovery_internal = True
        try:
            out = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes':16000}))
        finally:
            del f.core.pm65_recovery_internal
        self.assertFalse(out['ok'], 'Essential working details were silently omitted')
        self.assertEqual(out['error']['code'], 'CONTEXT_INCOMPLETE')
        self.assertEqual(before, self.query(f, 'SELECT * FROM pm_contexts'))
        self.assertLessEqual(len(json.dumps(out, separators=(',',':')).encode()), 16000)
        out = f.core.execute('prepare_context', self.prepare_request(f, budget={'max_bytes':16000}))
        self.assertTrue(out['ok'], out)
        self.assertIn('bounded-detail-' + ('q' * 22000), json.dumps(out))
        self.assertLessEqual(len(json.dumps(out, separators=(',',':'), ensure_ascii=False).encode()),
                             out['data']['budget_note']['granted_max_bytes'])

    def test_foreign_owner_cannot_read_checkpoint_details(self):
        f, value, _ = self.saved_detail()
        request = self.resume_request(f)
        request['agent_id'] = 'foreign-agent'
        out = f.core.execute('resume_task', request)
        self.assertFalse(out['ok'])
        self.assertFalse(self.has_detail(out, value))

    def test_changed_checkpoint_before_registration_refuses_a_stale_prepared_view(self):
        f, _, _ = self.saved_detail()
        self.adapter(f)
        replacement = self.checkpoint_request(f)
        replacement['payload']['notes'] = ['Later provisional observation']
        fired = []
        def change(name, core, details):
            if name == 'm2_context_budget_prepared' and not fired:
                fired.append(True)
                reply = self.invoke_child(f, 'checkpoint_task', replacement)
                self.assertTrue(reply['ok'])
        f.core.fault_hook = change
        before = self.query(f, 'SELECT * FROM pm_contexts')
        out = f.core.execute('prepare_context', self.prepare_request(f))
        f.core.fault_hook = None
        self.assertTrue(fired)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'], 'STALE_DURING_PREPARE')
        self.assertEqual(before, self.query(f, 'SELECT * FROM pm_contexts'))


class NativeDiagnostics(MCPInputTests):
    def test_host_decline_and_cancel_are_distinct_and_do_not_claim_a_human_declined(self):
        for action in ('decline', 'cancel'):
            f, result, _, _ = self.run_native(action, {})
            self.assertFalse(result['ok'])
            diagnostic = getattr(f.core.recovery_input_attestor['attest'], 'diagnostic', {})
            self.assertEqual(diagnostic.get('code'), 'native_form_' + action)
            self.assertEqual(diagnostic.get('host_action'), action)
            self.assertEqual(diagnostic.get('ui_displayed'), 'unknown')
            self.assertFalse(diagnostic.get('human_decline_observed'))

    def test_incomplete_acceptance_is_not_misreported_as_cancellation(self):
        f, result, _, _ = self.run_native('accept', {})
        self.assertFalse(result['ok'])
        diagnostic = getattr(f.core.recovery_input_attestor['attest'], 'diagnostic', {})
        self.assertEqual(diagnostic.get('code'), 'native_form_incomplete')
        self.assertEqual(diagnostic.get('host_action'), 'accept')

    def test_missing_form_capability_has_a_separate_diagnostic(self):
        from types import SimpleNamespace as NS
        f = self.fresh_captured()
        m = f.module.load_module('pm631_missing_form', 'memory_v621_mcp_input.py')
        context = NS(meta={'x-codex-turn-metadata':{'thread_id':'a','turn_id':'b'}},
            session=NS(client_params=NS(capabilities=NS(elicitation=None))))
        try:
            m.registration(context, None)
        except ValueError as error:
            self.assertEqual(getattr(error,'diagnostic',{}).get('code'), 'native_form_capability_missing')
        else:
            self.fail('Missing form capability was accepted')


class DurableRoundTrip(M1Fixture):
    for _name, _fn in vars(PromotionServiceTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def fresh_process_context(self, f):
        scripts = Path(f.module.__file__).parent
        request = self.prepare_request(f, query='WEEK-SOURCE', intent='exact',
                                       exact_refs=[{'kind':'task','id':'WEEK-SOURCE'}])
        code = '''import sys,json,hashlib
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import memory_db as L, memory_v61 as V
c=V.Core(L,sys.argv[2],direct_io=True)
def synthetic(q):
 return {'challenge_sha256':V.digest(q),'current_input_confirmed':True,'coverage_revision':'synthetic-fresh-process-test'}
c.recovery_input_attestor={'adapter_id':'explicit-isolated-test-fixture','source_sha256':hashlib.sha256(Path(V.__file__).read_bytes()).hexdigest(),'coverage':'portable_explicit','attest':synthetic}
print(json.dumps(c.execute('prepare_context',json.loads(sys.argv[3]))))
'''
        process = subprocess.run([sys.executable,'-B','-c',code,str(scripts),str(f.db),json.dumps(request)],
                                 text=True,capture_output=True,timeout=40)
        self.assertEqual(process.returncode,0,'Fresh fixture process failed')
        return json.loads(process.stdout)

    def round_trip(self, operation):
        value = fresh_value('LABELLED-SYNTHETIC-FIX-TEST-')
        f = SourceCommitTests.ready(self, expected={'summary':value})
        request = self.source_request(f)
        request['mutations'][0]['content']['summary'] = value
        if operation == 'promote_task_checkpoint':
            checkpoint = FullRecoveryTests.checkpoint_request(self, f)
            checkpoint['payload']['notes'] = [value]
            saved = f.core.execute('checkpoint_task', checkpoint)
            self.assertTrue(saved['ok'])
            request['checkpoint_id'] = saved['data']['checkpoint_id']
            request['items'] = request.pop('mutations')
        result = f.core.execute(operation, request)
        self.assertTrue(result['ok'])
        self.assertTrue(result['durable_committed'])
        self.drain(f, result['receipt_id'])
        replay = self.invoke_child(f, operation, {**request,'request_id':str(uuid.uuid4())})
        self.assertTrue(replay['ok'])
        self.assertEqual(result['receipt_id'], replay['receipt_id'])
        fresh = self.fresh_process_context(f)
        self.assertTrue(fresh['ok'])
        self.assertTrue(any(value in json.dumps(item) for item in fresh['data']['relevant']),
                        'Fresh supported retrieval did not return the committed synthetic record')

    def test_durable_commit_receipt_jobs_and_fresh_process_retrieval(self):
        self.round_trip('commit_memory')

    def test_working_to_permanent_promotion_receipt_jobs_and_fresh_process_retrieval(self):
        self.round_trip('promote_task_checkpoint')
