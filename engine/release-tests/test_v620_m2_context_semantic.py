# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Request-aware context retains hybrid retrieval; synthetic provider only."""
from test_v620_m1 import M1Fixture
from test_v620_m2_full_recovery import FullRecoveryTests
from test_v620_m2_source_commit import SourceCommitTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_actions import PROFILES
import copy
import struct
import time


class ContextSemanticTests(M1Fixture):
    for _name,_fn in vars(FullRecoveryTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def vector_fixture(self,profile='local-direct'):
        f=SourceCommitTests.ready(self,profile,provider=True)
        out=f.core.execute('commit_memory',SourceCommitTests.source_request(self,f,wait_for='follow_up'));self.assertTrue(out['ok'],out)
        return f

    def test_conceptual_match_uses_current_vector_without_sending_request_body(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.vector_fixture(profile);calls=[]
                def provider(texts,identity,timeout):calls.append(copy.deepcopy(texts));return [[1.0,0.0,0.5] for _ in texts]
                f.core.provider=provider;query='zephyr orchard itinerary'
                out=f.core.execute('prepare_context',self.prepare_request(f,query=query,intent='conceptual'))
                self.assertTrue(out['ok'],out);self.assertEqual(calls,[[f.core._query_text(query)]])
                # 6.6.7 (F31): the question may carry the model's retrieval instruction, never more.
                self.assertTrue(calls[0][0].endswith(query))
                self.assertEqual(out['data']['retrieval']['route'],'hybrid');self.assertEqual(out['data']['retrieval']['semantic_status'],'available')
                task=self.query(f,'SELECT * FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]
                meta={x['key']:x['value'] for x in self.query(f,'SELECT key,value FROM meta')}
                cursor=f.core._parse_cursor(out['data']['cursor'],meta,task)
                self.assertEqual(cursor['last_scanned_change_id'],out['data']['snapshot_change_id'])
                self.assertTrue(out['data']['retrieval']['provider_called'])
                self.assertEqual([x['id'] for x in out['data']['relevant']],['WEEK-SOURCE'])
                self.assertNotIn(f.active_request_id,[x['id'] for x in out['data']['relevant']])

    def test_disabled_provider_retains_lexical_source_and_truthful_fallback(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=SourceCommitTests.ready(self,profile);out=f.core.execute('commit_memory',SourceCommitTests.source_request(self,f));self.assertTrue(out['ok'],out)
                def forbidden(*args):self.fail('Disabled provider must not be called')
                f.core.provider=forbidden
                out=f.core.execute('prepare_context',self.prepare_request(f,query='Weekly',intent='conceptual'))
                self.assertTrue(out['ok'],out);self.assertEqual(out['data']['retrieval']['semantic_status'],'disabled')
                self.assertTrue(out['data']['retrieval']['degraded']);self.assertFalse(out['data']['retrieval']['provider_called'])
                self.assertIn('WEEK-SOURCE',[x['id'] for x in out['data']['relevant']])

    def test_provider_failure_degrades_to_lexical_without_claiming_semantic_match(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.vector_fixture(profile)
                def unavailable(*args):raise OSError('synthetic provider unavailable')
                f.core.provider=unavailable
                out=f.core.execute('prepare_context',self.prepare_request(f,query='Weekly',intent='conceptual'))
                self.assertTrue(out['ok'],out);self.assertEqual(out['data']['retrieval']['semantic_status'],'unavailable')
                self.assertTrue(out['data']['retrieval']['degraded']);self.assertIn('WEEK-SOURCE',[x['id'] for x in out['data']['relevant']])

    def test_changed_model_never_reuses_old_provider_vector_as_semantic_match(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.vector_fixture(profile);(f.memory/'config.yaml').write_text('embeddings:\n  mode: auto\n  model: different-fixture-model\n')
                out=f.core.execute('prepare_context',self.prepare_request(f,query='zephyr orchard itinerary',intent='conceptual'))
                self.assertTrue(out['ok'],out);self.assertEqual(out['data']['relevant'],[])
                self.assertEqual(out['data']['retrieval']['semantic_status'],'available_with_incompatible_vectors_omitted')
                self.assertTrue(out['data']['retrieval']['degraded'])

    def test_vector_change_before_registration_refuses_stale_context(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.vector_fixture(profile);before=len(self.query(f,'SELECT * FROM pm_contexts'));seen=[]
                def fault(name,core,data):
                    if name=='m2_context_snapshot_prepared' and not seen:
                        seen.append(True);CaptureTests().mutate_db(f,"UPDATE pm_vectors SET vector=? WHERE record_id='WEEK-SOURCE'",(struct.pack('<3f',0,1,0),))
                f.core.fault_hook=fault
                out=f.core.execute('prepare_context',self.prepare_request(f,query='zephyr orchard itinerary',intent='conceptual'));f.core.fault_hook=None
                self.assertEqual(seen,[True]);self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STALE_DURING_PREPARE')
                self.assertEqual(len(self.query(f,'SELECT * FROM pm_contexts')),before)

    def test_provider_callback_cannot_extend_original_deadline(self):
        f=self.vector_fixture();before=len(self.query(f,'SELECT * FROM pm_contexts'))
        def late(*args):f.core.deadline+=100;time.sleep(.22);return [[1.0,0.0,0.5]]
        f.core.provider=late
        out=f.core.execute('prepare_context',self.prepare_request(f,query='zephyr orchard itinerary',intent='conceptual',deadline_ms=180))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'STORAGE_BUSY')
        self.assertEqual(len(self.query(f,'SELECT * FROM pm_contexts')),before)
