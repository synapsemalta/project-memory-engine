# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pmsetup.downloads import download, extract_archive, verify_embeddings, pull_model, tls_context
from pmsetup.engine import Engine
from pmsetup.integrations import install_integration, activation_prompt, command
from pmsetup.ownership import Ownership
from pmsetup.system import SetupError, Cancelled, write_json, read_json, digest, detect_hosts, setup_lock, safe_report, Locations


@pytest.mark.parametrize('system',['Darwin','Windows'])
@pytest.mark.parametrize('host',['codex','claude-code','cowork'])
def test_selective_install_and_uninstall_preserve_other_settings_and_project_data(loc,system,host):
    loc.system=system
    state={'format':1,'integrations':{},'files':{},'hooks':{}}
    owned=Ownership(loc.data,state)
    original={'hooks':{'SessionStart':[{'hooks':[{'type':'command','command':'my-existing-hook'}]}]},'custom':'keep'}
    cfg=loc.home/('.codex/hooks.json' if host=='codex' else '.claude/settings.json')
    write_json(cfg,original)
    memory=loc.home/'project/project_memory';memory.mkdir(parents=True)
    for name in ['memory.sqlite','continuity.sqlite','embedding.bin','backup.bak']:
        (memory/name).write_bytes(b'preserve-'+name.encode())
    before={p.name:p.read_bytes() for p in memory.iterdir()}
    state['integrations'][host]=install_integration(loc,host,owned)
    first=cfg.read_bytes()
    install_integration(loc,host,owned)
    assert first==cfg.read_bytes(), 'Repeat install must not duplicate hooks'
    assert set(state['integrations'])=={host}
    assert owned.remove(host)==[]
    assert read_json(cfg)==original
    assert {p.name:p.read_bytes() for p in memory.iterdir()}==before
    assert not state['integrations']


def test_modified_owned_file_is_never_deleted_or_overwritten(loc):
    state={};owner=Ownership(loc.data,state);path=loc.home/'skill.md'
    owner.put(path,b'installed','codex');path.write_bytes(b'user changes')
    with pytest.raises(SetupError,match='changed'):
        owner.put(path,b'upgrade','codex')
    warnings=owner.remove('codex')
    assert warnings and path.read_bytes()==b'user changes'
    assert state['integrations']['codex']['status']=='changes_preserved'


def test_existing_skill_is_backed_up_and_restored(loc):
    state={};owner=Ownership(loc.data,state);path=loc.home/'skill.md';path.write_bytes(b'original')
    owner.put(path,b'first','codex');owner.put(path,b'updated','codex')
    owner.remove('codex');assert path.read_bytes()==b'original'


def test_uninstall_does_not_reenable_an_old_project_memory_skill(loc):
    from pmsetup.integrations import skill_directory
    path=skill_directory(loc,'codex')/'SKILL.md';path.parent.mkdir(parents=True);path.write_text('old Project Memory skill')
    state={};owner=Ownership(loc.data,state)
    state['integrations']['codex']=install_integration(loc,'codex',owner)
    backup=Path(state['files'][str(path)]['backup'])
    owner.remove('codex')
    assert not path.exists() and backup.read_text()=='old Project Memory skill'


def test_cowork_plugin_is_guided_import_not_a_claim_of_active_hooks(loc):
    state={};owner=Ownership(loc.data,state);result=install_integration(loc,'cowork',owner)
    assert result['status']=='awaiting_plugin_import' and result['hooks']=='unverified'
    with zipfile.ZipFile(result['plugin']) as z:
        assert '.claude-plugin/plugin.json' in z.namelist()
        assert all(not name.endswith(('.sqlite','.bak')) for name in z.namelist())


def test_codex_bundle_identity_handles_different_application_name(loc):
    import plistlib
    loc.system='Darwin';path=loc.home/'Applications/ChatGPT.app/Contents';path.mkdir(parents=True)
    (path/'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier':'com.openai.codex'}))
    found=next(h for h in detect_hosts(loc,which=lambda _:None,probe_versions=False) if h.key=='codex')
    assert found.detected and found.location.endswith('.app')


