# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Settings-fragment preservation on disposable installer homes only."""
import copy
from pathlib import Path
import pytest
from pmsetup.ownership import Ownership
from pmsetup.system import SetupError,read_json,write_json
from pmsetup import settings_fragments as fragments

HOST='claude-code'


def setup(loc,document=None):
    state={};owner=Ownership(loc.data,state);path=loc.home/'.claude/settings.json'
    if document is not None:write_json(path,document)
    return owner,path


def install(owner,path,value='wrapper',keys=('statusLine','command'),**kw):
    return owner.settings_fragment('claude-statusline',path,keys,value,HOST,**kw)


def test_nested_command_upgrade_and_removal_preserve_other_values(loc):
    original={'statusLine':{'type':'command','command':'original | custom','padding':2},'custom':{'keep':True}}
    owner,path=setup(loc,original);install(owner,path)
    current=read_json(path);current['statusLine']['padding']=7;current['later']='user change';write_json(path,current)
    install(owner,path,'new wrapper')
    assert read_json(path)['statusLine']['padding']==7
    assert owner.remove(HOST)==[]
    restored=read_json(path)
    assert restored['statusLine']=={'type':'command','command':'original | custom','padding':7}
    assert restored['later']=='user change' and restored['custom']==original['custom']
    assert not owner.state['settings_fragments']


def test_unchanged_document_restores_exact_original_bytes_and_keeps_backup(loc):
    owner,path=setup(loc);path.parent.mkdir(parents=True)
    original=b'{"statusLine": {"command":"echo exact", "type":"command"}, "custom":3}\r\n'
    path.write_bytes(original);install(owner,path)
    backup=Path(owner.state['settings_fragments']['claude-statusline']['backup'])
    assert owner.remove(HOST)==[]
    assert path.read_bytes()==original and backup.read_bytes()==original


@pytest.mark.parametrize('original',[None,{}, {'statusLine':None,'custom':3}])
def test_new_top_level_setting_restores_absence_or_null(loc,original):
    owner,path=setup(loc,original)
    install(owner,path,{'type':'command','command':'wrapper'},keys=('statusLine',))
    assert owner.remove(HOST)==[]
    if original is None:assert not path.exists()
    else:assert read_json(path)==original


def test_modified_setting_is_preserved_with_its_supporting_files(loc):
    owner,path=setup(loc,{'statusLine':{'type':'command','command':'original'}})
    descriptor=loc.data/'previous-argv.json';owner.put(descriptor,b'["original"]',HOST)
    install(owner,path)
    owner.hooks(path,{'PostToolUse':[{'hooks':[{'type':'command','command':'owned-hook'}]}]},HOST)
    current=read_json(path);current['statusLine']['command']='user-selected command';write_json(path,current)
    warnings=owner.remove(HOST)
    assert warnings and 'changed setting' in warnings[0]
    assert read_json(path)['statusLine']['command']=='user-selected command'
    assert 'PostToolUse' not in read_json(path).get('hooks',{})
    assert descriptor.is_file() and 'claude-statusline' in owner.state['settings_fragments']
    assert owner.state['integrations'][HOST]['status']=='changes_preserved'


def test_user_edits_to_new_top_level_block_are_not_silently_removed(loc):
    owner,path=setup(loc,{})
    install(owner,path,{'type':'command','command':'wrapper'},keys=('statusLine',))
    current=read_json(path);current['statusLine']['padding']=3;write_json(path,current)
    assert owner.remove(HOST)
    assert read_json(path)==current


def test_repeated_install_is_byte_stable_and_preflight_writes_nothing(loc):
    owner,path=setup(loc,{'statusLine':{'type':'command','command':'original'}})
    before=path.read_bytes();result=install(owner,path,dry_run=True)
    assert result['changed'] and path.read_bytes()==before and not loc.data.exists()
    install(owner,path);first=path.read_bytes();state=copy.deepcopy(owner.state)
    assert install(owner,path)['reused']
    assert path.read_bytes()==first and owner.state==state


def test_changed_owned_command_refuses_upgrade_without_replacing_it(loc):
    owner,path=setup(loc,{'statusLine':{'type':'command','command':'original'}});install(owner,path)
    doc=read_json(path);doc['statusLine']['command']='user edit';write_json(path,doc)
    state=copy.deepcopy(owner.state);before=path.read_bytes()
    with pytest.raises(SetupError,match='changed'):install(owner,path,'new wrapper')
    assert path.read_bytes()==before and owner.state==state


