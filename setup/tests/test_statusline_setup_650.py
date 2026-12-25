# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Installer integration and crash recovery in disposable settings homes."""
import copy
import json
import os
from pathlib import Path
import shutil
import sys
import pytest
from pmsetup import settings_fragments, statusline_setup as setup, system
from pmsetup.integrations import install_integration, integration_current
from pmsetup.ownership import Ownership
from pmsetup.system import SetupError, read_json, write_json


def previous(loc):
    path = loc.home / '.claude/settings.json'
    value = {'statusLine': {'type': 'command', 'command': "cat | sed 's/a/b/' && printf '\\n東京'", 'padding': 2},
             'custom': {'kept': True}}
    write_json(path, value)
    return path, value


def host_shell(loc, name='bash'):
    # An absolute shell of the system under test: the plan judges paths by that
    # system's rules (on a Windows host a POSIX path is not absolute), and the
    # review also requires the file to exist. Windows PowerShell is on every
    # Windows machine; a cross-system plan (Windows on another host) only needs a
    # Windows-shaped path.
    if loc.system == 'Windows':
        root = os.environ.get('SystemRoot') if sys.platform == 'win32' else None
        program = (str(Path(root) / 'System32/WindowsPowerShell/v1.0/powershell.exe') if root
                   else 'C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
        return [program, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command']
    return ['/bin/' + name, '-c']


def test_plan_is_read_only_and_keeps_the_entire_previous_shell_command(loc):
    path, before = previous(loc); owner = Ownership(loc.data, {})
    shell = host_shell(loc, 'zsh')
    proposed = setup.plan(loc, owner, shell_argv=shell)
    assert read_json(path) == before and not loc.data.exists()
    assert json.loads(proposed['content']) == shell + [before['statusLine']['command']]
    assert setup.review(proposed)['requires_host_review']


def test_unknown_shell_preserves_existing_command_and_reports_missing_collector(loc):
    path, before = previous(loc); owner = Ownership(loc.data, {})
    result = install_integration(loc, 'claude-code', owner)
    assert read_json(path)['statusLine'] == before['statusLine']
    assert result['status_line']['status'] == 'matching_shell_review_required'
    assert not result['status_line']['native_host_qualified']
    assert not owner.state.get('settings_fragments') and not owner.state.get('status_lines')


@pytest.mark.parametrize('system_name,shell', [('Darwin', ['/bin/zsh', '-c']),
    ('Windows', ['C:/Program Files/Git/bin/bash.exe', '-c']),
    ('Windows', ['C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive', '-Command'])])
def test_chaining_install_reuse_upgrade_and_remove_keep_other_settings(loc, monkeypatch, system_name, shell):
    loc.system = system_name
    path, before = previous(loc); owner = Ownership(loc.data, {})
    result = install_integration(loc, 'claude-code', owner, statusline_shell=shell, statusline_reviewed=True)
    owner.state['integrations']['claude-code'] = result
    assert result['status_line']['status'] == 'awaiting_host_verification'
    assert result['status_line']['previous_command_chained'] and integration_current(loc, 'claude-code', owner.state)
    files = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in loc.home.rglob('*') if p.is_file()}
    assert install_integration(loc, 'claude-code', owner)['reused']
    assert files == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files}
    custom = read_json(path); custom['statusLine']['padding'] = 9; custom['new'] = 'kept'; write_json(path, custom)
    monkeypatch.setattr(system, 'VERSION', '7.0.0')
    result = install_integration(loc, 'claude-code', owner, statusline_reviewed=True)
    assert not result['reused']
    saved = owner.state['status_lines']['claude-code']
    assert json.loads(Path(saved['descriptor_path']).read_bytes()) == shell + [before['statusLine']['command']]
    assert owner.remove('claude-code') == []
    restored = read_json(path)
    assert restored['statusLine']['command'] == before['statusLine']['command']
    assert restored['statusLine']['padding'] == 9 and restored['new'] == 'kept'
    assert not owner.state.get('status_lines')


