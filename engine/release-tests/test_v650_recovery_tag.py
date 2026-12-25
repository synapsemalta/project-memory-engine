# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""R1 uses real disposable API reads, including post-preparation expansions."""
import copy
import json
import unittest
import uuid
from test_v620_m1 import M1Fixture
import test_v650_recovery_guard as guard_cases
import test_v650_recovery_card as card_cases
import test_v650_recovery_end as end_cases
import test_v620_m2_capture as capture_cases
import test_v620_m2_source_commit as source_cases
import test_v650_episode_store as episode_cases
import test_v650_recovery_package as package_cases


class RecoveryTagTests(M1Fixture):
    def fresh(self,seeded=False):
        h=guard_cases.RecoveryReadGuardTests();self.addCleanup(h.doCleanups)
        if seeded:
            helper=package_cases.RecoveryPackageTests();self.addCleanup(helper.doCleanups)
            f=helper.seeded_recovery();f.package_helper=helper
        else:f=h.fresh();h.larger_window_fixture(f)
        f.guard=h
        return f

    def ledger(self,f):return f.guard.ledger(f)

    def expand(self,f,cid,**extra):
        r=f.guard.base(f,context_id=cid,active_request_ref=f.saved['data']['active_request_ref'],
            recovery_episode_id=f.episode,refs=[],max_records=0)
        r.update(extra)
        return f.core.execute('expand_records',r)

    def prepared(self,f):
        out=f.guard.prepare(f);self.assertTrue(out['ok'],out)
        return out['data']['context_id']

    def test_R1_card_package_prepare_and_two_actual_expansions_share_one_allowance(self):
        f=self.fresh();f.meter_writer.sample(f,10000,window=475000)
        card=card_cases.RecoveryCardTests().card(f)
        total=len(card['message'].encode())+200
        results=[f.package_helper.package(f)]
        results.append(f.guard.prepare(f,recovery_episode_id=f.episode))
        for result in results:self.assertTrue(result['ok'],result)
        cid=results[-1]['data']['context_id']
        for _ in range(2):
            out=self.expand(f,cid);self.assertTrue(out['ok'],out)
            self.assertEqual(out['data']['superset_of'],cid)
            self.assertFalse(out['data']['recovery_budget']['recovery_open'])
            self.assertTrue(out['data']['recovery_budget']['explicit_episode_accounting'])
            cid=out['data']['context_id'];results.append(out)
        for result in results:
            budget=result['data']['recovery_budget']
            self.assertEqual(budget['charged_before_bytes'],total)
            self.assertEqual(budget['payload_limit'],budget['max_bytes']-total-600)
            total+=len(f.module.canonical(result).encode())+600
        row=self.ledger(f)
        self.assertEqual(row['charged_bytes'],total);self.assertEqual(row['reserved_bytes'],0)
        self.assertEqual(row['state'],'prepared');self.assertLessEqual(total,json.loads(row['allowance_json'])['max_bytes'])
        self.assertEqual(len({x['data']['recovery_budget']['recovery_id'] for x in results}),1)
        self.assertEqual(len(self.query(f,'SELECT * FROM pm65_recovery_deliveries',plane='continuity')),5)

    def test_untagged_expansion_still_uses_ordinary_budget_without_refilling_old_ledger(self):
        f=self.fresh();cid=self.prepared(f);before=self.ledger(f)
        r=f.guard.base(f,context_id=cid,active_request_ref=f.saved['data']['active_request_ref'],refs=[],max_records=0)
        out=f.core.execute('expand_records',r);self.assertTrue(out['ok'],out)
        self.assertNotIn('recovery_budget',out['data']);self.assertEqual(before,self.ledger(f))
        tagged=self.expand(f,cid);self.assertTrue(tagged['ok'],tagged)
        self.assertEqual(tagged['data']['recovery_budget']['charged_before_bytes'],before['charged_bytes'])

    def test_tag_cannot_select_foreign_scope_old_generation_or_missing_identity(self):
        f=self.fresh();cid=self.prepared(f);before=self.sqlstate(f)
        changes=[{'agent_id':'other-fixture'},{'context_generation':0},{'recovery_episode_id':'unknown'},
            {'store_epoch':str(uuid.uuid4())},{'task_run_id':None},{'active_request_ref':None},
            {'prepared_ref':f.saved['data']['active_request_ref']},{'allow_pending_recovery_delivery':True}]
        for extra in changes:
            with self.subTest(extra=extra):
                out=self.expand(f,cid,**extra);self.assertFalse(out['ok'],out)
                self.assertEqual(before,self.sqlstate(f));self.assertNotIn('records',out['data'])

    def test_tag_without_watch_table_or_exact_watch_row_cannot_use_normal_budgets(self):
        for table_exists in (False,True):
            with self.subTest(table_exists=table_exists):
                h=source_cases.SourceCommitTests();self.addCleanup(h.doCleanups);f=h.ready()
                with (f.memory/'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  v65_recovery_enabled: true\n')
                if table_exists:
                    ep=episode_cases.EpisodeStoreTests();self.addCleanup(ep.doCleanups)
                    with ep.tx(f):pass
                before=self.sqlstate(f)
                r={**h.prepare_request(f),'recovery_episode_id':str(uuid.uuid4())}
                out=f.core.execute('prepare_context',r)
                self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'RECOVERY_REQUIRED')
                self.assertEqual(before,self.sqlstate(f));self.assertNotIn('request_manifest',out['data'])

    def test_new_input_refuses_tag_without_using_saved_request_as_current_authority(self):
        f=self.fresh();cid=self.prepared(f)
        capture_cases.CaptureTests().observe(f);before=self.sqlstate(f)
        out=self.expand(f,cid);self.assertFalse(out['ok'],out)
        self.assertEqual(out['error']['code'],'REQUEST_CAPTURE_PENDING')
        self.assertEqual(before,self.sqlstate(f));self.assertNotIn('records',out['data'])

    def test_end_after_preparation_preserves_baseline_and_permanently_ends_tagged_reads(self):
        f=self.fresh();cid=self.prepared(f);before=self.ledger(f)
        h=end_cases.RecoveryEndTests();request=h.request(f)
        out=f.core.execute('recovery_end',request);self.assertTrue(out['ok'],out)
        row=self.ledger(f);self.assertEqual(row['state'],'ended')
        self.assertEqual(row['charged_bytes'],before['charged_bytes'])
        self.assertTrue(json.loads(row['close_evidence_json'])['baseline_recovered'])
        self.assertEqual(self.query(f,'SELECT baseline_required FROM pm_task_runs')[0]['baseline_required'],0)
        after=self.sqlstate(f);denied=self.expand(f,cid);self.assertFalse(denied['ok'],denied)
        self.assertEqual(after,self.sqlstate(f))

    def test_explicit_end_before_prepare_does_not_allow_tagged_normal_budget_fallback(self):
        f=self.fresh();h=end_cases.RecoveryEndTests()
        self.assertTrue(f.core.execute('recovery_end',h.request(f))['ok'])
        before=self.sqlstate(f);out=f.guard.prepare(f,recovery_episode_id=f.episode)
        self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))
        self.assertEqual(self.ledger(f)['state'],'ended')

    def test_insufficient_tag_budget_registers_no_context_and_charges_diagnostic(self):
        f=self.fresh();cid=self.prepared(f);before=self.query(f,'SELECT * FROM pm_contexts')
        spent=self.ledger(f)['charged_bytes']
        out=self.expand(f,cid,budget={'max_bytes':2048});self.assertFalse(out['ok'],out)
        self.assertEqual(before,self.query(f,'SELECT * FROM pm_contexts'))
        self.assertEqual(self.ledger(f)['charged_bytes'],spent+len(f.module.canonical(out).encode())+600)
        self.assertEqual(self.ledger(f)['state'],'prepared')

    def test_new_compaction_invalidates_old_tag_without_billing_new_episode(self):
        f=self.fresh();cid=self.prepared(f)
        f.meter_writer.sample(f,120000);f.lifecycle.ok(f,'PostToolUse','new-activity')
        f.lifecycle.ok(f,'PreCompact','next-pre');f.lifecycle.marker(f)
        f.meter_writer.sample(f,12000);f.lifecycle.ok(f,'PostCompact','next-post')
        before=self.sqlstate(f);out=self.expand(f,cid);self.assertFalse(out['ok'],out)
        self.assertEqual(before,self.sqlstate(f));self.assertNotIn('records',out['data'])

    def test_full_expansion_is_not_confused_with_package_summary_and_repeats_use_exact_reference(self):
        f=self.fresh(seeded=True)
        package=f.package_helper.package(f,query='Optional exact source used by this workflow')
        self.assertTrue(package['ok'],package);cid=self.prepared(f)
        ref=package['data']['package']['permanent'][0]['reference']
        source={'kind':ref['record_kind'],'id':ref['id'],'version':ref['version']}
        first=self.expand(f,cid,refs=[source],max_records=1);self.assertTrue(first['ok'],first)
        self.assertIn('content',first['data']['records'][0]['record'])
        second=self.expand(f,first['data']['context_id'],refs=[source],max_records=1)
        self.assertTrue(second['ok'],second);record=second['data']['records'][0]['record']
        self.assertNotIn('content',record);self.assertEqual(record['reference']['kind'],'record_content')
        self.assertEqual(record['delivered_in'],first['data']['recovery_budget']['delivery_id'])
        self.assertTrue(record['full_record_delivered'])

    def test_late_accounting_failure_cannot_authorize_another_expansion(self):
        f=self.fresh();cid=self.prepared(f)
        def fail(name,core,details):
            if name=='pm65_read_response_reserved':raise ValueError('Fixture failed before delivery accounting')
        f.core.fault_hook=fail
        try:failed=self.expand(f,cid)
        finally:f.core.fault_hook=None
        self.assertFalse(failed['ok'],failed);historical=failed['data']['historical_context_id']
        before=self.query(f,'SELECT * FROM pm_contexts')
        r=f.guard.base(f,context_id=historical,active_request_ref=f.saved['data']['active_request_ref'],refs=[],max_records=0)
        out=f.core.execute('expand_records',r)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'RECOVERY_DELIVERY_INCOMPLETE')
        self.assertEqual(before,self.query(f,'SELECT * FROM pm_contexts'))

    def test_prepared_allowance_can_shrink_but_cannot_be_refilled_by_larger_capacity(self):
        f=self.fresh();cid=self.prepared(f);original=json.loads(self.ledger(f)['allowance_json'])['max_bytes']
        helper=episode_cases.EpisodeStoreTests();self.addCleanup(helper.doCleanups)
        def capacity(n):
            with helper.tx(f) as conn:
                key,raw=conn.execute('SELECT watch_key,state_json FROM pm65_watch').fetchone()
                state=json.loads(raw);state['effective_capacity_tokens']=n
                state['context_capacity_tokens']=n   # 6.7.1: recovery reads the chat's real room first
                state['recovery_meter']['sample']['window_tokens']=n
                conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?',(json.dumps(state),key))
        capacity(1000000)
        out=self.expand(f,cid);self.assertTrue(out['ok'],out)
        self.assertEqual(out['data']['recovery_budget']['max_bytes'],original)
        capacity(100000);before=self.query(f,'SELECT * FROM pm_contexts')
        refused=self.expand(f,cid);self.assertFalse(refused['ok'],refused)
        self.assertEqual(before,self.query(f,'SELECT * FROM pm_contexts'))
        row=self.ledger(f);self.assertEqual(json.loads(row['allowance_json'])['max_bytes'],6000)
        self.assertGreater(row['charged_bytes'],6000)
        self.assertFalse(refused['data']['recovery_accounting']['combined_traffic_within_allowance'])

    def recovered_source(self):
        # Actual source fixture after a recorded compaction; host input and
        # compaction evidence are synthetic fixture callbacks, never native.
        h=source_cases.SourceCommitTests();self.addCleanup(h.doCleanups);f=h.ready()
        with (f.memory/'config.yaml').open('a') as stream:stream.write('\ncontinuity:\n  v65_recovery_enabled: true\n')
        ep=episode_cases.EpisodeStoreTests();self.addCleanup(ep.doCleanups)
        f.watch={k:f.identity2[k] for k in ('project_id','store_epoch','host_session_key','agent_id')}
        f.watch['task_run_id']=f.identity['task_run_id'];key=f.module.digest(list(f.watch.values()));f.watch['watch_key']=key
        with ep.tx(f) as conn:
            conn.execute('INSERT INTO pm65_watch(watch_key,project_id,store_epoch,host_session_key,agent_id,task_run_id,state_json,updated_ms) VALUES(?,?,?,?,?,?,?,?)',
                (key,*[f.watch[k] for k in ('project_id','store_epoch','host_session_key','agent_id','task_run_id')],'{}',100))
        decision,request=ep.confirmed(f);reset=f.core.execute('context_reset',request);self.assertTrue(reset['ok'],reset)
        f.episode=decision['reset_episode_ids'][0];f.generation=1;f.identity['context_generation']=1
        with ep.tx(f) as conn:
            episode_cases.record_reset(conn,key,f.episode,reset,now_ms=102)
            state=json.loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()[0])
            state['recovery_meter']={'episode_id':f.episode,'available':True,'fresh':True,'after_episode':True,
                'sample':{'window_tokens':1000000,'used_tokens':10000,'timestamp_ms':f.core.now()}}
            conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?',(json.dumps(state),key))
        f.guard=guard_cases.RecoveryReadGuardTests();self.addCleanup(f.guard.doCleanups)
        f.saved={'data':{'active_request_ref':h.current(f)['ref']}}
        return f,h

    def test_failed_delivery_context_cannot_commit_source_but_last_delivered_context_can(self):
        # This is an actual source transaction on a disposable store. Host input
        # and compaction evidence are synthetic fixture callbacks, never native.
        f,h=self.recovered_source();cid=self.prepared(f)
        def fail(name,core,details):
            if name=='pm65_read_response_reserved':raise ValueError('Fixture accounting failure')
        f.core.fault_hook=fail
        try:failed=self.expand(f,cid)
        finally:f.core.fault_hook=None
        self.assertFalse(failed['ok'],failed)
        f.source_context=failed['data']['historical_context_id'];attempt=h.source_request(f)
        before=self.sqlstate(f)['durable'];out=f.core.execute('commit_memory',attempt)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'RECOVERY_DELIVERY_INCOMPLETE')
        self.assertEqual(before,self.sqlstate(f)['durable'])
        out=f.core.execute('commit_memory',{**attempt,'request_id':str(uuid.uuid4()),'context_id':cid})
        self.assertTrue(out['ok'],out);self.assertTrue(out['durable_committed'])


if __name__=='__main__':unittest.main()
