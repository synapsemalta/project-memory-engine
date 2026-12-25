# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Cancellation must stop owned descendants, not only the immediate worker."""
import asyncio
import json
import os
import sys
from pathlib import Path
import psutil
import pytest
from test_cowork_dispatch_650 import Dispatcher,fake_project,request
from test_cowork_mcp_650 import session,wait_file,cancel_request


# 7.5.0: the fixture programs write their marker under a temporary name, then rename it, so a reader never sees a
# half-written file (the 7.4.1 run once read one mid-write under load: JSONDecodeError).
ATOMIC=('def _atomic(path,text):\n'
        ' temporary=path.with_name(path.name+".tmp")\n'
        ' temporary.write_text(text)\n'
        ' os.replace(temporary,path)\n')


def terminated(process):
    try:return not process.is_running() or process.status()==psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:return True


@pytest.mark.skipif(os.name=='nt',reason='POSIX exited-group proof; Windows owns a separate kill-on-close job')
@pytest.mark.parametrize('completion',['normal','task','sdk'])
def test_exited_worker_cannot_leave_its_owned_child_running(loc,completion):
    marker=loc.home/'exited-worker-child.json'
    descendant=('import time\ntime.sleep(60)\n')
    pipes=(',stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL' if completion=='normal' else '')
    body=('import subprocess,sys,json,os\nfrom pathlib import Path\n'+ATOMIC+
        'def execute_v61(*args,**kwargs):\n'
        ' child=subprocess.Popen([sys.executable,"-I","-B","-c",'+repr(descendant)+'],stdin=subprocess.DEVNULL'+pipes+')\n'
        ' _atomic(Path('+repr(str(marker))+'),json.dumps({"pid":child.pid,"parent":os.getpid()}))\n'
        ' return {"ok":True,"data":{"reply_preserved":True}}\n')
    root=fake_project(loc,'exited-worker',body)
    async def run():
        child=None;pending=None
        async def observe_exit():
            nonlocal child
            await wait_file(marker);pids=json.loads(marker.read_text())
            child=psutil.Process(pids['pid'])
            for _ in range(200):
                if not psutil.pid_exists(pids['parent']):break
                await asyncio.sleep(.01)
            assert not psutil.pid_exists(pids['parent']), 'The worker leader must exit before cancellation.'
            assert not terminated(child) and not pending.done(), 'Inherited stdout must keep the call pending.'
        try:
            if completion=='sdk':
                async with session(loc) as client:
                    rid=client._request_id
                    pending=asyncio.create_task(client.call_tool('memory_discover',{'project_root':str(root),'request':request()}))
                    await observe_exit();await cancel_request(client,rid,pending)
            else:
                pending=asyncio.create_task(Dispatcher(loc.state_file).call(str(root),'discover',request()))
                if completion=='task':
                    await observe_exit();pending.cancel()
                    with pytest.raises(asyncio.CancelledError):await asyncio.wait_for(pending,5)
                else:
                    result=await asyncio.wait_for(pending,5)
                    assert result=={'ok':True,'data':{'reply_preserved':True}}
            pid=json.loads(marker.read_text())['pid']
            if child is None:
                try:child=psutil.Process(pid)
                except psutil.NoSuchProcess:pass        # it ended already, which is what is asked for here
            if child is not None:
                for _ in range(100):
                    if terminated(child):break
                    await asyncio.sleep(.01)
                assert terminated(child), 'An exited leader does not mean its owned group is empty.'
            assert not list((loc.data/'cowork-runtime').iterdir())
        finally:
            if pending is not None and not pending.done():
                pending.cancel()
                try:await pending
                except BaseException:pass
            if child is None and marker.exists():
                pid=json.loads(marker.read_text())['pid']
                if psutil.pid_exists(pid):child=psutil.Process(pid)
            if child is not None and not terminated(child):
                child.kill()
                try:child.wait(timeout=5)
                except psutil.TimeoutExpired:pass
    asyncio.run(run())


