# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import json
import os
from pathlib import Path
import shutil
import threading
import tomllib

import pytest

from pmsetup.codex_cli import CodexClient, cli_candidates, inspect_cli
from pmsetup.hook_review import HookReview
from pmsetup.integrations import EVENTS, install_integration
from pmsetup.ownership import Ownership
from pmsetup.system import SetupError, Host, digest, read_json, write_json


@pytest.fixture(scope='session')
def native_cli():
    root = Path(__file__).resolve().parents[1]
    # Reuse a separately hash-verified disposable helper without adding its
    # binary or mutable test home to a sealed application source bundle.
    if os.environ.get('PROJECT_MEMORY_TEST_CODEX_ROOT'):
        root = Path(os.environ['PROJECT_MEMORY_TEST_CODEX_ROOT']).resolve()
    info = read_json(root/'.native-codex/cli-info.json')
    assert info, 'Run tools/prepare_codex_test_helper.py; native hook tests must not be skipped.'
    binary = root/info['relative_path']
    assert binary.is_file() and digest(binary) == info['sha256']
    return inspect_cli(binary, 'setup')


@pytest.fixture
def hook_setup(loc):
    # A genuine installed integration plus exact source files. No fabricated
    # engine pass report, project store, chat or hook execution is involved.
    state = {}
    owner = Ownership(loc.data, state)
    state['integrations']['codex'] = install_integration(loc, 'codex', owner)
    app = loc.release/'app'; app.mkdir(parents=True)
    shutil.copytree(loc.bundle/'pmsetup', app/'pmsetup', ignore=shutil.ignore_patterns('__pycache__'))
    from pmsetup import APPLICATION_FILES
    for name in APPLICATION_FILES:
        (app/name).parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(loc.bundle/name, app/name)
    hashes = {p.relative_to(app).as_posix():digest(p) for p in app.rglob('*') if p.is_file()}
    write_json(loc.release/'installed-bundle.json', {'application_files':hashes})
    write_json(loc.state_file, state)
    config = loc.home/'.codex/config.toml'
    config.write_text('# Keep this comment\nmodel = "fixture-preserve"\n[hooks.state."unrelated-hook"]\nenabled = false\ntrusted_hash = "keep-this-value"\n')
    return loc


def test_native_review_is_read_only_then_exact_trust_survives_a_fresh_process(hook_setup, native_cli):
    loc = hook_setup; config = loc.home/'.codex/config.toml'
    before = config.read_bytes(); service = HookReview(loc)
    review = service.inspect(cli=native_cli, allow_download=False)
    # One owned hook per Codex event Setup installs (six since PostCompact).
    assert review['status'] == 'review_required' and len(review['hooks']) == len(EVENTS['codex'])
    assert all(h['trustStatus']=='untrusted' for h in review['hooks'])
    assert config.read_bytes() == before
    result = service.allow(review)
    assert result['status']=='trusted' and not result['execution_verified']
    actual = tomllib.loads(config.read_text())
    assert actual['model']=='fixture-preserve' and '# Keep this comment' in config.read_text()
    assert actual['hooks']['state']['unrelated-hook']=={'enabled':False,'trusted_hash':'keep-this-value'}
    assert set(actual['hooks']['state'])=={'unrelated-hook',*(h['key'] for h in review['hooks'])}
    for h in review['hooks']:
        assert actual['hooks']['state'][h['key']]=={'enabled':True,'trusted_hash':h['currentHash']}
    fresh = HookReview(loc).inspect(cli=native_cli, allow_download=False)
    assert fresh['status']=='trusted'
    stamp=(config.read_bytes(),config.stat().st_mtime_ns)
    service.allow(review)  # Reconcile a hypothetical lost response without another native write.
    assert stamp==(config.read_bytes(),config.stat().st_mtime_ns)
    backups=list((loc.data/'backups/codex-hook-review').glob('*/config.toml'))
    assert len(backups)==1 and backups[0].read_bytes()==before
    assert not (loc.home/'project_memory').exists()


def test_native_fresh_user_without_config_can_review_and_allow(hook_setup, native_cli):
    loc=hook_setup;path=loc.home/'.codex/config.toml';path.unlink()
    service=HookReview(loc);review=service.inspect(cli=native_cli,allow_download=False)
    assert not path.exists()
    assert service.allow(review)['status']=='trusted'


