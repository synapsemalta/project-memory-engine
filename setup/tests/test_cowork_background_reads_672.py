# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2 (M5): a Cowork chat that only reads starts overdue background chores too.

A first 6.7.1 Cowork chat only read, and its Cowork-only project showed one
background job waiting about 7 days: F65 started the chores only after a call that saved. A
successful read now starts them when they are due, in the same contained worker, but only where
the person lets Cowork save without asking. With that switch off a Cowork chat changes nothing.
"""
import time
import uuid

from pmsetup.system import read_json, write_json
from test_cowork_background_671 import call, project, ran, request  # noqa: F401 (fixtures run here too)
from test_cowork_background_671 import host  # noqa: F401


def allow_saving(loc, root):
    state = read_json(loc.state_file)
    state['projects'][str(root)]['cowork_grant'] = {'state': 'active', 'grant_id': str(uuid.uuid4()),
                                                    'granted_ms': int(time.time() * 1000)}
    write_json(loc.state_file, state)


def test_a_read_starts_the_chores_where_cowork_may_save(loc):
    root = project(loc)
    allow_saving(loc, root)
    result, router = call(loc, root, 'discover')
    assert result['ok'] and result['durable_committed'] is False
    assert [r['reason'] for r in ran(root)] == ['cowork:discover']
    assert router.background_status() == {'runs': 1, 'failures': 0, 'waiting': 0, 'last': 'done'}


def test_a_read_never_starts_them_with_the_switch_off(loc):
    root = project(loc)
    result, router = call(loc, root, 'discover')
    assert result['ok'] and ran(root) == [] and router.background_status()['runs'] == 0
    state = read_json(loc.state_file)
    state['projects'][str(root)]['cowork_grant'] = {'state': 'revoked'}       # turned off later
    write_json(loc.state_file, state)
    call(loc, root, 'discover')
    assert ran(root) == []


def test_a_refused_read_starts_nothing(loc):
    root = project(loc)
    allow_saving(loc, root)
    result, router = call(loc, root, 'refused_save')
    assert result['ok'] is False and ran(root) == []


def test_reads_start_them_once_per_due_time(loc):
    root = project(loc)
    allow_saving(loc, root)
    call(loc, root, 'discover')
    call(loc, root, 'discover')       # the engine's kick stamped the next due time
    assert len(ran(root)) == 1


def test_a_save_still_runs_them_with_the_switch_off(loc):
    # Unchanged from 6.7.1: a save only happens where Cowork may save; the fixture engine accepts it.
    root = project(loc)
    call(loc, root, 'commit_memory')
    assert [r['reason'] for r in ran(root)] == ['cowork:commit_memory']