def test_absent_statusline_needs_no_shell_selection_and_reuses(loc):
    owner = Ownership(loc.data, {})
    result = install_integration(loc, 'claude-code', owner)
    owner.state['integrations']['claude-code'] = result
    assert result['status_line']['status'] == 'awaiting_settings_review'
    assert 'statusLine' not in read_json(loc.home / '.claude/settings.json')
    assert install_integration(loc, 'claude-code', owner)['reused']
    result = install_integration(loc, 'claude-code', owner, statusline_reviewed=True)
    owner.state['integrations']['claude-code'] = result
    assert not result['status_line']['previous_command_chained']
    assert install_integration(loc, 'claude-code', owner)['reused']
    assert owner.remove('claude-code') == []
    assert 'statusLine' not in read_json(loc.home / '.claude/settings.json')


@pytest.mark.parametrize('change', ['command', 'type', 'descriptor'])
def test_user_edits_refuse_reinstall_and_are_preserved(loc, change):
    path, _ = previous(loc); owner = Ownership(loc.data, {})
    owner.state['integrations']['claude-code'] = install_integration(loc, 'claude-code', owner, statusline_shell=host_shell(loc), statusline_reviewed=True)
    if change == 'descriptor':
        changed = Path(owner.state['status_lines']['claude-code']['descriptor_path']); changed.write_text('[]')
    else:
        changed = path; doc = read_json(path); doc['statusLine'][change] = 'user edit'; write_json(path, doc)
    before = changed.read_bytes()
    assert not integration_current(loc, 'claude-code', owner.state)
    with pytest.raises(SetupError): install_integration(loc, 'claude-code', owner)
    assert changed.read_bytes() == before


def test_interrupted_settings_publication_resumes_same_original_command(loc, monkeypatch):
    path, before = previous(loc); owner = Ownership(loc.data, {})
    proposed = setup.plan(loc, owner, shell_argv=host_shell(loc))
    real = settings_fragments.write_json
    def fail(destination, value):
        if destination == path: raise OSError('Fixture settings interruption')
        return real(destination, value)
    with monkeypatch.context() as patch:
        patch.setattr(settings_fragments, 'write_json', fail)
        with pytest.raises(OSError): setup.apply(owner, proposed)
    assert read_json(path) == before
    saved = read_json(loc.state_file); descriptor = saved['status_lines']['claude-code']['descriptor_path']
    resumed = Ownership(loc.data, saved)
    setup.apply(resumed, setup.plan(loc, resumed))
    assert setup.current(loc, resumed)
    assert resumed.state['status_lines']['claude-code']['descriptor_path'] == descriptor
    assert resumed.remove('claude-code') == [] and read_json(path) == before


def test_pending_descriptor_publication_is_recovered(loc, monkeypatch):
    path, before = previous(loc); owner = Ownership(loc.data, {})
    proposed = setup.plan(loc, owner, shell_argv=host_shell(loc))
    from pmsetup import ownership
    real = ownership.write_json; fired = []
    def fail(destination, value):
        record = value.get('files', {}).get(str(proposed['descriptor']), {})
        if record and record.get('pending') is False and not fired:
            fired.append(True); raise OSError('Fixture after descriptor publication')
        return real(destination, value)
    with monkeypatch.context() as patch:
        patch.setattr(ownership, 'write_json', fail)
        with pytest.raises(OSError): setup.apply(owner, proposed)
    resumed = Ownership(loc.data, read_json(loc.state_file))
    assert resumed.state['files'][str(proposed['descriptor'])]['pending']
    setup.apply(resumed, setup.plan(loc, resumed))
    assert setup.current(loc, resumed)
    assert resumed.remove('claude-code') == [] and read_json(path) == before


def test_changed_command_retains_descriptor_for_manual_review_on_removal(loc):
    path, _ = previous(loc); owner = Ownership(loc.data, {})
    owner.state['integrations']['claude-code'] = install_integration(loc, 'claude-code', owner, statusline_shell=host_shell(loc), statusline_reviewed=True)
    descriptor = Path(owner.state['status_lines']['claude-code']['descriptor_path'])
    doc = read_json(path); doc['statusLine']['command'] += ' user edit'; write_json(path, doc)
    assert owner.remove('claude-code')
    assert descriptor.exists() and owner.state['status_lines']['claude-code']


