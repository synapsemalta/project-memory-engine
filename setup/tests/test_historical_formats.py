# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Actual historical DDL, synthetic records, exact preservation, and refusal cases."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
FORMATS = json.loads((Path(__file__).parent/'fixtures/historical-formats.json').read_text(encoding='utf-8'))


def make_fixture(project, label, mode='wal'):
    memory = project/'project_memory'; memory.mkdir(parents=True)
    item = FORMATS[label]
    with contextlib.closing(sqlite3.connect(memory/'memory.sqlite')) as conn:
        conn.executescript(item['durable_sql'])
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'meta' in names:
            conn.executemany('INSERT INTO meta VALUES(?,?)', [('schema_version',item['schema']),('skill_version',label),('custom_value','preserve Ħaż-Żebbuġ')])
        conn.execute("INSERT INTO sessions VALUES('S-old','2020-01-01',NULL,NULL)")
        conn.execute("INSERT INTO steps(step_id,ts,session_id,type,summary,details) VALUES('STEP-old','2020-01-01','S-old','work','Earlier work','Original details')")
        conn.execute("INSERT INTO tasks(task_id,status,summary) VALUES('TASK-old','in_progress','Original task')")
        conn.execute("INSERT INTO decisions(decision_id,status,summary,rationale) VALUES('DEC-old','accepted','Keep history','Original rationale')")
        conn.execute("INSERT INTO artifacts(artifact_id,path,description) VALUES('ART-old','old.txt','Original artifact')")
        conn.execute("INSERT INTO files VALUES('old.txt','original-hash','2020-01-01')")
        if 'embeddings' in names:
            conn.execute("INSERT INTO embeddings VALUES('decisions','DEC-old','old-model',2,?,'2020-01-01')", (bytes.fromhex('0000803f00000000'),))
        conn.execute('CREATE TABLE custom_extension(key TEXT PRIMARY KEY, data BLOB)')
        conn.execute('INSERT INTO custom_extension VALUES(?,?)',('keep',b'\x00\xff\x01'))
        conn.commit(); conn.execute('PRAGMA journal_mode='+mode)
    if 'continuity_sql' in item:
        (memory/'runtime').mkdir()
        with contextlib.closing(sqlite3.connect(memory/'runtime/continuity.sqlite')) as conn:
            conn.executescript(item['continuity_sql'])
            conn.execute("INSERT INTO continuity_meta VALUES('schema_version','1')")
            conn.execute("INSERT INTO continuity_meta VALUES('custom_key','original')")
            payload=json.dumps({'payload_version':1,'objective':'Recover this original working detail','exact_next_action':'Continue original step'})
            sha=hashlib.sha256(payload.encode()).hexdigest()
            conn.execute("INSERT INTO host_sessions(host_session_key,host,created_ts,updated_ts) VALUES('test:old','test','2020-01-01','2020-01-01')")
            conn.execute("INSERT INTO agent_state(host_session_key,agent_id,last_checkpoint_id,updated_ts) VALUES('test:old','root','CP-old','2020-01-01')")
            conn.execute("INSERT INTO checkpoints(checkpoint_id,host_session_key,agent_id,generation,trigger,status,payload_json,payload_sha256,created_ts,updated_ts) VALUES('CP-old','test:old','root',0,'policy','active',?,?,'2020-01-01','2020-01-01')",(payload,sha))
            conn.execute("INSERT INTO emergency_snapshots(snapshot_id,host_session_key,agent_id,checkpoint_id,phase,payload_json,payload_sha256,created_ts) VALUES('SNAP-old','test:old','root','CP-old','pre',?,?,'2020-01-01')",(payload,sha))
            conn.execute("INSERT INTO compaction_events(compaction_event_id,host_session_key,agent_id,generation,phase,checkpoint_id,snapshot_id,created_ts) VALUES('COMP-old','test:old','root',1,'pre','CP-old','SNAP-old','2020-01-01')")
            conn.execute('CREATE TABLE custom_continuity(key TEXT, payload TEXT)')
            conn.execute("INSERT INTO custom_continuity VALUES('working','Keep provisional detail')")
            conn.commit(); conn.execute('PRAGMA journal_mode='+mode)
    config = 'project_name: "Żebbuġ fixture"\nparent_memory: "../../project_memory"\nembeddings:\n  mode: off\ncontext_budget:\n  index_max_lines: 60\n'
    # Exercise LF and Windows CRLF preservation on every host.
    if mode == "wal": config = config.replace("\n", "\r\n")
    (memory/'config.yaml').write_bytes(config.encode("utf-8"))
    (memory/'INDEX.md').write_text('# Project Index\n\n## State Snapshot\n- Original project snapshot\n',encoding='utf-8')
    (memory/'CURRENT.md').write_text('Original provisional view',encoding='utf-8')
    (memory/'scripts').mkdir(); (memory/'scripts/memory_db.py').write_text('# old helper preserved in backup\n')
    return memory


