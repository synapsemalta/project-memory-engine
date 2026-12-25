# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.1 (F65): a project used from Cowork gets its background chores too.

Cowork has no hooks, and only hooks started a project's background chores, so in a project used
only from Cowork they never ran: one project's chores last ran four days earlier
and three notes saved from Cowork while the search model was loading stayed unprepared. After a
call that saved something, when they are due, the connector now runs them in a worker of its
own: from a fresh approved snapshot, contained like any call, started by the engine's own kick
(its due time, settings and lock), after a few quiet seconds and never delaying a reply.

The real worker runs here. On a host that is not native macOS or Windows its storage check is
the only thing left out (these temporary folders stand in for a native project).
"""
import asyncio
import json
import os
import sys
import time
import uuid

import pytest
from pmsetup.project_links import remember_project
from pmsetup.system import read_json, write_json

from fixture_paths import APPLICATION_ROOT
PLUGIN = APPLICATION_ROOT / 'cowork-server'
sys.path.insert(0, str(PLUGIN))
import project_memory_cowork_dispatch as dispatch  # noqa: E402
import project_memory_cowork_protocol as protocol  # noqa: E402
import project_memory_cowork_roots as roots  # noqa: E402

NATIVE = sys.platform in ('darwin', 'win32', 'linux')
HARNESS = ('import sys;sys.path.insert(0,sys.argv[1]);import project_memory_cowork_roots as r;'
           'r.native_storage=lambda path:None;from project_memory_cowork_worker import main;raise SystemExit(main())')
SAVES = {'commit_memory': 'durable_committed', 'checkpoint_task': 'continuity_committed'}
ENGINE = ('SAVES=' + repr(SAVES) + '\n'
          'def execute_v61(db,operation,request,**kwargs):\n'
          ' out={"ok":True,"request_id":request["request_id"],"durable_committed":False,"continuity_committed":False,'
          '"data":{"operation":operation}}\n'
          ' if operation in SAVES:out[SAVES[operation]]=True\n'
          ' if operation=="refused_save":out.update(ok=False,commit_state="not_committed")\n'
          ' if operation=="kept_receipt":out.update(ok=False,commit_state="committed",durable_committed=True)\n'
          ' return out\n')
# The engine's kick, due check and stamp as memory_v65_background has them; its detached start
# refuses here, so only a run inside the worker (its _spawn replaced) can record anything.
BACKGROUND = '''import json,os,time
def _due(memory):
    try:ahead=os.stat(os.path.join(memory,"runtime","background","next-due")).st_mtime-time.time()
    except OSError:return True
    return ahead<=0 or ahead>3660
def _spawn(memory,reason):
    raise RuntimeError("a detached start")
def drain(memory,*,seconds=3.0,reason=None,provider=None):
    folder=os.path.join(memory,"runtime","background");os.makedirs(folder,exist_ok=True)
    with open(os.path.join(folder,"ran.json"),"a") as stream:
        stream.write(json.dumps({"memory":memory,"reason":reason,"pid":os.getpid(),"file":os.path.abspath(__file__)})+"\\n")
    return "done"
def kick(memory,reason=None):
    try:
        if not _due(memory) or not os.path.isfile(os.path.join(memory,"memory.sqlite")):return False
        folder=os.path.join(memory,"runtime","background");os.makedirs(folder,exist_ok=True)
        stamp=os.path.join(folder,"next-due");open(stamp,"a").close();later=time.time()+120;os.utime(stamp,(later,later))
        _spawn(memory,reason);return True
    except Exception:return False
'''


@pytest.fixture(autouse=True)
def host(monkeypatch):
    if not NATIVE:
        monkeypatch.setattr(roots, 'native_storage', lambda path: None)
        monkeypatch.setattr(dispatch, 'BOOTSTRAP', HARNESS)


def request(**kw):
    return {'api_version': 2, 'request_id': str(uuid.uuid4()), **kw}


def project(loc, name='solo', background=BACKGROUND, store=True):
    root = loc.home / name
    scripts = root / 'project_memory/scripts'
    scripts.mkdir(parents=True)
    (scripts / 'memory_v62.py').write_text("VERSION='6.7.1'\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION=2,8,3\n")
    for helper in ('memory_v61.py', 'memory_v61_adapter.py'):
        (scripts / helper).write_text('# fixture module\n')
    (scripts / 'memory_db.py').write_text(ENGINE)
    if background is not None:
        (scripts / dispatch.BACKGROUND).write_text(background)
    if store:
        (root / 'project_memory/memory.sqlite').write_bytes(b'')
    state = read_json(loc.state_file)
    remember_project(state, root, 'cowork')
    write_json(loc.state_file, state)
    return root


def call(loc, root, operation, req=None, quiet=0.0, router=None):
    async def run():
        nonlocal router
        router = router or dispatch.Dispatcher(loc.state_file, background_quiet=quiet)
        result = await router.call(str(root), operation, req or request(operation_id=str(uuid.uuid4())))
        await router.settle()
        return result, router
    return asyncio.run(run())


def ran(root):
    path = root / 'project_memory/runtime/background/ran.json'
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


@pytest.mark.parametrize('operation', sorted(SAVES))
def test_a_save_from_cowork_runs_the_background_chores_in_a_worker(loc, operation):
    root = project(loc)
    result, router = call(loc, root, operation)
    assert result['ok'] and result[SAVES[operation]] is True
    runs = ran(root)
    assert [(r['memory'], r['reason']) for r in runs] == [(str(root / 'project_memory'), 'cowork:' + operation)]
    # Run from the approved private snapshot by a worker, never from the project folder or here.
    assert os.path.dirname(runs[0]['file']).startswith(str(loc.data / 'cowork-runtime' / 'engine-'))
    assert runs[0]['pid'] != os.getpid()
    assert router.background_status() == {'runs': 1, 'failures': 0, 'waiting': 0, 'last': 'done'}
    assert not list((loc.data / 'cowork-runtime').iterdir())          # its snapshot is gone too


def test_a_read_or_a_refused_save_runs_nothing(loc):
    # 6.7.2 (M5): a read runs them only where Cowork may save (test_cowork_background_reads_672);
    # this project has that switch off.
    root = project(loc)
    for operation in ('discover', 'refused_save'):
        result, router = call(loc, root, operation)
        assert result['data']['operation'] == operation
        assert ran(root) == [] and router.background_status()['runs'] == 0


def test_a_kept_receipt_after_a_failed_reply_still_runs_them(loc):
    root = project(loc)
    result, router = call(loc, root, 'kept_receipt')
    assert not result['ok'] and result['durable_committed'] is True
    assert [r['reason'] for r in ran(root)] == ['cowork:kept_receipt']


def test_once_per_due_time(loc):
    root = project(loc)
    _, router = call(loc, root, 'commit_memory')
    call(loc, root, 'commit_memory', router=None)
    assert len(ran(root)) == 1                          # the kick moved the due time on
    stamp = root / 'project_memory/runtime/background/next-due'
    now = time.time()
    os.utime(stamp, (now - 1, now - 1))
    call(loc, root, 'checkpoint_task')
    assert len(ran(root)) == 2
    far = time.time() + 7200                            # a clock that jumped back: due
    os.utime(stamp, (far, far))
    call(loc, root, 'commit_memory')
    assert len(ran(root)) == 3


def test_switched_off_without_a_store_or_without_chores_runs_nothing(loc, monkeypatch):
    root = project(loc)
    monkeypatch.setenv('PROJECT_MEMORY_BACKGROUND', '0')
    _, router = call(loc, root, 'commit_memory')
    assert ran(root) == [] and router.background_status()['runs'] == 0
    monkeypatch.delenv('PROJECT_MEMORY_BACKGROUND')
    bare = project(loc, 'bare', store=False)
    _, router = call(loc, bare, 'commit_memory')
    assert router.background_status()['runs'] == 0
    old = project(loc, 'old', background=None)          # an engine before 6.6.8
    result, router = call(loc, old, 'commit_memory')
    assert result['ok'] and router.background_status() == {'runs': 0, 'failures': 0, 'waiting': 0, 'last': None}


def test_it_waits_for_the_chat_to_go_quiet(loc):
    root = project(loc)

    async def run():
        router = dispatch.Dispatcher(loc.state_file, background_quiet=0.6)
        first = time.monotonic()
        await router.call(str(root), 'commit_memory', request(operation_id=str(uuid.uuid4())))
        assert router.background_status()['waiting'] == 1
        await asyncio.sleep(0.3)
        await router.call(str(root), 'discover', request())        # the chat is still working
        last = time.monotonic()
        assert ran(root) == []
        await router.settle()
        return first, last
    first, last = asyncio.run(run())
    assert len(ran(root)) == 1
    stamp = (root / 'project_memory/runtime/background/next-due').stat().st_mtime
    assert stamp > time.time() + 100                    # the run's own kick, after the quiet time


def test_a_reply_never_waits_for_the_chores(loc):
    slow = BACKGROUND.replace('return "done"', 'time.sleep(1.5);return "done"')
    root = project(loc, background=slow)

    async def run():
        router = dispatch.Dispatcher(loc.state_file, background_quiet=0)
        started = time.monotonic()
        result = await router.call(str(root), 'commit_memory', request(operation_id=str(uuid.uuid4())))
        answered = time.monotonic() - started
        await router.settle()
        return result, answered, router
    result, answered, router = asyncio.run(run())
    assert result['ok'] and answered < 1.5 and len(ran(root)) == 1


def test_a_failed_background_run_never_changes_a_reply(loc):
    broken = BACKGROUND.replace('def drain(', 'raise RuntimeError("broken module")\ndef drain(')
    root = project(loc, background=broken)
    result, router = call(loc, root, 'commit_memory')
    assert result['ok'] and result['durable_committed'] is True
    status = router.background_status()
    assert status['runs'] == 1 and status['failures'] == 1 and ran(root) == []


def test_a_project_no_longer_activated_runs_nothing(loc):
    root = project(loc)

    async def run():
        router = dispatch.Dispatcher(loc.state_file, background_quiet=0.3)
        await router.call(str(root), 'commit_memory', request(operation_id=str(uuid.uuid4())))
        write_json(loc.state_file, {'projects': {}})                 # Setup turned Cowork off
        await router.settle()
        return router
    router = asyncio.run(run())
    assert ran(root) == [] and router.background_status()['failures'] == 1


def test_only_the_dispatcher_can_ask_for_a_background_run(loc):
    root = project(loc)
    # A model-supplied call of that name is an ordinary API call: the engine answers it.
    result, router = call(loc, root, protocol.BACKGROUND_OPERATION)
    assert result['data']['operation'] == protocol.BACKGROUND_OPERATION and ran(root) == []
    # A forged private envelope with anything else in it is refused before any engine code.
    import project_memory_cowork_worker as worker
    for bad in ({'deadline_ms': 1, 'reason': 'cowork:x'}, {'deadline_ms': protocol.BACKGROUND_DEADLINE_MS},
                {'deadline_ms': protocol.BACKGROUND_DEADLINE_MS, 'reason': 'hook:x'},
                request(operation_id=str(uuid.uuid4()))):
        envelope = {'format': 1, 'registry': str(loc.state_file), 'project_root': str(root), 'snapshot': str(root),
                    'version': '6.7.1', 'registry_sha256': '0' * 64, 'files_sha256': '0' * 64,
                    'operation': protocol.BACKGROUND_OPERATION, 'request': bad, 'background': True}
        refused = json.loads(worker.execute(envelope))
        assert refused['error']['code'] == 'REQUEST_INVALID' and refused['commit_state'] == 'not_committed'
    assert ran(root) == []


def test_the_reason_fits_the_engine_rule():
    import re
    for operation in ('commit_memory', 'a very long operation/name*with odd characters in it', '', None):
        reason = protocol.background_request(operation)['reason']
        assert re.fullmatch(r'[A-Za-z0-9_:.-]{1,40}', reason) and reason.startswith('cowork:')
        assert protocol.valid_background_request(protocol.background_request(operation))


def test_with_the_real_engine_and_store(loc):
    """The engine's own background module (6.6.8 or later) on a real disposable store."""
    import shutil
    from pathlib import Path
    from fixture_paths import engine_root
    from test_search_model_667 import fake_ollama, make_project
    engine = Path(os.environ['PROJECT_MEMORY_TEST_ENGINE']) if os.environ.get('PROJECT_MEMORY_TEST_ENGINE') else engine_root()
    scripts = engine / 'codex-skills-folder/project-memory/scripts'
    if not (scripts / dispatch.BACKGROUND).is_file():
        pytest.skip('needs a 6.6.8 or later engine (PROJECT_MEMORY_TEST_ENGINE)')
    with fake_ollama() as (endpoint, _):
        project = make_project(loc.home, engine, endpoint, count=6)
        target = project / 'project_memory/scripts'
        target.mkdir(exist_ok=True)
        for source in scripts.iterdir():
            if source.suffix == '.py' or source.name in ('handoff_qualification.json', 'handoff_numerical_policy.json'):
                shutil.copy2(source, target / source.name)
        state = read_json(loc.state_file)
        remember_project(state, project, 'cowork')
        write_json(loc.state_file, state)

        async def run():
            router = dispatch.Dispatcher(loc.state_file, background_quiet=0)
            with router.registry.snapshot(str(project)) as snapshot:
                assert router.schedule_background(snapshot, 'commit_memory')
            await router.settle()
            return router
        router = asyncio.run(run())
    status = json.loads((project / 'project_memory/runtime/background/status.json').read_text())
    assert status['kicked_by'] == 'cowork:commit_memory', status
    assert status['result'] in ('done', 'busy') and status['error_code'] is None, status
    assert router.background_status() == {'runs': 1, 'failures': 0, 'waiting': 0, 'last': status['result']}
    stamp = (project / 'project_memory/runtime/background/next-due').stat().st_mtime
    assert stamp > time.time() + 60                     # the engine's own next due time
    assert not list((loc.data / 'cowork-runtime').iterdir())
