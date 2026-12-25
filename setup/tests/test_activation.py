# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest

ROOT=Path(__file__).resolve().parents[1]
# 6.6.8 (F58): the connection is named "project-memory" ("project-memory-621" until 6.6.7).
from pmsetup.claude_connection import NAME


def invoke(package,project,python,host,apply=False,quiesced=False):
    code="from pathlib import Path;from activate import activate;import sys,json;print(json.dumps(activate(Path(sys.argv[1]),Path(sys.argv[2]),Path(sys.argv[3]),sys.argv[4],apply=sys.argv[5]=='1',quiesced=sys.argv[6]=='1')))"
    return subprocess.run([str(python),'-c',code,str(package),str(project),str(python),host,str(int(apply)),str(int(quiesced))],cwd=ROOT,
                          capture_output=True,text=True,env=dict(os.environ,MEMORY_DIRECT_IO='1',PYTHONDONTWRITEBYTECODE='1'),timeout=90)


def test_fresh_plan_is_read_only(package,tmp_path,private_python):
    project=tmp_path.resolve()/'fresh';project.mkdir()
    p=invoke(package,project,private_python,'codex');assert p.returncode==0,p.stderr
    assert not (project/'project_memory').exists()


@pytest.mark.parametrize('host',['codex','claude-code','cowork'])
def test_fresh_activation_and_repeat_upgrade_preserve_complete_memory(package,tmp_path,private_python,host):
    project=tmp_path.resolve()/'fresh';project.mkdir()
    (project/'user-file.txt').write_text('keep')
    p=invoke(package,project,private_python,host,apply=True);assert p.returncode==0,p.stderr
    memory=project/'project_memory'
    import sqlite3
    def logical():
        values=[]
        for path in [memory/'memory.sqlite',memory/'runtime/continuity.sqlite']:
            with sqlite3.connect(str(path)) as conn:values.append(list(conn.iterdump()))
        return values
    before=logical();config=(memory/'config.yaml').read_bytes()
    plan=invoke(package,project,private_python,host);assert plan.returncode==0,plan.stderr
    same=invoke(package,project,private_python,host,apply=True);assert same.returncode==0,same.stderr
    assert json.loads(same.stdout.splitlines()[-1])['state']=='already_current'
    assert logical()==before
    # A changed helper still requires a real quiesced upgrade; the no-op path
    # must not weaken the existing caller-stop requirement for source changes.
    helper=memory/'scripts/memory_v62.py';helper.write_text(helper.read_text()+'\n# disposable older-file fixture\n')
    failed=invoke(package,project,private_python,host,apply=True);assert failed.returncode!=0
    assert logical()==before
    repeated=invoke(package,project,private_python,host,apply=True,quiesced=True);assert repeated.returncode==0,repeated.stderr
    assert logical()==before and config==(memory/'config.yaml').read_bytes()
    assert (project/'user-file.txt').read_text()=='keep'
    output=json.loads(repeated.stdout.splitlines()[-1]);assert output['hooks']=='awaiting_host_verification'
    if host!='codex':assert not (project/'.codex/config.toml').exists()


def test_unrelated_existing_memory_directory_is_not_reinitialized(package,tmp_path,private_python):
    project=tmp_path.resolve()/'existing';memory=project/'project_memory';memory.mkdir(parents=True)
    (memory/'precious.txt').write_text('keep')
    p=invoke(package,project,private_python,'codex',apply=True,quiesced=True)
    assert p.returncode!=0 and (memory/'precious.txt').read_text()=='keep'
    assert not (memory/'memory.sqlite').exists()