def rows(path):
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return {name: {'columns':[r[1] for r in conn.execute('PRAGMA table_info("'+name+'")')],
                       'rows':conn.execute('SELECT * FROM "'+name+'"').fetchall()}
                for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'mem_fts%' ORDER BY name")}


def unchanged_original(path, before):
    with contextlib.closing(sqlite3.connect(path)) as conn:
        for name, item in before.items():
            got=conn.execute('SELECT '+','.join('"'+c+'"' for c in item['columns'])+' FROM "'+name+'"').fetchall()
            expected=item['rows']
            if name in {'meta','continuity_meta'}:
                # Explicit schema/engine/paired-identity stamps are migration metadata.
                got=dict(got)
                for key,value in expected:
                    if key not in {'schema_version','skill_version'}: assert got[key]==value
            else: assert sorted(got,key=repr)==sorted(expected,key=repr),name


def invoke(package, project, python, apply=False):
    code="from pathlib import Path;from activate import activate;import sys,json;print(json.dumps(activate(Path(sys.argv[1]),Path(sys.argv[2]),Path(sys.executable),'codex',apply=sys.argv[3]=='1',quiesced=sys.argv[3]=='1')))"
    return subprocess.run([str(python),'-B','-c',code,str(package),str(project),'1' if apply else '0'],
        cwd=os.environ.get('PM_ACTIVATOR_ROOT',ROOT),env=dict(os.environ,MEMORY_DIRECT_IO='1',PYTHONDONTWRITEBYTECODE='1'),
        capture_output=True,text=True,encoding='utf-8',timeout=100)


@pytest.mark.parametrize('label',list(FORMATS))
@pytest.mark.parametrize('mode',['delete','wal'])
def test_historical_format_migration_preserves_all_original_columns(package,tmp_path,private_python,label,mode):
    project=tmp_path.resolve()/'legacy';memory=make_fixture(project,label,mode)
    paths=[memory/'memory.sqlite']
    if (memory/'runtime/continuity.sqlite').exists():paths.append(memory/'runtime/continuity.sqlite')
    before=[rows(p) for p in paths];config=(memory/'config.yaml').read_bytes();index=(memory/'INDEX.md').read_bytes()
    planned=invoke(package,project,private_python);assert planned.returncode==0,planned.stderr
    assert json.loads(planned.stdout)['legacy_backup_and_trial_required'] is True
    for p,old in zip(paths,before):assert rows(p)==old
    assert not (memory/'upgrade-audits').exists()
    applied=invoke(package,project,private_python,True);assert applied.returncode==0,applied.stderr
    for p,old in zip(paths,before):unchanged_original(p,old)
    assert (memory/'config.yaml').read_bytes().startswith(config)
    assert (memory/'INDEX.md').read_bytes()==index
    assert (memory/'CURRENT.md').read_text()=='Original provisional view'
    report=json.loads((memory/'runtime/setup-legacy-schema.json').read_text())
    assert report['complete'] and report['trial_verified'] and report['original_columns_and_rows_preserved']
    for item,old in zip(report['pair'],before):assert rows(Path(item['backup']))==old
    assert (Path(report['audit'])/'prior-files/scripts/memory_db.py').read_text()=='# old helper preserved in backup\n'
    with contextlib.closing(sqlite3.connect(memory/'memory.sqlite')) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]=='8'
        assert conn.execute("SELECT COUNT(*) FROM pm_records WHERE record_id IN ('STEP-old','TASK-old','DEC-old','ART-old')").fetchone()[0]==4
    pair=[memory/'memory.sqlite',memory/'runtime/continuity.sqlite'];after=[rows(p) for p in pair]
    repeated=invoke(package,project,private_python,True);assert repeated.returncode==0,repeated.stderr
    assert json.loads(repeated.stdout)['state']=='already_current'
    assert [rows(p) for p in pair]==after


