# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""04-R3: historical commitment is not current action authority.

Primary fixtures use an independent process importing exact original checkpoint04
modules, never relaxed current validation or a manually fabricated committed row.
Other corruption/fault tests are explicitly marked synthetic. No external effect.
"""
from test_v620_m1 import M1Fixture, SCRIPTS
from test_v620_m2_actions import ActionProgressTests, PROFILES
from test_v620_m2_capture import CaptureTests
from test_v620_m2_bootstrap import BootstrapTests
import contextlib, copy, hashlib, json, os, subprocess, sys, uuid
from pathlib import Path
from unittest import mock

# 7.1: the exact 6.2.0 checkpoint-04 sources these tests pin by hash are gone. StandInCheckpoint04ReplayTests (end
# of file) runs the same checks against a stand-in writer, labelled as such everywhere: today's engine in its own
# process with the two checks checkpoint 04 did not have put back. Not evidence about genuine 6.2.0 data.
STAND_IN_NOTE = ('Stand-in for the 6.2.0 checkpoint-04 writer (7.1): today\'s engine, run in its own process, with '
                 'two checks restored to their checkpoint-04 form: an action\'s expected output predicates are '
                 'compared with Python equality, so True passes for 1, when a plan is saved and when a saved plan is '
                 'read back. Not evidence about genuine 6.2.0 data.')
# (today's check, its checkpoint-04 form): each occurs exactly once in memory_v62_actions.py
STAND_IN_CHECKS = (
    ("self.need(all(k in pred and self._json_equal(pred[k],v) for k,v in cond['expected'].items()),",
     "self.need(all(k in pred and pred[k]==v for k,v in cond['expected'].items()),"),
    ("control.need(all(k in pred and control._json_equal(pred[k],v) for k,v in cond['expected'].items()),",
     "control.need(all(k in pred and pred[k]==v for k,v in cond['expected'].items()),"),
)
_STAND_IN = {}


def stand_in_scripts():
    """The stand-in writer's scripts: a copy of today's with STAND_IN_CHECKS put back (once per process)."""
    if 'root' not in _STAND_IN:
        import atexit, shutil, tempfile
        base = Path(tempfile.mkdtemp(prefix='pm620-standin04-'))
        atexit.register(shutil.rmtree, base, True)
        root = base / 'scripts'
        shutil.copytree(SCRIPTS, root, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        actions = root / 'memory_v62_actions.py'
        text = actions.read_text(encoding='utf-8')
        for today, old in STAND_IN_CHECKS:
            assert text.count(today) == 1, 'a check the stand-in restores is not where it was: ' + today
            text = text.replace(today, old)
        actions.write_text(text, encoding='utf-8')
        (base / 'STAND-IN.txt').write_text(STAND_IN_NOTE + '\n', encoding='utf-8')
        _STAND_IN['root'] = root
    return _STAND_IN['root']


class ReplayOutcomeTests(M1Fixture):
    # Fixture methods only, not inherited/recounted test methods.
    for _name, _fn in vars(ActionProgressTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    old_writer = 'genuine'     # 7.1: StandInCheckpoint04ReplayTests sets 'stand-in'

    def historical(self, profile, typ='artifact', *, weak=True, progress=False):
        if self.old_writer == 'stand-in':
            root = stand_in_scripts()
            hashes = {'memory_v62_actions.py': hashlib.sha256((root/'memory_v62_actions.py').read_bytes()).hexdigest()}
            manifest = {'checkpoint_sha256': None, 'stand_in': STAND_IN_NOTE}
        else:
            if not os.environ.get('PM620_ORIGINAL04_SCRIPTS'):
                # 7.0.2: these pin the exact 6.2.0 checkpoint-04 sources by hash; no copy of them survives.
                # 7.1: StandInCheckpoint04ReplayTests runs the same checks against a labelled stand-in.
                self.skipTest('needs the exact 6.2.0 checkpoint-04 engine sources: set PM620_ORIGINAL04_SCRIPTS')
            root = Path(os.environ['PM620_ORIGINAL04_SCRIPTS'])
            manifest = json.loads((root/'ORIGINAL-SOURCE-MANIFEST.json').read_text())
            self.assertEqual(manifest['checkpoint_sha256'],
                             'fca09d64b5a7bf5c333eec77e0b3424db5830f19d34ae71ae59f2a2ad01ba8df')
            hashes = {}
            for entry in manifest['files']:
                p = root/entry['path']; hashes[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
                self.assertEqual(hashes[p.name], entry['sha256'])
                self.assertEqual(p.stat().st_size, entry['bytes'])
            self.assertEqual(hashes['memory_v62_actions.py'],
                             '8c762726646f2cc7eebc6f8151caa550bdd7304dd43b64ed2703bf0b2bf43ff9')
        f = self.fresh_captured(profile)
        body = CaptureTests().body(f, rid=f.active_request_id)
        body['completion_conditions'][0]['expected']['item_count'] = 1
        self.steer(f, 'revise', body=body)
        q = self.plan_req(f, typ=typ)
        if weak:
            q['action']['expected']['outputs']['batch-manifest']['item_count'] = True
            q['action_sha256'] = f.module.digest(q['action'])
        old = self.invoke_child(f, 'request_plan_action', q, scripts=root)
        self.assertTrue(old['ok'], old); self.assert_receipt(f, old)
        operation = 'request_plan_action'
        if progress:
            # Build the exact request from the already captured binding. The new
            # status reader must not be relaxed to admit the old action.
            p, e = self.artifact(f, q)
            q = {k: copy.deepcopy(v) for k,v in q.items() if k not in ('action','action_sha256')}
            q.update(operation_id=str(uuid.uuid4()), request_id=str(uuid.uuid4()),
                     progress={'completed_stages':['batch-manifest'],
                               'remaining_stages':['catalogue','draft-batch'],
                               'next_action':'Continue unfinished weekly batch; no source effect.'},
                     action_observations=[{'action_id':old['data']['persisted_operation_result']['actions'][0]['action_id'],
                         'expected_observation_revision':0, 'state':'verified', 'reason':'Synthetic exact old writer observation.', 'evidence':[e]}])
            operation = 'request_progress'
            old = self.invoke_child(f, operation, q, scripts=root)
            self.assertTrue(old['ok'], old); self.assert_receipt(f, old)
        self.record('genuine-checkpoint04-writer' if self.old_writer == 'genuine' else 'stand-in-checkpoint04-writer',
                    profile=profile, operation=operation,
                    old_source=hashes, checkpoint_sha256=manifest['checkpoint_sha256'], stand_in=manifest.get('stand_in'),
                    request=q, old_response=old, no_external_dispatch=True)
        return f, operation, q, old

    def known_refusal(self, f, op, q, old):
        before = self.sqlstate(f)
        out = f.core.execute(op, q)
        self.assertFalse(out['ok'], out)
        self.assertEqual(out['error']['code'], 'RECOVERY_REQUIRED', out)
        self.assertTrue(out['durable_committed'], out)
        self.assertEqual(out['commit_state'], 'committed', out)
        self.assertTrue(out['replayed'], out)
        self.assertEqual(out['receipt_id'], old['receipt_id'])
        self.assertEqual(out['data']['persisted_receipt'], old['data']['persisted_receipt'])
        self.assertEqual(out['data']['persisted_operation_result'], old['data']['persisted_operation_result'])
        self.assert_receipt(f, out)
        self.assertTrue(out['data']['historical_commit_known'])
        self.assertEqual(out['data']['action_history_validation'], 'refused')
        self.assertFalse(out['data']['applies_to_active_request'])
        self.assertFalse(out['data']['current_action_authorized'])
        self.assertFalse(out['data']['mutation_ready']); self.assertFalse(out['data']['effect_executed'])
        self.assertEqual(out['data']['completion_state'], 'unverified')
        self.assertFalse(out['retry_safe']); self.assertTrue(out['same_request_retry_safe'])
        self.assertIn('never repeat a source effect with a new ID', out['error']['retry_action'])
        self.assertEqual(before, self.sqlstate(f))
        self.record('authenticated-history-refused-current', profile=f.core.profile(), operation=op,
                    request=q, response=out, before=before, after=self.sqlstate(f))
        return out

    def hidden_refusal(self, f, op, q):
        before=self.sqlstate(f); out=f.core.execute(op,q)
        self.assertFalse(out['ok'],out)
        self.assertIsNone(out.get('receipt_id'),out)
        self.assertNotIn('persisted_receipt',out['data'])
        self.assertNotIn('persisted_operation_result',out['data'])
        self.assertFalse(out.get('replayed',False),out)
        self.assertEqual(before,self.sqlstate(f))
        return out

    def test_genuine_old_weak_artifact_replay_retains_exact_history_repeated(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile)
                for _ in range(3):
                    self.known_refusal(f,op,{**q,'request_id':str(uuid.uuid4())},old)
                self.assertEqual(len(self.query(f,'SELECT * FROM pm_commits WHERE operation_id=?',(q['operation_id'],))),1)

    def test_genuine_old_source_and_external_intentions_retain_receipts_not_authority(self):
        for profile in PROFILES:
            for typ in ('source_operation','external_operation'):
                with self.subTest(profile=profile,action_type=typ):
                    f,op,q,old=self.historical(profile,typ=typ)
                    self.known_refusal(f,op,q,old)
                    self.assertEqual(self.row(f,q['action']['action_id'])['state'],'planned')

    def test_genuine_old_weak_progress_replay_preserves_original_result(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile,progress=True)
                self.known_refusal(f,op,q,old)
                self.known_refusal(f,op,q,old)

    def test_unsafe_history_still_refuses_status_and_new_progress_without_repair(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile);self.known_refusal(f,op,q,old)
                before=self.sqlstate(f);s=self.status(f)
                self.assertFalse(s['ok'],s);self.assertEqual(s['error']['code'],'RECOVERY_REQUIRED',s)
                progress={k:copy.deepcopy(v) for k,v in q.items() if k not in ('action','action_sha256')}
                progress.update(operation_id=str(uuid.uuid4()),progress={'completed_stages':[],
                    'remaining_stages':['catalogue','batch-manifest','draft-batch'],'next_action':'Explicit reconciliation needed.'},
                    action_observations=[{'action_id':q['action']['action_id'],'expected_observation_revision':0,
                        'state':'unknown','evidence':[],'reason':'Do not dispatch or replay an effect.'}])
                p=self.hidden_refusal(f,'request_progress',progress)
                self.assertFalse(p['durable_committed']);self.assertEqual(p['commit_state'],'not_committed')
                self.assertEqual(before,self.sqlstate(f))

    def test_legitimate_old_action_replay_survives_later_intent_as_history(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile,weak=False)
                body=CaptureTests().body(f,rid=f.active_request_id);body['objective']='A newer objective, not the original action.'
                self.steer(f,'revise',body=body);before=self.sqlstate(f)
                out=f.core.execute(op,q);self.assertTrue(out['ok'],out);self.assert_receipt(f,out)
                self.assertEqual(old['data']['persisted_operation_result'],out['data']['persisted_operation_result'])
                self.assertFalse(out['data']['applies_to_active_request']);self.assertEqual(before,self.sqlstate(f))

    def test_postauthentication_action_lookup_failure_preserves_known_receipt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile,weak=False);raw=f.core.connection;before=self.sqlstate(f)
                class Proxy:
                    def __init__(self,c):self.c=c
                    def execute(self,sql,*args,**kw):
                        if sql.startswith('SELECT * FROM pm_request_actions WHERE active_request_id='):
                            raise OSError('synthetic unavailable action history after receipt authentication')
                        return self.c.execute(sql,*args,**kw)
                    def __getattr__(self,n):return getattr(self.c,n)
                @contextlib.contextmanager
                def wrapped(**kw):
                    with raw(**kw) as c:yield Proxy(c)
                with mock.patch.object(f.core,'connection',wrapped):out=f.core.execute(op,q)
                self.assertFalse(out['ok'],out);self.assertIsNotNone(out.get('receipt_id'),out);self.assert_receipt(f,out)
                self.assertEqual(old['receipt_id'],out['receipt_id']);self.assertFalse(out['data']['applies_to_active_request'])
                self.assertEqual(before,self.sqlstate(f))

    def test_authenticated_late_observer_error_keeps_history_without_success(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile,weak=False);before=self.sqlstate(f)
                def fault(n,c,d):
                    if n=='m2_action_historical_receipt_authenticated':raise OSError('injected observer failure after known historical commit')
                f.core.fault_hook=fault
                try:out=f.core.execute(op,q)
                finally:f.core.fault_hook=None
                self.assertFalse(out['ok'],out);self.assert_receipt(f,out)
                self.assertEqual(old['receipt_id'],out['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_unknown_empty_replay_finalization_keeps_authenticated_old_fact(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile,weak=False);raw=f.core.connection;before=self.sqlstate(f)
                @contextlib.contextmanager
                def wrapped(**kw):
                    with raw(**kw) as c:yield c
                    if not kw.get('write') and getattr(getattr(getattr(f.core,'_m2_foundation',None),'request_control',None),'receipt',None) is not None:raise f.module.PMError('COMMIT_UNKNOWN','synthetic empty-read ending uncertainty after authentication',commit_state='unknown')
                with mock.patch.object(f.core,'connection',wrapped):out=f.core.execute(op,q)
                self.assertFalse(out['ok'],out);self.assert_receipt(f,out)
                self.assertEqual(out['data']['current_transaction_outcome'],'unknown')
                self.assertEqual(old['receipt_id'],out['receipt_id']);self.assertEqual(before,self.sqlstate(f))

    def test_wrong_request_content_cannot_expose_the_real_receipt(self):
        for profile in PROFILES:
            for field in ('action','active_request_ref','context_generation'):
                with self.subTest(profile=profile,changed=field):
                    f,op,q,old=self.historical(profile);q=copy.deepcopy(q)
                    if field=='action':
                        q['action']['original_operation_id']=str(uuid.uuid4());q['action_sha256']=f.module.digest(q['action'])
                    elif field=='active_request_ref':q[field]['record_version']+=1
                    else:q[field]+=1
                    out=self.hidden_refusal(f,op,q);self.assertEqual(out['error']['code'],'IDEMPOTENCY_KEY_REUSE')
                    self.assertFalse(out['durable_committed'])

    def test_foreign_owner_wrong_task_project_and_epoch_cannot_expose_history(self):
        for profile in PROFILES:
            for field in ('host_session_key','agent_id','task_run_id','project_id','store_epoch'):
                with self.subTest(profile=profile,field=field):
                    f,op,q,old=self.historical(profile);q=copy.deepcopy(q)
                    if field=='host_session_key':q[field]='portable:foreign-owner'
                    elif field=='agent_id':q[field]='foreign-agent'
                    elif field=='task_run_id':q[field]='RUN-'+str(uuid.uuid4())
                    else:q[field]=str(uuid.uuid4())
                    out=self.hidden_refusal(f,op,q);self.assertIsNot(out['durable_committed'],True)

    def test_partial_receipt_validation_never_becomes_authenticated_history(self):
        # Deliberately corrupted receipt metadata on a disposable fixture.
        for profile in PROFILES:
            for field in ('project_id','owner','active_request_ref'):
                with self.subTest(profile=profile,field=field):
                    f,op,q,old=self.historical(profile)
                    row=self.assert_receipt(f,old);validation=json.loads(row['validation_manifest_json'])
                    if field=='active_request_ref':validation[field]['intent_revision']+=1
                    else:validation[field]='unrelated-binding'
                    CaptureTests().mutate_db(f,'UPDATE pm_commits SET validation_manifest_json=? WHERE receipt_id=?',
                                            (f.module.canonical(validation),row['receipt_id']))
                    out=self.hidden_refusal(f,op,q);self.assertFalse(out['durable_committed'])

    def test_missing_changed_revision_stops_before_authentication(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile,progress=True)
                row=self.assert_receipt(f,old);result=json.loads(row['result_json'])
                self.assertTrue(result['changed_requests'])
                result['changed_requests'][0]['record_version']+=1000
                CaptureTests().mutate_db(f,'UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(f.module.canonical(result),row['receipt_id']))
                out=self.hidden_refusal(f,op,q);self.assertFalse(out['durable_committed'])

    def test_unavailable_receipt_lookup_does_not_infer_commit_from_operation_id(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile);raw=f.core.connection;before=self.sqlstate(f)
                class Proxy:
                    def __init__(self,c):self.c=c
                    def execute(self,sql,*args,**kw):
                        if sql.startswith('SELECT * FROM pm_commits WHERE owner_key='):raise OSError('synthetic receipt lookup unavailable')
                        return self.c.execute(sql,*args,**kw)
                    def __getattr__(self,n):return getattr(self.c,n)
                @contextlib.contextmanager
                def wrapped(**kw):
                    with raw(**kw) as c:yield Proxy(c)
                with mock.patch.object(f.core,'connection',wrapped):out=f.core.execute(op,q)
                self.assertFalse(out['ok']);self.assertEqual(out['commit_state'],'unknown',out)
                self.assertIsNone(out['durable_committed']);self.assertIsNone(out.get('receipt_id'))
                self.assertNotIn('persisted_operation_result',out['data']);self.assertEqual(before,self.sqlstate(f))

    def test_new_precommit_failure_does_not_invent_a_receipt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.plan_req(f);before=self.sqlstate(f)
                def fault(n,c,d):
                    if n=='m2_action_before_commit':raise OSError('synthetic precommit failure')
                f.core.fault_hook=fault
                try:out=f.core.execute('request_plan_action',q)
                finally:f.core.fault_hook=None
                self.assertFalse(out['ok']);self.assertFalse(out['durable_committed']);self.assertEqual(out['commit_state'],'not_committed')
                self.assertIsNone(out.get('receipt_id'));self.assertEqual(before,self.sqlstate(f))

    def test_new_postcommit_failure_retains_exact_receipt_on_identical_retry(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f=self.fresh_captured(profile);q=self.plan_req(f)
                def fault(n,c,d):
                    if n=='m2_action_after_commit':raise OSError('synthetic known postcommit failure')
                f.core.fault_hook=fault
                try:out=f.core.execute('request_plan_action',q)
                finally:f.core.fault_hook=None
                self.assertFalse(out['ok']);self.assert_receipt(f,out);before=self.sqlstate(f)
                replay=f.core.execute('request_plan_action',q);self.assertTrue(replay['ok'],replay)
                self.assertEqual(out['data']['persisted_receipt'],replay['data']['persisted_receipt']);self.assertEqual(before,self.sqlstate(f))

    def test_new_unknown_publication_stays_unknown_until_identical_stored_recovery(self):
        for profile in PROFILES:
            for landed in (False,True):
                with self.subTest(profile=profile,landed=landed):
                    f=self.fresh_captured(profile);q=self.plan_req(f);raw=f.core.connection
                    @contextlib.contextmanager
                    def uncertain(**kw):
                        if not kw.get('write'):
                            with raw(**kw) as c:yield c
                        elif landed:
                            with raw(**kw) as c:yield c
                            raise f.module.PMError('COMMIT_UNKNOWN','synthetic landed uncertainty',commit_state='unknown')
                        else:
                            with raw(**kw) as c:
                                yield c
                                raise f.module.PMError('COMMIT_UNKNOWN','synthetic unlanded uncertainty',commit_state='unknown')
                    with mock.patch.object(f.core,'connection',uncertain):out=f.core.execute('request_plan_action',q)
                    self.assertFalse(out['ok']);self.assertEqual(out['commit_state'],'unknown',out)
                    self.assertIsNone(out['durable_committed']);self.assertIsNone(out.get('receipt_id'))
                    self.assertFalse(out['retry_safe']);self.assertTrue(out['same_request_retry_safe'])
                    replay=f.core.execute('request_plan_action',q);self.assertTrue(replay['ok'],replay);self.assert_receipt(f,replay)
                    self.assertEqual(len(self.query(f,'SELECT * FROM pm_commits WHERE operation_id=?',(q['operation_id'],))),1)

    def test_new_pending_notice_cannot_turn_bad_historical_replay_into_authority(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile);CaptureTests().observe(f)
                self.known_refusal(f,op,q,old)

    def test_same_slot_new_operation_cannot_borrow_invalid_historical_commit(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                f,op,q,old=self.historical(profile);other={**q,'operation_id':str(uuid.uuid4()),'request_id':str(uuid.uuid4())}
                out=self.hidden_refusal(f,op,other);self.assertEqual(out['error']['code'],'COMPLETION_EVIDENCE_INCOMPLETE')
                self.assertFalse(out['durable_committed']);self.assertEqual(out['commit_state'],'not_committed')


class StandInCheckpoint04ReplayTests(ReplayOutcomeTests):
    """7.1: every ReplayOutcomeTests check, with the stand-in writer (STAND_IN_NOTE) in place of the genuine one.

    The bodies that use the old writer run again here under names that say stand-in; every inherited name is
    switched off, so each original runs (or skips) once, in ReplayOutcomeTests, under the name it always had.
    """
    old_writer = 'stand-in'


def _standin_copies():
    import inspect
    for name in [n for n in vars(ReplayOutcomeTests) if n.startswith('test_')]:
        body = getattr(ReplayOutcomeTests, name)
        if 'self.historical(' in inspect.getsource(body):
            setattr(StandInCheckpoint04ReplayTests, 'test_standin_' + name[len('test_'):].replace('genuine_', ''), body)
        setattr(StandInCheckpoint04ReplayTests, name, None)


_standin_copies()
