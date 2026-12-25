# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.1.1: Setup keeps Claude Code's chat logs for a year (cleanupPeriodDays), on disposable homes only."""
import json
import os
import plistlib
import time

import pytest

from pmsetup import claude_logs
from pmsetup.ownership import Ownership
from pmsetup.system import SetupError, read_json, write_json


@pytest.fixture(autouse=True)
def no_policies(tmp_path, monkeypatch):
    """No organization policy unless a test writes one: the managed places point at empty folders."""
    managed = tmp_path / 'managed'; managed.mkdir()
    monkeypatch.setattr(claude_logs, 'MANAGED_DIRS', {'Darwin': [managed], 'Windows': [managed], 'Linux': [managed]})
    monkeypatch.setattr(claude_logs, 'MANAGED_PLISTS', [tmp_path / 'managed-prefs' / 'com.anthropic.claudecode.plist'])
    monkeypatch.setattr(claude_logs, '_registry_values', lambda: iter(()))
    return managed


def installed(loc, extra=None):
    """A Setup that has run once (its own state file), and Claude Code's user settings file."""
    write_json(loc.state_file, {'format': 2, 'projects': {}, 'files': {}, 'hooks': {}, 'integrations': {}})
    path = loc.home / '.claude/settings.json'
    if extra is not None:
        write_json(path, extra)
    return path


def test_a_year_is_offered_by_default_and_only_the_one_key_is_written(loc):
    path = installed(loc, {'theme': 'dark', 'permissions': {'allow': ['Bash(npm test)']}})
    st = claude_logs.status(loc, read_json(loc.state_file))
    assert st['state'] == 'offer' and st['days'] == 30 and not st['set_in_file']
    assert claude_logs.apply(loc) == {'changed': True, 'days': 365, 'state': 'done'}
    doc = read_json(path)
    assert doc == {'theme': 'dark', 'permissions': {'allow': ['Bash(npm test)']}, 'cleanupPeriodDays': 365}
    record = read_json(loc.state_file)['settings_fragments'][claude_logs.FRAGMENT]
    assert record['owner'] == 'claude-code-logs' and record['keys'] == ['cleanupPeriodDays']
    assert record['original'] == {'present': False, 'value': None} and record['backup']
    st = claude_logs.status(loc, read_json(loc.state_file))
    assert st['state'] == 'done' and st['set_by_setup'] and st['days'] == 365
    assert claude_logs.apply(loc)['changed'] is False          # a second run changes nothing


def test_change_back_restores_the_exact_file_and_a_new_file_goes_again(loc):
    path = installed(loc)
    assert not path.exists()
    claude_logs.apply(loc)
    assert read_json(path) == {'cleanupPeriodDays': 365}
    assert claude_logs.change_back(loc) == []
    assert not path.exists(), 'a file Setup created for this one key is removed again'
    assert not read_json(loc.state_file).get('settings_fragments')
    assert claude_logs.status(loc, read_json(loc.state_file))['state'] == 'offer'


def test_a_shorter_period_is_raised_remembered_and_put_back(loc):
    path = installed(loc, {'cleanupPeriodDays': 90, 'model': 'opus'})
    st = claude_logs.status(loc, read_json(loc.state_file))
    assert st['state'] == 'offer' and st['days'] == 90 and st['set_in_file']
    assert 'after 90 days' in claude_logs.offer_note(st)
    claude_logs.apply(loc)
    assert read_json(path) == {'cleanupPeriodDays': 365, 'model': 'opus'}
    st = claude_logs.status(loc, read_json(loc.state_file))
    assert st['original_days'] == 90 and 'Change back to 90 days' in claude_logs.change_back_question(st)
    assert claude_logs.change_back(loc) == []
    assert read_json(path) == {'cleanupPeriodDays': 90, 'model': 'opus'}


def test_a_longer_period_is_never_lowered(loc):
    path = installed(loc, {'cleanupPeriodDays': 400})
    before = path.read_bytes()
    st = claude_logs.status(loc, read_json(loc.state_file))
    assert st['state'] == 'longer' and st['days'] == 400
    assert claude_logs.finish_status(st)['buttons'] == []
    assert claude_logs.apply(loc) == {'changed': False, 'days': 400, 'state': 'longer'}
    assert path.read_bytes() == before and not read_json(loc.state_file).get('settings_fragments')


