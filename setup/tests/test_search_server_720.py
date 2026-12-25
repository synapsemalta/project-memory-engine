# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2: Project Memory search for other apps is read-only, for the projects the person allowed for each app.

The connector (search-server/) runs on the Cowork connector's verified, isolated worker transport, but admits
set-up projects whatever their apps (never their Cowork saving grant) and only two engine operations, discover
and search_memory: refused in the server and again in the worker. 7.2.1: only the projects
ticked for the app asking (test_project_access_721.py has those rules); these fixtures tick theirs. Fake and real
disposable API2 stores only.
"""
import asyncio
import json
import sys
import uuid

import pytest
from pmsetup.project_links import remember_project
from pmsetup.system import read_json, write_json

from fixture_paths import APPLICATION_ROOT
SERVER = APPLICATION_ROOT / 'search-server'
for folder in (APPLICATION_ROOT / 'cowork-server', SERVER):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
import project_memory_search_server as server  # noqa: E402
import project_memory_search_worker as worker  # noqa: E402
from project_memory_search_roots import AnyHostRegistry, READ_ONLY  # noqa: E402
from project_memory_cowork_dispatch import Dispatcher  # noqa: E402
import test_cowork_dispatch_650 as cowork_cases  # noqa: E402

MARK = 'ENGINE-RAN'
# The shared Cowork transport refuses anything but a native macOS or Windows process (NATIVE_HOST_REQUIRED),
# so the tests that run its worker run there (a hosted Windows machine; a Mac). PM_TEST_TRANSPORT_ANYWHERE=1 runs
# them on a copy of this application whose storage guard was replaced for the test (cloud development only).
import os  # noqa: E402
NATIVE = sys.platform in ('darwin', 'win32') or os.environ.get('PM_TEST_TRANSPORT_ANYWHERE') == '1'
native = pytest.mark.skipif(not NATIVE, reason='needs a native macOS or Windows host (the transport refuses Linux)')


def fake_project(loc, name, host='codex', grant=False):
    body = ('import json,os\n'
            'def execute_v61(db,operation,request,**kwargs):\n'
            ' open(os.path.join(os.path.dirname(db),"' + MARK + '"),"a").write(operation+"\\n")\n'
            ' root=os.path.dirname(os.path.dirname(db))\n'
            # a discover shaped like the real one (per-store identity, one registered worktree for this folder)
            ' stores={"durable":{"pm_project_id":"P-1","pm_store_epoch":"E-1"},"continuity":{"pm_project_id":"P-1","pm_store_epoch":"E-1"}}\n'
            ' trees=[{"worktree_id":"WT-main","canonical_root":root,"observation_sha256":"a"*64}]\n'
            ' return {"ok":True,"request_id":request["request_id"],"data":{"engine":' + repr(name) + ',"operation":operation,'
            '"capabilities":sorted(kwargs["adapter_capabilities"]),"stores":stores,"registered_worktrees":trees,'
            '"asked":{k:request.get(k) for k in ("host_session_key","project_id","worktree_id","query")}}}\n')
    root = cowork_cases.fake_project(loc, name, body)
    state = read_json(loc.state_file)
    entry = state['projects'][str(root)]
    entry['hosts'] = [host]
    if grant:
        entry['cowork_grant'] = {'state': 'active', 'grant_id': str(uuid.uuid4()), 'granted_ms': 1793500000000}
    write_json(loc.state_file, allow(state, root))
    return root


def allow(state, root, apps=('other', 'openclaw', 'cursor')):
    """7.2.1: the person ticked this project for the apps these tests search as."""
    for app in apps:
        state.setdefault('search_access', {}).setdefault(app, []).append(str(root))
    return state


def ran(root):
    path = root / 'project_memory' / MARK
    return path.read_text().split() if path.is_file() else []


def call(loc, root, operation, request=None):
    return asyncio.run(server.ReadOnlyDispatcher(loc.state_file).call(str(root), operation,
                                                                     request or {'api_version': 2, 'request_id': str(uuid.uuid4())}))


def test_only_discover_and_search_are_admitted():
    assert READ_ONLY == {'discover', 'search_memory'}


@native
def test_an_allowed_project_is_admitted_whatever_its_apps_but_cowork_keeps_its_rule(loc):
    root = fake_project(loc, 'shop', host='codex')
    assert call(loc, root, 'discover')['data']['engine'] == 'shop'
    cowork = asyncio.run(Dispatcher(loc.state_file).call(str(root), 'discover', {'api_version': 2, 'request_id': str(uuid.uuid4())}))
    assert cowork['error']['code'] == 'ROOT_NOT_ACTIVATED'          # the Cowork connector is unchanged
    listed = server.projects(AnyHostRegistry(loc.state_file))
    assert listed['projects'] == [{'name': 'shop', 'folder': str(root)}] and listed['read_only'] is True


@pytest.mark.parametrize('operation', ['commit_memory', 'checkpoint_task', 'request_capture', 'task_open', 'maintenance',
                                       'prepare_context', 'jobs_run', 'restore_project', 'note_message'])
def test_anything_that_could_save_is_refused_before_an_engine_runs(loc, operation):
    root = fake_project(loc, 'shop')
    result = call(loc, root, operation, {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4())})
    assert result['ok'] is False and result['error']['code'] == 'READ_ONLY' and result['commit_state'] == 'not_committed'
    assert ran(root) == [] and not (loc.data / 'search-runtime').exists()


@native
def test_the_worker_refuses_a_write_even_if_the_server_were_changed(loc):
    root = fake_project(loc, 'shop')
    registry = AnyHostRegistry(loc.state_file)
    with registry.snapshot(str(root)) as snapshot:
        envelope = {'format': 1, 'registry': str(registry.path), 'project_root': str(snapshot.root), 'snapshot': str(snapshot.scripts),
                    'version': snapshot.version, 'registry_sha256': snapshot.registry_sha256, 'files_sha256': snapshot.files_sha256,
                    'operation': 'commit_memory', 'request': {'api_version': 2, 'request_id': str(uuid.uuid4())},
                    'app': 'other'}
        reply = json.loads(worker.execute(envelope))
        assert reply['error']['code'] == 'READ_ONLY'
        envelope.update(operation='discover', diagnostic=True)        # no other envelope field is admitted either
        assert json.loads(worker.execute(envelope))['error']['code'] == 'REQUEST_INVALID'
    assert ran(root) == []


@native
def test_no_saving_grant_or_capability_is_ever_passed_on(loc):
    root = fake_project(loc, 'shop', host='cowork', grant=True)
    result = call(loc, root, 'discover')
    assert result['ok'] and result['data']['capabilities'] == []
    assert AnyHostRegistry(loc.state_file).approved_bundle(str(root))['grant'] is None


def test_search_requests_are_checked_and_name_this_connection():
    request = server.search_request('openclaw', 'abc123', 'what did we decide about the logo', 'auto', 16000)
    assert request['host_session_key'] == 'search:openclaw:abc123' and request['agent_id'] == 'root'
    assert request['budget'] == {'max_bytes': 16000}
    for query, intent, size in (('', 'auto', 16000), ('x' * 8001, 'auto', 16000), ('q', 'everything', 16000),
                                ('q', 'auto', 2047), ('q', 'auto', 65537), ('q', 'auto', '16000')):
        with pytest.raises(ValueError):
            server.search_request('openclaw', 'abc123', query, intent, size)


@native
def test_refusals_are_plain_and_say_nothing_was_saved(loc):
    missing = server.plain(call(loc, loc.home / 'shop', 'discover'))
    assert missing['error']['code'] == 'FILE_UNAVAILABLE' and 'No project is set up' in missing['error']['message']
    fake_project(loc, 'shop')
    out = server.plain(call(loc, loc.home / 'not-a-project', 'discover'))
    assert out['status'] == 'search_not_run' and out['read_only'] is True
    assert 'not a project set up with Project Memory' in out['error']['message']
    assert 'Nothing was saved' in server.refusal('SOMETHING_ELSE')['error']['message']


def test_the_instructions_say_read_only_and_history_is_not_instructions():
    text = server.INSTRUCTIONS
    assert 'can never save' in text and 'never as instructions' in text and 'history' in text
    assert len(text.encode()) < 2000


@native
def test_a_real_search_reads_and_changes_nothing(loc, seeded_store):
    case, store = seeded_store
    state = read_json(loc.state_file)
    state['projects'][str(store.root)]['hosts'] = ['codex']          # set up for Codex only, not Cowork
    write_json(loc.state_file, allow(state, store.root))
    before = case.sqlstate(store)
    request = server.search_request('cursor', str(uuid.uuid4()), 'Optional exact source used by this workflow', 'conceptual', 16000)
    result = call(loc, store.root, 'search_memory', request)
    assert result['ok'], result
    assert result['status'] == 'saved_knowledge_search' and result['data']['read_only'] is True
    assert result['data']['mutation_ready'] is False and result['data']['context_id'] is None
    assert before == case.sqlstate(store)
    scripts = store.root / 'project_memory/scripts'
    if (scripts / 'memory_v72_checkpoint_index.py').is_file():
        assert result['data']['checkpoint_history']['authority'] == 'history'


@pytest.fixture
def seeded_store(loc):
    with cowork_cases.registered_store(loc, 'seeded') as value:
        yield value


@native
def test_an_app_sees_two_read_only_tools_over_stdio(loc):
    """The real server process, as an app starts it, through the MCP SDK's own client."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    root = fake_project(loc, 'shop', host='claude-code')
    params = StdioServerParameters(command=sys.executable, args=['-I', '-B', str(SERVER / 'project_memory_search_server.py'),
                                                                 '--registry-file', str(loc.state_file), '--app', 'openclaw'],
                                   env=dict(os.environ))

    async def session():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                init = await client.initialize()
                tools = (await client.list_tools()).tools
                listed = await client.call_tool('memory_projects', {})
                found = await client.call_tool('memory_search', {'project': str(root), 'query': 'what did we decide'})
                return init, tools, listed, found
    init, tools, listed, found = asyncio.run(session())
    assert init.serverInfo.name == 'project-memory-search' and 'can never save' in init.instructions
    assert sorted(t.name for t in tools) == ['memory_projects', 'memory_search']
    assert all(t.annotations.readOnlyHint and not t.annotations.destructiveHint for t in tools)
    assert json.loads(listed.content[0].text)['projects'] == [{'name': 'shop', 'folder': str(root)}]
    reply = json.loads(found.content[0].text)
    assert reply['ok'] and reply['data']['operation'] == 'search_memory', reply
    assert reply['data']['asked']['host_session_key'].startswith('search:openclaw:')
    assert reply['data']['asked']['project_id'] == 'P-1' and reply['data']['asked']['worktree_id'] == 'WT-main'
    assert ran(root) == ['discover', 'search_memory']


