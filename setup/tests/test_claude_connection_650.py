# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Connection preflight retains existing runtime/bytes and detects races."""
import json
from pathlib import Path
import pytest
from pmsetup.claude_connection import prepare,NAME
from pmsetup.system import SetupError


def entry(root):
    return {'command':str(root/'retained/6.4.0/python'),
            'args':[str(root/'project_memory/mcp-server/project_memory_server.py'),'--root',str(root)],
            'env':{'MEMORY_DIRECT_IO':'1','EXISTING_SETTING':'keep'},'timeout':321}


def test_existing_connection_preserves_exact_bytes_and_old_runtime(tmp_path):
    root=tmp_path.resolve();p=root/'.mcp.json'
    value={'mcpServers':{NAME:entry(root),'unrelated':{'command':'leave-alone'}}}
    raw=(json.dumps(value,ensure_ascii=False,indent=4)+'\r\n').replace('\n','\r\n').encode()
    p.write_bytes(raw);before=p.stat().st_mtime_ns
    plan=prepare(root,root/'new/6.5.0/python');plan.apply()
    assert plan.action=='preserve' and plan.runtime==entry(root)['command']
    assert p.read_bytes()==raw and p.stat().st_mtime_ns==before
    assert not plan.public()['runtime_verified'] and not plan.public()['native_host_qualified']
    assert 'EXISTING_SETTING' not in repr(plan)


@pytest.mark.parametrize('change',[{'args':['foreign']},{'command':'python'},{'env':{'MEMORY_DIRECT_IO':'0'}},{'type':'http'}])
def test_conflict_is_read_only(tmp_path,change):
    root=tmp_path.resolve();p=root/'.mcp.json';value=entry(root);value.update(change)
    p.write_text(json.dumps({'mcpServers':{NAME:value}}));before=p.read_bytes()
    with pytest.raises(SetupError,match='before any memory upgrade'):prepare(root,root/'new-python')
    assert p.read_bytes()==before and not (root/'project_memory').exists()


@pytest.mark.parametrize('raw',[b'[]',b'{"mcpServers":[]}',b'{"mcpServers":{},"mcpServers":{}}',b'{"x":NaN}'])
def test_malformed_or_ambiguous_config_refuses(tmp_path,raw):
    root=tmp_path.resolve();p=root/'.mcp.json';p.write_bytes(raw)
    with pytest.raises(SetupError):prepare(root,root/'python')
    assert p.read_bytes()==raw


def test_creation_keeps_other_servers_and_refuses_a_later_edit(tmp_path):
    root=tmp_path.resolve();p=root/'.mcp.json'
    p.write_text(json.dumps({'mcpServers':{'unrelated':{'args':['keep']}},'other':17}))
    plan=prepare(root,root/'python');p.write_bytes(p.read_bytes()+b'\n')
    changed=p.read_bytes()
    with pytest.raises(SetupError,match='changed during setup'):plan.apply()
    assert p.read_bytes()==changed
    plan=prepare(root,root/'python');plan.apply();value=json.loads(p.read_bytes())
    assert value['other']==17 and value['mcpServers']['unrelated']=={'args':['keep']}
    assert value['mcpServers'][NAME]['env']['MEMORY_DIRECT_IO']=='1'


def test_existing_alias_is_not_duplicated(tmp_path):
    root=tmp_path.resolve();p=root/'.mcp.json';p.write_text(json.dumps({'mcpServers':{'custom-memory':entry(root)}}))
    with pytest.raises(SetupError,match='duplicate'):prepare(root,root/'python')
