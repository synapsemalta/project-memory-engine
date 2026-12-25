# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.0.4 R2 registered-tool, owner-isolation and unlocked-enrichment regressions."""
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'codex-skills-folder/project-memory/scripts/memory_db.py'
FACADE = ROOT / 'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


class StubServer:
    def __init__(self, **kwargs): self.tools = {}
    def tool(self, **kwargs):
        def register(function):
            from support_mcp_702 import synchronous
            self.tools[kwargs['name']] = synchronous(function)
            return function
        return register


class CandidateCorrections(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pm604-r2-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.m = load('pm604_r2_helper', HELPER)
        sdk = types.ModuleType('mcp.server'); sdk.MCPServer = StubServer
        from support_mcp_702 import stub_types
        with mock.patch.dict(sys.modules, {'memory_db': self.m, 'mcp': types.ModuleType('mcp'), 'mcp.server': sdk, 'mcp.types': stub_types()}):
            self.f = load('pm604_r2_facade', FACADE)
            self.registered = self.f.build_server()
        self.f.ALLOWED_ROOTS[:] = [str(self.root)]

    def project(self, name='project', direct=True):
        project = self.root / name; memory = project / 'project_memory'; memory.mkdir(parents=True)
        (memory / 'config.yaml').write_text('embeddings:\n  mode: off\n')
        self.f.DIRECT_IO = direct
        return project

    def upgraded(self, name='project', direct=True):
        project = self.project(name, direct)
        r = self.registered.tools['memory_upgrade'](project_root=str(project), confirmed=True)
        self.assertTrue(r['ok'], r)
        return project

    @staticmethod
    def rows(db, query):
        with contextlib.closing(sqlite3.connect(db)) as c: return c.execute(query).fetchall()

    def enable_embeddings(self, project):
        (project / 'project_memory/config.yaml').write_text('embeddings:\n  mode: auto\ncontinuity:\n  enabled: false\n')

    def ready(self, endpoint, model):
        return {'reachable': True, 'model_present': True, 'dim': 3, 'endpoint': endpoint, 'model': model}

    def save(self, project, identifier='DEC-main', summary='first'):
        return self.f.invoke(str(project), 'upsert_decision', id=identifier, status='proposed', summary=summary)

    def child(self, project, direct, update_same=False, summarize='newer'):
        code = '''
import importlib.util,json,sys
s=importlib.util.spec_from_file_location('child',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
db=sys.argv[2];direct=sys.argv[3]=='1'
c=m.get_observer_conn(db,direct_io=direct)
assert c.execute("SELECT summary FROM decisions WHERE decision_id='DEC-main'").fetchone()[0]=='first'
m.finish_conn(c)
m.probe_endpoint=lambda e,model:{'reachable':True,'model_present':True,'dim':3,'endpoint':e,'model':model}
m.embed_texts=lambda *a,**k:[[9.0,8.0,7.0]]
args=m.build_parser().parse_args((['--direct-io'] if direct else [])+[db,'upsert_decision','--id',sys.argv[4],'--status','proposed','--summary',sys.argv[5]])
args.direct_io=direct
r=m.execute_command(args)
assert r['ok'] and r['durable_committed'],r
print('child-completed')
'''
        result = subprocess.run([sys.executable, '-B', '-c', code, str(HELPER), str(project/'project_memory/memory.sqlite'),
                                 '1' if direct else '0', 'DEC-main' if update_same else 'DEC-other', summarize],
                                capture_output=True, text=True, timeout=6)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('child-completed', result.stdout)

    def test_088_registered_upgrade_and_boot_honor_both_modes(self):
        for direct in (False, True):
            with self.subTest(direct=direct):
                p = self.upgraded('mode-'+str(direct), direct)
                result = self.registered.tools['memory_boot'](project_root=str(p))
                self.assertTrue(result['ok'], result)
                self.assertFalse(result['upgrade']['needs_upgrade'], result)
                if direct:
                    self.f.DIRECT_IO = False
                    with self.assertRaisesRegex(sqlite3.OperationalError, 'UNSAFE_COPY_MODE'):
                        self.f.upgrade_state(str(p))
                    self.f.DIRECT_IO = True
                    self.assertTrue(self.registered.tools['memory_boot'](project_root=str(p))['ok'])

    def test_089_postflight_failure_retains_successful_commit(self):
        p = self.project(); real = self.f.upgrade_state; calls=[]
        def fail_postflight(root):
            calls.append(root)
            if len(calls)>1: raise RuntimeError('injected diagnostic failure')
            return real(root)
        with mock.patch.object(self.f, 'upgrade_state', side_effect=fail_postflight):
            r = self.registered.tools['memory_upgrade'](project_root=str(p), confirmed=True)
        self.assertTrue(r['ok'], r); self.assertIs(r['durable_committed'], True)
        self.assertEqual(r['commit_state'], 'committed'); self.assertIs(r['retry_safe'], False)
        self.assertEqual(r['warnings'][-1]['code'], 'POSTFLIGHT_FAILED')
        self.assertEqual(self.rows(p/'project_memory/memory.sqlite','SELECT count(*) FROM steps')[0][0],1)

    def test_090_observer_does_not_bootstrap_or_switch_journaling(self):
        p = self.project(); db=p/'project_memory/memory.sqlite'
        with contextlib.closing(sqlite3.connect(db)) as c:
            c.executescript("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT); CREATE TABLE steps(step_id TEXT); INSERT INTO meta VALUES('schema_version','7'); INSERT INTO meta VALUES('skill_version','future');")
            c.commit()
        before=db.read_bytes()
        state=self.f.upgrade_state(str(p)); self.assertTrue(state['database_is_newer_than_server'])
        self.assertEqual(db.read_bytes(),before)
        self.assertEqual(self.rows(db,'PRAGMA journal_mode')[0][0],'delete')
        missing=p/'absent.sqlite'
        with self.assertRaises(FileNotFoundError): self.m.get_observer_conn(str(missing),direct_io=True)
        self.assertFalse(missing.exists())

    def test_091_checkpoint_keys_cannot_cross_chat_or_agent(self):
        for direct in (False,True):
            with self.subTest(direct=direct):
                p=self.upgraded('owners-'+str(direct),direct)
                payload={'payload_version':1,'objective':'same','current_subtask':'check','exact_next_action':'continue','last_completed':'setup',
                         'user_constraints':[],'working_files':[],'evidence':[],'test_state':[], 'provisional_hypotheses':[],
                         'open_questions':[],'active_task_ids':[],'relevant_decision_ids':[]}
                path=p/'payload.json';path.write_text(json.dumps(payload))
                def cp(chat,agent):
                    return self.f.invoke(str(p),'checkpoint',from_json=str(path),trigger='policy',host='test',host_session_id=chat,agent_id=agent,idempotency_key='shared-key')
                first=cp('chat-A','root');retry=cp('chat-A','root')
                self.assertTrue(first['ok'] and retry['ok']);self.assertTrue(json.loads(retry['stdout'])['deduplicated'])
                db=p/'project_memory/runtime/continuity.sqlite'
                before={t:self.rows(db,'SELECT * FROM '+t) for t in ('host_sessions','agent_state','checkpoints')}
                for chat,agent in (('chat-B','root'),('chat-A','child')):
                    r=cp(chat,agent);self.assertFalse(r['ok'],r);self.assertIn('OWNER_MISMATCH',r['stderr'])
                    for table,rows in before.items():self.assertEqual(self.rows(db,'SELECT * FROM '+table),rows)

    def test_092_slow_provider_releases_storage_for_independent_clients(self):
        for direct in (False,True):
            with self.subTest(direct=direct):
                p=self.upgraded('barrier-'+str(direct),direct);self.enable_embeddings(p)
                def provider(*a,**k):
                    self.child(p,direct)
                    return [[1.0,2.0,3.0]]
                with mock.patch.object(self.m,'probe_endpoint',side_effect=self.ready),mock.patch.object(self.m,'embed_texts',side_effect=provider):r=self.save(p)
                self.assertTrue(r['ok'],r);self.assertEqual(r['follow_up']['embedding']['status'],'stored',r)

    def test_093_late_embedding_cannot_replace_newer_source_vector(self):
        p=self.upgraded();self.enable_embeddings(p)
        def provider(*a,**k):
            self.child(p,True,update_same=True)
            return [[1.0,2.0,3.0]]
        with mock.patch.object(self.m,'probe_endpoint',side_effect=self.ready),mock.patch.object(self.m,'embed_texts',side_effect=provider):r=self.save(p)
        self.assertEqual(r['follow_up']['embedding']['status'],'obsolete',r)
        db=p/'project_memory/memory.sqlite'
        self.assertEqual(self.rows(db,"SELECT summary FROM decisions WHERE decision_id='DEC-main'")[0][0],'newer')
        self.assertEqual(self.rows(db,"SELECT hex(vec) FROM embeddings WHERE ref_id='DEC-main'")[0][0],self.m._pack_vec([9.,8.,7.]).hex().upper())

    def test_094_provider_failure_keeps_source_and_fts_committed(self):
        p=self.upgraded();self.enable_embeddings(p)
        with mock.patch.object(self.m,'probe_endpoint',side_effect=RuntimeError('provider failed')):r=self.save(p)
        self.assertTrue(r['ok'],r);self.assertTrue(r['durable_committed']);self.assertFalse(r['retry_safe'])
        self.assertEqual(r['follow_up']['embedding']['status'],'failed',r)
        db=p/'project_memory/memory.sqlite'
        self.assertEqual(self.rows(db,"SELECT summary FROM decisions WHERE decision_id='DEC-main'")[0][0],'first')
        self.assertEqual(self.rows(db,"SELECT summary FROM mem_fts WHERE kind='decisions' AND ref_id='DEC-main'")[0][0],'first')

    def test_095_file_hashing_precedes_database_ownership(self):
        p=self.upgraded();file=p/'source.txt';file.write_text('content');observed=[]
        real=self.m._hash_file
        def check(path):
            observed.append(path)
            self.assertFalse(any(state['depth'] for state in self.m._IO_STATES.values()))
            self.assertFalse(Path(str(p/'project_memory/memory.sqlite')+'.lock').exists())
            return real(path)
        with mock.patch.object(self.m,'_hash_file',side_effect=check):
            r=self.f.invoke(str(p),'add_step',type='implementation',summary='file observation',files=str(file))
        self.assertTrue(r['ok'],r);self.assertIn(str(file),observed)
        self.assertEqual(self.rows(p/'project_memory/memory.sqlite','SELECT last_hash FROM files WHERE path='+"'"+str(file)+"'")[0][0],real(file))

    def test_096_failed_vector_publication_does_not_repeat_source(self):
        p=self.upgraded();self.enable_embeddings(p)
        with mock.patch.object(self.m,'probe_endpoint',side_effect=self.ready),mock.patch.object(self.m,'embed_texts',return_value=[[1.,2.,3.]]),mock.patch.object(self.m,'store_vector',side_effect=sqlite3.OperationalError('disk full')):r=self.save(p)
        self.assertTrue(r['ok'],r);self.assertTrue(r['durable_committed']);self.assertFalse(r['retry_safe'])
        self.assertEqual(r['follow_up']['embedding']['status'],'failed',r)
        self.assertEqual(self.rows(p/'project_memory/memory.sqlite',"SELECT count(*) FROM decisions WHERE decision_id='DEC-main'")[0][0],1)

    def test_097_changed_provider_config_rejects_late_result(self):
        p=self.upgraded();self.enable_embeddings(p)
        def provider(*a,**k):
            cfg=p/'project_memory/config.yaml';cfg.write_text(cfg.read_text().replace('mode: auto','mode: off'))
            return [[1.,2.,3.]]
        with mock.patch.object(self.m,'probe_endpoint',side_effect=self.ready),mock.patch.object(self.m,'embed_texts',side_effect=provider):r=self.save(p)
        self.assertEqual(r['follow_up']['embedding']['status'],'obsolete',r)
        self.assertEqual(self.rows(p/'project_memory/memory.sqlite','SELECT count(*) FROM embeddings')[0][0],0)


if __name__=='__main__':unittest.main(verbosity=2)