@pytest.mark.parametrize('host',['claude-code','cowork'])
def test_upgrade_keeps_retained_claude_runtime_and_exact_connection_bytes(package,tmp_path,private_python,host):
    project=tmp_path.resolve()/'retained-runtime';project.mkdir()
    first=invoke(package,project,private_python,host,apply=True)
    assert first.returncode==0,first.stderr
    connection=project/'.mcp.json';value=json.loads(connection.read_bytes())
    retained=tmp_path.resolve()/'retained-6.4.0-python'
    # This case verifies preservation, not runtime executability; the separate
    # retained-runtime smoke probe runs the actual installed interpreter.
    value['mcpServers'][NAME]['command']=str(retained)
    value['mcpServers'][NAME]['env']['KEEP_CUSTOM_SETTING']='fixture'
    raw=(json.dumps(value,ensure_ascii=False,indent=3)+'\r\n').encode('utf-8')
    connection.write_bytes(raw);stamp=connection.stat().st_mtime_ns
    helper=project/'project_memory/scripts/memory_v62.py'
    helper.write_bytes(helper.read_bytes()+b'\n# older source fixture\n')
    result=invoke(package,project,private_python,host,apply=True,quiesced=True)
    assert result.returncode==0,result.stderr
    assert connection.read_bytes()==raw and connection.stat().st_mtime_ns==stamp
    report=json.loads(result.stdout.splitlines()[-1])
    assert report['claude_connection']['action']=='preserve'
    assert report['claude_connection']['runtime']==str(retained)
    assert report['claude_connection']['runtime_verified'] is False
    assert (project/'project_memory/mcp-server/project_memory_server.py').read_bytes()==(
        package/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py').read_bytes()


@pytest.mark.parametrize('host',['claude-code','cowork'])
def test_conflicting_claude_connection_refuses_before_any_upgrade(package,tmp_path,private_python,host):
    project=tmp_path.resolve()/'conflicting-runtime';project.mkdir()
    first=invoke(package,project,private_python,host,apply=True)
    assert first.returncode==0,first.stderr
    connection=project/'.mcp.json';value=json.loads(connection.read_bytes())
    value['mcpServers'][NAME]['env']['MEMORY_DIRECT_IO']='0'
    connection.write_text(json.dumps(value))
    helper=project/'project_memory/scripts/memory_v62.py'
    helper.write_bytes(helper.read_bytes()+b'\n# older source fixture\n')
    import hashlib,sqlite3
    def snapshot():
        paths=[project/'project_memory/memory.sqlite',project/'project_memory/runtime/continuity.sqlite']
        dumps=[]
        for path in paths:
            with sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True) as conn:dumps.append(list(conn.iterdump()))
        files={p.relative_to(project).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in project.rglob('*') if p.is_file() and not p.name.endswith(('.sqlite','.sqlite-wal','.sqlite-shm'))}
        return dumps,files
    before=snapshot();result=invoke(package,project,private_python,host,apply=True,quiesced=True)
    assert result.returncode!=0 and 'MCP_CONFLICT' in result.stderr
    assert snapshot()==before


def test_non_ascii_unmanaged_settings_survive_upgrade_with_utf8_mode_disabled(package,tmp_path,private_python):
    project=tmp_path.resolve()/'unicode-settings';project.mkdir()
    (project/'.codex').mkdir()
    config='custom_label = "Ħaż-Żebbuġ — café"\n'
    agents='User instructions: żomm l-istorja.\n'
    # Exact bytes: Path.write_text would turn '\n' into '\r\n' on Windows.
    (project/'.codex/config.toml').write_bytes(config.encode('utf-8'))
    (project/'AGENTS.md').write_bytes(agents.encode('utf-8'))
    code="from pathlib import Path;from activate import activate;import sys;activate(Path(sys.argv[1]),Path(sys.argv[2]),Path(sys.argv[3]),'codex',apply=True)"
    env=dict(os.environ,MEMORY_DIRECT_IO='1',PYTHONDONTWRITEBYTECODE='1',PYTHONUTF8='0')
    result=subprocess.run([str(private_python),'-X','utf8=0','-c',code,str(package),str(project),str(private_python)],
                          cwd=ROOT,env=env,capture_output=True,timeout=90)
    assert result.returncode==0,result.stderr.decode('utf-8',errors='replace')
    assert (project/'.codex/config.toml').read_bytes().startswith(config.encode('utf-8'))
    assert (project/'AGENTS.md').read_bytes().startswith(agents.encode('utf-8'))


