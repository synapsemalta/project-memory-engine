# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Persistent recovery accounting in disposable stores; no native delivery claim."""
import dataclasses
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import time
import unittest
import uuid
from test_v620_m1 import M1Fixture,SCRIPTS
import test_v650_episode_store as episode_cases
from memory_v65_episode_store import persist,read_cursor,record_reset
from memory_v65_episodes import observe
from memory_v65_recovery_budget import allowance,RecoveryBudgetExceeded,no_meter_core_allowance
from memory_v65_recovery_store import (
    account,cancel_unsent,close,inspect,open_recovery,references,request_core_fallback,
    reserve,resize_reserved,update_allowance)


class RecoveryStoreTests(M1Fixture):
    def fresh(self,current=None,*,acknowledge=True):
        helper=episode_cases.EpisodeStoreTests();self.addCleanup(helper.doCleanups)
        f=helper.setup_episode();decision,request=helper.confirmed(f)
        f.helper=helper;f.key=f.watch['watch_key'];f.episode_id=decision['reset_episode_ids'][0]
        f.generation=1;f.allowance=current or allowance(475000,50000,occupancy_fresh=True,meter_available=True)
        if acknowledge:
            result=f.core.execute('context_reset',request);self.assertTrue(result['ok'],result)
            with helper.tx(f) as conn:
                record_reset(conn,f.key,f.episode_id,result,now_ms=102)
                out=open_recovery(conn,f.key,f.episode_id,1,f.allowance,now_ms=103)
            f.rid=out['recovery_id']
        return f

    def tx(self,f,commit=True):return f.helper.tx(f,commit)
    def args(self,f):return (f.key,f.rid,f.generation)
    def state(self,f):
        with self.tx(f) as conn:return inspect(conn,*self.args(f))

    def send(self,f,text,*,kind='tool',operation='recovery_package',refs=None,limit=None,delivery_id=None):
        did=delivery_id or str(uuid.uuid4())
        with self.tx(f) as conn:
            reserve(conn,*self.args(f),did,operation,kind=kind,
                    payload_bytes=len(text.encode('utf-8')) if limit is None else limit,now_ms=104)
            result=account(conn,*self.args(f),did,text,content_refs=refs,now_ms=105)
        return did,result

    def ref(self,text='next action'):
        return {'kind':'checkpoint_field','checkpoint_id':'CP-fixture','field':'exact_next_action',
                'sha256':hashlib.sha256(text.encode()).hexdigest()}

    def test_only_acknowledged_exact_reset_can_open_and_replay_never_resets_charges(self):
        f=self.fresh(acknowledge=False);before=self.sqlstate(f)
        with self.assertRaisesRegex(ValueError,'acknowledged reset'):
            with self.tx(f) as conn:open_recovery(conn,f.key,f.episode_id,1,f.allowance,now_ms=103)
        self.assertEqual(before,self.sqlstate(f))
        f=self.fresh();self.send(f,'saved card',kind='card');before=self.sqlstate(f)
        with self.tx(f) as conn:
            replay=open_recovery(conn,f.key,f.episode_id,1,allowance(),now_ms=200)
        self.assertEqual(replay['charged_bytes'],210);self.assertEqual(before,self.sqlstate(f))
        with self.assertRaisesRegex(ValueError,'generation or owner'):
            with self.tx(f) as conn:open_recovery(conn,f.key,f.episode_id,2,f.allowance,now_ms=201)
        self.assertEqual(before,self.sqlstate(f))

    def test_R1_card_package_prepare_and_two_expansions_have_one_persistent_total(self):
        f=self.fresh();self.send(f,'c'*1900,kind='card',operation='hook_card')
        for operation,length in [('recovery_package',8000),('prepare_context',9000),
                                 ('expand_records',3000),('search_memory',4000)]:
            self.send(f,'x'*length,operation=operation)
        state=self.state(f);self.assertEqual(state['charged_bytes'],28500)
        self.assertEqual(state['remaining_bytes'],0);self.assertEqual(state['reserved_bytes'],0)
        before=self.sqlstate(f)
        with self.assertRaises(RecoveryBudgetExceeded):self.send(f,'one more')
        self.assertEqual(before,self.sqlstate(f))

    def test_reservation_survives_restart_and_cannot_be_refunded_as_a_sent_reply(self):
        f=self.fresh();did=str(uuid.uuid4())
        with self.tx(f) as conn:
            reserve(conn,*self.args(f),did,'resume_task',kind='tool',payload_bytes=5000,now_ms=104)
        # Independent connections observe the same held budget after a lost process.
        self.assertEqual(self.state(f)['reserved_bytes'],5600)
        before=self.sqlstate(f)
        with self.tx(f) as conn:
            replay=reserve(conn,*self.args(f),did,'resume_task',kind='tool',payload_bytes=5000,now_ms=105)
        self.assertTrue(replay['replayed_reservation']);self.assertEqual(before,self.sqlstate(f))
        with self.assertRaisesRegex(ValueError,'Unresolved delivery'):
            with self.tx(f) as conn:close(conn,*self.args(f),reason='ended',evidence={},now_ms=106)
        with self.tx(f) as conn:account(conn,*self.args(f),did,'x'*4000,now_ms=107)
        self.assertEqual(self.state(f)['reserved_bytes'],0);self.assertEqual(self.state(f)['charged_bytes'],4600)
        with self.assertRaisesRegex(ValueError,'unsent reservation'):
            with self.tx(f) as conn:cancel_unsent(conn,*self.args(f),did,reason='too late',now_ms=108)

    def test_accounting_retry_is_idempotent_but_a_second_send_is_charged_again(self):
        f=self.fresh();text='日本語 🙂';ref=self.ref(text)
        did,first=self.send(f,text,refs=[ref]);before=self.sqlstate(f)
        with self.tx(f) as conn:replay=account(conn,*self.args(f),did,text,content_refs=[ref],now_ms=200)
        self.assertTrue(replay['replayed_accounting']);self.assertEqual(before,self.sqlstate(f))
        self.assertFalse(first['host_delivery_confirmed'])
        self.send(f,text,refs=[ref]);self.assertEqual(self.state(f)['charged_bytes'],first['charged_bytes']*2)
        with self.tx(f) as conn:
            found=references(conn,*self.args(f),[ref]);self.assertEqual(found[0]['delivered_in'],did)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_recovery_content',plane='continuity')),1)

    def test_R8_reference_only_reply_still_costs_bytes_and_cannot_reuse_send_identity(self):
        f=self.fresh();did,_=self.send(f,'next action',refs=[self.ref()])
        with self.tx(f) as conn:refs=references(conn,*self.args(f),[self.ref()])
        body=json.dumps({'references':refs},ensure_ascii=False);prior=self.state(f)['charged_bytes']
        self.send(f,body);self.assertEqual(self.state(f)['charged_bytes'],prior+len(body.encode())+600)
        with self.assertRaisesRegex(ValueError,'already settled'):
            with self.tx(f) as conn:
                reserve(conn,*self.args(f),did,'recovery_package',kind='tool',payload_bytes=11,now_ms=110)

    def test_changed_reply_invalid_reference_or_oversized_payload_never_changes_totals(self):
        f=self.fresh();did,_=self.send(f,'a',refs=[self.ref('a')]);before=self.sqlstate(f)
        for body,refs in [('b',[self.ref('b')]),('a',[{'bad':'reference'}])]:
            with self.assertRaises(ValueError):
                with self.tx(f) as conn:account(conn,*self.args(f),did,body,content_refs=refs,now_ms=200)
            self.assertEqual(before,self.sqlstate(f))
        with self.assertRaisesRegex(ValueError,'reserved payload limit'):self.send(f,'too large',limit=2)
        self.assertEqual(before,self.sqlstate(f))

    def test_account_and_content_refs_roll_back_together_after_an_interruption(self):
        f=self.fresh();did=str(uuid.uuid4())
        with self.tx(f) as conn:
            reserve(conn,*self.args(f),did,'recovery_package',kind='tool',payload_bytes=100,now_ms=104)
        before=self.sqlstate(f)
        with self.tx(f,commit=False) as conn:account(conn,*self.args(f),did,'next action',content_refs=[self.ref()],now_ms=105)
        self.assertEqual(before,self.sqlstate(f))
        with self.tx(f) as conn:account(conn,*self.args(f),did,'next action',content_refs=[self.ref()],now_ms=106)
        self.assertEqual(self.state(f)['charged_bytes'],611)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_recovery_content',plane='continuity')),1)

    def test_capacity_drop_keeps_old_charges_and_reservations_and_refuses_delivery(self):
        f=self.fresh();self.send(f,'x'*7000)
        did=str(uuid.uuid4())
        with self.tx(f) as conn:
            reserve(conn,*self.args(f),did,'expand_records',kind='tool',payload_bytes=1000,now_ms=110)
            out=update_allowance(conn,*self.args(f),allowance(128000,70000,occupancy_fresh=True,meter_available=True),expected_revision=0,now_ms=111)
        self.assertEqual(out['allowance']['max_bytes'],6800);self.assertEqual(out['overdrawn_bytes'],2400)
        self.assertEqual(out['remaining_bytes'],0);before=self.sqlstate(f)
        with self.assertRaises(RecoveryBudgetExceeded):
            with self.tx(f) as conn:account(conn,*self.args(f),did,'small',now_ms=112)
        self.assertEqual(before,self.sqlstate(f))
        with self.assertRaisesRegex(ValueError,'current revision'):
            with self.tx(f) as conn:update_allowance(conn,*self.args(f),f.allowance,expected_revision=0,now_ms=113)
        self.assertEqual(before,self.sqlstate(f))

    def test_R6_one_time_no_meter_core_keeps_previous_charges(self):
        f=self.fresh(allowance());self.send(f,'c'*1000,kind='card')
        with self.tx(f) as conn:out=request_core_fallback(conn,*self.args(f),now_ms=110)
        self.assertEqual(out['allowance']['max_bytes'],8192);self.assertEqual(out['remaining_bytes'],6992)
        self.assertEqual(out['charged_bytes'],1200);self.assertTrue(out['core_fallback_used'])
        before=self.sqlstate(f)
        with self.assertRaisesRegex(ValueError,'already requested'):
            with self.tx(f) as conn:request_core_fallback(conn,*self.args(f),now_ms=111)
        with self.assertRaisesRegex(ValueError,'one-time fallback'):
            with self.tx(f) as conn:update_allowance(conn,*self.args(f),no_meter_core_allowance(allowance()),expected_revision=1,now_ms=112)
        self.assertEqual(before,self.sqlstate(f))

    def test_foreign_watch_generation_and_forged_allowance_are_refused_without_writes(self):
        f=self.fresh();before=self.sqlstate(f)
        for key,gen in [('foreign',1),(f.key,2)]:
            with self.assertRaisesRegex(ValueError,'different watch or generation'):
                with self.tx(f) as conn:reserve(conn,key,f.rid,gen,'bad','resume_task',kind='tool',payload_bytes=100,now_ms=110)
        with self.assertRaisesRegex(ValueError,'capacity and observation'):
            with self.tx(f) as conn:
                update_allowance(conn,*self.args(f),dataclasses.replace(f.allowance,max_bytes=1048576),expected_revision=0,now_ms=111)
        self.assertEqual(before,self.sqlstate(f))

    def test_exact_unsent_cancellation_releases_only_its_reservation(self):
        f=self.fresh();ids=[str(uuid.uuid4()) for _ in range(2)]
        with self.tx(f) as conn:
            for did in ids:reserve(conn,*self.args(f),did,'search_memory',kind='tool',payload_bytes=1000,now_ms=110)
            cancel_unsent(conn,*self.args(f),ids[0],reason='builder failed before reply existed',now_ms=111)
        self.assertEqual(self.state(f)['reserved_bytes'],1600);self.assertEqual(self.state(f)['charged_bytes'],0)
        with self.assertRaises(ValueError):
            with self.tx(f) as conn:cancel_unsent(conn,*self.args(f),ids[0],reason='repeated',now_ms=112)

    def test_preflight_estimate_can_change_only_before_delivery_with_exact_old_limit(self):
        f=self.fresh();did=str(uuid.uuid4())
        with self.tx(f) as conn:
            reserve(conn,*self.args(f),did,'prepare_context',kind='tool',payload_bytes=1000,now_ms=110)
            resize_reserved(conn,*self.args(f),did,expected_limit=1000,payload_bytes=2000,now_ms=111)
        self.assertEqual(self.state(f)['reserved_bytes'],2600);before=self.sqlstate(f)
        with self.assertRaises(ValueError):
            with self.tx(f) as conn:resize_reserved(conn,*self.args(f),did,expected_limit=1000,payload_bytes=3000,now_ms=112)
        self.assertEqual(before,self.sqlstate(f))
        with self.tx(f) as conn:account(conn,*self.args(f),did,'complete baseline',now_ms=113)
        with self.assertRaises(ValueError):
            with self.tx(f) as conn:resize_reserved(conn,*self.args(f),did,expected_limit=2000,payload_bytes=2500,now_ms=114)

    def test_error_responses_are_charged_and_closure_invalidates_content_references(self):
        f=self.fresh();did,_=self.send(f,'next action',refs=[self.ref()])
        error=json.dumps({'ok':False,'error':{'code':'RECOVERY_BUDGET_EXCEEDED'}})
        self.send(f,error,operation='refused_read')
        self.assertEqual(self.state(f)['charged_bytes'],611+len(error.encode())+600)
        with self.tx(f) as conn:out=close(conn,*self.args(f),reason='ended',evidence={'reason':'explicit fixture end'},now_ms=112)
        self.assertEqual(out['state'],'ended');self.assertFalse(out['mutation_ready'])
        with self.assertRaisesRegex(ValueError,'closed'):
            with self.tx(f) as conn:references(conn,*self.args(f),[self.ref()])
        # This accounting helper never changes the durable task readiness guard.
        task=self.query(f,'SELECT baseline_required FROM pm_task_runs WHERE task_run_id=?',(f.watch['task_run_id'],))[0]
        self.assertEqual(task['baseline_required'],1)

    def test_changed_field_hash_or_record_version_is_never_a_delivered_reference(self):
        f=self.fresh();field=self.ref()
        record={'kind':'record','record_kind':'decision','id':'DEC-test','version':1,'sha256':'a'*64}
        request={'kind':'request','id':'REQ-test','record_version':1,'manifest_sha256':'b'*64}
        self.send(f,'fixture encoded content',refs=[field,record,request])
        with self.tx(f) as conn:
            self.assertEqual(len(references(conn,*self.args(f),[field,record,request])),3)
            self.assertEqual(references(conn,*self.args(f),[
                {**field,'sha256':'c'*64},{**record,'version':2},{**request,'record_version':2}]),[])

    def test_corrupt_totals_refuse_and_callers_cannot_skip_a_transaction(self):
        f=self.fresh();self.send(f,'x');before=self.sqlstate(f)
        with self.assertRaisesRegex(ValueError,'totals disagree'):
            with self.tx(f) as conn:
                conn.execute('UPDATE pm65_recovery_ledger SET charged_bytes=charged_bytes+1 WHERE recovery_id=?',(f.rid,))
                inspect(conn,*self.args(f))
        self.assertEqual(before,self.sqlstate(f))
        import sqlite3
        with contextlib.closing(sqlite3.connect(f.memory/'runtime/continuity.sqlite')) as conn:
            self.assertFalse(conn.in_transaction)
            with self.assertRaisesRegex(ValueError,'Caller transaction'):
                reserve(conn,*self.args(f),'no-transaction','search_memory',kind='tool',payload_bytes=5,now_ms=120)
        self.assertEqual(before,self.sqlstate(f))

    def test_new_episode_supersedes_old_budget_and_never_inherits_old_references(self):
        f=self.fresh();self.send(f,'next action',refs=[self.ref()]);old=f.rid
        with self.tx(f) as conn:cursor=read_cursor(conn,f.key)
        for n,name in enumerate(('PostToolUse','PreCompact','PostCompact'),start=110):
            decision=observe(cursor,{'event':name,'turn_id':'fixture-turn','trigger':'auto'},
                             {},watch_key=f.key,now_ms=n)
            reservations={}
            if decision['reset_episode_ids']:
                episode=decision['episodes'][0];request=f.helper.reservation(f,episode)
                request.update(context_generation=1,previous_context_generation=1)
                reservations[episode['episode_id']]=request
            with self.tx(f) as conn:persist(conn,f.key,cursor,decision,reservations,now_ms=n)
            cursor=decision['state']
        self.assertEqual(len(decision['reset_episode_ids']),1)
        result=f.core.execute('context_reset',request);self.assertTrue(result['ok'],result)
        with self.tx(f) as conn:
            eid=decision['reset_episode_ids'][0];record_reset(conn,f.key,eid,result,now_ms=114)
            new=open_recovery(conn,f.key,eid,2,f.allowance,now_ms=115)
            self.assertEqual(inspect(conn,f.key,old,1)['state'],'superseded')
            self.assertEqual(new['charged_bytes'],0)
            self.assertEqual(references(conn,f.key,new['recovery_id'],2,[self.ref()]),[])
            with self.assertRaisesRegex(ValueError,'closed'):references(conn,f.key,old,1,[self.ref()])

    def test_concurrent_processes_cannot_oversubscribe_one_allowance(self):
        f=self.fresh(allowance(200000,50000,occupancy_fresh=True,meter_available=True))
        code='''import json,sqlite3,sys,time\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nfrom memory_v65_recovery_store import reserve\nfrom memory_v65_recovery_budget import RecoveryBudgetExceeded\nargs=json.loads(sys.stdin.readline())\nPath(sys.argv[4]).write_text("ready")\nuntil=time.monotonic()+10\nwhile not Path(sys.argv[3]).exists():\n if time.monotonic()>until:raise RuntimeError("fixture barrier timeout")\n time.sleep(.01)\nwith sqlite3.connect(sys.argv[2],timeout=10) as conn:\n conn.execute("PRAGMA foreign_keys=ON");conn.execute("BEGIN IMMEDIATE")\n try:\n  result=reserve(conn,*args,"recovery_package",kind="tool",payload_bytes=8000,now_ms=120)\n except RecoveryBudgetExceeded as error:\n  conn.rollback();result={"error":error.code}\n else:conn.commit()\n print(json.dumps(result))\n'''
        go=f.root/'recovery-go';processes=[];results=[]
        for i in range(2):
            ready=f.root/('recovery-ready-'+str(i))
            child=subprocess.Popen([sys.executable,'-B','-c',code,str(SCRIPTS),str(f.memory/'runtime/continuity.sqlite'),str(go),str(ready)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1'})
            self.addCleanup(lambda p=child:p.kill() if p.poll() is None else None)
            child.stdin.write(json.dumps([*self.args(f),str(uuid.uuid4())])+'\n');child.stdin.flush();processes.append((child,ready))
        until=time.monotonic()+10
        while not all(p.exists() for _,p in processes):
            self.assertLess(time.monotonic(),until,'fixture processes did not start');time.sleep(.01)
        go.write_text('go')
        for child,_ in processes:
            stdout,stderr=child.communicate(timeout=20);self.assertEqual(child.returncode,0,stderr)
            results.append(json.loads(stdout))
        self.assertEqual(sum('delivery_id' in x for x in results),1)
        self.assertEqual(sum(x.get('error')=='RECOVERY_BUDGET_EXCEEDED' for x in results),1)
        state=self.state(f);self.assertEqual(state['reserved_bytes'],8600);self.assertEqual(state['remaining_bytes'],3400)


if __name__=='__main__':unittest.main()
