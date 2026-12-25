# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: OpenClaw's full Project Memory connection includes search, so Setup's read-only search connector is not
offered to OpenClaw while the full one is there, and installing the full one takes out Setup's own read-only entry.
Disposable folders only; OpenClaw's command is a stand-in.
"""
import pytest

from pmsetup import openclaw_setup
from pmsetup import search_connector as sc
from pmsetup.system import read_json, write_json


@pytest.fixture
def openclaw_found(monkeypatch):
    monkeypatch.setattr(sc, 'openclaw_command', lambda loc: '/stand-in/openclaw')


def test_the_read_only_connector_is_not_offered_beside_the_full_one(loc, openclaw_found):
    assert 'openclaw' in sc.found_apps(loc)
    assert 'openclaw' in sc.found_apps(loc, {})
    assert 'openclaw' not in sc.found_apps(loc, {'openclaw': {'run': 1}})
    assert sc.full_openclaw({'openclaw': {}}) and not sc.full_openclaw({}) and not sc.full_openclaw(None)


def test_apply_never_adds_it_to_openclaw_while_the_full_one_is_there(loc, openclaw_found, monkeypatch):
    loc.data.mkdir(parents=True, exist_ok=True)
    write_json(loc.state_file, {'openclaw': {'run': 1}})

    def refuse(*_args, **_kwargs):
        raise AssertionError('the read-only entry must not be added to OpenClaw')

    monkeypatch.setattr(sc, '_install_openclaw', refuse)
    monkeypatch.setattr(sc, '_put_launcher', lambda loc, state: None)
    assert sc.apply(loc, ['openclaw']) == {}
    assert 'openclaw' not in sc.apply(loc)
    status = sc.status(loc, read_json(loc.state_file))
    assert 'openclaw' not in status['found'] and 'openclaw' not in status['available']


def test_installing_the_full_connection_takes_out_setups_own_search_entry(loc, monkeypatch):
    loc.data.mkdir(parents=True, exist_ok=True)
    state = {sc.STATE_KEY: {'apps': {'openclaw': {'kind': 'openclaw', 'installed': {'command': 'x'}}}}}
    write_json(loc.state_file, state)
    removed = []
    monkeypatch.setattr(sc, '_remove_openclaw', lambda loc, record: removed.append(record) or None)
    monkeypatch.setattr(sc, '_drop_launcher', lambda loc, state: None)
    assert openclaw_setup._replace_search_entry(loc, state) is True
    assert removed and 'openclaw' not in sc._records(state)
    assert openclaw_setup._replace_search_entry(loc, state) is False      # nothing of Setup's is left to take out


def test_a_refusal_keeps_the_full_install_going(loc, monkeypatch):
    loc.data.mkdir(parents=True, exist_ok=True)
    state = {sc.STATE_KEY: {'apps': {'openclaw': {'kind': 'openclaw'}}}}

    def broken(*_args, **_kwargs):
        raise RuntimeError('stand-in failure')

    monkeypatch.setattr(sc, 'remove_locked', broken)
    assert openclaw_setup._replace_search_entry(loc, state) is False