@pytest.mark.parametrize('change',['config','hook','script','disable'])
def test_native_changes_after_review_require_a_new_review(hook_setup,native_cli,change):
    loc=hook_setup;service=HookReview(loc);review=service.inspect(cli=native_cli,allow_download=False)
    config=loc.home/'.codex/config.toml';hook_file=loc.home/'.codex/hooks.json'
    if change=='config':config.write_text(config.read_text()+'\n[features]\nweb_search = false\n')
    elif change=='hook':
        doc=read_json(hook_file);doc['hooks']['SessionStart'][0]['hooks'][0]['command']+=' changed';write_json(hook_file,doc)
    elif change=='script':
        path=loc.release/'app/hook.py';path.write_text(path.read_text()+'\n# changed fixture\n')
    else:
        with CodexClient(native_cli['path'],loc.home/'.codex',cwd=loc.home) as client:
            # Preserve the genuine helper's reason if fixture setup is refused.
            # Never retry the write or skip the stale-review refusal assertions.
            native_errors=[]
            original_get=client.messages.get
            def observe_response(*args,**kwargs):
                response=original_get(*args,**kwargs)
                if isinstance(response,dict) and 'error' in response:
                    native_errors.append(response['error'])
                return response
            client.messages.get=observe_response
            try:
                client.call('config/batchWrite',{'edits':[{'keyPath':'hooks.state','mergeStrategy':'upsert','value':{review['hooks'][0]['key']:{'enabled':False}}}]})
            except SetupError as error:
                pytest.fail(f'Native disable-fixture write refused: {native_errors!r}; {error.code}')
    before=config.read_bytes()
    with pytest.raises(SetupError):service.allow(review)
    assert config.read_bytes()==before


def test_native_user_disabled_hooks_are_not_silently_enabled(hook_setup,native_cli):
    config=hook_setup.home/'.codex/config.toml';config.write_text(config.read_text()+'\n[features]\nhooks = false\n')
    before=config.read_bytes()
    with pytest.raises(SetupError,match='switched off'):
        HookReview(hook_setup).inspect(cli=native_cli,allow_download=False)
    assert config.read_bytes()==before


def test_native_cancel_does_not_save_hook_trust(hook_setup,native_cli):
    cancel=threading.Event();cancel.set();path=hook_setup.home/'.codex/config.toml';before=path.read_bytes()
    with pytest.raises(SetupError):HookReview(hook_setup,cancel=cancel).inspect(cli=native_cli,allow_download=False)
    assert path.read_bytes()==before


def test_cancel_during_discovery_never_starts_helper_or_download(hook_setup,native_cli,monkeypatch):
    import pmsetup.hook_review as module
    cancel=threading.Event();cancel.set()
    monkeypatch.setattr(module,'cli_candidates',lambda *args:[(Path(native_cli['path']),'setup')])
    monkeypatch.setattr(module,'inspect_cli',lambda *args:pytest.fail('Cancelled discovery started a helper'))
    monkeypatch.setattr(module,'install_private_cli',lambda *args:pytest.fail('Cancelled discovery downloaded a helper'))
    with pytest.raises(SetupError) as failure:HookReview(hook_setup,cancel=cancel).inspect()
    assert failure.value.code=='CANCELLED'


@pytest.mark.parametrize('system,rel',[('Darwin','Contents/Resources/codex-cli/bin/codex'),('Windows','resources/codex-cli/bin/codex.exe')])
def test_desktop_helper_precedes_standalone_cli_without_a_path_install(loc,system,rel):
    loc.system=system;app=loc.home/('Codex.app' if system=='Darwin' else 'Codex/Codex.exe')
    base=app if system=='Darwin' else app.parent
    binary=base/rel;binary.parent.mkdir(parents=True);binary.write_bytes(b'discovery fixture')
    rows=list(cli_candidates(loc,Host('codex','Codex',True,str(app)),which=lambda _:None))
    assert rows[0]==(binary.resolve(),'desktop')


def test_windows_npm_cli_is_found_without_executing_its_shell_shim(loc):
    loc.system='Windows';shim=loc.home/'npm/codex.cmd';shim.parent.mkdir();shim.write_text('fixture')
    binary=shim.parent/'node_modules/@openai/codex/vendor/x86_64-pc-windows-msvc/codex/codex.exe'
    binary.parent.mkdir(parents=True);binary.write_bytes(b'fixture')
    rows=list(cli_candidates(loc,which=lambda _:str(shim)))
    assert (binary.resolve(),'existing') in rows and all(path!=shim for path,_ in rows)


def test_windows_store_desktop_helper_is_reused_without_path_cli(loc,monkeypatch):
    import pmsetup.codex_cli as module
    loc.system='Windows';root=loc.home/'Store App'
    binary=root/'app/resources/codex-cli/bin/codex.exe'
    binary.parent.mkdir(parents=True);binary.write_bytes(b'Store fixture')
    observed=[]
    monkeypatch.setattr(module,'_store_roots',lambda app_id:observed.append(app_id) or [root])
    host=Host('codex','Codex',True,app_id='OpenAI.Codex_fixture!App')
    rows=list(cli_candidates(loc,host,which=lambda _:None))
    assert observed==[host.app_id] and rows[0]==(binary.resolve(),'desktop')