@pytest.mark.parametrize('shell', [['bash', '-c'], ['/bin/sh', '-c'], ['/bin/zsh', '-x'],
                                  ['/bin/zsh', '-c', 'extra-command'], []])
def test_shell_profiles_are_explicit_and_bounded(loc, shell):
    path, before = previous(loc); owner = Ownership(loc.data, {})
    with pytest.raises(SetupError): setup.plan(loc, owner, shell_argv=shell)
    assert read_json(path) == before and not loc.data.exists()


def test_unknown_statusline_format_is_preserved_before_any_install_effect(loc):
    path = loc.home / '.claude/settings.json'; write_json(path, {'statusLine': {'type': 'future-format'}})
    before = path.read_bytes(); owner = Ownership(loc.data, {})
    with pytest.raises(SetupError): install_integration(loc, 'claude-code', owner)
    assert path.read_bytes() == before and not loc.data.exists()


def fixture_release(loc, state):
    # Synthetic installation marker for command-guard tests only, no native proof.
    from pmsetup import APPLICATION_FILES
    from pmsetup.system import digest
    app = loc.release/'app'; app.mkdir(parents=True)
    shutil.copytree(loc.bundle/'pmsetup', app/'pmsetup', ignore=shutil.ignore_patterns('__pycache__'))
    for name in APPLICATION_FILES:
        (app/name).parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(loc.bundle/name, app/name)
    hashes = {p.relative_to(app).as_posix(): digest(p) for p in app.rglob('*') if p.is_file()}
    write_json(loc.release/'installed-bundle.json', {'application_files': hashes})
    loc.interpreter.parent.mkdir(parents=True); loc.interpreter.write_text('Not executed by this fixture')
    write_json(loc.state_file, state)


def test_cli_inspection_is_read_only_then_explicit_apply_changes_only_disposable_settings(loc, monkeypatch, capsys):
    import statusline_setup as cli
    path, before = previous(loc); owner = Ownership(loc.data, {})
    owner.state['integrations']['claude-code'] = install_integration(loc, 'claude-code', owner)
    fixture_release(loc, owner.state)
    shell = loc.home/'shell.json'; write_json(shell, host_shell(loc))
    monkeypatch.setattr(cli.Locations, 'current', lambda **kwargs: loc)
    argv = ['statusline_setup.py', '--shell-argv-file', str(shell)]
    monkeypatch.setattr(sys, 'argv', argv)
    files = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in loc.home.rglob('*') if p.is_file()}
    assert cli.main() == 0
    review = json.loads(capsys.readouterr().out)
    assert review['requires_host_review'] and not review['native_host_qualified']
    assert files == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files}
    monkeypatch.setattr(sys, 'argv', argv+['--apply'])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'awaiting_host_verification'
    assert read_json(path)['statusLine']['command'] != before['statusLine']['command']


@pytest.mark.parametrize('failure', ['newer-version', 'missing-entry', 'modified-module', 'missing-runtime'])
def test_cli_refuses_wrong_release_without_touching_settings(loc, monkeypatch, capsys, failure):
    import statusline_setup as cli
    owner = Ownership(loc.data, {}); owner.state['integrations']['claude-code'] = {'status': 'installed'}
    fixture_release(loc, owner.state)
    path, _ = previous(loc); shell = loc.home/'shell.json'; write_json(shell, host_shell(loc))
    if failure == 'newer-version':
        state = read_json(loc.state_file); state['product_version'] = '99.0.0'; write_json(loc.state_file, state)
    elif failure == 'missing-entry': (loc.release/'app/statusline.py').unlink()
    elif failure == 'modified-module': (loc.release/'app/pmsetup/statusline_dispatch.py').write_text('changed')
    elif failure == 'missing-runtime': loc.interpreter.unlink()
    before = path.read_bytes(); state_before = loc.state_file.read_bytes()
    monkeypatch.setattr(cli.Locations, 'current', lambda **kwargs: loc)
    monkeypatch.setattr(sys, 'argv', ['statusline_setup.py', '--shell-argv-file', str(shell), '--apply'])
    assert cli.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result['code'] in {'DOWNGRADE_REFUSED', 'STATUSLINE_RELEASE_REQUIRED'}
    assert path.read_bytes() == before and loc.state_file.read_bytes() == state_before