def test_managed_mac_search_startup_uses_only_current_user_and_loopback(loc):
    from pmsetup.startup import configure_startup
    import plistlib
    loc.system='Darwin';exe=loc.data/'ollama/0.35.1/ollama';exe.parent.mkdir(parents=True);exe.write_bytes(b'fixture')
    result=configure_startup(loc,{'ollama_managed_executable':str(exe)})
    doc=plistlib.loads(Path(result['path']).read_bytes())
    assert doc['EnvironmentVariables']['OLLAMA_HOST']=='127.0.0.1:11434'
    assert doc['ProgramArguments']==[str(exe),'serve']
    assert str(loc.home) in result['path'] and result['scope']=='current_user'


def test_existing_ollama_startup_is_not_changed(loc):
    from pmsetup.startup import configure_startup
    assert configure_startup(loc,{})['status']=='existing_ollama_preserved'
    assert not (loc.home/'Library/LaunchAgents').exists()


def test_uninstall_removes_only_owned_project_connections_and_keeps_memory(loc):
    from pmsetup.project_links import remember_project,remove_project_links,BEGIN,END
    project=loc.home/'project';memory=project/'project_memory';memory.mkdir(parents=True)
    (memory/'memory.sqlite').write_bytes(b'precious memory')
    (project/'.codex').mkdir()
    managed=BEGIN+'\n[mcp_servers.project-memory-621]\ncommand = "private-python"\n'+END
    cfg=project/'.codex/config.toml';cfg.write_text('model = "user-choice"\n'+managed+'\n')
    (project/'AGENTS.md').write_text('User instructions\n'+managed)
    state={};remember_project(state,project,'codex')
    assert remove_project_links(state,['codex'])==[]
    assert cfg.read_text()=='model = "user-choice"\n\n'
    assert (project/'AGENTS.md').read_text()=='User instructions\n'
    assert (memory/'memory.sqlite').read_bytes()==b'precious memory'


def test_shared_claude_project_connection_remains_until_both_integrations_removed(loc):
    from pmsetup.project_links import remember_project,remove_project_links
    project=loc.home/'project';project.mkdir()
    connection={'type':'stdio','command':'private-python','args':['memory-server']}
    write_json(project/'.mcp.json',{'mcpServers':{'project-memory-621':connection,'other':{'command':'keep'}}})
    state={};remember_project(state,project,'claude-code');remember_project(state,project,'cowork')
    remove_project_links(state,['claude-code'])
    assert read_json(project/'.mcp.json')['mcpServers']['project-memory-621']==connection
    remove_project_links(state,['cowork'])
    assert read_json(project/'.mcp.json')['mcpServers']=={'other':{'command':'keep'}}


def test_corrupt_backup_is_not_restored(loc):
    state={};owner=Ownership(loc.data,state);path=loc.home/'skill.md';path.write_bytes(b'original')
    owner.put(path,b'installed','codex');Path(state['files'][str(path)]['backup']).write_bytes(b'corrupt')
    with pytest.raises(SetupError):owner.remove('codex')
    assert path.read_bytes()==b'installed'


def test_interrupted_owned_write_can_retry_exact_payload(loc,monkeypatch):
    import pmsetup.ownership as module
    state={};owner=Ownership(loc.data,state);path=loc.home/'skill.md';path.write_bytes(b'original')
    original_write=module.atomic_write
    def fail(target,data):
        if target==path:raise OSError('simulated disk failure')
        original_write(target,data)
    monkeypatch.setattr(module,'atomic_write',fail)
    with pytest.raises(OSError):owner.put(path,b'new','codex')
    assert path.read_bytes()==b'original'
    monkeypatch.setattr(module,'atomic_write',original_write)
    owner=Ownership(loc.data,read_json(loc.state_file));owner.put(path,b'new','codex')
    assert path.read_bytes()==b'new'
    owner.remove('codex');assert path.read_bytes()==b'original'


