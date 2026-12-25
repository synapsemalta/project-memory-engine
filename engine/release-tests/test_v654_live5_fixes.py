# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""LIVE-TEST-5 and the first real-project session (Codex, 6.5.4).

Disposable stores and labelled synthetic host input only.
"""
import asyncio
from contextvars import ContextVar
import unittest
from unittest import mock
import uuid
from test_v620_m1 import M1Fixture
import test_v650_lifecycle as lifecycle
import test_v652_native_completion as native

# A real Codex tool-call ID from a live session: 14 consecutive digits look like
# a card number to the identity screen, which refused the whole hook.
CARD_LIKE_CALL='call_b118713c66954603802819fa39db50ee'


class Live5Tests(M1Fixture):
    for _name,_fn in vars(lifecycle.LifecycleTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def test_card_like_host_call_id_is_observed_and_replays_exactly(self):
        f,b=self.setup_lifecycle()
        first=self.ok(f,'PostToolUse',CARD_LIKE_CALL)
        self.assertNotIn('Identity metadata',first.get('message') or '')
        again=self.ok(f,'PostToolUse',CARD_LIKE_CALL)
        self.assertNotIn('Identity metadata',again.get('message') or '')
        rows=self.query(f,"SELECT event_id FROM pm65_host_observations WHERE event_name='PostToolUse'",plane='continuity')
        ids={r['event_id'] for r in rows}
        self.assertNotIn(CARD_LIKE_CALL,ids)
        self.assertEqual(len([i for i in ids if i.startswith('host-delivery:')]),1)

    def test_ordinary_host_call_id_is_kept_as_is(self):
        f,b=self.setup_lifecycle()
        self.ok(f,'PostToolUse','call_3ab13e37cad94739a93732a122c993e3')
        rows=self.query(f,"SELECT event_id FROM pm65_host_observations WHERE event_name='PostToolUse'",plane='continuity')
        self.assertIn('call_3ab13e37cad94739a93732a122c993e3',{r['event_id'] for r in rows})

    def test_capture_notice_names_the_bound_task_run(self):
        f,b=self.setup_lifecycle()
        out=self.command(f,'UserPromptSubmit','first-prompt',message_id='first-prompt-message',prompt='Start the fixture task.')
        message=out.get('message') or ''
        self.assertIn('CAPTURE REQUIRED',message)
        self.assertIn('task_run_id '+f.identity['task_run_id'],message)
        self.assertIn('agent_id root',message)

    def status(self,f,**extra):
        return f.core.execute('request_status',{'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
            'task_run_id':f.identity['task_run_id'],**extra})

    def test_request_status_accepts_the_current_generation_and_names_a_stale_one(self):
        f,b=self.setup_lifecycle()
        plain=self.status(f);current=plain['data']['context_generation']
        same=self.status(f,context_generation=current)
        self.assertEqual((plain['ok'],plain['status']),(same['ok'],same['status']))
        stale=self.status(f,context_generation=current+1)
        self.assertFalse(stale['ok']);self.assertEqual(stale['error']['code'],'REBASE_REQUIRED')
        self.assertIn('call request_status without context_generation',stale['error']['message'])

    def test_missing_operation_id_says_missing(self):
        f,b=self.setup_lifecycle()
        out=f.core.execute('jobs_run',{'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
            'task_run_id':f.identity['task_run_id'],'context_generation':f.identity['context_generation']})
        self.assertFalse(out['ok']);self.assertIn('Missing operation_id',out['error']['message'])

    def test_incomplete_checkpoint_request_reference_names_the_fields(self):
        # LIVE-TEST-5: "Complete checkpoint request reference required." did not
        # say which reference or which fields, so the agent inspected receipts.
        f,b=self.setup_lifecycle()
        ref={'id':'REQ-synthetic'}
        out=f.core.execute('checkpoint_task',{'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
            **f.identity2,'task_run_id':f.identity['task_run_id'],'context_generation':f.identity['context_generation'],
            'active_request_ref':ref,'trigger':'manual','payload':{'payload_version':3,'active_request_ref':ref}})
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'REQUEST_BINDING_REQUIRED')
        self.assertFalse(out['durable_committed'])
        for word in ('active_request_ref','id','intent_revision','record_version','binding_revision','input_revision'):
            self.assertIn(word,out['error']['message'])

    def test_payload_request_reference_refusal_says_where(self):
        import memory_v62_checkpoint as checkpoint
        class Refused(Exception):pass
        class Control:
            def need(self,ok,code,message):
                if not ok:raise Refused(code,message)
        with self.assertRaises(Refused) as caught:
            checkpoint.normalize_payload(Control(),{'payload_version':3,'active_request_ref':{'id':'REQ-synthetic'}})
        self.assertEqual(caught.exception.args[0],'REQUEST_BINDING_REQUIRED')
        self.assertTrue(caught.exception.args[1].startswith('payload.active_request_ref must be the complete'))


class HealthTransportIdTests(unittest.TestCase):
    """memory_health_status refused a call without a caller UUID (LIVE-TEST-5)."""
    server=native.ServerRegistrationTests.server

    def forwarded(self,operation,request):
        server=self.server();seen={}
        current=ContextVar('synthetic-native-turn')
        context=type('Context',(),{})();context.meta={'x-codex-turn-metadata':{'thread_id':'thread-1','turn_id':'turn-1'}}
        context.session=object();token=current.set(context);self.addCleanup(current.reset,token)
        def invoke(root,op,body,capabilities):
            seen.update(body);return {'ok':True,'data':{}}
        health=mock.Mock();health.begin.return_value=object();health.finish.return_value={'state':'unknown'}
        with mock.patch('mcp.server.lowlevel.server.request_ctx',current),\
                mock.patch.object(server,'resolve_project',return_value='/synthetic/project'),\
                mock.patch.object(server,'invoke_v61',side_effect=invoke),\
                mock.patch.object(server,'SERVER_HEALTH',health),\
                mock.patch.object(server,'attach_report',side_effect=lambda result,*a,**k:result):
            asyncio.run(server.invoke_native('/synthetic/project',operation,request))
        return seen

    def test_health_status_gets_a_transport_request_id(self):
        seen=self.forwarded('health_status',{'api_version':2})
        self.assertEqual(str(uuid.UUID(seen['request_id'])),seen['request_id'])
        given=str(uuid.uuid4())
        self.assertEqual(self.forwarded('health_status',{'api_version':2,'request_id':given})['request_id'],given)

    def test_task_reads_and_writes_are_not_filled_in(self):
        for operation in ('request_status','checkpoint_task','commit_memory'):
            with self.subTest(operation=operation):
                self.assertNotIn('request_id',self.forwarded(operation,{'api_version':2}))


if __name__=='__main__':
    import unittest;unittest.main()