@pytest.mark.parametrize('cancellation',['task','sdk'])
def test_cancelled_worker_does_not_leave_a_signal_ignoring_descendant(loc,cancellation):
    marker=loc.home/'owned-descendant.json'
    descendant=('import json,os,signal,time\nfrom pathlib import Path\n'+ATOMIC+
        'if os.name!="nt":signal.signal(signal.SIGTERM,signal.SIG_IGN)\n'
        '_atomic(Path('+repr(str(marker))+'),json.dumps({"pid":os.getpid(),"parent":os.getppid()}))\n'
        'time.sleep(60)\n')
    body=('import subprocess,sys,time\n'
        'def execute_v61(*args,**kwargs):\n'
        ' subprocess.Popen([sys.executable,"-I","-B","-c",'+repr(descendant)+'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n'
        ' time.sleep(60)\n return {"ok":True}\n')
    root=fake_project(loc,'worker-tree',body)
    async def run():
        child=None;pending=None
        try:
            if cancellation=='task':
                pending=asyncio.create_task(Dispatcher(loc.state_file).call(str(root),'discover',request()))
                await wait_file(marker);child=psutil.Process(json.loads(marker.read_text())['pid'])
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):await asyncio.wait_for(pending,5)
            else:
                async with session(loc) as client:
                    rid=client._request_id
                    pending=asyncio.create_task(client.call_tool('memory_discover',{'project_root':str(root),'request':request()}))
                    await wait_file(marker);child=psutil.Process(json.loads(marker.read_text())['pid'])
                    await cancel_request(client,rid,pending)
            for _ in range(100):
                if terminated(child):break
                await asyncio.sleep(.02)
            assert terminated(child),'The immediate worker stopped but its owned descendant is still running.'
            assert not list((loc.data/'cowork-runtime').iterdir())
        finally:
            if pending is not None and not pending.done():
                pending.cancel()
                try:await pending
                except BaseException:pass
            if child is None and marker.exists():child=psutil.Process(json.loads(marker.read_text())['pid'])
            if child is not None and not terminated(child):
                child.kill()
                try:child.wait(timeout=5)
                except psutil.TimeoutExpired:pass
    asyncio.run(run())


@pytest.mark.skipif(os.name!='nt',reason='Actual Windows job close/exit semantics require a native Windows runner')
def test_native_windows_normal_worker_exit_keeps_its_reply_and_stops_its_child(loc):
    marker=loc.home/'normal-exit-child.json'
    descendant=('import json,os,time\nfrom pathlib import Path\n'+ATOMIC+
        '_atomic(Path('+repr(str(marker))+'),json.dumps({"pid":os.getpid()}))\n'
        'time.sleep(60)\n')
    body=('import subprocess,sys,time\nfrom pathlib import Path\n'
        'def execute_v61(*args,**kwargs):\n'
        ' import project_memory_cowork_job as jobs\n'
        ' child=subprocess.Popen([sys.executable,"-I","-B","-c",'+repr(descendant)+'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n'
        ' marker=Path('+repr(str(marker))+')\n'
        ' for _ in range(500):\n'
        '  if marker.exists():break\n'
        '  time.sleep(.01)\n'
        ' return {"ok":True,"data":{"owned_job_present":jobs._owned_job is not None,"child":child.pid}}\n')
    root=fake_project(loc,'normal-worker-exit',body);child=None
    try:
        result=asyncio.run(Dispatcher(loc.state_file).call(str(root),'discover',request()))
        assert result['ok'],result
        assert result['data']['owned_job_present']
        child=psutil.Process(result['data']['child']) if psutil.pid_exists(result['data']['child']) else None
        if child is not None:
            try:child.wait(timeout=5)
            except psutil.TimeoutExpired:pass
            assert terminated(child),'Closing the worker must close its private job and stop its child.'
    finally:
        if child is None and marker.exists():
            pid=json.loads(marker.read_text())['pid']
            child=psutil.Process(pid) if psutil.pid_exists(pid) else None
        if child is not None and not terminated(child):
            child.kill()
            try:child.wait(timeout=5)
            except psutil.TimeoutExpired:pass