INVENTORIES=[{'source_zip':'old.zip','source_sha256':'a'*64,'bundle':'old','stage':'stage','audit':'audit','backup':'backup','trial':'trial'},
             {'archive':'old.zip','package':'old','audit':'audit','trial':'trial','binding':
              {'api_version':1,'host_session_key':'test:old','agent_id':'root','deadline_ms':30000,
               'project_id':'old-project','store_epoch':'old-epoch','task_run_id':'old-task','context_generation':0},'context_id':'context'}]


@pytest.mark.parametrize('inventory',INVENTORIES)
def test_path_inventory_is_not_an_interrupted_upgrade(package,tmp_path,private_python,inventory):
    project=tmp_path.resolve()/'current';project.mkdir()
    first=invoke(package,project,private_python,True);assert first.returncode==0,first.stderr
    path=project/'project_memory/runtime/upgrade-arbitrary-old-version-paths.json';path.write_text(json.dumps(inventory))
    before=path.read_bytes()
    again=invoke(package,project,private_python,True);assert again.returncode==0,again.stderr
    assert json.loads(again.stdout)['state']=='already_current'
    assert path.read_bytes()==before
    # Exercise the updater too, rather than only the activator's no-op path.
    helper=project/'project_memory/scripts/memory_v62.py';helper.write_text(helper.read_text()+'\n# older helper\n')
    updated=invoke(package,project,private_python,True);assert updated.returncode==0,updated.stderr
    assert path.read_bytes()==before


@pytest.mark.parametrize('value',[{'state':'installing'}, {'state':'backing_up'}, {}, {'state':'complete','unexpected':True}, None])
def test_ambiguous_or_incomplete_upgrade_records_do_not_get_ignored(package,tmp_path,private_python,value):
    project=tmp_path.resolve()/'legacy';memory=make_fixture(project,'6.0.1')
    path=memory/'runtime/upgrade-very-old-paths.json'
    # A valid complete journal remains admissible; all other shapes must stop.
    path.write_text('{broken' if value is None else json.dumps(value))
    before=rows(memory/'memory.sqlite')
    result=invoke(package,project,private_python)
    if value and value.get('state')=='complete':assert result.returncode==0,result.stderr
    else:
        assert result.returncode!=0
        assert not (memory/'upgrade-audits').exists()
    assert rows(memory/'memory.sqlite')==before


@pytest.mark.parametrize('problem',['future','unknown_table_shape','continuity_mismatch','future_engine'])
def test_unknown_formats_fail_before_any_migration(package,tmp_path,private_python,problem):
    project=tmp_path.resolve()/'legacy';memory=make_fixture(project,'6.0.1')
    db=memory/('runtime/continuity.sqlite' if problem=='continuity_mismatch' else 'memory.sqlite')
    with contextlib.closing(sqlite3.connect(db)) as conn:
        if problem=='future_engine':(memory/'scripts/memory_v62.py').write_text("VERSION = '99.0.0'\n")
        elif problem=='unknown_table_shape':conn.execute('ALTER TABLE tasks RENAME COLUMN summary TO something_else')
        else:conn.execute("UPDATE "+('continuity_meta' if problem=='continuity_mismatch' else 'meta')+" SET value='99' WHERE key='schema_version'")
        conn.commit()
    before=rows(db);result=invoke(package,project,private_python,True)
    assert result.returncode!=0 and rows(db)==before
    assert not (memory/'runtime/setup-legacy-schema.json').exists()


