# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""WinAPI contract doubles and pre-engine refusal; not native Windows proof."""
import ctypes as ct
import json
from pathlib import Path
import pytest
from test_cowork_dispatch_650 import fake_project,request
from project_memory_cowork_roots import RootRegistry
import project_memory_cowork_job as jobs
import project_memory_cowork_worker as worker


class Kernel:
    def __init__(self,fail=None):self.fail=fail;self.calls=[]
    def CreateJobObjectW(self,security,name):
        self.calls.append(('create',security,name));return 0 if self.fail=='create' else 123
    def SetInformationJobObject(self,job,kind,value,size):
        raw=ct.string_at(value,size);limits=jobs.ExtendedLimits.from_buffer_copy(raw)
        self.calls.append(('limits',job,kind,size,limits.basic.flags))
        expected=jobs.ExtendedLimits();expected.basic.flags=jobs.KILL_ON_CLOSE
        assert raw==bytes(expected),'Only kill-on-close may be enabled; no breakaway or unrelated limits.'
        return self.fail!='limits'
    def GetCurrentProcess(self):self.calls.append(('current',));return 456
    def AssignProcessToJobObject(self,job,process):
        self.calls.append(('assign',job,process));return self.fail!='assign'
    def CloseHandle(self,handle):self.calls.append(('close',handle));return True


@pytest.fixture(autouse=True)
def isolated_contract_state(monkeypatch):
    monkeypatch.setattr(jobs,'_owned_job',None)


def test_win64_structure_uses_fixed_width_fields_and_expected_alignment():
    assert ct.sizeof(ct.c_void_p)==8,'These release targets use a 64-bit runtime.'
    assert ct.sizeof(jobs.BasicLimits)==64 and ct.sizeof(jobs.IoCounters)==48
    assert ct.sizeof(jobs.ExtendedLimits)==144
    assert jobs.BasicLimits.flags.offset==16 and jobs.BasicLimits.min_working_set.offset==24
    assert jobs.ExtendedLimits.io.offset==64 and jobs.ExtendedLimits.process_memory.offset==112


def test_unnamed_noninherited_job_contains_only_current_worker_and_keeps_its_handle():
    api=Kernel();jobs.contain_current_process(api=api)
    assert api.calls==[('create',None,None),('limits',123,9,144,0x2000),('current',),('assign',123,456)]
    assert jobs._owned_job==(api,123)
    before=list(api.calls);jobs.contain_current_process(api=api)
    assert api.calls==before,'A repeated setup must not nest another job or close the owned one.'


@pytest.mark.parametrize('stage,reason',[('create','job_creation_failed'),('limits','job_limits_failed'),('assign','job_assignment_failed')])
def test_failed_setup_closes_only_the_unjoined_job(stage,reason):
    api=Kernel(stage)
    with pytest.raises(jobs.JobUnavailable,match=reason):jobs.contain_current_process(api=api)
    assert jobs._owned_job is None
    assert [call for call in api.calls if call[0]=='close']==([] if stage=='create' else [('close',123)])
    if stage=='limits':assert not any(call[0]=='assign' for call in api.calls)


@pytest.mark.parametrize('isolated',[False,True])
def test_windows_containment_refusal_happens_before_project_engine_import(loc,monkeypatch,isolated):
    marker=loc.home/'engine-imported'
    root=fake_project(loc,'contained',
        'from pathlib import Path\nPath('+repr(str(marker))+').touch()\n'
        'def execute_v61(*a,**k):return {"ok":True}\n')
    monkeypatch.setattr(worker,'WINDOWS_WORKER',True)
    monkeypatch.setattr(worker,'ISOLATED_WORKER',isolated)
    called=[]
    def refused():called.append(True);raise jobs.JobUnavailable('fixture assignment failure')
    monkeypatch.setattr(jobs,'contain_current_process',refused)
    registry=RootRegistry(loc.state_file)
    with registry.snapshot(root) as snap:
        envelope={'format':1,'registry':str(registry.path),'project_root':str(root),
            'snapshot':str(snap.scripts),'version':snap.version,'registry_sha256':snap.registry_sha256,
            'files_sha256':snap.files_sha256,'operation':'discover','request':request()}
        out=json.loads(worker.execute(envelope))
    assert out['error']['code']=='WORKER_CONTAINMENT_UNAVAILABLE' and out['commit_state']=='not_committed'
    assert not out['durable_committed'] and not out['continuity_committed']
    assert not marker.exists() and called==([True] if isolated else [])
