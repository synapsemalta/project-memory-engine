# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import json
import os
import threading
import time

import pytest
import core_acceptance


def test_acceptance_report_uses_exact_candidate_version_and_refuses_missing_evidence(tmp_path):
    scope=tmp_path/'RELEASE-SCOPE.json'
    for version in ('6.4.2','6.5.0'):
        scope.write_text(json.dumps({'release_version':version}))
        assert core_acceptance.candidate_version(tmp_path)==version
    scope.write_text('{}')
    with pytest.raises(ValueError):core_acceptance.candidate_version(tmp_path)


def sharing_error():
    error=PermissionError('Windows destination is open')
    error.winerror=5
    return error


def test_progress_retries_transient_windows_sharing_error_without_losing_result(tmp_path,monkeypatch):
    path=tmp_path/'progress.json';path.write_text('{"completed": 0}')
    real=core_acceptance.os.replace;calls=[]
    def replace(source,target):
        calls.append(True)
        if len(calls)<3:raise sharing_error()
        return real(source,target)
    monkeypatch.setattr(core_acceptance.os,'replace',replace)
    core_acceptance.save(path,{'completed':65,'total':71})
    assert len(calls)==3 and json.loads(path.read_text())=={'completed':65,'total':71}
    assert list(tmp_path.iterdir())==[path]


def test_permanent_progress_denial_keeps_old_report_and_is_never_reported_as_success(tmp_path,monkeypatch):
    path=tmp_path/'progress.json';original=b'{"completed": 64}';path.write_bytes(original)
    def denied(*args):raise sharing_error()
    monkeypatch.setattr(core_acceptance.os,'replace',denied)
    monkeypatch.setattr(core_acceptance,'WINDOWS_REPLACE_RETRY_SECONDS',.06)
    with pytest.raises(PermissionError):core_acceptance.save(path,{'successful':True})
    assert path.read_bytes()==original and list(tmp_path.iterdir())==[path]


def test_real_progress_reader_can_overlap_publication(tmp_path):
    path=tmp_path/'progress.json';original={'completed':64};path.write_text(json.dumps(original))
    errors=[]
    def writer():
        try:core_acceptance.save(path,{'completed':65})
        except Exception as error:errors.append(error)
    with path.open('r') as reader:
        if os.name=='nt':
            # Reproduce the old one-attempt publisher's failure on the real OS.
            probe=tmp_path/'old-publisher.tmp';probe.write_text('{"completed": 65}')
            with pytest.raises(PermissionError) as failure:os.replace(probe,path)
            assert failure.value.winerror in (5,32,33)
            probe.unlink()
        thread=threading.Thread(target=writer);thread.start()
        time.sleep(.12)
        assert json.load(reader)==original
    thread.join(timeout=3)
    assert not thread.is_alive() and not errors
    assert json.loads(path.read_text())=={'completed':65}
    assert list(tmp_path.iterdir())==[path]
