# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Required decisions as operative summaries in compact recovery.

Disposable fixtures only; this is not native-host evidence. Every required record
stays listed; rationale/tags are fetched on demand through expand_records. A
decision/constraint seen only as a summary cannot be changed, replaced or deleted
until its complete record has been fetched (DETAILS_REQUIRED).
"""
import copy
import json
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v620_m2_bootstrap as bootstrap
import test_v650_recovery_tag as tag_cases
import test_v650_required_fit as fit_cases
import test_v650_recovery_guard as guard_cases
from memory_v65_recovery_projection import compact_required
from memory_v65_details_rule import message,summary_refs,unread,with_expanded

size=fit_cases.size
canonical=lambda value:json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False)

TASK_A=lambda f:{'level':'task','project_id':f.identity2['project_id'],'task_id':'TASK-A','worktree_id':'WT-main',
    'branch_ref':None,'observed_commit':None,'path_prefixes':[],'topic_keys':[]}


def attest(f):
    f.core.approval_attestor=lambda mutation,actor:{'approved':True,
        'actor':'synthetic fixture approver','source_ref':'fixture:details-rule'}


def seed_rules(owner,profile):
    # Two accepted decisions through the supported pre-migration commit; the
    # approval witness is a synthetic fixture callback.
    f=owner.fixture(profile,migrate=False,open_task=False);f.open_task('TASK-DETAILS-RULE-SEED');attest(f)
    prepared=f.core.execute('prepare_context',f.req(query='Seed decisions'));owner.assertTrue(prepared['ok'],prepared)
    mutations=[{'action':'create','kind':'decision','id':'DEC-RULE-%04d'%i,'expected_version':0,'status':'accepted',
        'content':{'summary':'Rule %d'%i,'body':'Rule %d in full'%i,'rationale':'why %d'%i}} for i in (1,2)]
    mutations[0]['scope']=TASK_A(f)
    saved=f.core.execute('commit_memory',f.req(operation_id=str(uuid.uuid4()),
        context_id=prepared['data']['context_id'],mutations=mutations))
    owner.assertTrue(saved['ok'],saved);owner.assertTrue(f.core.execute('migrate_project',f.m1_request)['ok'])
    f.identity2['host_session_key']='portable:bootstrap-A'
    return f


class RequiredSummaryTests(M1Fixture):
    def helper(self):
        helper=fit_cases.RequiredFitTests();self.addCleanup(helper.doCleanups)
        return helper

    def test_summaries_fit_the_standard_allowance_without_the_required_stretch(self):
        h=self.helper();f=h.fresh();h.capture_pending(f)
        h.config(f,{'required_baseline_fit_enabled':False})
        result,_=h.prepare(f);self.assertTrue(result['ok'],result)
        budget=result['data']['recovery_budget']
        self.assertNotIn('required_fit',budget);self.assertEqual(budget['max_bytes'],27000)
        h.assert_required_summaries(f,result['data'])

    def test_claude_code_sized_windows_recover_all_24_decisions(self):
        for capacity in (200000,128000):
            with self.subTest(capacity=capacity):
                h=self.helper();f=h.fresh(capacity,window=capacity);h.capture_pending(f)
                before=f.cards.ledger(f);f.contexts_before=len(h.query(f,'SELECT context_id FROM pm_contexts'))
                result,reply_bytes=h.prepare(f)
                h.assert_baseline(f,result,reply_bytes,before)
                h.checkpoint_and_readback(f)

    def test_details_on_demand_are_charged_to_the_same_prepared_recovery(self):
        h=self.helper();f=h.fresh();h.capture_pending(f)
        result,_=h.prepare(f);self.assertTrue(result['ok'],result)
        # The recovered working notes (returned since 6.5.1) share this allowance,
        # so one on-demand record is fetched here.
        refs=[{'kind':x['kind'],'id':x['id'],'version':x['version']} for x in result['data']['required'][:1]]
        before=f.cards.ledger(f)
        out=f.core.execute('expand_records',guard_cases.RecoveryReadGuardTests().base(f,
            context_id=result['data']['context_id'],active_request_ref=f.saved['data']['active_request_ref'],
            recovery_episode_id=f.episode,refs=refs,max_records=len(refs)))
        self.assertTrue(out['ok'],out)
        self.assertEqual({x['record']['id']:x['record']['content'] for x in out['data']['records']},
            {r['id']:f.expected_required[r['id']] for r in refs})
        self.assertEqual(out['data']['recovery_budget']['recovery_id'],result['data']['recovery_budget']['recovery_id'])
        self.assertGreater(f.cards.ledger(f)['charged_bytes'],before['charged_bytes'])

    def test_projection_only_omits_declared_details(self):
        scope={'level':'project','project_id':'P','path_prefixes':[],'topic_keys':[]}
        prov={'origin':'legacy_import','acceptance':'unverified_legacy'}
        items=[]
        for i,(summary,body) in enumerate((('Use SQLite','Use SQLite'),('Ship weekly','Ship every Friday after review'))):
            items.append({'kind':'decision','id':'DEC-%04d'%i,'version':1,'authority':'legacy_operative',
                'status':'accepted','scope':scope,
                'content':{'summary':summary,'body':body,'rationale':'because '*i,'tags':'a,b'},
                'provenance_summary':prov,'evidence_refs':[],
                'expansion_ref':{'kind':'decision','id':'DEC-%04d'%i,'version':1},'current':True})
        items.append({'kind':'constraint','id':'CON-0001','version':2,'authority':'accepted','status':'accepted',
            'scope':{'level':'task','task_id':'T'},
            'content':{'summary':'Never push to main','body':'Never push to main without review'},
            'provenance_summary':{'origin':'user','acceptance':'accepted'},'evidence_refs':['E1'],
            'expansion_ref':{'kind':'constraint','id':'CON-0001','version':2},'current':True,
            'unresolved_conflicts':{'status':'requires_review','refs':[]}})
        out,rep=compact_required(copy.deepcopy(items),canonical)
        self.assertEqual([x['id'] for x in out],[x['id'] for x in items])
        self.assertEqual(out[0]['content'],{'summary':'Use SQLite'})
        self.assertEqual(out[1]['content'],{'summary':'Ship weekly','body':'Ship every Friday after review'})
        self.assertEqual(out[2]['content'],{'summary':'Never push to main','body':'Never push to main without review'})
        self.assertNotIn('details_bytes',out[2])
        self.assertEqual(out[0]['details_bytes'],size('')+size('a,b'))
        self.assertEqual(rep['shared']['scope'],scope);self.assertEqual(rep['shared']['provenance_summary'],prov)
        self.assertEqual(out[2]['scope'],items[2]['scope']);self.assertEqual(out[2]['evidence_refs'],['E1'])
        self.assertEqual(out[2]['unresolved_conflicts'],items[2]['unresolved_conflicts'])
        for original,compact in zip(items,out):
            for field in ('kind','id','version'):self.assertEqual(compact[field],original[field])
            for field in ('authority','status','current','scope','provenance_summary'):
                self.assertEqual(compact.get(field,rep['shared'].get(field)),original[field])
        self.assertEqual(compact_required([],canonical),([],None))

    def observation(self,f,cid):
        return json.loads(self.query(f,'SELECT continuity_observation_json FROM pm_contexts WHERE context_id=?',
            (cid,))[0]['continuity_observation_json'])

    def test_details_rule_helpers(self):
        data={'required_representation':{'format':'operative_summary_v1'},'required':[
            {'kind':'decision','id':'DEC-2'},{'kind':'constraint','id':'CON-1'},{'kind':'task','id':'T-1'}]}
        held=summary_refs(data)
        self.assertEqual(held,[{'kind':'decision','id':'DEC-2'},{'kind':'constraint','id':'CON-1'}])
        self.assertEqual(summary_refs({'required':data['required']}),[])
        observation={'required_summary_refs':held}
        self.assertTrue(unread(observation,'decision','DEC-2'));self.assertFalse(unread(observation,'decision','DEC-9'))
        self.assertFalse(unread(observation,'task','T-1'));self.assertFalse(unread({},'decision','DEC-2'))
        observation['expanded_refs']=with_expanded(observation,
            [{'kind':'decision','id':'DEC-2','version':3},{'kind':'task','id':'T-1','version':1}])
        self.assertEqual(observation['expanded_refs'],[{'kind':'decision','id':'DEC-2'}])
        self.assertFalse(unread(observation,'decision','DEC-2'));self.assertTrue(unread(observation,'constraint','CON-1'))
        self.assertEqual(with_expanded(observation,[{'kind':'constraint','id':'CON-1'}]),
            [{'kind':'constraint','id':'CON-1'},{'kind':'decision','id':'DEC-2'}])
        self.assertIn('expand_records',message('DEC-2'))

    def test_summary_only_decision_cannot_change_until_its_full_record_is_fetched(self):
        # Actual source transactions on a disposable store; host input, approval
        # and compaction evidence are synthetic fixture callbacks, never native.
        tag=tag_cases.RecoveryTagTests();self.addCleanup(tag.doCleanups)
        with mock.patch.object(bootstrap.BootstrapTests,'fresh',seed_rules):f,h=tag.recovered_source()
        out=f.guard.prepare(f,response_format='compact');self.assertTrue(out['ok'],out)
        data=out['data'];cid=data['context_id'];self.assertEqual(data['response_format'],'compact-recovery-v2')
        self.assertTrue(data['required_representation']['notes'].startswith(
            'Before acting on, changing or contradicting a decision, fetch its full record'))
        self.assertEqual(self.observation(f,cid)['required_summary_refs'],
            [{'kind':'decision','id':'DEC-RULE-0001'},{'kind':'decision','id':'DEC-RULE-0002'}])
        attest(f);f.source_context=cid;attempt=h.source_request(f)
        attempt['mutations'].append({'action':'update','kind':'decision','id':'DEC-RULE-0001','expected_version':1,
            'status':'accepted','content':{'summary':'Weekly batch 21–27 September 2026','body':'Rule 1 revised'}})
        attempt['output_records']['batch-manifest'].append({'kind':'decision','id':'DEC-RULE-0001'})
        replacing=copy.deepcopy(attempt);replacing['request_id']=str(uuid.uuid4())
        replacing['mutations'][-1]={'action':'create','kind':'decision','id':'DEC-RULE-0003','expected_version':0,
            'status':'accepted','scope':TASK_A(f),'content':{'summary':'Weekly batch 21–27 September 2026','body':'Rule 3 replaces rule 1'},
            'supersedes':[{'kind':'decision','id':'DEC-RULE-0001','version':1}]}
        replacing['output_records']['batch-manifest'][-1]={'kind':'decision','id':'DEC-RULE-0003'}
        before=self.sqlstate(f)['durable']
        for request in (attempt,replacing):
            refused=f.core.execute('commit_memory',request);self.assertFalse(refused['ok'],refused)
            self.assertEqual(refused['error']['code'],'DETAILS_REQUIRED',refused)
            self.assertIn('expand_records',refused['error']['message'])
        self.assertEqual(before,self.sqlstate(f)['durable'])
        budget={'max_bytes':65536}
        other=tag.expand(f,cid,refs=[{'kind':'decision','id':'DEC-RULE-0002','version':1}],max_records=1,budget=budget)
        self.assertTrue(other['ok'],other)
        refused=f.core.execute('commit_memory',{**attempt,'request_id':str(uuid.uuid4()),'context_id':other['data']['context_id']})
        self.assertEqual(refused['error']['code'],'DETAILS_REQUIRED',refused)
        fetched=tag.expand(f,cid,refs=[{'kind':'decision','id':'DEC-RULE-0001','version':1}],max_records=1,budget=budget)
        self.assertTrue(fetched['ok'],fetched);fid=fetched['data']['context_id']
        self.assertEqual(self.observation(f,fid)['expanded_refs'],[{'kind':'decision','id':'DEC-RULE-0001'}])
        saved=f.core.execute('commit_memory',{**attempt,'request_id':str(uuid.uuid4()),'context_id':fid})
        self.assertTrue(saved['ok'],saved)


if __name__=='__main__':unittest.main()