def test_a_broken_settings_file_changes_nothing(loc):
    path = installed(loc)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"theme": "dark",}')
    st = claude_logs.status(loc, read_json(loc.state_file))
    assert st['state'] == 'error' and st['error']['code'] == 'SETTINGS_FORMAT'
    assert claude_logs.finish_status(st)['state'] == 'info', 'never a step that blocks All done'
    with pytest.raises(SetupError) as raised:
        claude_logs.apply(loc)
    assert raised.value.code == 'SETTINGS_FORMAT'
    assert path.read_text() == '{"theme": "dark",}' and not read_json(loc.state_file).get('settings_fragments')


def test_a_value_that_is_not_days_is_left_for_claude_code(loc):
    path = installed(loc, {'cleanupPeriodDays': 'forever'})
    st = claude_logs.status(loc, read_json(loc.state_file))
    assert st['state'] == 'invalid'
    with pytest.raises(SetupError) as raised:
        claude_logs.apply(loc)
    assert raised.value.code == 'CLAUDE_LOGS_VALUE' and read_json(path) == {'cleanupPeriodDays': 'forever'}


def test_a_value_the_person_changed_since_is_their_choice(loc):
    path = installed(loc, {})
    claude_logs.apply(loc)
    write_json(path, {'cleanupPeriodDays': 100, 'later': True})
    st = claude_logs.status(loc, read_json(loc.state_file))
    assert st['state'] == 'changed' and st['days'] == 100
    row = claude_logs.finish_status(st)
    assert row['state'] == 'info' and 'leaves your choice' in row['detail']
    warnings = claude_logs.change_back(loc)
    assert warnings and 'Kept changed setting' in warnings[0]
    assert read_json(path) == {'cleanupPeriodDays': 100, 'later': True}
    # Asked again later, Setup keeps a year and remembers 100 as what was there.
    claude_logs.apply(loc)
    assert read_json(path) == {'cleanupPeriodDays': 365, 'later': True}
    assert claude_logs.status(loc, read_json(loc.state_file))['original_days'] == 100


def test_a_change_made_while_setup_writes_is_refused(loc, monkeypatch):
    path = installed(loc, {'theme': 'dark'})
    real = claude_logs.fragments.document
    calls = []

    def racing(target):
        calls.append(target)
        if len(calls) == 3:           # status, install's first read, then its re-read after journalling
            write_json(path, {'theme': 'dark', 'cleanupPeriodDays': 7})
        return real(target)
    monkeypatch.setattr(claude_logs.fragments, 'document', racing)
    with pytest.raises(SetupError) as raised:
        claude_logs.apply(loc)
    assert raised.value.code == 'LOCAL_SETTINGS_CHANGES'
    assert read_json(path) == {'theme': 'dark', 'cleanupPeriodDays': 7}


def test_removing_the_claude_code_integration_keeps_the_period_and_says_so(loc):
    path = installed(loc, {'statusLine': {'type': 'command', 'command': 'echo mine'}})
    state = read_json(loc.state_file); owner = Ownership(loc.data, state)
    owner.settings_fragment('claude-statusline', path, ['statusLine', 'command'], 'project memory wrapper', 'claude-code')
    claude_logs.apply(loc)
    state = read_json(loc.state_file)
    assert Ownership(loc.data, state).remove('claude-code') == []
    doc = read_json(path)
    assert doc['statusLine']['command'] == 'echo mine', 'the integration put its own change back'
    assert doc['cleanupPeriodDays'] == 365, 'the person’s chat-log choice stays'
    note = claude_logs.uninstall_note(loc, state)
    assert note.startswith('Kept: Claude Code still keeps its chat logs for 365 days')


