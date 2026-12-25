# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""What's left logic and the Cowork saving default (6.5.7). Disposable homes only."""
import json

from pmsetup import finish_steps
from pmsetup.cowork_grant import apply_defaults, set_grant
from pmsetup.system import read_json, write_json

GRANT = {'state': 'active', 'grant_id': '1f91dcd4-cce3-45dd-b5be-f8375868e314', 'granted_ms': 1792019587098}


def registry(loc, **projects):
    entries = {}
    for name, entry in projects.items():
        path = loc.home / name; path.mkdir()
        entries[str(path)] = dict(entry, blocks={})
    write_json(loc.state_file, {'format': 2, 'projects': entries})
    return {name: str(loc.home / name) for name in projects}


def test_default_turns_saving_on_only_where_no_choice_was_made(loc):
    paths = registry(loc,
        new={'hosts': ['codex', 'cowork']},
        switched_off={'hosts': ['cowork'], 'cowork_grant_history': [{'grant_id': 'x', 'granted_ms': 1, 'revoked_ms': 2}]},
        codex_only={'hosts': ['codex']},
        already_on={'hosts': ['cowork'], 'cowork_grant': dict(GRANT)})
    turned = apply_defaults(loc, list(paths.values()) + [str(loc.home / 'missing')], now=1792019600)
    assert turned == [paths['new']]
    projects = read_json(loc.state_file)['projects']
    assert projects[paths['new']]['cowork_grant']['state'] == 'active'
    assert projects[paths['new']]['cowork_grant']['granted_by'] == 'setup_default'
    assert projects[paths['new']]['cowork_grant']['granted_ms'] == 1792019600000
    assert 'cowork_grant' not in projects[paths['switched_off']], 'An earlier "off" always stands'
    assert 'cowork_grant' not in projects[paths['codex_only']]
    assert projects[paths['already_on']]['cowork_grant'] == GRANT, 'An existing grant keeps its identity'
    assert apply_defaults(loc, list(paths.values())) == []


def test_switching_off_after_the_default_is_never_undone(loc):
    paths = registry(loc, project={'hosts': ['cowork']})
    apply_defaults(loc, [paths['project']])
    set_grant(loc, paths['project'], False)
    assert apply_defaults(loc, [paths['project']]) == []
    assert 'cowork_grant' not in read_json(loc.state_file)['projects'][paths['project']]


def test_nothing_is_written_when_nothing_changes(loc):
    paths = registry(loc, project={'hosts': ['codex']})
    before = loc.state_file.stat().st_mtime_ns
    assert apply_defaults(loc, [paths['project']]) == []
    assert loc.state_file.stat().st_mtime_ns == before


def test_cowork_saving_column_says_what_is_true_or_what_setup_will_do():
    text = finish_steps.saving_text
    on = {'hosts': ['cowork'], 'cowork_grant': dict(GRANT)}
    off = {'hosts': ['cowork'], 'cowork_grant_history': [{'revoked_ms': 1}]}
    unset = {'hosts': ['cowork']}
    assert text(on, cowork_selected=False, default_on=False, project_selected=False) == 'On'
    assert text(off, cowork_selected=True, default_on=True, project_selected=True) == 'Off'
    assert text(unset, cowork_selected=True, default_on=True, project_selected=True) == 'On after setup'
    assert text(unset, cowork_selected=True, default_on=False, project_selected=True) == 'Off'
    assert text(unset, cowork_selected=True, default_on=True, project_selected=False) == 'Off'
    assert text(None, cowork_selected=True, default_on=True, project_selected=True) == 'On after setup'
    assert text(None, cowork_selected=False, default_on=True, project_selected=True) == '—'
    assert finish_steps.apps_text({'hosts': ['cowork', 'codex']}) == 'Codex, Cowork'
    assert finish_steps.apps_text(None) == '—'


def test_plugin_step_follows_the_zip_and_the_persons_import(loc):
    state = {'changes_summary': {'integrations_updated': ['cowork']}}
    assert finish_steps.plugin_status(loc, state)['state'] == 'attention'
    zip_path = loc.data / finish_steps.PLUGIN_ZIP; zip_path.parent.mkdir(parents=True); zip_path.write_bytes(b'one')
    first = finish_steps.plugin_status(loc, state)
    assert first['state'] == 'todo' and 'Customize' in first['detail']
    write_json(loc.state_file, {'format': 2})
    finish_steps.acknowledge_plugin(loc, first['digest'])
    saved = read_json(loc.state_file)
    assert finish_steps.plugin_status(loc, dict(saved, **state))['state'] == 'done'
    assert finish_steps.plugin_status(loc, {'changes_summary': {'integrations_updated': []}})['state'] == 'done'
    zip_path.write_bytes(b'two')
    assert finish_steps.plugin_status(loc, dict(saved, changes_summary={'integrations_updated': []}))['state'] == 'todo'


def test_saving_and_project_summaries_are_plain(loc):
    assert finish_steps.saving_status({'projects': {}})['detail'].startswith('No project is set up for Cowork')
    state = {'projects': {'/a/One': {'hosts': ['cowork'], 'cowork_grant': dict(GRANT)},
                          '/a/Two': {'hosts': ['cowork']}}}
    mixed = finish_steps.saving_status(state)
    assert 'On for 1 of 2' in mixed['detail'] and 'Two' in mixed['detail'] and mixed['state'] == 'info'
    state['projects']['/a/Two']['cowork_grant'] = dict(GRANT)
    assert finish_steps.saving_status(state)['detail'].startswith('On for all 2 Cowork projects')
    assert finish_steps.projects_status([], '6.5.7')['title'] == 'Apps connected'
    done = finish_steps.projects_status([{'name': 'A', 'state': 'installed', 'changed': True},
                                         {'name': 'B', 'state': 'installed', 'changed': False}], '6.5.7')
    assert done['state'] == 'done' and '1 updated to 6.5.7' in done['detail'] and '1 already up to date' in done['detail']
    bad = finish_steps.projects_status([{'name': 'A', 'state': 'needs_attention'}], '6.5.7')
    assert bad['state'] == 'attention' and 'A' in bad['detail'] and 'untouched' in bad['detail']
