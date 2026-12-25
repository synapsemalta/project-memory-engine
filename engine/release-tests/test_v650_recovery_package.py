# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Guarded recovery-package API with disposable command-path meter fixtures."""
import copy
import asyncio
from contextvars import ContextVar
import json
import os
import subprocess
import sys
import time
import uuid
import unittest
from types import SimpleNamespace
from unittest import mock
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v650_lifecycle as lifecycle_cases
import test_v650_episode_store as episode_cases
import test_v620_m2_full_recovery as recovery_cases
import test_v620_m2_context_05c as context_cases
import test_v620_m2_capture as capture_cases
import test_v650_health_api as health_cases
from memory_v65_episode_store import record_reset
from memory_v65_recovery_package import observed_allowance


class RecoveryPackageTests(M1Fixture):
    def fresh(self,*,constraints=None,next_action=None,post_used=10000,no_meter=False,restart=False):
        helper=lifecycle_cases.LifecycleTests();self.addCleanup(helper.doCleanups)
        f,b=helper.setup_lifecycle();f.lifecycle=helper;f.meter_writer=b
        with (f.memory/'config.yaml').open('a') as stream:stream.write('  v65_recovery_enabled: true\n')
        request=f.m1_helper.checkpoint_request(f)
        if constraints is not None:request['payload']['user_constraints']=constraints
        if next_action is not None:request['payload']['exact_next_action']=next_action
        saved=f.core.execute('checkpoint_task',request);self.assertTrue(saved['ok'],saved)
        f.saved=saved
        b.sample(f,100000);helper.ok(f,'PostToolUse')
        if restart:
            out=helper.ok(f,'SessionStart',source='startup');f.restart_card=out
        else:
            helper.ok(f,'PreCompact')
            helper.marker(f);b.sample(f,post_used);out=helper.ok(f,'PostCompact')
        f.episode=out['operation_result']['data']['episode']['episode_id']
        f.generation=out['operation_result']['data']['context_generation']
        if no_meter:helper.ok(f,'PostToolUse',transcript_path=str(f.root/'missing-transcript.jsonl'))
        return f

    def request(self,f,**extra):
        return {'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
            'task_run_id':f.identity['task_run_id'],'context_generation':f.generation,
            'episode_id':f.episode,'deadline_ms':10000,**extra}

    def package(self,f,**extra):return f.core.execute('recovery_package',self.request(f,**extra))

    def ledger(self,f):return self.query(f,'SELECT * FROM pm65_recovery_ledger',plane='continuity')[0]

    def test_actual_api_returns_core_without_manifest_or_new_authority_and_accounts_exact_result(self):
        f=self.fresh();before=self.sqlstate(f)['durable']
        with mock.patch.object(f.core,'recovery_input_attestor',{'attest':mock.Mock(side_effect=AssertionError('No input confirmation on package read'))},create=True):
            result=self.package(f)
        self.assertTrue(result['ok'],result)
        data=result['data'];package=data['package']
        self.assertEqual(package['header']['checkpoint_id'],f.saved['data']['checkpoint_id'])
        self.assertEqual(package['core']['exact_next_action'],'Continue missing current batch outputs')
        self.assertFalse(package['request_manifest_included']);self.assertNotIn('request_manifest',data)
        self.assertFalse(data['mutation_ready']);self.assertFalse(data['recovery_complete'])
        self.assertEqual(before,self.sqlstate(f)['durable'])
        row=self.ledger(f);self.assertEqual(row['charged_bytes'],len(f.module.canonical(result).encode())+600)
        self.assertEqual(row['reserved_bytes'],0)
        self.assertEqual(json.loads(row['allowance_json'])['max_bytes'],15360)
        task=self.query(f,'SELECT baseline_required FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]
        self.assertEqual(task['baseline_required'],1)

    def test_repeated_package_is_references_only_but_explicit_redelivery_costs_again(self):
        f=self.fresh();first=self.package(f);self.assertTrue(first['ok'],first)
        second=self.package(f);self.assertTrue(second['ok'],second)
        self.assertTrue(all(isinstance(value,dict) and 'delivered_in' in value for value in second['data']['package']['core'].values()))
        third=self.package(f,redeliver=True,redeliver_reason='Fixture host lost the earlier response')
        self.assertTrue(third['ok'],third)
        self.assertEqual(first['data']['package']['core'],third['data']['package']['core'])
        total=sum(len(f.module.canonical(x).encode())+600 for x in (first,second,third))
        self.assertEqual(self.ledger(f)['charged_bytes'],total)

    def test_mandatory_overflow_returns_no_partial_core_and_preserves_baseline(self):
        f=self.fresh(constraints=['Keep this exact constraint '+str(i)+' x'*50 for i in range(20)],post_used=150000)
        before=self.sqlstate(f)['durable'];result=self.package(f)
        self.assertFalse(result['ok'],result);self.assertEqual(result['error']['code'],'RECOVERY_BUDGET_EXCEEDED')
        self.assertNotIn('package',result['data']);self.assertFalse(result['data']['required_complete'])
        self.assertEqual(before,self.sqlstate(f)['durable'])
        self.assertEqual(self.ledger(f)['charged_bytes'],len(f.module.canonical(result).encode())+600)
        self.assertLessEqual(self.ledger(f)['charged_bytes'],3600)

    def test_missing_identity_foreign_owner_and_unknown_episode_refuse_before_bookkeeping(self):
        f=self.fresh();before=self.sqlstate(f)
        for changes in ({'host_session_key':'codex:foreign'},{'context_generation':0},{'episode_id':'unknown-episode'}):
            result=f.core.execute('recovery_package',self.request(f,**changes))
            self.assertFalse(result['ok'],result);self.assertNotIn('package',result['data'])
            self.assertEqual(before,self.sqlstate(f))
        result=f.core.execute('recovery_package',{k:v for k,v in self.request(f).items() if k!='task_run_id'})
        self.assertFalse(result['ok'],result);self.assertEqual(before,self.sqlstate(f))

    def test_crash_before_accounting_preserves_uncertain_reservation_without_refunding(self):
        f=self.fresh()
        def crash(name,core,details):
            if name=='pm65_package_reserved':raise SystemExit('fixture crash before package body')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):self.package(f)
        finally:f.core.fault_hook=None
        held=self.ledger(f)['reserved_bytes'];self.assertGreater(held,0)
        result=self.package(f);self.assertTrue(result['ok'],result)
        self.assertEqual(self.ledger(f)['reserved_bytes'],held)
        rows=self.query(f,'SELECT state FROM pm65_recovery_deliveries',plane='continuity')
        self.assertEqual(sorted(r['state'] for r in rows),['accounted','reserved'])
        self.assertEqual(self.ledger(f)['charged_bytes'],len(f.module.canonical(result).encode())+600)
        self.assertLessEqual(self.ledger(f)['charged_bytes']+held,15360)

    def test_crash_after_accounting_preserves_charge_and_next_call_returns_references(self):
        f=self.fresh()
        def crash(name,core,details):
            if name=='pm65_package_accounted':raise SystemExit('fixture lost transport after accounting')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):self.package(f)
        finally:f.core.fault_hook=None
        charged=self.ledger(f)['charged_bytes'];self.assertGreater(charged,0)
        result=self.package(f);self.assertTrue(result['ok'],result)
        self.assertIn('delivered_in',result['data']['package']['core']['objective'])
        self.assertEqual(self.ledger(f)['charged_bytes'],charged+len(f.module.canonical(result).encode())+600)

    def test_no_meter_fallback_is_explicit_once_and_labeled_unverified(self):
        f=self.fresh(no_meter=True)
        result=self.package(f,no_meter_core_once=True);self.assertTrue(result['ok'],result)
        budget=result['data']['recovery_budget']
        self.assertEqual(budget['max_bytes'],8192);self.assertEqual(budget['basis'],'unverified_no_meter_core')
        failed=self.package(f,no_meter_core_once=True);self.assertFalse(failed['ok'],failed)
        self.assertNotIn('package',failed['data'])

    def test_fresh_post_episode_sample_recomputes_allowance_without_resetting_old_charge(self):
        f=self.fresh(no_meter=True,constraints=['Preserve '+str(i)+' x'*50 for i in range(20)])
        first=self.package(f);self.assertFalse(first['ok'],first)
        self.assertEqual(first['error']['code'],'RECOVERY_BUDGET_EXCEEDED')
        spent=self.ledger(f)['charged_bytes'];self.assertGreater(spent,0)
        f.meter_writer.sample(f,12000);f.lifecycle.ok(f,'PostToolUse')
        second=self.package(f);self.assertTrue(second['ok'],second)
        self.assertEqual(second['data']['recovery_budget']['basis'],'fresh_occupancy')
        self.assertEqual(second['data']['recovery_budget']['charged_before_bytes'],spent)
        self.assertEqual(self.ledger(f)['charged_bytes'],spent+len(f.module.canonical(second).encode())+600)

    def test_meter_must_be_fresh_after_this_episode_and_capacity_can_only_shrink(self):
        state={'effective_capacity_tokens':128000,'recovery_meter':{'episode_id':'e','available':True,
            'fresh':True,'after_episode':True,'sample':{'window_tokens':475000,'used_tokens':70000,'timestamp_ms':100000}}}
        self.assertEqual(observed_allowance(state,'e',100001).max_bytes,6800)
        self.assertTrue(observed_allowance(state,'other',100001).core_only)
        self.assertTrue(observed_allowance(state,'e',140001).core_only)
        state['recovery_meter']['after_episode']=False
        self.assertTrue(observed_allowance(state,'e',100001).core_only)

    def test_new_input_before_delivery_refuses_and_returns_no_partial_checkpoint(self):
        f=self.fresh();fired=[]
        def steer(name,core,details):
            if name=='pm65_package_composed' and not fired:
                fired.append(True);capture_cases.CaptureTests().observe(f)
        f.core.fault_hook=steer
        try:result=self.package(f)
        finally:f.core.fault_hook=None
        self.assertTrue(fired);self.assertFalse(result['ok'],result)
        self.assertEqual(result['error']['code'],'STALE_DURING_RECOVERY')
        self.assertNotIn('package',result['data']);self.assertFalse(result['data']['mutation_ready'])
        self.assertFalse(result['data']['recovery_accounting_incomplete'])
        self.assertEqual(result['data']['recovery_accounting']['state'],'charged_to_recovery')
        self.assertEqual(self.ledger(f)['charged_bytes'],len(f.module.canonical(result).encode())+600)
        self.assertTrue(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'"))

    def test_explicit_small_reply_budget_is_respected_and_caller_authority_fields_refuse(self):
        f=self.fresh();before=self.sqlstate(f)
        forged=self.package(f,current_input_confirmed=True)
        self.assertFalse(forged['ok']);self.assertEqual(forged['error']['code'],'VALIDATION_ERROR')
        self.assertEqual(before,self.sqlstate(f))
        result=self.package(f,budget={'max_bytes':2048})
        self.assertFalse(result['ok'],result);self.assertEqual(result['error']['code'],'RECOVERY_BUDGET_EXCEEDED')
        self.assertLessEqual(len(f.module.canonical(result).encode()),2048)
        self.assertNotIn('package',result['data'])

    def test_two_api_processes_share_one_recovery_and_second_reply_uses_references(self):
        f=self.fresh();go=f.root/'package-go';children=[];results=[]
        code='''import json,sys,time\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nimport memory_db as L\nimport memory_v61 as V\nrequest=json.loads(sys.stdin.readline())\nPath(sys.argv[4]).write_text("ready")\nuntil=time.monotonic()+10\nwhile not Path(sys.argv[3]).exists():\n if time.monotonic()>until:raise RuntimeError("fixture barrier timeout")\n time.sleep(.01)\nprint(V.canonical(V.Core(L,sys.argv[2],direct_io=True).execute("recovery_package",request)))\n'''
        for i in range(2):
            ready=f.root/('package-ready-'+str(i))
            child=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.db),str(go),str(ready)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1'})
            self.addCleanup(lambda p=child:p.kill() if p.poll() is None else None)
            child.stdin.write(json.dumps(self.request(f))+'\n');child.stdin.flush();children.append((child,ready))
        until=time.monotonic()+10
        while not all(p.exists() for _,p in children):
            self.assertLess(time.monotonic(),until,'fixture processes did not start');time.sleep(.01)
        go.write_text('go')
        for child,_ in children:
            stdout,stderr=child.communicate(timeout=20);self.assertEqual(child.returncode,0,stderr)
            result=json.loads(stdout);self.assertTrue(result['ok'],result);results.append(result)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_recovery_ledger',plane='continuity')),1)
        self.assertEqual(sum(isinstance(x['data']['package']['core']['objective'],str) for x in results),1)
        self.assertEqual(self.ledger(f)['charged_bytes'],sum(len(f.module.canonical(x).encode())+600 for x in results))

    def seeded_recovery(self):
        seed=context_cases.Context05CTests();self.addCleanup(seed.doCleanups);f=seed.seeded()
        helper=recovery_cases.FullRecoveryTests();self.addCleanup(helper.doCleanups);helper.ready(f)
        with (f.memory/'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  v65_recovery_enabled: true\n')
        saved=f.core.execute('checkpoint_task',helper.checkpoint_request(f));self.assertTrue(saved['ok'],saved)
        ep=episode_cases.EpisodeStoreTests();self.addCleanup(ep.doCleanups)
        f.watch={k:f.identity2[k] for k in ('project_id','store_epoch','host_session_key','agent_id')}
        f.watch['task_run_id']=f.identity['task_run_id'];key=f.module.digest(list(f.watch.values()));f.watch['watch_key']=key
        with ep.tx(f) as conn:
            conn.execute('INSERT INTO pm65_watch(watch_key,project_id,store_epoch,host_session_key,agent_id,task_run_id,state_json,updated_ms) VALUES(?,?,?,?,?,?,?,?)',
                (key,*[f.watch[k] for k in ('project_id','store_epoch','host_session_key','agent_id','task_run_id')],'{}',100))
        decision,request=ep.confirmed(f);reset=f.core.execute('context_reset',request);self.assertTrue(reset['ok'],reset)
        f.episode=decision['reset_episode_ids'][0];f.generation=1
        with ep.tx(f) as conn:
            record_reset(conn,key,f.episode,reset,now_ms=102)
            state=json.loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()[0])
            state['recovery_meter']={'episode_id':f.episode,'available':True,'fresh':True,'after_episode':True,
                'sample':{'window_tokens':475000,'used_tokens':50000,'timestamp_ms':f.core.now()}}
            conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?',(json.dumps(state),key))
        f.saved=saved
        return f

    def test_optional_saved_record_is_scoped_and_mandatory_policies_stay_out(self):
        f=self.seeded_recovery()
        result=self.package(f,query='Optional exact source used by this workflow')
        self.assertTrue(result['ok'],result)
        items=result['data']['package']['permanent']
        self.assertEqual([x['reference']['id'] for x in items],['KNOWLEDGE-A'])
        self.assertLessEqual(len(items[0]['summary'].encode()),600)
        self.assertNotIn('POLICY-A',json.dumps(result['data']['package']))

    def server_tools(self,f,compact):
        helper=health_cases.HealthAPITests();self.addCleanup(helper.doCleanups)
        server=helper.server(f);registered={}
        def register(**metadata):
            def decorate(fn):registered[metadata['name']]=fn;return fn
            return decorate
        server._register_v61_tools(register,compact=compact)
        return server,registered

    def test_compact_MCP_tool_returns_exact_accounted_bytes_without_late_diagnostics(self):
        f=self.fresh();server,registered=self.server_tools(f,True)
        native=ContextVar('s5-package-request');token=native.set(SimpleNamespace(
            meta={'x-codex-turn-metadata':{'thread_id':'m1-fixture-chat','turn_id':'fixture-turn'}},session=object()))
        self.addCleanup(native.reset,token)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',native):
            output=asyncio.run(registered['memory_recovery_package'](self.request(f),str(f.root)))
        self.assertEqual(len(output.content),1);self.assertEqual(output.content[0].type,'text')
        encoded=output.content[0].text;result=json.loads(encoded);self.assertTrue(result['ok'],result)
        self.assertEqual(self.ledger(f)['charged_bytes'],len(encoded.encode())+600)
        self.assertNotIn('native_confirmation_reason',result['data'])
        self.assertNotIn('memory_health',result['data'])

    def test_unqualified_response_format_cannot_bypass_gate_through_generic_call(self):
        f=self.fresh();server,registered=self.server_tools(f,False);before=self.sqlstate(f)
        calls=[registered['memory_recovery_package'](self.request(f),str(f.root)),
               registered['memory_call']('recovery_package',self.request(f),str(f.root)),
               server.invoke_native(str(f.root),'recovery_package',self.request(f))]
        for call in calls:
            result=asyncio.run(call);self.assertFalse(result['ok'],result)
            self.assertEqual(result['error']['code'],'CAPABILITY_UNAVAILABLE')
        self.assertEqual(before,self.sqlstate(f))


if __name__=='__main__':unittest.main()