def test_an_organization_policy_is_left_alone(loc, no_policies):
    path = installed(loc, {'theme': 'dark'})
    (no_policies / 'managed-settings.d').mkdir()
    write_json(no_policies / 'managed-settings.d' / '20-retention.json', {'cleanupPeriodDays': 14})
    st = claude_logs.status(loc, read_json(loc.state_file))
    assert st['state'] == 'managed' and st['days'] == 14
    assert st['managed']['source'] == 'a managed settings file (20-retention.json)'
    assert claude_logs.finish_status(st)['buttons'] == []
    with pytest.raises(SetupError) as raised:
        claude_logs.apply(loc)
    assert raised.value.code == 'CLAUDE_LOGS_MANAGED' and read_json(path) == {'theme': 'dark'}


def test_a_managed_file_and_a_mac_profile_count_as_policy(loc, no_policies, tmp_path):
    installed(loc, {})
    write_json(no_policies / 'managed-settings.json', {'cleanupPeriodDays': 60})
    assert claude_logs.managed_value(loc)['days'] == 60
    (no_policies / 'managed-settings.json').unlink()
    if loc.system == 'Darwin':
        profile = claude_logs.MANAGED_PLISTS[0]; profile.parent.mkdir(parents=True)
        profile.write_bytes(plistlib.dumps({'cleanupPeriodDays': 21}))
        assert claude_logs.managed_value(loc) == {'days': 21, 'source': 'a managed profile (com.anthropic.claudecode)'}
    # A policy without the key is no policy for it.
    write_json(no_policies / 'managed-settings.json', {'model': 'opus'})
    if loc.system == 'Darwin':
        claude_logs.MANAGED_PLISTS[0].unlink()
    assert claude_logs.managed_value(loc) is None


def test_log_sizes_come_from_names_sizes_and_dates_only(loc, monkeypatch):
    root = loc.home / '.claude/projects'
    (root / 'proj-a').mkdir(parents=True); (root / 'proj-b' / 'subagents').mkdir(parents=True)
    old = root / 'proj-a' / 'one.jsonl'; old.write_bytes(b'x' * 3000)
    new = root / 'proj-b' / 'subagents' / 'two.jsonl'; new.write_bytes(b'y' * 1000)
    (root / 'proj-a' / 'notes.txt').write_text('not a log')
    now = time.time()
    os.utime(old, (now - 20 * 86400, now - 20 * 86400)); os.utime(new, (now, now))
    real_open = open

    def guarded(file, *args, **kwargs):
        assert not str(file).endswith('.jsonl'), 'a chat log was opened'
        return real_open(file, *args, **kwargs)
    monkeypatch.setattr('builtins.open', guarded)
    stats = claude_logs.log_stats(loc, now=now)
    assert stats['count'] == 2 and stats['bytes'] == 4000 and stats['complete']
    assert stats['monthly_bytes'] == int(4000 / 20 * 30)
    assert abs(stats['oldest'] - (now - 20 * 86400)) < 2 and abs(stats['newest'] - now) < 2


def test_the_first_page_note_gives_the_size_here_in_plain_words(loc):
    installed(loc, {})
    st = claude_logs.status(loc, read_json(loc.state_file), with_logs=False)
    st['logs'] = {'monthly_bytes': 23 * 1024 * 1024}
    assert claude_logs.offer_note(st) == ('Claude Code deletes them after 30 days. Kept for a year, your older chats '
                                          'can still be opened. About 23 MB a month here, kept on this computer.')
    st['logs'] = {'monthly_bytes': None}
    assert claude_logs.offer_note(st).endswith('They stay on this computer.')
    for text in (claude_logs.CHECKBOX, claude_logs.offer_note(st), claude_logs.change_back_question(st)):
        assert '—' not in text


def test_whats_left_rows(loc):
    installed(loc, {})
    st = claude_logs.status(loc, read_json(loc.state_file), with_logs=False)
    offer = claude_logs.finish_status(st, chosen=False)
    assert offer['state'] == 'info' and offer['buttons'] == ['keep'] and offer['detail'].startswith('Not changed, as you chose.')
    failed = claude_logs.finish_status(st, chosen=True, failed='The settings file is not valid unambiguous JSON.')
    assert failed['state'] == 'attention' and failed['buttons'] == ['keep', 'skip']
    claude_logs.apply(loc)
    done = claude_logs.finish_status(claude_logs.status(loc, read_json(loc.state_file), with_logs=False), chosen=True)
    assert done['state'] == 'done' and done['buttons'] == ['change_back'] and '365 days' in done['detail']


