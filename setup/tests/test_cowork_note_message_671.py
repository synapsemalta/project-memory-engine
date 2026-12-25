# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.1 (F63, F66, W31): Cowork records a message in one call and finds its project by itself.

F63: in a chat without hooks every new message cost four calls before a save (notice, bind once
the notice had its envelope hash, status, capture). memory_note_message runs them in order through
the same guarded calls; the chat still says whether the message changes anything.
F66: a real discover names project_id and store_epoch only per store, so the 6.6.7 filling (F38)
never found them and every Cowork search without them was refused.
W31: the connector's instructions name the activated projects and say to use memory there.

Real 6.7.1 engine and disposable stores, through the real worker (on a host that is not native
macOS or Windows only its storage check is left out, as in test_cowork_background_671).
"""
import asyncio
import contextlib
import os
import shutil
import sys
import uuid
from pathlib import Path

import pytest
from pmsetup.project_links import remember_project
from pmsetup.system import write_json

from fixture_paths import engine_root
from test_cowork_background_671 import dispatch, host  # noqa: F401 (the worker harness, autouse)
import project_memory_cowork_protocol as protocol
import project_memory_cowork_server as server

ENGINE = Path(os.environ['PROJECT_MEMORY_TEST_ENGINE']) if os.environ.get('PROJECT_MEMORY_TEST_ENGINE') else engine_root()
SCRIPTS = ENGINE / 'codex-skills-folder/project-memory/scripts'
RELEASE_TESTS = ENGINE / 'release-tests'
CHAT = 'cowork:note-test'


@contextlib.contextmanager
def cowork_task(loc):
    """A disposable store with this Cowork chat's own open task, activated for Cowork."""
    if not (SCRIPTS / 'memory_v65_background.py').is_file():
        pytest.skip('needs a 6.6.8 or later engine (notice_bind; PROJECT_MEMORY_TEST_ENGINE)')
    # The engine refuses to run beside same-named modules of another release (the connector's own
    # copies, imported by other tests in this process): set them aside, and restore the table after.
    saved = dict(sys.modules)
    for name, module in saved.items():
        if (name.startswith(('memory_', 'pm_', 'continuity_', 'handoff_')) and
                not str(getattr(module, '__file__', '') or '').startswith(str(SCRIPTS))):
            sys.modules.pop(name, None)
    sys.path.insert(0, str(RELEASE_TESTS)); sys.path.insert(0, str(SCRIPTS))
    case = None
    try:
        import test_v620_m2_bootstrap as bootstrap_cases
        case = bootstrap_cases.BootstrapTests()
        f = case.fresh('local-direct')
        f.identity2['host_session_key'] = CHAT
        f.identity.update(f.identity2)
        case.opened(f, identity_binding={'mode': 'host_explicit', 'host': 'cowork', 'source_ref': 'cowork:connector-chat'})
        root = f.db.parent.parent
        helpers = root / 'project_memory/scripts'
        helpers.mkdir(exist_ok=True)
        for source in SCRIPTS.iterdir():
            if source.suffix == '.py' or source.name in ('handoff_qualification.json', 'handoff_numerical_policy.json'):
                shutil.copy2(source, helpers / source.name)
        state = {}
        remember_project(state, root, 'cowork')
        write_json(loc.state_file, state)
        yield case, f, root
    finally:
        if case is not None:
            case.doCleanups()
        sys.path.remove(str(SCRIPTS)); sys.path.remove(str(RELEASE_TESTS))
        for name in [name for name in sys.modules if name not in saved]:
            del sys.modules[name]
        sys.modules.update(saved)


def run(loc, coroutine):
    async def main():
        router = dispatch.Dispatcher(loc.state_file, background_quiet=0)
        try:
            return await coroutine(router)
        finally:
            await router.settle()
    return asyncio.run(main())


def note(f, **kw):
    return {'host_session_key': CHAT, 'task_run_id': f.identity['task_run_id'],
            'context_generation': f.identity['context_generation'], **kw}


def events(case, f, event_id):
    return case.query(f, 'SELECT event_id,state,task_run_id FROM pm_input_events WHERE event_id=?', (event_id,))


def status(router, root, f):
    return router.call(str(root), 'request_status', {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2,
                                                    'task_run_id': f.identity['task_run_id'],
                                                    'context_generation': f.identity['context_generation']})


