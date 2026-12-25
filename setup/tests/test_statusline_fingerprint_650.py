# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The real installer proposal must be recognized by the engine observer."""
import base64
import hashlib
import json
from pathlib import Path
import re
import shlex
import sys
import pytest
from pmsetup import statusline_setup as setup
from pmsetup.integrations import hook_command
from pmsetup.ownership import Ownership

from fixture_paths import engine_root
SCRIPTS=engine_root()/'codex-skills-folder/project-memory/scripts'
sys.path.insert(0,str(SCRIPTS))
from memory_v65_claude_fingerprint import integration_config
from memory_v65_fingerprint import command_shape


def proposal(loc):
    proposed=setup.plan(loc,Ownership(loc.data,{}))
    proposed['descriptor'].parent.mkdir(parents=True,exist_ok=True)
    proposed['descriptor'].write_bytes(proposed['content'])
    settings=loc.home/'.claude/settings.json';settings.parent.mkdir(exist_ok=True)
    settings.write_text(json.dumps({'statusLine':proposed['value']}))
    return proposed,settings


# On Windows Setup writes the status line as PowerShell with an encoded literal
# argument vector (pmsetup.integrations.hook_command). Edit the words inside it and
# re-encode them the same way, so each case changes what the person would run.
POWERSHELL='powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand '


def words_of(command):
    if not command.startswith(POWERSHELL):
        return shlex.split(command)
    script=base64.b64decode(command[len(POWERSHELL):],validate=True).decode('utf-16le')
    head,tail="$ErrorActionPreference = 'Stop'; & ",'; exit $LASTEXITCODE'
    assert script.startswith(head) and script.endswith(tail)
    return [value.replace("''","'") for value in re.findall(r"'((?:[^']|'')*)'",script[len(head):-len(tail)])]


def rebuilt(command,words):
    return hook_command(words,'Windows') if command.startswith(POWERSHELL) else shlex.join(words)


def with_pin(command,pin):
    words=words_of(command);words[words.index('--previous-argv-sha256')+1]=pin
    return rebuilt(command,words)


def with_second_pin(command,pin):
    return rebuilt(command,words_of(command)+['--previous-argv-sha256',pin])


def observe(loc):
    return integration_config(loc.home/'project',home=loc.home,environment={})


def test_actual_install_proposal_without_previous_command_is_observed(loc):
    proposed,_=proposal(loc)
    assert json.loads(proposed['content'])==[]
    before=proposed['descriptor'].read_bytes()
    result=observe(loc)
    assert result['statusline_entry_present']
    assert result['integration_observation_complete']
    assert not result['effective_settings_verified']
    assert proposed['descriptor'].read_bytes()==before


def test_installer_data_directory_and_digest_are_literal_bounded_arguments(loc):
    command=shlex.join([sys.executable,str(loc.data/'project-memory/statusline.py'),'--data-dir',str(loc.data),
        '--previous-argv-file',str(loc.data/'previous.json'),'--previous-argv-sha256','a'*64])
    assert command_shape(command)['available']
    for value in ('too-short','secret-value','a'*63,'A'*64):
        bad=command.replace('a'*64,value);shape=command_shape(bad)
        assert not shape['available']
        assert value not in json.dumps(shape)


@pytest.mark.parametrize('changed',['content','digest','duplicate_digest','missing_descriptor'])
def test_changed_or_ambiguous_pinned_descriptor_is_incomplete(loc,changed):
    proposed,settings=proposal(loc)
    if changed=='content':proposed['descriptor'].write_text('["/usr/bin/python3","/other.py"]')
    elif changed=='missing_descriptor':proposed['descriptor'].unlink()
    else:
        body=json.loads(settings.read_text())
        if changed=='digest':body['statusLine']['command']=with_pin(body['statusLine']['command'],'b'*64)
        else:body['statusLine']['command']=with_second_pin(body['statusLine']['command'],'b'*64)
        settings.write_text(json.dumps(body))
    assert not observe(loc)['integration_observation_complete']


def test_pinned_prior_environment_secrets_do_not_enter_the_fingerprint(loc):
    proposed,settings=proposal(loc)
    original=proposed['value']['command'];observed=[]
    for secret in ('secret-one','secret-two'):
        raw=json.dumps(['env','TOKEN='+secret,'python3','/fixture/original.py']).encode()
        proposed['descriptor'].write_bytes(raw)
        command=with_pin(original,hashlib.sha256(raw).hexdigest())
        settings.write_text(json.dumps({'statusLine':{'type':'command','command':command}}))
        result=observe(loc)
        assert result['integration_observation_complete']
        assert secret not in json.dumps(result)
        observed.append(result['hashes'])
    assert observed[0]==observed[1]