def test_failed_config_write_resumes_journal_with_one_original_backup(loc,monkeypatch):
    owner,path=setup(loc,{'statusLine':{'type':'command','command':'original'}})
    original=path.read_bytes();real=fragments.write_json
    def interrupted(target,value):
        if target==path:raise OSError('fixture write interruption')
        return real(target,value)
    with monkeypatch.context() as patch:
        patch.setattr(fragments,'write_json',interrupted)
        with pytest.raises(OSError):install(owner,path)
    record=read_json(loc.state_file)['settings_fragments']['claude-statusline']
    assert record['pending'] and path.read_bytes()==original
    backup=record['backup'];resumed=Ownership(loc.data,read_json(loc.state_file))
    install(resumed,path)
    assert not resumed.state['settings_fragments']['claude-statusline']['pending']
    assert resumed.state['settings_fragments']['claude-statusline']['backup']==backup
    assert resumed.remove(HOST)==[] and path.read_bytes()==original


def test_unrelated_change_while_journalling_survives(loc,monkeypatch):
    owner,path=setup(loc,{'statusLine':{'type':'command','command':'original'},'custom':1})
    real=fragments.write_json;fired=[]
    def interleaved(target,value):
        real(target,value)
        if target==loc.state_file and not fired:
            fired.append(True);doc=read_json(path);doc['custom']=2;write_json(path,doc)
    monkeypatch.setattr(fragments,'write_json',interleaved)
    install(owner,path)
    assert read_json(path)['custom']==2


def test_same_key_change_while_journalling_is_preserved_and_pending(loc,monkeypatch):
    owner,path=setup(loc,{'statusLine':{'type':'command','command':'original'}})
    real=fragments.write_json;fired=[]
    def interleaved(target,value):
        real(target,value)
        if target==loc.state_file and not fired:
            fired.append(True);doc=read_json(path);doc['statusLine']['command']='new user choice';write_json(path,doc)
    monkeypatch.setattr(fragments,'write_json',interleaved)
    with pytest.raises(SetupError,match='changed'):install(owner,path)
    assert read_json(path)['statusLine']['command']=='new user choice'
    assert read_json(loc.state_file)['settings_fragments']['claude-statusline']['pending']


def test_interrupted_removal_can_finish_without_repeating_other_edits(loc,monkeypatch):
    owner,path=setup(loc,{'statusLine':{'type':'command','command':'original'}});install(owner,path)
    real=fragments.atomic_write
    def interrupted(target,data):
        if target==path:raise OSError('fixture restore interruption')
        return real(target,data)
    with monkeypatch.context() as patch:
        patch.setattr(fragments,'atomic_write',interrupted)
        with pytest.raises(OSError):owner.remove(HOST)
    saved=read_json(loc.state_file);assert saved['settings_fragments']['claude-statusline']['removing']
    resumed=Ownership(loc.data,saved);assert resumed.remove(HOST)==[]
    assert read_json(path)['statusLine']['command']=='original'


def test_overlapping_owners_cannot_claim_the_same_setting(loc):
    owner,path=setup(loc,{'statusLine':{'type':'command','command':'original'}});install(owner,path)
    before=path.read_bytes()
    with pytest.raises(SetupError,match='overlapping'):
        owner.settings_fragment('other-fragment',path,['statusLine'],{},'another-owner')
    assert path.read_bytes()==before


@pytest.mark.parametrize('raw',[b'{"statusLine":1,"statusLine":2}',b'{"statusLine":NaN}',b'[]'])
def test_ambiguous_or_invalid_settings_are_preserved(loc,raw):
    owner,path=setup(loc);path.parent.mkdir(parents=True);path.write_bytes(raw)
    with pytest.raises(SetupError):install(owner,path)
    assert path.read_bytes()==raw and not loc.data.exists()


def test_symlinked_settings_are_refused_without_writes(loc):
    owner,path=setup(loc);path.parent.mkdir(parents=True)
    actual=loc.home/'actual.json';write_json(actual,{'statusLine':{'command':'original'}})
    try:path.symlink_to(actual)
    except OSError:pytest.skip('Symlink creation not supported for this test account')
    before=actual.read_bytes()
    with pytest.raises(SetupError):install(owner,path)
    assert actual.read_bytes()==before and not loc.data.exists()