def test_store_package_resolution_passes_exact_family_as_data(loc,monkeypatch):
    import pmsetup.codex_cli as module
    from types import SimpleNamespace
    calls=[]
    def probe(args,**kwargs):
        calls.append((args,kwargs))
        return SimpleNamespace(returncode=0,stdout=json.dumps(str(loc.home/'Store App')))
    monkeypatch.setattr(module,'run',probe)
    assert module._store_roots('OpenAI.Codex_fixture!App')==[loc.home/'Store App']
    assert calls[0][1]['env']['PM_SETUP_PACKAGE_FAMILY']=='OpenAI.Codex_fixture'
    assert 'OpenAI.Codex_fixture' not in calls[0][0][-1]
    assert module._store_roots("unsafe';command!App")==[] and len(calls)==1


def test_managed_policy_refuses_without_a_configuration_write(hook_setup,native_cli):
    class PolicyClient(CodexClient):
        def call(self,method,params):
            if method=='configRequirements/read':return {'requirements':{'allowManagedHooksOnly':True}}
            assert method!='config/batchWrite'
            return super().call(method,params)
    path=hook_setup.home/'.codex/config.toml';before=path.read_bytes()
    with pytest.raises(SetupError,match='organisation'):
        HookReview(hook_setup,client_factory=PolicyClient).inspect(cli=native_cli,allow_download=False)
    assert path.read_bytes()==before


def test_missing_cli_routes_to_verified_private_helper_and_only_inspects(hook_setup,native_cli,monkeypatch):
    import pmsetup.hook_review as module
    downloads=[]
    monkeypatch.setattr(module,'cli_candidates',lambda *args:iter(()))
    monkeypatch.setattr(module,'install_private_cli',lambda *args:downloads.append(True) or native_cli)
    config=hook_setup.home/'.codex/config.toml';before=config.read_bytes()
    result=HookReview(hook_setup).inspect()
    assert downloads==[True] and result['cli']['source']=='setup'
    assert result['status']=='review_required' and config.read_bytes()==before


def test_lost_native_write_response_is_reconciled_without_repeating_the_write(hook_setup,native_cli):
    writes=[]
    class LostResponse(CodexClient):
        def call(self,method,params):
            result=super().call(method,params)
            if method=='config/batchWrite':
                writes.append(method)
                raise SetupError('CODEX_CONNECTION','Fixture lost response after native save')
            return result
    service=HookReview(hook_setup,client_factory=LostResponse)
    review=service.inspect(cli=native_cli,allow_download=False)
    assert service.allow(review)['status']=='trusted' and len(writes)==1


def test_native_compare_and_swap_preserves_a_concurrent_config_change(hook_setup,native_cli):
    config=hook_setup.home/'.codex/config.toml'
    class ConcurrentChange(CodexClient):
        def call(self,method,params):
            if method=='config/batchWrite':
                config.write_text(config.read_text()+'\n[features]\nweb_search = false\n')
            return super().call(method,params)
    service=HookReview(hook_setup,client_factory=ConcurrentChange)
    review=service.inspect(cli=native_cli,allow_download=False)
    with pytest.raises(SetupError):service.allow(review)
    doc=tomllib.loads(config.read_text())
    assert doc['features']['web_search'] is False
    assert set(doc['hooks']['state'])=={'unrelated-hook'}


def test_project_hook_review_is_reported_without_silently_trusting_it(hook_setup,native_cli):
    import json
    loc=hook_setup;project=loc.home/'selected-project';project.mkdir()
    config=loc.home/'.codex/config.toml'
    config.write_text(config.read_text()+'\n[projects.'+json.dumps(str(project))+']\ntrust_level="trusted"\n')
    write_json(project/'.codex/hooks.json',{'hooks':{'SessionStart':[{'hooks':[{'type':'command','command':'echo project_memory fixture never executed'}]}]}})
    service=HookReview(loc,project_roots=[str(project)])
    before=service.inspect(cli=native_cli,allow_download=False)
    assert before['project_reviews'][0]['status']=='review_required'
    assert before['project_reviews'][0]['review_count']==1
    after=service.allow(before)
    assert after['status']=='trusted'
    assert after['project_reviews'][0]['status']=='review_required'
    # Every owned hook plus the preserved unrelated entry.
    assert len(tomllib.loads(config.read_text())['hooks']['state'])==len(EVENTS['codex'])+1