def test_a_message_that_changes_nothing_takes_one_call(loc):
    with cowork_task(loc) as (case, f, root):
        async def go(router):
            out = await router.note_message(str(root), note(f, no_change=True, reason='A question about progress.'))
            return out, await status(router, root, f)
        out, after = run(loc, go)
        assert out['ok'] and out['status'] == 'message_noted', out
        assert (out['recorded'], out['bound'], out['classified']) == (True, True, True)
        rows = events(case, f, out['event_id'])
        assert len(rows) == 1 and rows[0]['task_run_id'] == f.identity['task_run_id']
        assert out['event_id'] not in (after.get('data') or {}).get('pending_event_ids', [])


def test_a_message_that_changes_the_request_is_linked_and_ready_to_capture(loc):
    with cowork_task(loc) as (case, f, root):
        async def go(router):
            out = await router.note_message(str(root), note(f, no_change=False))
            pending = out.get('pending') or {}
            capture = {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2,
                       'task_run_id': f.identity['task_run_id'], 'context_generation': f.identity['context_generation'],
                       'operation_id': str(uuid.uuid4()), 'mode': 'new',
                       'expected_input_revision': pending.get('input_revision'),
                       'expected_binding_revision': pending.get('binding_revision'),
                       'pending_event_ids': pending.get('pending_event_ids'),
                       'pending_set_sha256': pending.get('pending_set_sha256'),
                       'capture_provenance': {'mode': 'agent_interpretation', 'source_ref': 'cowork:current-turn'},
                       'structured_request': case_body(case, f)}
            return out, await router.call(str(root), 'request_capture', capture)
        out, captured = run(loc, go)
        assert out['ok'] and out['status'] == 'message_linked' and not out['classified'], out
        assert out['pending']['pending_event_ids'] == [out['event_id']]
        assert captured['ok'], captured                    # the reply was all the capture needed


def test_several_linked_messages_keep_their_recorded_order(loc):
    # 6.7.2 (F63 follow-up): four linked messages noted one after another, with a no-change one
    # between them, are captured as one recorded chain and not flagged.
    with cowork_task(loc) as (case, f, root):
        async def go(router):
            ids = []
            for kind in (False, False, True, False):
                out = await router.note_message(str(root), note(f, no_change=kind, **({'reason': 'Thanks.'} if kind else {})))
                assert out['ok'], out
                if not kind:
                    ids.append(out['event_id'])
            pending = out.get('pending') or {}
            capture = {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2,
                       'task_run_id': f.identity['task_run_id'], 'context_generation': f.identity['context_generation'],
                       'operation_id': str(uuid.uuid4()), 'mode': 'new',
                       'expected_input_revision': pending.get('input_revision'),
                       'expected_binding_revision': pending.get('binding_revision'),
                       'pending_event_ids': pending.get('pending_event_ids'),
                       'pending_set_sha256': pending.get('pending_set_sha256'),
                       'capture_provenance': {'mode': 'agent_interpretation', 'source_ref': 'cowork:current-turn'},
                       'structured_request': case_body(case, f)}
            return ids, pending, await router.call(str(root), 'request_capture', capture)
        ids, pending, captured = run(loc, go)
        assert pending['pending_event_ids'] == ids
        assert captured['ok'], captured
        result = captured['data']['persisted_operation_result']
        assert (result['order_basis'], result['order_flagged']) == ('recorded_chain', False), result


def case_body(case, f):
    import test_v620_m2_capture as capture_cases
    return capture_cases.CaptureTests().body(f)


def test_the_same_call_sent_again_records_the_message_once(loc):
    with cowork_task(loc) as (case, f, root):
        event = 'EVT-' + str(uuid.uuid4())
        request = note(f, no_change=True, reason='Thanks, carry on.', event_id=event)

        async def go(router):
            return await router.note_message(str(root), request), await router.note_message(str(root), request)
        first, again = run(loc, go)
        assert first['ok'] and first['classified'], first
        assert again['ok'] and again['event_id'] == event, again
        assert len(events(case, f, event)) == 1


