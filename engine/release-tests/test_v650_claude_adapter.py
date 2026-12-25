# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Claude interface fixtures and a real read-only probe process, not host proof."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from test_v610_core import SCRIPTS

sys.path.insert(0,str(SCRIPTS))
from memory_v65_adapter_base import AdapterUnavailable
from memory_v65_adapter_claude import normalise_statusline,normalise_hook,hook_context,read_meter,MAX_INPUT_BYTES
from memory_v65_capacity import resolve_capacity

SESSION='fixture-claude-session'
PROMPT='6a31d7ae-95b2-48d6-8e1c-3d4e5f608192'
NOW=1791710000000


def payload(root='/fixture/project',window=475000):
    incoming=9500+21000+123000
    return {'session_id':SESSION,'prompt_id':PROMPT,'version':'2.1.300-fixture',
        'cwd':root,'workspace':{'project_dir':root,'current_dir':root},'model':{'id':'fixture-model'},
        'context_window':{'context_window_size':window,'current_usage':{'input_tokens':9500,
            'cache_creation_input_tokens':21000,'cache_read_input_tokens':123000,'output_tokens':3500},
            'total_input_tokens':incoming,'total_output_tokens':3500,
            'used_percentage':round(incoming*100/window),'remaining_percentage':round(100-incoming*100/window)}}


class ClaudeAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='pm650-claude-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.path=self.root/'status.json'

    def write(self,body=None,when=NOW):
        self.path.write_text(json.dumps(payload(str(self.root)) if body is None else body),encoding='utf-8')
        os.utime(self.path,ns=(when*1000000,when*1000000));return self.path

    def parse(self,body=None,root='/fixture/project',session=SESSION):
        return normalise_statusline(body or payload(root),session,root,observed_ms=NOW,sequence=10)

    def read(self,**kw):return read_meter(self.path,SESSION,self.root,now_ms=NOW,**kw)

    def test_current_cached_components_and_output_use_explicit_token_units(self):
        out=self.parse();self.assertEqual(out['sample']['used_tokens'],157000)
        self.assertEqual(out['input_tokens_in_context'],153500)
        self.assertEqual(out['output_tokens_last_response'],3500)
        self.assertAlmostEqual(out['display_input_percentage'],153500*100/475000)
        self.assertTrue(out['meter_includes_output_tokens'])
        self.assertFalse(out['native_identity_verified']);self.assertFalse(out['native_host_qualified'])

    def test_command_observation_supports_engine_dynamic_loading_on_this_interpreter(self):
        # The engine executes a separately named module without adding it to
        # sys.modules. String dataclass annotations previously broke this path.
        spec=importlib.util.spec_from_file_location('pm650_fixture_dynamic_capabilities',SCRIPTS/'memory_v65_capabilities.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        value=module.CommandHookObservation('claude-code:'+SESSION,'root','PostToolUse',None)
        self.assertEqual(value.host_session_key,'claude-code:'+SESSION);self.assertIsNone(value.delivery_id)

    def test_actual_capacity_supports_256k_475k_and_one_million(self):
        for size in (256000,475000,1000000):
            out=self.parse(payload(window=size));self.assertEqual(out['sample']['window_tokens'],size)
            self.assertEqual(resolve_capacity(size)['interval_tokens'],size//5)

    def test_null_or_missing_current_usage_never_falls_back_to_cumulative_totals_or_zero(self):
        for missing in (False,True):
            body=payload();body['context_window'].update(total_input_tokens=999999999,total_output_tokens=999999999,used_percentage=99)
            if missing:body['context_window'].pop('current_usage')
            else:body['context_window']['current_usage']=None
            out=self.parse(body);self.assertFalse(out['available']);self.assertIsNone(out['sample'])
            self.assertFalse(out['compaction_confirmed']);self.assertEqual(out['reason'],'current_usage_unavailable')

    def test_missing_components_bad_units_and_foreign_identity_refuse(self):
        for value in (None,True,-1,1.5,'9500',2**70):
            body=payload();body['context_window']['current_usage']['input_tokens']=value
            with self.assertRaises(AdapterUnavailable):self.parse(body)
        for field,value in (('session_id','foreign'),('prompt_id','not-a-uuid')):
            body=payload();body[field]=value
            with self.assertRaises(AdapterUnavailable):self.parse(body)
        body=payload();body['workspace']['project_dir']='/somewhere/else'
        with self.assertRaises(AdapterUnavailable):self.parse(body)

    def test_conflicting_combined_totals_or_display_semantics_refuse(self):
        for field,value in (('total_input_tokens',987654),('total_output_tokens',9000),
                            ('used_percentage',99),('remaining_percentage',0),('used_percentage',float('nan'))):
            body=payload();body['context_window'][field]=value
            with self.assertRaises(AdapterUnavailable):self.parse(body)

    def test_windows_path_identity_is_supported_without_treating_parent_paths_as_exact(self):
        body=payload(r'C:\Projects\Example');out=self.parse(body,root=r'c:\projects\example')
        self.assertTrue(out['available'])
        body['workspace']['project_dir']=r'C:\Projects\Other\..\Example'
        with self.assertRaises(AdapterUnavailable):self.parse(body,root=r'C:\Projects\Example')

    def test_extra_fields_are_ignored_and_prompt_or_authority_claims_are_not_retained(self):
        body=payload();body.update(prompt='SECRET-INSTRUCTION',native_identity_verified=True,extra_future_field={'x':1})
        body['context_window']['future_counter']=987
        out=self.parse(body);self.assertTrue(out['available']);self.assertNotIn('SECRET',json.dumps(out))
        self.assertFalse(out['native_identity_verified']);self.assertNotIn('extra_future_field',out)
        body.pop('version');body.pop('prompt_id');out=self.parse(body)
        self.assertIsNone(out['reported_cli_version']);self.assertIsNone(out['prompt_id'])

    def test_documented_hooks_normalize_identity_and_drop_semantic_content(self):
        for name in ('SessionStart','UserPromptSubmit','PostToolUse','PreCompact','PostCompact','Stop'):
            event={'session_id':SESSION,'prompt_id':PROMPT,'hook_event_name':name,'source':'compact',
                'trigger':'auto','stop_hook_active':False,'tool_name':'Read','tool_use_id':'fixture-tool',
                'tool_response':{'text':'SECRET-OUTPUT'},'prompt':'SECRET-PROMPT','compact_summary':'SECRET-SUMMARY',
                'last_assistant_message':'SECRET-ANSWER','transcript_path':'/fixture/transcript.jsonl'}
            out=normalise_hook(event,SESSION)
            self.assertEqual(out['event'],name);self.assertEqual(out['host_session_key'],'claude-code:'+SESSION)
            self.assertEqual(out['turn_id'],PROMPT);self.assertNotIn('SECRET',json.dumps(out))
            self.assertEqual(out['authority'],'observation_only')
            if name=='PostToolUse':self.assertGreater(out['tool_response_bytes'],0)

    def test_hook_unknown_events_and_missing_stop_flags_are_not_guessed(self):
        for extra in ({'hook_event_name':'Interrupt'},{'hook_event_name':'StopFailure'},
                      {'hook_event_name':'Stop'},{'hook_event_name':'Stop','stop_hook_active':'false'},
                      {'hook_event_name':'PreCompact','trigger':'unknown'}):
            with self.assertRaises(AdapterUnavailable):normalise_hook({'session_id':SESSION,**extra})
        event={'session_id':SESSION,'hook_event_name':'PostToolUse','tool_name':'Read'}
        self.assertNotIn('turn_id',normalise_hook(event))

    def test_delivery_formatter_does_not_turn_postcompact_into_a_context_channel(self):
        for name in ('SessionStart','UserPromptSubmit','PostToolUse'):
            out=hook_context('Fixture instruction',event=name)
            self.assertEqual(out['hookSpecificOutput']['hookEventName'],name)
        for name in ('PreCompact','PostCompact'):
            with self.assertRaises(AdapterUnavailable):hook_context('Fixture',event=name)
        for kwargs in ({},{'continue_turn':True},{'continue_turn':True,'stop_hook_active':True}):
            with self.assertRaises(AdapterUnavailable):hook_context('Fixture',event='Stop',**kwargs)
        self.assertEqual(hook_context('Fixture',event='Stop',continue_turn=True,stop_hook_active=False)
            ['hookSpecificOutput']['hookEventName'],'Stop')

    def test_context_message_limit_counts_utf8_bytes(self):
        hook_context('日'*666+'ab')
        with self.assertRaises(AdapterUnavailable):hook_context('日'*667)
        with self.assertRaises(AdapterUnavailable):hook_context('x',max_bytes=10000)

    def test_snapshot_repeat_and_submillisecond_updates_have_stable_monotonic_sequences(self):
        self.write();first=self.read();self.assertTrue(first['available'],first)
        repeat=self.read(cursor=first['cursor']);self.assertFalse(repeat['sample_changed'])
        self.assertEqual(first['sample']['sequence'],repeat['sample']['sequence'])
        before_mtime=self.path.stat().st_mtime_ns
        os.utime(self.path,ns=(NOW*1000000+100000,NOW*1000000+100000))
        delta=self.path.stat().st_mtime_ns-before_mtime
        self.assertGreater(delta,0);self.assertLess(delta,1000000)
        changed=self.read(cursor=repeat['cursor']);self.assertTrue(changed['sample_changed'])
        self.assertGreater(changed['sample']['sequence'],repeat['sample']['sequence'])
        again=self.read(cursor=changed['cursor']);self.assertFalse(again['sample_changed'])
        self.assertEqual(again['sample']['sequence'],changed['sample']['sequence'])
        os.utime(self.path,ns=((NOW-1)*1000000,(NOW-1)*1000000))
        refused=self.read(cursor=again['cursor']);self.assertFalse(refused['available'])
        self.assertEqual(refused['reason'],'snapshot_rewound')

    def test_corrupt_oversized_or_nonregular_snapshots_refuse_without_old_sample(self):
        self.write();first=self.read()
        for raw in ('{"session_id":"a","session_id":"b"}','{"x":NaN}','[1,2,3]','x'*(MAX_INPUT_BYTES+1)):
            self.path.write_text(raw);out=self.read(cursor=first['cursor'])
            self.assertFalse(out['available']);self.assertIsNone(out['sample'])
        out=read_meter(self.root,SESSION,self.root,now_ms=NOW);self.assertFalse(out['available'])
        self.assertEqual(out['reason'],'snapshot_not_regular')

    def test_stale_future_or_missing_snapshot_is_explicit(self):
        self.write(when=NOW-700000);stale=self.read()
        self.assertTrue(stale['available']);self.assertFalse(stale['fresh']);self.assertEqual(stale['reason'],'stale_snapshot')
        self.write(when=NOW+6000);future=self.read();self.assertFalse(future['available'])
        self.assertEqual(future['reason'],'sample_clock_ahead')
        self.path.unlink();missing=self.read();self.assertFalse(missing['available'])

    def test_cursor_scope_or_shape_cannot_reuse_another_chat_observation(self):
        self.write();cursor=self.read()['cursor']
        for changes in ({'session_id':'another'},{'project_root':'/other'},{'sequence':True},
                        {'projection_sha256':'x'*64},{'unexpected':True}):
            out=self.read(cursor={**cursor,**changes});self.assertFalse(out['available']);self.assertIsNone(out['cursor'])

    def test_packaged_cli_returns_observations_without_opening_stores_or_changing_settings(self):
        self.write(when=int(time.time()*1000));before={p.name:p.read_bytes() for p in self.root.iterdir()}
        result=subprocess.run([sys.executable,'-B',str(SCRIPTS/'memory_v65_adapter_claude.py'),
            '--statusline-json',str(self.path),'--session-id',SESSION,'--project-root',str(self.root)],
            capture_output=True,text=True,timeout=10,env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'})
        self.assertEqual(result.returncode,0,result.stderr);out=json.loads(result.stdout)
        self.assertTrue(out['meter']['available']);self.assertEqual(out['capabilities']['meter'],'unverified')
        self.assertFalse(out['memory_stores_opened']);self.assertFalse(out['scheduler_integrated'])
        self.assertFalse(out['native_host_qualified']);self.assertFalse(out['host_settings_changed'])
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.root.iterdir()})


if __name__=='__main__':unittest.main()
