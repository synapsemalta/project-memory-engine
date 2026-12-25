# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""S6 origin review in disposable stores; no promotion or native qualification."""
import asyncio
import copy
import contextlib
from contextvars import ContextVar
import json
import sqlite3
from types import SimpleNamespace
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_watch as watch_cases
import test_v650_recovery_package as package_cases
import test_v650_health_api as health_cases
import test_v620_m2_capture as capture_cases
from memory_v65_consolidation_items import catalog,digest


class ConsolidationQueueTests(M1Fixture):
    def fresh(self):
        helper=watch_cases.WatchTests();self.addCleanup(helper.doCleanups)
        f=helper.ready_watch()
        with (f.memory/'config.yaml').open('a') as stream:stream.write('  v65_consolidation_enabled: true\n')
        return f

    def save(self,f,**fields):
        request=f.m1_helper.checkpoint_request(f);request['payload'].update(fields)
        result=f.core.execute('checkpoint_task',request);self.assertTrue(result['ok'],result)
        return result

    def request(self,f,**fields):
        return {'api_version':2,'request_id':str(uuid.uuid4()),**f.identity2,
                'task_run_id':f.identity['task_run_id'],'context_generation':f.identity['context_generation'],
                'active_request_ref':copy.deepcopy(f.m1_helper.current(f)['ref']),**fields}

    def queue(self,f,**fields):return f.core.execute('consolidation_queue',self.request(f,**fields))

    def test_empty_queue_creates_no_tasks_ledger_context_or_notice(self):
        f=self.fresh();before=self.sqlstate(f);result=self.queue(f)
        self.assertTrue(result['ok'],result);self.assertEqual(result['data']['items'],[])
        self.assertFalse(result['data']['has_more']);self.assertFalse(result['data']['ledger_available'])
        self.assertEqual(before,self.sqlstate(f))

    def test_five_semantic_fields_keep_exact_origins_and_no_semantic_authority(self):
        f=self.fresh();saved=self.save(f,evidence=['Observed receipt'],user_constraints=['Preserve stores'],
            last_completed='Built candidate',provisional_hypotheses=['May need follow-up'],open_questions=['Check native delivery'])
        before=self.sqlstate(f);result=self.queue(f);self.assertTrue(result['ok'],result)
        items=result['data']['items'];self.assertEqual(len(items),5)
        self.assertEqual({x['field'] for x in items},{'evidence','user_constraints','last_completed','provisional_hypotheses','open_questions'})
        self.assertTrue(all(x['checkpoint_id']==saved['data']['checkpoint_id'] and
            x['payload_sha256']==saved['data']['payload_sha256'] for x in items))
        self.assertTrue(all(x['provisional'] and not x['semantically_verified'] and not x['can_promote'] for x in items))
        self.assertTrue(all(not x['requires_current_anchor'] and not x['disposition_persisted'] for x in items))
        self.assertFalse(result['data']['mutation_ready']);self.assertEqual(before,self.sqlstate(f))

    def test_forty_items_page_without_loss_duplicates_or_implicit_promotion(self):
        f=self.fresh();self.save(f,evidence=['Receipt '+str(i) for i in range(39)])
        before=self.sqlstate(f);items=[];cursor=None
        for page in range(8):
            result=self.queue(f,**({'cursor':cursor} if cursor else {}));self.assertTrue(result['ok'],result)
            self.assertLessEqual(len(result['data']['items']),10);items.extend(result['data']['items'])
            cursor=result['data']['next_cursor']
            if cursor is None:break
        self.assertIsNone(cursor);self.assertEqual(len(items),40)
        self.assertEqual(len({x['origin_key'] for x in items}),40)
        self.assertEqual(before,self.sqlstate(f))

    def test_many_checkpoints_have_bounded_scan_and_exact_continuation(self):
        f=self.fresh();saved=[self.save(f,last_completed='Milestone '+str(i))['data']['checkpoint_id'] for i in range(5)]
        one=self.queue(f);self.assertTrue(one['ok'],one)
        self.assertEqual(one['data']['checkpoints_inspected'],3);self.assertTrue(one['data']['has_more'])
        two=self.queue(f,cursor=one['data']['next_cursor']);self.assertTrue(two['ok'],two)
        self.assertFalse(two['data']['has_more'])
        self.assertEqual({x['checkpoint_id'] for x in one['data']['items']+two['data']['items']},set(saved))

    def test_duplicate_content_is_one_origin_but_different_fields_and_checkpoints_are_distinct(self):
        f=self.fresh();self.save(f,evidence=['Same','Same'],user_constraints=['Same'])
        one=self.queue(f);self.assertTrue(one['ok'],one)
        same=[x for x in one['data']['items'] if x['value']=='Same']
        self.assertEqual(sorted(x['occurrences'] for x in same),[1,2])
        self.assertEqual(len({x['origin_key'] for x in same}),2)
        self.save(f,evidence=['Same']);two=self.queue(f);self.assertTrue(two['ok'],two)
        self.assertEqual(len({x['origin_key'] for x in two['data']['items'] if x['value']=='Same'}),3)

    def test_foreign_scope_and_invalid_cursor_make_no_changes(self):
        f=self.fresh();self.save(f,evidence=['One','Two']);first=self.queue(f,limit=1)
        cursor=first['data']['next_cursor'];before=self.sqlstate(f)
        variants=[{'host_session_key':'codex:another-chat'},{'store_epoch':str(uuid.uuid4())},
            {'context_generation':1},{'limit':11},{'cursor':{**cursor,'item_offset':999}},
            {'cursor':{**cursor,'payload_sha256':'0'*64}},{'cursor':{**cursor,'extra':True}},
            {'active_request_ref':{**self.request(f)['active_request_ref'],'record_version':999}}]
        for fields in variants:
            result=self.queue(f,**fields);self.assertFalse(result['ok'],result)
            self.assertNotIn('items',result['data']);self.assertEqual(before,self.sqlstate(f))

    def test_hash_corruption_returns_no_partial_items(self):
        f=self.fresh();saved=self.save(f,evidence=['Original'])
        # Deliberately corrupt only this disposable fixture, never a live store.
        with contextlib.closing(sqlite3.connect(f.memory/'runtime/continuity.sqlite')) as conn:
            conn.create_function('pm_writer_api_version',0,lambda:2)
            conn.create_function('pm_write_authorized',0,lambda:1)
            conn.create_function('pm_maintenance_authorized',0,lambda:1)
            conn.execute('UPDATE checkpoints SET payload_sha256=? WHERE checkpoint_id=?',('0'*64,saved['data']['checkpoint_id']))
            conn.commit()
        before=self.sqlstate(f);result=self.queue(f)
        self.assertFalse(result['ok']);self.assertEqual(result['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')
        self.assertNotIn('items',result['data']);self.assertEqual(before,self.sqlstate(f))

    def test_large_origin_refuses_whole_item_until_explicit_budget_fits(self):
        f=self.fresh();value='日本語 🔧 '*900;self.save(f,evidence=[value])
        before=self.sqlstate(f);small=self.queue(f,budget={'max_bytes':4096})
        self.assertFalse(small['ok'],small);self.assertEqual(small['error']['code'],'CONTEXT_INCOMPLETE')
        self.assertNotIn('items',small['data'])
        large=self.queue(f,budget={'max_bytes':48000});self.assertTrue(large['ok'],large)
        self.assertEqual(large['data']['items'][0]['value'],value)
        self.assertLessEqual(len(f.module.canonical(large).encode()),48000);self.assertEqual(before,self.sqlstate(f))

    def test_multilingual_pagination_respects_bytes_and_does_not_change_values(self):
        f=self.fresh();values=['日本語','العربية','🙂','e\u0301'];self.save(f,evidence=values)
        found=[];cursor=None
        for _ in range(10):
            result=self.queue(f,budget={'max_bytes':4096},**({'cursor':cursor} if cursor else {}))
            self.assertTrue(result['ok'],result);self.assertLessEqual(len(f.module.canonical(result).encode()),4096)
            found.extend(x['value'] for x in result['data']['items'] if x['field']=='evidence')
            cursor=result['data']['next_cursor']
            if cursor is None:break
        self.assertEqual(found,values);self.assertIsNone(cursor)

    def test_disabled_and_pending_input_refuse_without_creating_dispositions(self):
        f=self.fresh();self.save(f)
        path=f.memory/'config.yaml';path.write_text(path.read_text().replace('v65_consolidation_enabled: true','v65_consolidation_enabled: false'))
        before=self.sqlstate(f);result=self.queue(f);self.assertFalse(result['ok'])
        self.assertEqual(result['error']['code'],'CONSOLIDATION_DISABLED');self.assertEqual(before,self.sqlstate(f))
        path.write_text(path.read_text().replace('v65_consolidation_enabled: false','v65_consolidation_enabled: true'))
        capture_cases.CaptureTests().observe(f)
        before=self.sqlstate(f);result=self.queue(f);self.assertFalse(result['ok'])
        self.assertEqual(result['error']['code'],'REQUEST_CAPTURE_PENDING');self.assertEqual(before,self.sqlstate(f))

    def test_old_generation_requires_anchor_and_queue_shares_recovery_budget(self):
        helper=package_cases.RecoveryPackageTests();self.addCleanup(helper.doCleanups);f=helper.fresh()
        with (f.memory/'config.yaml').open('a') as stream:stream.write('  v65_consolidation_enabled: true\n')
        package=helper.package(f);self.assertTrue(package['ok'],package)
        request=self.request(f,context_generation=f.generation)
        charged_before=helper.ledger(f)['charged_bytes']
        before=self.sqlstate(f)['durable'];result=f.core.execute('consolidation_queue',request)
        self.assertTrue(result['ok'],result);self.assertTrue(all(x['requires_current_anchor'] for x in result['data']['items']))
        self.assertFalse(result['data']['mutation_ready']);self.assertEqual(before,self.sqlstate(f)['durable'])
        ledger=helper.ledger(f)
        self.assertEqual(ledger['charged_bytes']-charged_before,len(f.module.canonical(result).encode())+600)
        self.assertEqual(ledger['state'],'open')

    def test_new_notice_during_review_refuses_without_returning_partial_origins(self):
        f=self.fresh();self.save(f);request=self.request(f,deadline_ms=10000);injected=[]
        helper=capture_cases.CaptureTests();self.addCleanup(helper.doCleanups)
        def notify(name,core,details):
            if name=='pm65_consolidation_queue_read' and not injected:
                injected.append(True)
                notice=helper.notice(f,observation={'task_run_id':f.identity['task_run_id']})
                result=self.invoke_child(f,'request_notice',notice)
                self.assertTrue(result['ok'],result)
                injected.append(notice['notice']['event_id'])
        f.core.fault_hook=notify
        try:result=f.core.execute('consolidation_queue',request)
        finally:f.core.fault_hook=None
        self.assertTrue(injected);self.assertFalse(result['ok'],result)
        self.assertEqual(result['error']['code'],'REQUEST_CAPTURE_PENDING',result)
        self.assertNotIn('items',result['data']);self.assertFalse(result['data']['mutation_ready'])
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE event_id=? AND state='pending'",(injected[1],))),1)

    def test_catalog_hash_and_task_validation_precede_origin_use(self):
        f=self.fresh();request=f.m1_helper.checkpoint_request(f);payload=request['payload']
        expected={'project_id':f.identity['project_id'],'task_run_id':f.identity['task_run_id']}
        original=copy.deepcopy(payload);out=catalog('CP-test',digest(payload),payload,**expected)
        self.assertEqual(payload,original);self.assertTrue(out['transient_items'])
        for changes in ({'payload_sha256':'0'*64},{'project_id':'foreign'},{'task_run_id':'foreign'}):
            args={'checkpoint_id':'CP-test','payload_sha256':digest(payload),'payload':payload,**expected,**changes}
            with self.assertRaises(ValueError):catalog(**args)
        with self.assertRaises(ValueError):catalog('CP-test',digest({**payload,'payload_version':2}),{**payload,'payload_version':2},**expected)

    def test_native_queue_registration_and_cross_chat_guard(self):
        f=self.fresh();self.save(f);helper=health_cases.HealthAPITests();server=helper.server(f)
        self.addCleanup(helper.doCleanups);registered={}
        def register(**metadata):
            def wrap(fn):registered[metadata['name']]=metadata;return fn
            return wrap
        server._register_v61_tools(register)
        self.assertTrue(registered['memory_consolidation_queue']['annotations'].readOnlyHint)
        request_ctx=ContextVar('s6-queue');token=request_ctx.set(SimpleNamespace(
            meta={'x-codex-turn-metadata':{'thread_id':'another-chat','turn_id':'fixture'}},session=object()))
        self.addCleanup(request_ctx.reset,token)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',request_ctx),mock.patch.object(server,'invoke_v61') as invoke:
            with self.assertRaises(server.AccessDenied):
                asyncio.run(server.invoke_native(str(f.root),'consolidation_queue',self.request(f)))
            invoke.assert_not_called()

    def test_synthetic_native_queue_preserves_complete_origins_within_response_budget(self):
        f=self.fresh();self.save(f,evidence=['保存された観察 🔧'])
        helper=health_cases.HealthAPITests();server=helper.server(f);self.addCleanup(helper.doCleanups)
        request_ctx=ContextVar('s6-native-read');token=request_ctx.set(SimpleNamespace(
            meta={'x-codex-turn-metadata':{'thread_id':'m1-fixture-chat','turn_id':'fixture'}},session=object()))
        self.addCleanup(request_ctx.reset,token);request=self.request(f,budget={'max_bytes':4096})
        before=self.sqlstate(f)
        with mock.patch('mcp.server.lowlevel.server.request_ctx',request_ctx):
            result=asyncio.run(server.invoke_native(str(f.root),'consolidation_queue',request))
        self.assertTrue(result['ok'],result)
        self.assertEqual(result['data']['items'][0]['value'],'保存された観察 🔧')
        self.assertLessEqual(len(f.module.canonical(result).encode()),4096)
        self.assertFalse(result['data']['mutation_ready']);self.assertEqual(before,self.sqlstate(f))


if __name__=='__main__':unittest.main()