def test_committed_bridge_resumes_after_report_interruption(package,tmp_path):
    from activate import load
    from pmsetup import legacy_schema as bridge
    from unittest import mock
    project=tmp_path.resolve()/'legacy';memory=make_fixture(project,'6.0.1')
    legacy=load('fixture_bridge',package/'codex-skills-folder/project-memory/scripts/memory_db.py')
    original=bridge.write_json
    def interrupt(path,value):
        if path.name==bridge.JOURNAL and value.get('complete'):raise OSError('interrupted after commit')
        original(path,value)
    with mock.patch.object(bridge,'write_json',interrupt),pytest.raises(OSError):bridge.bridge(package,project,legacy)
    old=json.loads((memory/'runtime'/bridge.JOURNAL).read_text());data=rows(memory/'memory.sqlite')
    result=bridge.bridge(package,project,legacy)
    assert result['complete'] and result['audit']==old['audit']
    assert rows(memory/'memory.sqlite')==data


def test_trial_preservation_failure_keeps_original_databases(package,tmp_path):
    from activate import load
    from pmsetup import legacy_schema as bridge
    from unittest import mock
    project=tmp_path.resolve()/'legacy';memory=make_fixture(project,'6.0.1')
    legacy=load('fixture_bridge',package/'codex-skills-folder/project-memory/scripts/memory_db.py')
    before=rows(memory/'memory.sqlite');original=bridge.transform
    def corrupt(conn,*args):
        original(conn,*args);conn.execute("UPDATE decisions SET summary='unwanted change'")
    with mock.patch.object(bridge,'transform',corrupt),pytest.raises(Exception,match='trial changed'):bridge.bridge(package,project,legacy)
    assert rows(memory/'memory.sqlite')==before


def test_missing_quiescence_refuses_early_migration(package,tmp_path,private_python):
    project=tmp_path.resolve()/'legacy';memory=make_fixture(project,'6.0.1');before=rows(memory/'memory.sqlite')
    code="from pathlib import Path;from activate import activate;import sys;activate(Path(sys.argv[1]),Path(sys.argv[2]),Path(sys.executable),'codex',apply=True)"
    result=subprocess.run([str(private_python),'-c',code,str(package),str(project)],cwd=ROOT,capture_output=True,text=True)
    assert result.returncode!=0 and 'Close other memory callers' in result.stderr
    assert rows(memory/'memory.sqlite')==before and not (memory/'runtime/setup-legacy-schema.json').exists()


@pytest.mark.parametrize('tamper',['backup','live'])
def test_bridge_resume_refuses_changed_sources_or_backups(package,tmp_path,tamper):
    from activate import load
    from pmsetup import legacy_schema as bridge
    from unittest import mock
    project=tmp_path.resolve()/'legacy';memory=make_fixture(project,'6.0.1')
    legacy=load('fixture_bridge',package/'codex-skills-folder/project-memory/scripts/memory_db.py')
    with mock.patch.object(bridge,'transform',side_effect=OSError('interrupted trial')),pytest.raises(OSError):
        bridge.bridge(package,project,legacy)
    state=json.loads((memory/'runtime'/bridge.JOURNAL).read_text())
    path=Path(state['pair'][0]['backup']) if tamper=='backup' else memory/'memory.sqlite'
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE decisions SET summary='Changed after backup'");conn.commit()
    before=rows(memory/'memory.sqlite')
    with pytest.raises(Exception,match='changed'):bridge.bridge(package,project,legacy)
    assert rows(memory/'memory.sqlite')==before