# ---- the Setup window (offscreen) ----------------------------------------------------------------------------

def _window(loc, hosts):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host(k, k, True) for k in hosts], auto_hook_check=False)
    window.project_job.wait(3000); app.processEvents()
    return app, window


def test_the_first_page_offers_a_year_only_with_claude_code_and_only_below_a_year(loc):
    installed(loc, {})
    app, window = _window(loc, ['codex', 'claude-code'])
    window.update_project_count(); app.processEvents()
    assert not window.claude_logs.isHidden() and window.claude_logs.isChecked()
    assert window.claude_logs.text() == 'Keep Claude Code’s chat logs for a year (recommended)'
    assert window.claude_logs_note.text().startswith('Claude Code deletes them after 30 days.')
    window.checkboxes['claude-code'].setChecked(False); window.update_project_count(); app.processEvents()
    assert window.claude_logs.isHidden() and window.claude_logs_note.isHidden()
    window.checkboxes['claude-code'].setChecked(True); window.mode = 'uninstall'; window.update_project_count()
    assert window.claude_logs.isHidden(), 'never offered while uninstalling'
    window.mode = 'install'
    write_json(loc.home / '.claude/settings.json', {'cleanupPeriodDays': 730})
    window.claude_logs_state = None; window.update_project_count(); app.processEvents()
    assert window.claude_logs.isHidden(), 'nothing to offer when it is a year or more already'
    window.close(); app.processEvents()


def _finished(loc, app, window, run):
    from pmsetup.projects import inspect_project
    project = loc.home / 'ready'; project.mkdir(exist_ok=True)
    window.selected_projects = [inspect_project(project)]; window.selected = ['claude-code']
    state = read_json(loc.state_file)
    state['project_results'] = [{'name': 'ready', 'project': str(project), 'state': 'installed', 'changed': True}]
    state['claude_logs_run'] = run
    window.installed(state); window.show(); app.processEvents()


def test_whats_left_shows_the_year_and_change_back_puts_it_back(loc, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    path = installed(loc, {'cleanupPeriodDays': 45})
    claude_logs.apply(loc)
    app, window = _window(loc, ['claude-code'])
    _finished(loc, app, window, {'chosen': True, 'failed': None})
    assert window.step_claude_logs.isVisible() and window.step_claude_logs.state == 'done'
    assert window.claude_logs_back.isVisible() and not window.claude_logs_keep.isVisible()
    asked = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: asked.append(a[2]) or QMessageBox.StandardButton.Yes)
    window.change_back_claude_logs(); app.processEvents()
    assert asked and asked[0].startswith('Change back to 45 days?')
    assert read_json(path) == {'cleanupPeriodDays': 45}
    assert window.step_claude_logs.state == 'info' and window.claude_logs_keep.isVisible()
    window.keep_claude_logs(); app.processEvents()
    assert read_json(path) == {'cleanupPeriodDays': 365} and window.step_claude_logs.state == 'done'
    window.close(); app.processEvents()


def test_a_failed_change_can_be_left_for_later(loc):
    installed(loc, {})
    app, window = _window(loc, ['claude-code'])
    _finished(loc, app, window, {'chosen': True, 'failed': 'The settings file is not valid unambiguous JSON.'})
    assert window.step_claude_logs.state == 'attention'
    assert window.claude_logs_keep.isVisible() and window.claude_logs_skip.isVisible()
    window.skip_claude_logs(); app.processEvents()
    assert window.step_claude_logs.state == 'info' and not window.claude_logs_skip.isVisible()
    from pmsetup.gui import OPEN_STATES
    assert window.step_claude_logs.state not in OPEN_STATES, 'Not now never leaves a step open'
    window.close(); app.processEvents()