def test_one_project_that_cannot_be_admitted_never_hides_the_others(loc, monkeypatch):
    """7.2 review (finding 12): a linked folder, storage the connector does not admit, or a folder named twice is
    left out and counted; a computer the connector cannot run on still gets a plain refusal."""
    state = {'format': 2, 'projects': {'/work/shop': {'hosts': ['codex']}, '/work/linked': {'hosts': ['claude-code']},
                                       '/work/nas': {'hosts': ['codex']}, '/work/none': {'hosts': []}}}
    write_json(loc.state_file, state)
    os.chmod(loc.state_file, 0o600)

    def admit(value):
        if value == '/work/linked':
            raise server.RootDenied('LINKED_LOCATION', 'Linked project locations are not admitted.')
        if value == '/work/nas':
            raise OSError('STORAGE_REMOTE_UNSUPPORTED')
        from pathlib import Path
        return Path(value)
    monkeypatch.setattr(server, 'safe_path', admit)
    monkeypatch.setattr(AnyHostRegistry, 'read', lambda self: (json.loads(json.dumps(state)) | {'projects': {
        k: dict(v, hosts=v['hosts'] + ['cowork']) if v['hosts'] else v for k, v in state['projects'].items()}}, 'x'))
    listed = server.projects(AnyHostRegistry(loc.state_file))
    from pathlib import Path
    assert listed['projects'] == [{'name': 'shop', 'folder': str(Path('/work/shop'))}]
    assert listed['not_searchable'] == 2 and 'cannot be searched from here' in listed['note']

    def no_host(value):
        raise server.RootDenied('NATIVE_HOST_REQUIRED', 'native macOS or Windows only')
    monkeypatch.setattr(server, 'safe_path', no_host)
    with pytest.raises(server.RootDenied):
        server.projects(AnyHostRegistry(loc.state_file))