def test_before_the_task_is_open_it_records_then_links_with_the_same_call(loc):
    with cowork_task(loc) as (case, f, root):
        event = 'EVT-' + str(uuid.uuid4())

        async def go(router):
            first = await router.note_message(str(root), {'host_session_key': CHAT, 'no_change': False, 'event_id': event})
            then = await router.note_message(str(root), note(f, no_change=True, reason='Just saying hello.', event_id=event))
            return first, then
        first, then = run(loc, go)
        assert first['ok'] and first['status'] == 'message_recorded' and not first['bound'], first
        assert 'memory_task_open' in first['next']
        assert then['ok'] and then['bound'] and then['classified'], then
        assert len(events(case, f, event)) == 1


@pytest.mark.parametrize('bad', [
    {'no_change': True, 'reason': 'x'},                                     # no chat
    {'host_session_key': 'claude-code:x', 'no_change': False},              # not a Cowork chat
    {'host_session_key': CHAT},                                             # no classification
    {'host_session_key': CHAT, 'no_change': True},                          # no reason, no task
    {'host_session_key': CHAT, 'no_change': False, 'event_id': 'EVT-1'},    # not an event ID
    {'host_session_key': CHAT, 'no_change': False, 'task_run_id': 'run'},   # no generation
])
def test_an_incomplete_request_is_refused_before_anything_is_recorded(loc, bad):
    with cowork_task(loc) as (case, f, root):
        before = case.query(f, 'SELECT COUNT(*) AS n FROM pm_input_events')[0]['n']
        out = run(loc, lambda router: router.note_message(str(root), bad))
        assert out['ok'] is False and out['error']['code'] == 'REQUEST_INVALID', out
        assert 'memory_note_message needs' in out['error']['message']
        assert case.query(f, 'SELECT COUNT(*) AS n FROM pm_input_events')[0]['n'] == before


def test_a_cowork_search_finds_the_project_by_itself(loc):
    """F66: the identity comes from the real discover's own stores."""
    with cowork_task(loc) as (case, f, root):
        async def go(router):
            return await router.complete_search(str(root), {'query': 'anything', 'host_session_key': CHAT})
        request, refusal = run(loc, go)
        assert refusal is None, refusal
        assert (request['project_id'], request['store_epoch']) == (f.identity2['project_id'], f.identity2['store_epoch'])
        assert request['worktree_id'] == 'WT-main' and len(request['expected_worktree_sha256']) == 64


def test_store_identity_reads_the_stores_and_never_guesses():
    stores = lambda durable, continuity: {'ok': True, 'project_id': None, 'store_epoch': None, 'data': {'stores': {
        'durable': {'pm_project_id': durable[0], 'pm_store_epoch': durable[1]},
        'continuity': {'pm_project_id': continuity[0], 'pm_store_epoch': continuity[1]}}}}
    assert protocol.store_identity(stores(('P', 'E'), ('P', 'E'))) == ('P', 'E')
    assert protocol.store_identity(stores(('P', 'E'), ('Q', 'E'))) is None          # the stores disagree
    assert protocol.store_identity({'ok': True, 'project_id': 'P', 'store_epoch': 'E'}) == ('P', 'E')
    assert protocol.store_identity({'ok': False}) is None


class Registry:
    def __init__(self, roots):
        self.list = roots

    def roots(self):
        if isinstance(self.list, Exception):
            raise self.list
        return self.list


def test_the_instructions_name_the_projects_and_say_to_use_memory_unasked():
    text = server.instructions(Registry(['/Users/lena/Projects/Greenery', '/Users/lena/Projects/QA']))
    assert '"Greenery" (/Users/lena/Projects/Greenery)' in text and '"QA" (/Users/lena/Projects/QA)' in text
    assert 'without being asked' in text and 'memory_search_saved' in text and 'memory_note_message' in text
    assert text.endswith(server.GUARDS)


def test_the_instructions_stay_bounded_and_survive_a_missing_registry():
    many = server.instructions(Registry(['/Users/lena/' + ('x' * 200) + str(i) for i in range(40)]))
    assert len(many.encode()) <= server.MAX_INSTRUCTION_BYTES and 'more (memory_list_projects' in many
    assert 'memory_list_projects' in server.instructions(Registry(OSError('unreadable')))
    odd = server.instructions(Registry(['/Users/lena/odd\nname\x07']))
    assert '\n' not in odd and '\x07' not in odd