def test_hook_changes_and_unrelated_entries_are_preserved(loc):
    state={};owner=Ownership(loc.data,state)
    state['integrations']['codex']=install_integration(loc,'codex',owner)
    path=loc.home/'.codex/hooks.json';doc=read_json(path)
    doc['hooks']['SessionStart'][0]['hooks'][0]['command']='user edited command'
    write_json(path,doc);warnings=owner.remove('codex')
    assert warnings
    assert read_json(path)['hooks']['SessionStart'][0]['hooks'][0]['command']=='user edited command'


def test_malformed_config_does_not_get_replaced(loc):
    path=loc.home/'.codex/hooks.json';path.parent.mkdir();path.write_text('{broken')
    owner=Ownership(loc.data,{})
    with pytest.raises(SetupError):owner.hooks(path,{},'codex')
    assert path.read_text()=='{broken'


@pytest.mark.parametrize('system',['Darwin','Windows'])
def test_detection_does_not_infer_installation_from_settings_only(loc,system):
    loc.system=system;(loc.home/'.codex').mkdir();(loc.home/'.claude').mkdir()
    found=detect_hosts(loc,which=lambda _:None,probe_versions=False)
    # On macOS, real /Applications can contain apps; Claude Code has no app fallback.
    assert not next(h for h in found if h.key=='claude-code').detected


def test_cowork_detection_is_not_feature_verification(loc):
    loc.system='Darwin';app=loc.home/'Applications/Claude.app';app.mkdir(parents=True)
    host=next(h for h in detect_hosts(loc,which=lambda _:None,probe_versions=False) if h.key=='cowork')
    assert host.detected and 'checked in Claude' in host.detail


@pytest.mark.parametrize('system',['Darwin','Windows'])
def test_activation_prompt_has_scope_and_confirmation_boundaries(loc,system):
    loc.system=system
    for host in ['codex','claude-code','cowork']:
        prompt=activation_prompt(loc,host)
        assert 'Never supply a human confirmation' in prompt and 'preserve' in prompt.lower()
        if host=='cowork':
            assert 'memory_list_projects' in prompt and 'native-host memory tools' in prompt
            assert 'Do not choose a global latest' in prompt and '--host cowork' not in prompt
        else:
            assert '--host '+host in prompt and 'do not use a global' in prompt


def test_command_quoting_for_spaces_and_windows_metacharacters():
    assert command(['/a folder/python','a;echo evil'],'Darwin')=="'/a folder/python' 'a;echo evil'"
    assert '"C:\\A Folder\\python.exe"' in command([r'C:\A Folder\python.exe','script.py'],'Windows')
    with pytest.raises(SetupError):command([r'C:\bad%name\python.exe'],'Windows')


def test_windows_hook_command_preserves_stdin_paths_and_exit_status(tmp_path,private_python):
    from pmsetup.integrations import hook_command
    import base64
    script=tmp_path.resolve()/"hook with space & apostrophe's.py"
    script.write_text("import sys\nprint(sys.stdin.read())\nsys.exit(7)\n")
    cmd=hook_command([private_python,script],'Windows')
    payload=base64.b64decode(cmd.split()[-1]).decode('utf-16le')
    assert "apostrophe''s.py" in payload and 'exit $LASTEXITCODE' in payload
    assert 'ExecutionPolicy' not in cmd
    if sys.platform=='win32':
        p=subprocess.run(cmd.split(),input='{"probe":true}',capture_output=True,text=True,timeout=30)
        assert p.returncode==7 and '{"probe":true}' in p.stdout


@pytest.mark.parametrize('name',['../escape','/absolute','C:/escape','a/../../escape','..\\escape'])
def test_zip_path_traversal_rejected(tmp_path,name):
    archive=tmp_path/'bad.zip'
    with zipfile.ZipFile(archive,'w') as z:z.writestr(name,'bad')
    with pytest.raises(SetupError):extract_archive(archive,tmp_path/'out')
    assert not (tmp_path/'out').exists()


