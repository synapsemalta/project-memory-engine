# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Original weekly-batch/old-receipt incident as a complete supported workflow."""
import copy,json,hashlib,uuid
from test_v620_m1 import M1Fixture
from test_v620_m2_completion import CompletionTests
from test_v620_m2_full_recovery import FullRecoveryTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import PROFILES

class WeeklyRecoveryTests(M1Fixture):
    for _name,_fn in vars(CompletionTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def old_completed(self,profile):
        f=self.fresh_captured(profile);cap=CaptureTests();cap.observe(f);body=cap.body(f,rid=f.active_request_id)
        body['objective']='Finish the older single-day scheduling request'
        body['required_outputs']=['batch-manifest']
        body['date_scope'].update(start='2026-09-20',end='2026-09-20',source_wording='20 September only')
        body['completion_conditions']=[{'condition_id':'old-output','validator':'manifest_fields_equal','output_id':'batch-manifest','expected':{'summary':'Older single-day schedule'}},
            {'condition_id':'old-jobs','validator':'receipt_complete','output_id':'batch-manifest','expected':{'embeddings':'disabled_allowed'}}]
        out=f.core.execute('request_capture',cap.capture_request(f,mode='revise',rid=f.active_request_id,body=body));self.assertTrue(out['ok'],out)
        f.source_plan,_=self.reserve(f,typ='source_operation');self.adapter(f)
        context=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(context['ok'],context);f.source_context=context['data']['context_id']
        source=self.source_request(f);source['mutations'][0]['content']['summary']='Older single-day schedule'
        out=f.core.execute('commit_memory',source);self.assertTrue(out['ok'],out);self.drain(f,out['receipt_id'])
        q=self.complete_request(f);done=f.core.execute('request_complete',q);self.assertTrue(done['ok'],done);self.drain(f,done['receipt_id'])
        observed=f.core.execute('resume_task',self.resume_request(f));self.assertEqual(observed['data']['completion_state'],'completed',observed)
        return f,q,done

    def test_U01_completed_old_schedule_cannot_displace_new_week_after_compaction(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,old_q,old_done=self.old_completed(profile);old_id=f.active_request_id
                cap=CaptureTests();cap.observe(f);newid='REQ-'+str(uuid.uuid4());body=cap.body(f,rid=newid)
                body['objective']='Prepare the whole weekly batch for 21–27 September'
                body['required_outputs']=['catalogue','batch-manifest']
                body['completion_conditions']=[{'condition_id':'catalogue-correct','validator':'manifest_fields_equal','output_id':'catalogue','expected':{'week':'21–27 September'}},
                    {'condition_id':'manifest-correct','validator':'manifest_fields_equal','output_id':'batch-manifest','expected':{'week':'21–27 September','state':'prepared'}}]
                out=f.core.execute('request_capture',cap.capture_request(f,mode='replace',rid=old_id,body=body,select_new=True));self.assertTrue(out['ok'],out);f.active_request_id=newid
                plan,_=self.reserve(f,output='catalogue');catalogue_plan=plan
                value={'memory_action':self.metadata(f,plan,oid='catalogue'),'content':{'week':'21–27 September'}}
                path=f.core.project_root/'surviving-catalogue.json';path.write_text(json.dumps(value));raw=path.read_bytes()
                evidence={'type':'artifact','output_id':'catalogue','path':path.name,'sha256':hashlib.sha256(raw).hexdigest()}
                observed=f.core.execute('request_progress',self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[evidence],complete=['catalogue']))
                self.assertTrue(observed['ok'],observed);self.drain(f,observed['receipt_id'])
                manifest_plan,_=self.reserve(f,output='batch-manifest')
                manifest_path,_=self.artifact(f,manifest_plan,path='surviving-manifest.json')
                partial=json.loads(manifest_path.read_text());partial['content']['state']='preparing';manifest_path.write_text(json.dumps(partial));manifest_raw=manifest_path.read_bytes()
                cp=FullRecoveryTests.checkpoint_request(self,f);cp['payload']['objective']='Older single-day scheduling request is complete';cp['payload']['exact_next_action']='Check the old receipt and finish'
                saved=f.core.execute('checkpoint_task',cp);self.assertTrue(saved['ok'],saved)
                reset=f.core.execute('context_reset',self.reset_request(f));self.assertTrue(reset['ok'],reset);f.identity['context_generation']=reset['data']['context_generation']
                before=self.sqlstate(f)
                for _ in range(3):
                    read=f.core.execute('resume_task',self.resume_request(f));self.assertTrue(read['ok'],read)
                    current=read['data']['selected_request'];self.assertEqual(current['ref']['id'],newid)
                    self.assertEqual(current['request']['date_scope']['start'],'2026-09-21');self.assertEqual(current['request']['date_scope']['end'],'2026-09-27')
                    self.assertEqual(current['request']['progress']['completed_stages'],['catalogue'])
                    self.assertIn('batch-manifest',current['request']['progress']['remaining_stages'])
                    self.assertFalse(read['data']['fresh_evidence_complete']);self.assertNotEqual(read['data']['completion_state'],'completed')
                    self.assertFalse(read['data']['checkpoint']['used_as_current_intent'])
                self.assertEqual(before,self.sqlstate(f));self.assertEqual(raw,path.read_bytes());self.assertEqual(manifest_raw,manifest_path.read_bytes())
                historical=f.core.execute('request_complete',dict(old_q,request_id=str(uuid.uuid4())))
                self.assertTrue(historical['durable_committed'],historical);self.assertEqual(historical['receipt_id'],old_done['receipt_id'])
                self.assertFalse(historical['data']['completion_verified']);self.assertEqual(before,self.sqlstate(f))
                ready=f.core.execute('prepare_context',self.prepare_request(f));self.assertTrue(ready['ok'],ready);f.source_context=ready['data']['context_id']
                refused=f.core.execute('request_complete',self.complete_request(f));self.assertFalse(refused['ok'],refused)
                plan=manifest_plan;_,proof=self.artifact(f,plan,path='surviving-manifest.json')
                progress_request=self.observe_req(f,plan['action']['action_id'],state='verified',evidence=[proof],complete=['catalogue','batch-manifest'])
                progress_request['action_observations'].append(self.observe_req(f,catalogue_plan['action']['action_id'],state='verified',evidence=[evidence])['action_observations'][0])
                progress=f.core.execute('request_progress',progress_request)
                self.assertTrue(progress['ok'],progress);self.drain(f,progress['receipt_id'])
                # 7.0.2: since 6.5 completing a request with unsorted checkpoint notes needs a consolidation decision.
                done=f.core.execute('request_complete',dict(self.complete_request(f),consolidation='deferred'));self.assertTrue(done['ok'],done);self.drain(f,done['receipt_id'])
                read=f.core.execute('resume_task',self.resume_request(f));self.assertEqual(read['data']['completion_state'],'completed',read)
                self.assertNotEqual(done['receipt_id'],old_done['receipt_id']);self.assertEqual(raw,path.read_bytes())