@pytest.mark.parametrize('schema',[6,7])
def test_legacy_upgrade_preserves_history_vectors_and_configuration(package,tmp_path,private_python,schema):
    project=tmp_path.resolve()/'legacy';memory=project/'project_memory';memory.mkdir(parents=True)
    config='project_name: Custom\nembeddings:\n  mode: off\ncontext_budget:\n  index_max_lines: 60\n'
    (memory/'config.yaml').write_text(config)
    # Create an old-version disposable fixture. No live memory is queried.
    code="""
from pathlib import Path
import sys,sqlite3,uuid
from activate import core_for,load
package,project=Path(sys.argv[1]),Path(sys.argv[2]);memory=project/'project_memory'
legacy=load('legacy_fixture',package/'codex-skills-folder/project-memory/scripts/memory_db.py')
with sqlite3.connect(memory/'memory.sqlite') as c:
 c.executescript(legacy.DEFAULT_SCHEMA)
 c.execute("INSERT INTO meta VALUES('schema_version','6')")
 c.execute("INSERT INTO sessions VALUES('S','2020-01-01',NULL,NULL)")
 c.execute("INSERT INTO decisions(decision_id,status,summary,rationale,tags) VALUES('D','implemented','Keep history','Original rationale','local')")
 c.execute("INSERT INTO embeddings VALUES('decisions','D','old-model',1,?, 'old')",(b'\\x00\\x00\\x80\\x3f',))
if sys.argv[3]=='7':
 r=core_for(package,memory).execute('migrate_project',{'api_version':1,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),'host_session_key':'test:legacy','agent_id':'root','confirmed':True,'quiesced':True})
 assert r['ok'],r
"""
    made=subprocess.run([str(private_python),'-c',code,str(package),str(project),str(schema)],cwd=ROOT,capture_output=True,text=True)
    assert made.returncode==0,made.stderr
    configuration_before=(memory/'config.yaml').read_text()
    plan=invoke(package,project,private_python,'codex');assert plan.returncode==0,plan.stderr
    assert 'migrate_and_upgrade' in plan.stdout
    applied=invoke(package,project,private_python,'codex',apply=True,quiesced=True);assert applied.returncode==0,applied.stderr
    import sqlite3
    with sqlite3.connect(memory/'memory.sqlite') as c:
        assert c.execute("SELECT summary FROM decisions WHERE decision_id='D'").fetchone()[0]=='Keep history'
        assert c.execute('SELECT * FROM embeddings').fetchone()[4]==b'\x00\x00\x80\x3f'
    configuration_after=(memory/'config.yaml').read_text()
    if schema==7:
        assert configuration_after==configuration_before
    else:
        # The existing 6->7 migration appends its documented runtime defaults.
        # Original settings and the explicit 60-line policy remain byte-for-byte.
        assert configuration_after.startswith(configuration_before)
        addition=configuration_after[len(configuration_before):]
        assert addition.lstrip().startswith('memory_interface:')
        assert 'storage_profile: local-direct' in addition
        assert configuration_after.count('index_max_lines: 60')==1


def test_interrupted_fresh_setup_reuses_migration_receipts(package,tmp_path,private_python):
    project=tmp_path.resolve()/'interrupted';project.mkdir()
    code="""
import activate,sys
from pathlib import Path
original=activate.migrate_pair
def crash(*args,**kw):
 original(*args,**kw)
 raise OSError('simulated interruption after migration')
activate.migrate_pair=crash
activate.activate(Path(sys.argv[1]),Path(sys.argv[2]),Path(sys.executable),'codex',apply=True)
"""
    first=subprocess.run([str(private_python),'-c',code,str(package),str(project)],cwd=ROOT,capture_output=True,text=True)
    assert first.returncode!=0 and 'simulated interruption' in first.stderr
    memory=project/'project_memory'
    saved=json.loads((memory/'runtime/setup-6.3-migration.json').read_text())
    second=invoke(package,project,private_python,'codex',apply=True,quiesced=True)
    assert second.returncode==0,second.stderr
    assert saved==json.loads((memory/'runtime/setup-6.3-migration.json').read_text())