def test_zip_symlink_rejected(tmp_path):
    archive=tmp_path/'bad.zip';entry=zipfile.ZipInfo('link');entry.create_system=3;entry.external_attr=(stat.S_IFLNK|0o777)<<16
    with zipfile.ZipFile(archive,'w') as z:z.writestr(entry,'../outside')
    with pytest.raises(SetupError):extract_archive(archive,tmp_path/'out')


def test_archive_never_extracts_over_existing_directory(tmp_path):
    archive=tmp_path/'a.zip'
    with zipfile.ZipFile(archive,'w') as z:z.writestr('file','new')
    target=tmp_path/'existing';target.mkdir();(target/'file').write_text('keep')
    with pytest.raises(FileExistsError):extract_archive(archive,target)
    assert (target/'file').read_text()=='keep'


def test_tar_escape_rejected(tmp_path):
    archive=tmp_path/'a.tar'
    with tarfile.open(archive,'w') as t:
        info=tarfile.TarInfo('../escape');info.size=1;t.addfile(info,io.BytesIO(b'x'))
    with pytest.raises(tarfile.FilterError):extract_archive(archive,tmp_path/'out')


@pytest.fixture
def server():
    data=b'important package bytes'*10000
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            start=int(self.headers.get('Range','bytes=0-').split('=')[1].split('-')[0])
            partial='Range' in self.headers
            self.send_response(206 if partial else 200)
            self.send_header('Content-Length',str(len(data)-start))
            if partial:self.send_header('Content-Range',f'bytes {start}-{len(data)-1}/{len(data)}')
            self.end_headers();self.wfile.write(data[start:])
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers()
            if self.path.endswith('/embed'):
                self.wfile.write(json.dumps({'embeddings':[[1,0,0],[.99,.01,0],[0,0,1]]}).encode())
            else:
                for item in [{'status':'pulling','digest':'layer','completed':5,'total':10},{'status':'success'}]:
                    self.wfile.write(json.dumps(item).encode()+b'\n')
    http=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
    yield f'http://127.0.0.1:{http.server_port}',data
    http.shutdown();thread.join();http.server_close()


def test_download_resumes_and_verifies_exact_bytes(tmp_path,server):
    url,data=server;target=tmp_path/'pkg';target.with_name('pkg.part').write_bytes(data[:1234])
    events=[];download(url,target,hashlib.sha256(data).hexdigest(),lambda *e:events.append(e),threading.Event(),allow_http=True)
    assert target.read_bytes()==data and events[-1][-1]==100


def test_wrong_download_digest_never_publishes_file(tmp_path,server):
    url,data=server;target=tmp_path/'pkg'
    with pytest.raises(SetupError,match='integrity'):
        download(url,target,'0'*64,lambda *e:None,threading.Event(),allow_http=True)
    assert not target.exists()


def test_cancel_preserves_partial_download(tmp_path,server):
    url,data=server;cancel=threading.Event();cancel.set();target=tmp_path/'pkg'
    with pytest.raises(Cancelled):download(url,target,hashlib.sha256(data).hexdigest(),lambda *e:None,cancel,allow_http=True)
    assert not target.exists()


def test_insecure_download_refused(tmp_path):
    with pytest.raises(SetupError):download('http://example.invalid',tmp_path/'pkg','0'*64,lambda *e:None,threading.Event())


def test_tls_verification_remains_enabled():
    import ssl
    ctx=tls_context();assert ctx.check_hostname and ctx.verify_mode==ssl.CERT_REQUIRED


def test_model_download_and_real_similarity_calculation(server):
    url,_=server;events=[]
    pull_model(url,'test',lambda *e:events.append(e),threading.Event())
    assert events[-1][-1]==100
    result=verify_embeddings(url,'test');assert result['dimensions']==3 and result['host_connection']=='not_yet_verified'


