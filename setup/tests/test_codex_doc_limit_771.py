# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.1: Codex reads the whole of each project's AGENTS.md.

Codex reads 32 KiB of AGENTS.md unless project_doc_max_bytes says more, and a project's own instructions plus Project
Memory's part can be more: the end of Project Memory's part (how to save) never reached Codex. Setup raises the
setting to 65,536 when it is missing or smaller, after a backup and a checked edit, and puts back exactly what it
changed when Codex is removed, only while the value is still the one Setup set."""
import os
import stat
import tomllib

from pmsetup import codex_doc_limit as limit


def write_settings(loc, text):
    path = limit.settings(loc)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    os.chmod(path, 0o600)
    return path


CODEX = ('model = "gpt-5"\napproval_policy = "never"\n# Codex\'s own note\n\n[projects."/x"]\ntrust_level = "trusted"\n\n'
         '[mcp_servers.thing]\ncommand = "x"\nargs = [\n  "a",\n]\n')


def test_a_missing_setting_is_added_at_the_top_and_nothing_else_changes(loc):
    path = write_settings(loc, CODEX)
    before = tomllib.loads(CODEX)
    # Windows has no owner-only mode bits (S_IMODE reads 0o666 there): the file keeps whatever it had.
    mode = stat.S_IMODE(path.stat().st_mode)
    state = {}
    out = limit.ensure(loc, state)
    assert out['state'] == 'set' and out['set_by_setup'] is True and out['before'] is None
    after = tomllib.loads(path.read_text(encoding='utf-8'))
    assert after.pop('project_doc_max_bytes') == 65536
    assert after == before, 'only that one setting'
    assert path.read_text(encoding='utf-8').endswith(CODEX), "Codex's own text is kept as it was"
    assert stat.S_IMODE(path.stat().st_mode) == mode
    if os.name != 'nt':
        assert mode == 0o600
    assert open(out['backup'], encoding='utf-8').read() == CODEX
    assert state['codex_doc_limit'] == out
    assert 'whole' in limit.summary(state)
    assert limit.ensure(loc, state) == out, 'running Setup again changes nothing'


def test_a_larger_value_is_kept_and_a_smaller_one_is_raised_and_put_back(loc):
    path = write_settings(loc, 'project_doc_max_bytes = 100000\n' + CODEX)
    state = {}
    assert limit.ensure(loc, state)['state'] == 'already_enough'
    assert 'project_doc_max_bytes = 100000' in path.read_text(encoding='utf-8')
    assert limit.restore(loc, state) is None, 'not Setup\'s to change'
    text = 'project_doc_max_bytes = 32768\n' + CODEX
    write_settings(loc, text)
    state = {}
    out = limit.ensure(loc, state)
    assert (out['state'], out['before']) == ('set', 32768)
    assert tomllib.loads(path.read_text(encoding='utf-8'))['project_doc_max_bytes'] == 65536
    assert 'Put back' in limit.restore(loc, state)
    assert path.read_text(encoding='utf-8') == text
    assert 'codex_doc_limit' not in state


def test_removing_codex_takes_out_exactly_what_setup_added(loc):
    path = write_settings(loc, CODEX)
    state = {}
    limit.ensure(loc, state)
    assert 'Put back' in limit.restore(loc, state)
    assert path.read_text(encoding='utf-8') == CODEX, 'the line and its comment are gone, nothing else changed'


def test_a_value_the_person_changed_since_is_kept(loc):
    path = write_settings(loc, CODEX)
    state = {}
    limit.ensure(loc, state)
    path.write_text(path.read_text(encoding='utf-8').replace('= 65536', '= 90000'), encoding='utf-8')
    line = limit.restore(loc, state)
    assert 'was kept' in line
    assert tomllib.loads(path.read_text(encoding='utf-8'))['project_doc_max_bytes'] == 90000


def test_settings_setup_cannot_read_are_never_written(loc):
    broken = 'model = "gpt-5\n[projects\n'
    path = write_settings(loc, broken)
    state = {}
    out = limit.ensure(loc, state)
    assert out['state'] == 'not_changed'
    assert path.read_text(encoding='utf-8') == broken
    assert '~/.codex/config.toml' in limit.summary(state)


def test_a_setting_written_inside_a_table_only_is_not_touched_there(loc):
    text = '[profiles.fast]\nproject_doc_max_bytes = 1000\n'
    path = write_settings(loc, text)
    state = {}
    out = limit.ensure(loc, state)
    assert out['state'] == 'set'
    after = tomllib.loads(path.read_text(encoding='utf-8'))
    assert after['project_doc_max_bytes'] == 65536
    assert after['profiles']['fast']['project_doc_max_bytes'] == 1000, "a profile's own value stays"
    assert path.read_text(encoding='utf-8').endswith(text)
