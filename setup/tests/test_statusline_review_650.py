# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Review binding and preservation using disposable installation fixtures."""
import copy
from pathlib import Path
import threading
import pytest
from pmsetup.integrations import install_integration
from pmsetup.ownership import Ownership
from pmsetup.statusline_review import StatuslineReview
from pmsetup.system import SetupError,Cancelled,read_json,write_json
from test_statusline_setup_650 import fixture_release,host_shell,previous


def installed(loc,existing=True):
    if existing:previous(loc)
    owner=Ownership(loc.data,{})
    owner.state['integrations']['claude-code']=install_integration(loc,'claude-code',owner)
    fixture_release(loc,owner.state)
    return loc.home/'.claude/settings.json',StatuslineReview(loc)


def test_inspection_and_missing_shell_are_read_only(loc):
    path,service=installed(loc)
    files={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in loc.home.rglob('*') if p.is_file()}
    missing=service.inspect();assert missing['status']=='matching_shell_required'
    result=service.inspect(shell_argv=host_shell(loc))
    assert result['status']=='review_required' and not result['native_host_qualified']
    assert result['previous_argv'][-1]==read_json(path)['statusLine']['command']
    assert files=={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in files}


def test_explicit_apply_configures_without_claiming_native_execution(loc):
    path,service=installed(loc)
    result=service.apply(service.inspect(shell_argv=host_shell(loc)))
    assert result['status']=='configured' and not result['native_host_qualified']
    saved=read_json(loc.state_file)
    assert saved['integrations']['claude-code']['status_line']['status']=='awaiting_host_verification'
    before=path.read_bytes();assert service.inspect()['status']=='configured'
    assert path.read_bytes()==before


def test_empty_settings_need_no_shell_selection(loc):
    path,service=installed(loc,existing=False)
    review=service.inspect();assert review['status']=='review_required' and review['shell_argv']==[]
    assert service.apply(review)['status']=='configured'
    assert 'statusLine' in read_json(path)


@pytest.mark.parametrize('change',['command','type','application','review','displayed-proposal'])
def test_changed_review_cannot_overwrite_current_state(loc,change):
    path,service=installed(loc);review=service.inspect(shell_argv=host_shell(loc))
    if change in {'command','type'}:
        doc=read_json(path);doc['statusLine'][change]='new user choice';write_json(path,doc)
    elif change=='application':(loc.release/'app/statusline.py').write_text('changed setup bytes')
    elif change=='displayed-proposal':review['proposed_value']='An altered proposal with the old fingerprint'
    else:review['approval_fingerprint']='f'*64
    before=path.read_bytes();state=loc.state_file.read_bytes()
    with pytest.raises(SetupError):service.apply(review)
    assert path.read_bytes()==before and loc.state_file.read_bytes()==state


def test_unrelated_change_survives_without_invalidating_the_same_review(loc):
    path,service=installed(loc);review=service.inspect(shell_argv=host_shell(loc))
    doc=read_json(path);doc['custom']={'new':'kept'};doc['statusLine']['padding']=8;write_json(path,doc)
    assert service.apply(review)['status']=='configured'
    assert read_json(path)['custom']=={'new':'kept'} and read_json(path)['statusLine']['padding']==8


def test_lost_apply_result_is_inspected_and_never_replayed_as_a_fresh_change(loc):
    path,service=installed(loc);review=service.inspect(shell_argv=host_shell(loc))
    service.apply(review);before=path.read_bytes();state=loc.state_file.read_bytes()
    with pytest.raises(SetupError,match='no longer matches'):service.apply(review)
    assert service.inspect()['status']=='configured'
    assert path.read_bytes()==before and loc.state_file.read_bytes()==state


def test_missing_matching_shell_refuses_without_writes(loc):
    path,service=installed(loc);before=path.read_bytes()
    with pytest.raises(SetupError,match='unavailable'):
        service.inspect(shell_argv=[str(loc.home/'missing/zsh'),'-c'])
    assert path.read_bytes()==before


def test_cancel_before_apply_writes_nothing(loc):
    path,service=installed(loc);review=service.inspect(shell_argv=host_shell(loc))
    event=threading.Event();event.set();before=path.read_bytes();state=loc.state_file.read_bytes()
    with pytest.raises(Cancelled):StatuslineReview(loc,cancel=event).apply(review)
    assert path.read_bytes()==before and loc.state_file.read_bytes()==state


def test_only_review_required_result_can_be_applied(loc):
    path,service=installed(loc);before=path.read_bytes()
    for value in (None,{},service.inspect()):
        with pytest.raises(SetupError):service.apply(value)
    assert path.read_bytes()==before