def test_acceptance_failure_prevents_integration_changes(loc,monkeypatch):
    engine=Engine(loc)
    monkeypatch.setattr(engine,'preflight',lambda selected,**kw:None)
    monkeypatch.setattr(engine,'prepare_release',lambda:loc.bundle)
    def fail(_):raise SetupError('ACCEPTANCE_FAILED','required test failed')
    monkeypatch.setattr(engine,'acceptance',fail)
    with pytest.raises(SetupError):engine.install(['codex'],semantic=False)
    assert not (loc.home/'.codex/hooks.json').exists()
    assert not engine.state['integrations']


def test_enabled_legacy_plugin_is_preserved_for_project_scoped_migration(loc):
    path=loc.home/'.codex/config.toml';path.parent.mkdir()
    path.write_text('[plugins."project-memory@old"]\nenabled = true\n')
    plan=Engine(loc).check_existing_integrations(['codex'])
    assert plan==[{'host':'codex','plugin':'project-memory@old','enabled':True,'scope':'user','action':'keep_global_migrate_selected_project'}]
    assert not loc.state_file.exists()
    assert path.read_text().endswith('enabled = true\n')


def test_partial_integration_can_be_uninstalled_after_failure(loc,monkeypatch):
    import pmsetup.engine as module
    engine=Engine(loc)
    monkeypatch.setattr(engine,'preflight',lambda selected,**kw:None)
    monkeypatch.setattr(engine,'prepare_release',lambda:loc.bundle)
    monkeypatch.setattr(engine,'acceptance',lambda package:None)
    def partial(loc,host,owner):
        owner.put(loc.home/'partial-skill',b'partial',host)
        raise SetupError('SIMULATED','interrupted integration')
    monkeypatch.setattr(module,'install_integration',partial)
    with pytest.raises(SetupError):engine.install(['codex'],semantic=False)
    assert read_json(loc.state_file)['integrations']['codex']['status']=='installing'
    Engine(loc).uninstall(['codex'])
    assert not (loc.home/'partial-skill').exists()


def test_structured_credentials_are_redacted(loc):
    text=safe_report({'nested':{'api_key':'abc','password':'123','auth_token':'xyz'}},loc.home)
    assert 'abc' not in text and '123' not in text and 'xyz' not in text


def test_report_redacts_home_and_common_credentials(loc):
    report=safe_report({'path':str(loc.home/'a'), 'error':'Bearer abc123 password=secret sk-abc123 ghp_abc123'},loc.home)
    assert str(loc.home) not in report and 'abc123' not in report and 'password=secret' not in report
    assert '<HOME>' in report


def test_setup_lock_prevents_second_process(loc):
    with setup_lock(loc.data):
        code="from pathlib import Path;from pmsetup.system import setup_lock;\nwith setup_lock(Path(__import__('sys').argv[1])): print('acquired')"
        p=subprocess.run([sys.executable,'-c',code,str(loc.data)],cwd=loc.bundle,capture_output=True,text=True)
        assert p.returncode!=0 and 'Another Project Memory setup' in p.stderr


def test_uninitialized_project_hook_is_noop(tmp_path):
    root=tmp_path.resolve()
    p=subprocess.run([sys.executable,str(Path(__file__).resolve().parents[1]/'hook.py'),'--host','codex'],
                     input=json.dumps({'cwd':str(root),'hook_event_name':'SessionStart'}),text=True,capture_output=True)
    assert p.returncode==0 and list(root.iterdir())==[]


def test_unregistered_project_cannot_execute_a_repository_supplied_helper(tmp_path):
    root=tmp_path.resolve();scripts=root/'project_memory/scripts';scripts.mkdir(parents=True)
    marker=root/'should-not-exist'
    (scripts/'continuity_hook.py').write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n")
    p=subprocess.run([sys.executable,str(Path(__file__).resolve().parents[1]/'hook.py'),'--host','codex'],
                     input=json.dumps({'cwd':str(root),'hook_event_name':'SessionStart'}),text=True,capture_output=True)
    assert p.returncode==0 and not marker.exists()
