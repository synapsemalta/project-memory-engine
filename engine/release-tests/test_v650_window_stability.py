# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Unexplained capacity changes must not postpone checkpoint requests."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
from memory_v65_adapter_codex import read_meter as codex_read
from memory_v65_adapter_claude_code import read_meter as snapshot_read
from memory_v65_claude_statusline import collect,read_meter as collector_read
from memory_v65_capacity import resolve_capacity
from memory_v65_scheduler import advance

NOW=1791748800000
STAMP='2026-10-11T20:00:00+00:00'


class WindowStabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();(self.root/'project_memory').mkdir()
        self.cursor={};self.tick=0

    def sample(self,kind,window=200000,model='same-model',used=10000):
        self.tick+=1;session='fixture-'+kind;path=self.root/(kind+'.json')
        if kind=='codex':
            if not path.exists():path.write_text(json.dumps({'type':'session_meta','payload':{'id':session}})+'\n')
            rows=[{'type':'turn_context','payload':{'model':model}},
                  {'timestamp':STAMP,'type':'event_msg','payload':{'type':'token_count','info':{
                      'model_context_window':window,'last_token_usage':{'total_tokens':used,'input_tokens':used-100,'output_tokens':100}}}}]
            with path.open('a') as stream:
                for row in rows:stream.write(json.dumps(row)+'\n')
            result=codex_read(path,session,self.cursor.get(kind),now_ms=NOW+self.tick)
        else:
            body={'session_id':session,'workspace':{'project_dir':str(self.root)},
                  'context_window':{'context_window_size':window,'current_usage':{
                      'input_tokens':used-100,'output_tokens':100,'cache_creation_input_tokens':0,'cache_read_input_tokens':0}}}
            if model is not None:body['model']={'id':model}
            if kind=='snapshot':
                path.write_text(json.dumps(body));os.utime(path,ns=((NOW+self.tick)*1000000,)*2)
                result=snapshot_read(path,session,self.root,self.cursor.get(kind),now_ms=NOW+self.tick)
            else:
                collect(body,self.root,now_ms=NOW+self.tick)
                result=collector_read(self.root,session,self.cursor.get(kind),now_ms=NOW+self.tick)
        self.cursor[kind]=result.get('cursor')
        return result

    def test_repeated_window_jump_is_rejected_until_real_model_change(self):
        for kind in ('codex','snapshot','collector'):
            with self.subTest(kind=kind):
                self.assertTrue(self.sample(kind)['available'])
                for _ in range(3):
                    bad=self.sample(kind,1000000,used=60000)
                    self.assertFalse(bad['available']);self.assertFalse(bad['fresh'])
                    self.assertIsNone(bad['sample']);self.assertEqual(bad['reason'],'window_changed_without_model_change')
                recovered=self.sample(kind,1000000,model='new-model',used=60000)
                self.assertTrue(recovered['available']);self.assertTrue(recovered['fresh'])

    def test_unknown_model_cannot_explain_a_capacity_change(self):
        for kind in ('codex','snapshot','collector'):
            with self.subTest(kind=kind):
                self.assertTrue(self.sample(kind,model=None)['available'])
                bad=self.sample(kind,1000000,model='first-known-model',used=60000)
                self.assertFalse(bad['available'])
                restored=self.sample(kind,200000,model='first-known-model',used=60000)
                self.assertTrue(restored['available'])
                self.assertTrue(self.sample(kind,1000000,model='second-model',used=60000)['available'])

    def test_collector_restart_keeps_baseline_without_reader_cursor(self):
        self.sample('collector')
        for _ in range(3):
            self.cursor['collector']=None
            self.assertFalse(self.sample('collector',1000000,used=60000)['available'])
        self.assertTrue(self.sample('collector',1000000,model='new-model',used=60000)['available'])

    def test_invalid_sample_cannot_erase_capacity_baseline(self):
        for kind in ('codex','snapshot','collector'):
            with self.subTest(kind=kind):
                self.sample(kind)
                self.assertFalse(self.sample(kind,window='wrong')['available'])
                bad=self.sample(kind,window=1000000,used=60000)
                self.assertFalse(bad['available']);self.assertEqual(bad['reason'],'window_changed_without_model_change')

    def test_compaction_does_not_authorize_a_new_capacity(self):
        first=self.sample('codex')
        path=self.root/'codex.json'
        with path.open('a') as stream:stream.write(json.dumps({'type':'compacted','payload':{}})+'\n')
        self.cursor['codex']=codex_read(path,'fixture-codex',first['cursor'],now_ms=NOW+self.tick)['cursor']
        self.assertFalse(self.sample('codex',1000000,used=1000)['available'])
        self.assertTrue(self.sample('codex',200000,used=1000)['available'])

    def test_initial_transcript_read_checks_multiple_samples_in_one_batch(self):
        self.sample('codex');self.sample('codex',1000000,used=60000)
        result=codex_read(self.root/'codex.json','fixture-codex',now_ms=NOW+self.tick)
        self.assertFalse(result['available'])
        self.assertEqual(result['reason'],'window_changed_without_model_change')

    def test_rotated_transcript_keeps_the_explained_capacity(self):
        first=self.sample('codex');path=self.root/'codex.json'
        path.rename(self.root/'old-rollout.json')
        jumped=self.sample('codex',1000000,used=60000)
        self.assertTrue(jumped['cursor_rebased'])
        self.assertFalse(jumped['available'])
        self.assertEqual(jumped['reason'],'window_changed_without_model_change')
        self.assertTrue(self.sample('codex',1000000,model='new-model',used=60000)['available'])

    def test_scheduler_retains_safe_interval_and_uses_verified_fallback_after_rebase(self):
        state={};generation=1
        def step(window,used,sequence,model='same-model'):
            nonlocal state
            meter={'available':True,'fresh':True,'sample':{'used_tokens':used,'window_tokens':window,
                'timestamp_ms':NOW+sequence,'sequence':sequence,'model':model}}
            out=advance(state,None,{'event':'PostToolUse','turn_id':'fixture','tool_name':'ordinary','tool_response_bytes':1},
                meter,resolve_capacity(window),now_ms=NOW+sequence,generation=generation,can_checkpoint=True,
                input_revision=1,meter_quality='verified_in_use',settings={'fallback_verified':True})
            state=out['state'];return out
        step(200000,10000,1)
        for sequence in range(2,6):out=step(1000000,60000,sequence)
        self.assertEqual(state['interval_tokens'],40000)
        self.assertFalse(state['meter_available']);self.assertTrue(state['fallback_active'])
        self.assertEqual(out['action'],'request');self.assertEqual(out['trigger_reason'],'meter_unavailable_toolgap')
        generation=2
        out=step(1000000,1000,6)
        self.assertFalse(state['meter_available'])
        out=step(1000000,1000,7,model='new-model')
        self.assertTrue(state['meter_available']);self.assertEqual(state['interval_tokens'],200000)

    def test_old_collector_envelope_is_read_and_upgraded_without_a_store(self):
        self.sample('collector')
        path=next((self.root/'project_memory').rglob('*.json'))
        old=json.loads(path.read_text());old['format']=1;old.pop('capacity_baseline',None)
        path.write_text(json.dumps(old))
        self.assertTrue(collector_read(self.root,'fixture-collector',now_ms=NOW+self.tick)['available'])
        self.assertFalse(self.sample('collector',1000000,used=60000)['available'])
        self.assertEqual(json.loads(path.read_text())['format'],2)
        self.assertEqual(list(self.root.rglob('*.sqlite')),[])


if __name__=='__main__':unittest.main()
