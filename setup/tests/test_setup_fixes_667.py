# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.7 Setup fixes (F40): older Project Memory hooks inside projects.

Five of six projects on one Mac still had the hooks Project Memory
6.0 to 6.2 wrote into <project>/.codex/hooks.json (six handlers each, running
project_memory/scripts/continuity_hook.py with the system python3 or an old venv). While
they existed, Setup 6.6.6's global hooks stood down in those projects ("deferred,
local_hook") and Setup said "Codex already allows Project Memory's automatic checks".
Setup now removes the old hooks and puts the new ones in place when the person allows them.

The fixtures below copy the SHAPE of those files (events, matchers, timeouts, command
forms, the description) with invented folder names; no real project content is used.
"""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from pmsetup import finish_steps, legacy
from pmsetup.hook_review import HookReview, review_roots
from pmsetup.integrations import hook_command, skill_text
from pmsetup.project_setup import ProjectSetup
from pmsetup.projects import inspect_project
from pmsetup.system import read_json, write_json

EVENTS = [('SessionStart', 'startup|resume|clear|compact', 20, 'Checking project continuity'),
          ('SubagentStart', None, 20, None), ('UserPromptSubmit', None, 20, None),
          ('PostToolUse', '*', 15, None), ('PreCompact', 'manual|auto', 20, 'Saving emergency continuity state'),
          ('PostCompact', 'manual|auto', 20, None)]


def old_command(root, form, system='Darwin'):
    script = root / 'project_memory/scripts/continuity_hook.py'
    if form == 'env-python3':
        return f"env MEMORY_DIRECT_IO=1 python3 '{script}' --host codex"
    if form == 'python3-B':
        return f"MEMORY_DIRECT_IO=1 python3 -B '{script}' --host codex"
    if form == 'venv':
        return f"MEMORY_DIRECT_IO=1 {root}/project_memory/runtime/mcp-venv/bin/python {script} --host codex"
    if form == 'windows':
        return hook_command([root / 'project_memory/runtime/python.exe', script, '--host', 'codex'], 'Windows')
    raise AssertionError(form)


def old_project(loc, name='Example Studio', form='env-python3', *, host='codex', extra=None):
    """A project as Project Memory 6.0-6.2 left it: memory folder, helper and six project hooks."""
    root = loc.home / name
    script = root / 'project_memory/scripts/continuity_hook.py'
    script.parent.mkdir(parents=True); script.write_text('# 6.6.x helper\n')
    hooks = {}
    for event, matcher, timeout, message in EVENTS:
        handler = {'type': 'command', 'command': old_command(root, form), 'timeout': timeout}
        if message: handler['statusMessage'] = message
        entry = {'hooks': [handler]}
        if matcher: entry['matcher'] = matcher
        hooks[event] = [entry]
    for event, entries in (extra or {}).items():
        hooks.setdefault(event, []).extend(entries)
    path = root / ('.codex/hooks.json' if host == 'codex' else '.claude/settings.json')
    doc = {'description': 'Project Memory 6.2.1 lifecycle hooks for this project, local-direct storage.', 'hooks': hooks}
    if host != 'codex': doc = {'permissions': {'allow': ['Bash(ls:*)']}, **doc}
    write_json(path, doc)
    return root, path


def install_global_hooks(loc, host):
    """Setup's own global hook entries, as Ownership records them after Install / update."""
    path = loc.home / ('.codex/hooks.json' if host == 'codex' else '.claude/settings.json')
    command = hook_command([loc.home / 'releases/6.6.7/python', loc.home / 'releases/6.6.7/app/hook.py', '--host', host], loc.system)
    entries = {event: [{'hooks': [{'type': 'command', 'command': command, 'timeout': 20}]}]
               for event in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop')}
    doc = read_json(path); doc.setdefault('hooks', {}).update(entries); write_json(path, doc)
    state = read_json(loc.state_file) or {'format': 2}
    state.setdefault('hooks', {})[host] = {'path': str(path), 'entries': entries}
    state.setdefault('integrations', {})[host] = {'status': 'installed', 'hooks': 'awaiting_host_verification'}
    write_json(loc.state_file, state)
    return path


# Finding them

@pytest.mark.parametrize('form', ['env-python3', 'python3-B', 'venv', 'windows'])
def test_all_six_older_hooks_are_recognised_in_every_command_form(loc, form):
    root, path = old_project(loc, form=form)
    found = legacy.old_project_hooks(root, 'codex')
    assert found == [{'path': str(path), 'handlers': 6, 'events': sorted(e[0] for e in EVENTS), 'state': 'found'}]


def test_a_project_without_memory_hooks_reports_nothing(loc):
    root = loc.home / 'clean'; root.mkdir()
    write_json(root / '.codex/hooks.json', {'hooks': {}})
    write_json(root / '.claude/settings.json', {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'say done'}]}]}})
    assert legacy.old_project_hooks(root, 'codex') == [] and legacy.old_project_hooks(root, 'claude-code') == []


# Replacing them

def test_replacing_removes_only_project_memory_and_backs_up_first(loc):
    mine = {'type': 'command', 'command': 'npm run lint', 'timeout': 30}
    root, path = old_project(loc, extra={'PostToolUse': [{'matcher': 'Edit', 'hooks': [mine]}],
                                         'Stop': [{'hooks': [mine]}]})
    doc = read_json(path)
    # A person's own handler sharing an entry with a memory handler stays in that entry.
    doc['hooks']['UserPromptSubmit'][0]['hooks'].append({'type': 'command', 'command': 'date >> prompts.log'})
    write_json(path, doc); original = path.read_bytes()
    if os.name == 'posix': os.chmod(path, 0o644)
    changed = legacy.migrate_project_memory_hooks(loc, root, 'codex')
    assert len(changed) == 1 and changed[0]['state'] == 'replaced' and changed[0]['handlers_removed'] == 6
    assert set(changed[0]['events']) == {e[0] for e in EVENTS}
    assert Path(changed[0]['backup']).read_bytes() == original
    after = read_json(path)
    assert after == {'description': doc['description'],     # other hooks remain, so the description stays
                     'hooks': {'UserPromptSubmit': [{'hooks': [{'type': 'command', 'command': 'date >> prompts.log'}]}],
                               'PostToolUse': [{'matcher': 'Edit', 'hooks': [mine]}], 'Stop': [{'hooks': [mine]}]}}
    if os.name == 'posix': assert path.stat().st_mode & 0o777 == 0o644
    assert legacy.old_project_hooks(root, 'codex') == []
    stamp = (path.read_bytes(), path.stat().st_mtime_ns)
    assert legacy.migrate_project_memory_hooks(loc, root, 'codex') == []
    assert stamp == (path.read_bytes(), path.stat().st_mtime_ns)


def test_a_file_with_only_project_memory_hooks_becomes_empty_hooks(loc):
    root, path = old_project(loc)
    legacy.migrate_project_memory_hooks(loc, root, 'codex')
    assert read_json(path) == {'hooks': {}}, 'the same result as the manual clean-up on 19 October'


def test_claude_code_settings_keep_everything_else(loc):
    root, path = old_project(loc, host='claude-code')
    write_json(root / '.claude/settings.local.json', {'hooks': {'Stop': [{'hooks': [
        {'type': 'command', 'command': old_command(root, 'python3-B').replace('codex', 'claude-code')}]}]}, 'model': 'keep'})
    changed = legacy.migrate_project_memory_hooks(loc, root, 'claude-code')
    assert [c['handlers_removed'] for c in changed] == [6, 1]
    assert read_json(path) == {'permissions': {'allow': ['Bash(ls:*)']}, 'hooks': {}}
    assert read_json(root / '.claude/settings.local.json') == {'hooks': {}, 'model': 'keep'}


def test_a_linked_or_unreadable_hook_file_is_left_alone_and_reported(loc):
    root, path = old_project(loc)
    if os.name == 'posix':
        shared = loc.home / 'dotfiles-hooks.json'; path.rename(shared); path.symlink_to(shared)
        before = shared.read_bytes()
        assert legacy.migrate_project_memory_hooks(loc, root, 'codex') == [
            {'path': str(path), 'handlers_removed': 0, 'state': 'linked_left_unchanged'}]
        assert legacy.old_project_hooks(root, 'codex')[0]['state'] == 'linked'
        assert path.is_symlink() and shared.read_bytes() == before
        path.unlink()
    path.write_text('{"hooks": {"Stop": [ broken')
    assert legacy.migrate_project_memory_hooks(loc, root, 'codex') == [
        {'path': str(path), 'handlers_removed': 0, 'state': 'unreadable'}]
    assert path.read_text() == '{"hooks": {"Stop": [ broken'


def test_after_replacing_the_dispatcher_no_longer_stands_down(loc):
    root, _ = old_project(loc)
    assert legacy.local_hook_present(root, 'codex', 'UserPromptSubmit')
    legacy.migrate_project_memory_hooks(loc, root, 'codex')
    assert not any(legacy.local_hook_present(root, 'codex', e[0]) for e in EVENTS)


# When Setup replaces them

def test_global_hooks_must_be_in_place_first(loc):
    assert not legacy.global_hooks_in_place(loc, 'claude-code')
    path = install_global_hooks(loc, 'claude-code')
    assert legacy.global_hooks_in_place(loc, 'claude-code')
    doc = read_json(path); doc['hooks'].pop('Stop'); write_json(path, doc)
    assert not legacy.global_hooks_in_place(loc, 'claude-code'), 'removed by hand: keep the old ones'
    state = read_json(loc.state_file); state['hooks']['claude-code']['pending'] = True; write_json(loc.state_file, state)
    assert not legacy.global_hooks_in_place(loc, 'claude-code')


def test_project_update_replaces_claude_code_hooks_but_leaves_codex_for_allow(loc):
    codex_root, codex_path = old_project(loc, 'Codex Project')
    claude_root, claude_path = old_project(loc, 'Claude Project', host='claude-code')
    install_global_hooks(loc, 'codex'); install_global_hooks(loc, 'claude-code')
    runner = lambda args, **kw: SimpleNamespace(returncode=0, stdout='{"ok":true,"state":"already_current"}')
    service = ProjectSetup(loc, idle_probe=lambda *a: [], runner=runner)
    rows = [inspect_project(codex_root), inspect_project(claude_root)]
    results = service.apply(rows, ['codex', 'claude-code'])
    codex, claude = results
    assert 'old_hooks_replaced' not in codex, 'Codex keeps its old hooks until it trusts the new ones'
    assert len(legacy.old_project_hooks(codex_root, 'codex')) == 1
    assert [(r['host'], r['state'], r['handlers_removed']) for r in claude['old_hooks_replaced']] == [('claude-code', 'replaced', 6)]
    assert read_json(claude_path)['hooks'] == {}
    status = finish_steps.projects_status(results, '6.6.7')
    assert 'Replaced older Project Memory hooks in Claude Project' in status['detail']


def test_without_setups_global_hooks_nothing_is_removed(loc):
    root, path = old_project(loc, host='claude-code'); before = path.read_bytes()
    runner = lambda args, **kw: SimpleNamespace(returncode=0, stdout='{"ok":true,"state":"already_current"}')
    results = ProjectSetup(loc, idle_probe=lambda *a: [], runner=runner).apply([inspect_project(root)], ['claude-code'])
    assert 'old_hooks_replaced' not in results[0] and path.read_bytes() == before


# Codex: Allow Project Memory replaces them

def trusted_review(loc, roots):
    hook = {'key': 'k1', 'eventName': 'userPromptSubmit', 'command': 'x', 'sourcePath': str(loc.home / '.codex/hooks.json'),
            'currentHash': 'h1', 'enabled': True, 'trustStatus': 'trusted'}
    reviews = [{'project': r, 'status': 'old_hooks_found' if legacy.old_project_hooks(Path(r), 'codex') else
                'no_additional_review_reported', 'review_count': 0,
                'old_hook_count': sum(i['handlers'] for i in legacy.old_project_hooks(Path(r), 'codex'))} for r in roots]
    return {'status': 'trusted', 'hooks': [hook], 'cli': {'path': 'codex', 'sha256': 'x', 'source': 'desktop', 'version': '1'},
            'owned': {'source': hook['sourcePath']}, 'config_version': 'v1', 'review_id': 'r1', 'checked_at': 1.0,
            'project_reviews': reviews, 'old_project_hooks': sum(r['old_hook_count'] for r in reviews)}


def test_allow_replaces_old_codex_hooks_once_codex_trusts_the_new_ones(loc):
    first, first_path = old_project(loc, 'Studio One')
    second, _ = old_project(loc, 'Studio Two', form='python3-B',
                            extra={'Stop': [{'hooks': [{'type': 'command', 'command': 'say done'}]}]})
    roots = [str(first), str(second)]
    service = HookReview(loc, project_roots=roots)
    reviewed = trusted_review(loc, roots)
    assert reviewed['old_project_hooks'] == 12
    service._snapshot = lambda cli: trusted_review(loc, roots)      # Codex reports the same trusted definitions
    result = service.allow(reviewed)
    assert [(Path(r['project']).name, r['state'], r['handlers_removed']) for r in result['old_hooks_replaced']] == [
        ('Studio One', 'replaced', 6), ('Studio Two', 'replaced', 6)]
    assert result['old_project_hooks'] == 0
    assert {p['status'] for p in result['project_reviews']} == {'no_additional_review_reported'}
    assert read_json(first_path) == {'hooks': {}}
    assert read_json(second / '.codex/hooks.json')['hooks'] == {'Stop': [{'hooks': [{'type': 'command', 'command': 'say done'}]}]}
    saved = read_json(loc.state_file)['integrations']['codex']
    assert saved['hook_trust']['status'] == 'trusted' and len(saved['old_hooks_replaced']['items']) == 2
    again = service.allow(trusted_review(loc, roots))
    assert again['old_hooks_replaced'] == []


def test_inspection_reports_old_hooks_and_keeps_unknown_ones_for_the_person(loc):
    root, _ = old_project(loc)
    service = HookReview(loc, project_roots=[str(root)])
    unknown = {'enabled': True, 'isManaged': False, 'trustStatus': 'untrusted', 'command': 'echo project_memory custom',
               'sourcePath': str(root / '.codex/hooks.json')}
    entries = [{'cwd': str(root), 'hooks': [unknown, dict(unknown, command=old_command(root, 'env-python3'))]}]
    reviews = service._project_reviews(entries, {'source': str(loc.home / '.codex/hooks.json')})
    assert reviews == [{'project': str(root), 'status': 'old_hooks_found', 'review_count': 1, 'old_hook_count': 6}]
    legacy.migrate_project_memory_hooks(loc, root, 'codex')
    reviews = service._project_reviews(entries, {'source': str(loc.home / '.codex/hooks.json')})
    assert reviews[0]['status'] == 'review_required' and reviews[0]['old_hook_count'] == 0


def test_allow_also_covers_codex_projects_set_up_before(loc):
    selected = loc.home / 'selected'; selected.mkdir()
    earlier = loc.home / 'earlier'; earlier.mkdir(); claude_only = loc.home / 'claude-only'; claude_only.mkdir()
    write_json(loc.state_file, {'format': 2, 'projects': {str(earlier): {'hosts': ['codex', 'cowork']},
                                                          str(claude_only): {'hosts': ['claude-code']},
                                                          str(loc.home / 'gone'): {'hosts': ['codex']},
                                                          str(selected): {'hosts': ['codex']}}})
    assert review_roots(loc, [str(selected)]) == [str(selected), str(earlier)]


# Words

def test_the_global_skill_no_longer_says_old_hooks_are_kept(loc):
    text = skill_text(loc, 'codex')
    assert 'defers to them' not in text and 'hook definitions are kept' not in text
    assert 'Setup backs them\nup and replaces them' in text and 'Never edit hook files yourself' in text
    assert '6.3 setup integration' not in text


def test_the_dispatcher_says_plainly_that_hooks_are_not_running(loc):
    source = (Path(__file__).resolve().parents[1] / 'hook.py').read_text(encoding='utf-8')
    assert 'Project Memory hooks are not running here' in source
    assert 'using this project’s existing memory hook configuration' not in source


def test_the_finish_page_offers_replace_old_hooks_even_when_codex_already_allows(loc):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    calls = []

    class Service:
        def __init__(self, *args, project_roots=(), **kwargs):
            calls.append(('roots', list(project_roots)))
        def inspect(self):
            old = 0 if any(c[0] == 'allow' for c in calls) else 6
            return {'status': 'trusted', 'hooks': [], 'old_project_hooks': old,
                    'project_reviews': [{'project': str(loc.home / 'Example Studio'), 'old_hook_count': old,
                                         'status': 'old_hooks_found' if old else 'no_additional_review_reported'}]}
        def allow(self, review):
            calls.append(('allow', review['old_project_hooks']))
            return {'status': 'trusted', 'hooks': [], 'old_project_hooks': 0,
                    'project_reviews': [{'project': str(loc.home / 'Example Studio'), 'old_hook_count': 0,
                                         'status': 'no_additional_review_reported'}],
                    'old_hooks_replaced': [{'project': str(loc.home / 'Example Studio'), 'state': 'replaced'}]}
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], hook_service_factory=Service)
    window.project_job.wait(3000); app.processEvents(); window.show(); window.pages.setCurrentIndex(3)
    window.check_inline_hooks(); window.hook_job.wait(3000); app.processEvents()
    assert window.hook_button.text() == 'Replace old hooks' and window.hook_button.isEnabled()
    assert window.step_hooks.state == 'todo' and 'Example Studio' in window.step_hooks.detail.text()
    QTest.mouseClick(window.hook_button, Qt.LeftButton); window.hook_job.wait(3000); app.processEvents()
    assert ('allow', 6) in calls
    assert window.hook_button.text() == 'Allowed' and not window.hook_button.isEnabled()
    assert window.step_hooks.state == 'done' and 'Replaced older Project Memory hooks in Example Studio' in window.step_hooks.detail.text()
    window.close(); app.processEvents()


# F41: older Project Memory instructions (skill folder, notes in AGENTS.md)

from pmsetup import old_instructions

BLOCK = ('# BEGIN PROJECT MEMORY 6.6.7\n# Project Memory 6.6.7\n\nRead `project_memory/references/API-6.6.7.md`.\n'
         'Older notes naming 6.2.1, task_bind or `.codex/hooks.json` are out of date.\n# END PROJECT MEMORY 6.6.7')

# Invented text in the four shapes found on 19 October 2026 (no real project content).
OLD_NOTES = {
    'section': ('## Imported project instructions\n\n## Project Memory in this workspace\n\n'
                'Project Memory 6.2.1 was installed on 2026-10-06. Use `.agents/skills/project-memory/SKILL.md` '
                'and `project_memory/references/API-6.2.1.md`.\n\n'),
    'bullets': ('# Studio instructions\n\n## Reminder\n\n- Keep the invoice reminder until confirmed.\n\n## Project Memory\n\n'
                '- This workspace uses Project Memory **6.2.1**, durable schema **8**.\n'
                '- Discover first and persist the `task_bind` routing.\n'
                '- An explicit read-only request prohibits memory writes.\n'
                '- Six project-local command hooks remain configured in `.codex/hooks.json`.\n\n'
                '## Calendar scope\n\n- Only the studio calendar.\n\n'),
    'mixed': ('# Project Memory\n\nThis portfolio uses the project-local Project Memory 6.2.1 installation.\n\n'
              'Keep child implementation details in each child project memory.\n\n'
              'Native hooks keep the commands in `.codex/hooks.json`, pointing to the 6.2.1 adapters.\n\n'
              'The 6.2.1 backups are in `project_memory/upgrade-audits/6.2.1-20261006/`.\n\n'),
    'unrelated': ('# Build notes\n\n## Tools\n\nWe pin the parser at 6.2.1 and keep hooks in `.codex/hooks.json`.\n\n'),
}


def notes_project(loc, shape, name='Notes Project', after=''):
    root = loc.home / name; (root / 'project_memory').mkdir(parents=True)
    (root / 'AGENTS.md').write_text(OLD_NOTES[shape] + BLOCK + '\n' + after, encoding='utf-8')
    return root


def test_old_notes_are_found_only_where_project_memory_is_named(loc):
    expected = {'section': [(3, 6)], 'bullets': [(7, 13)], 'mixed': [(3, 4), (7, 10)], 'unrelated': []}
    for shape, spans in expected.items():
        root = notes_project(loc, shape, name='p-' + shape)
        found = old_instructions.old_instruction_notes(root)
        assert [(n['first_line'], n['last_line']) for f in found for n in f['notes']] == spans, shape


def test_removing_old_notes_keeps_own_rules_and_the_managed_block(loc):
    root = notes_project(loc, 'bullets', after='\n## Project Memory notes added later\n\nUse API-6.2.1 calls.\n')
    raw = (root / 'AGENTS.md').read_bytes()
    shown = old_instructions.old_instruction_notes(root)
    changed = old_instructions.remove_old_notes(loc, root, '6.6.7', expected=shown)
    assert [c['state'] for c in changed] == ['removed']
    text = (root / 'AGENTS.md').read_text(encoding='utf-8')
    assert text == ('# Studio instructions\n\n## Reminder\n\n- Keep the invoice reminder until confirmed.\n\n'
                    '## Calendar scope\n\n- Only the studio calendar.\n\n' + BLOCK + '\n')
    assert Path(changed[0]['backup']).read_bytes() == raw
    audit = Path(changed[0]['backup']).parent
    assert audit.parent == root / 'project_memory/upgrade-audits' and 'Undo' in (audit / 'CHANGES.txt').read_text()
    assert old_instructions.old_instruction_notes(root) == []
    assert old_instructions.remove_old_notes(loc, root, '6.6.7', expected=[]) == []


def test_a_heading_with_own_rules_left_stays(loc):
    root = notes_project(loc, 'mixed')
    old_instructions.remove_old_notes(loc, root, '6.6.7', expected=old_instructions.old_instruction_notes(root))
    assert (root / 'AGENTS.md').read_text(encoding='utf-8') == (
        '# Project Memory\n\nKeep child implementation details in each child project memory.\n\n' + BLOCK + '\n')


def test_nothing_is_removed_if_the_file_changed_after_review(loc):
    root = notes_project(loc, 'section')
    shown = old_instructions.old_instruction_notes(root)
    path = root / 'AGENTS.md'; path.write_text(path.read_text().replace('2026-10-06', '2026-10-07'))
    before = path.read_bytes()
    assert old_instructions.remove_old_notes(loc, root, '6.6.7', expected=shown) == [
        {'file': 'AGENTS.md', 'state': 'changed_since_review', 'lines_removed': 0}]
    assert path.read_bytes() == before


def test_a_malformed_managed_block_is_never_touched(loc):
    root = notes_project(loc, 'section')
    path = root / 'AGENTS.md'; path.write_text(path.read_text() + '# END PROJECT MEMORY 6.6.7\n')
    assert old_instructions.old_instruction_notes(root) == [{'file': 'AGENTS.md', 'state': 'unreadable', 'notes': []}]
    before = path.read_bytes()
    assert old_instructions.remove_old_notes(loc, root, '6.6.7') == [] and path.read_bytes() == before


def old_skill(root, relative='.agents/skills/project-memory', name='project-memory'):
    folder = root / relative; (folder / 'references').mkdir(parents=True)
    (folder / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: Project Memory 6.2.1\n---\n# Old\n')
    (folder / 'references/API-6.2.1.md').write_text('old manual')
    return folder


def test_an_old_project_skill_folder_moves_into_the_audit_folder(loc):
    root = notes_project(loc, 'section'); folder = old_skill(root)
    other = old_skill(root, '.agents/skills/invoices', name='invoices')
    assert old_instructions.old_skill_folders(loc, root) == [folder]
    moved = old_instructions.move_old_skill_folders(loc, root, '6.6.7')
    assert len(moved) == 1 and not folder.exists() and other.is_dir()
    target = Path(moved[0]['to'])
    assert (target / 'references/API-6.2.1.md').read_text() == 'old manual'
    assert target.parent.parent == root / 'project_memory/upgrade-audits'
    assert 'Undo' in (target.parent / 'CHANGES.txt').read_text()
    assert old_instructions.move_old_skill_folders(loc, root, '6.6.7') == []


def test_the_global_skill_is_never_moved(loc):
    old_skill(loc.home)
    assert old_instructions.old_skill_folders(loc, loc.home) == []


def test_project_update_moves_the_old_skill_and_lists_notes_to_review(loc):
    root = notes_project(loc, 'bullets', name='Studio'); old_skill(root)
    runner = lambda args, **kw: SimpleNamespace(returncode=0, stdout='{"ok":true,"state":"already_current"}')
    results = ProjectSetup(loc, idle_probe=lambda *a: [], runner=runner).apply([inspect_project(root)], ['codex'])
    assert [m['state'] for m in results[0]['old_skills_moved']] == ['moved']
    assert 'Moved an older Project Memory skill folder out of Studio' in finish_steps.projects_status(results, '6.6.7')['detail']
    status = finish_steps.old_notes_status(results)
    assert status['state'] == 'todo' and 'Studio (AGENTS.md lines 7-13)' in status['detail']
    assert finish_steps.old_notes_status(results, kept=True)['state'] == 'info'
    old_instructions.remove_old_notes(loc, root, '6.6.7', expected=status['found'][0]['files'])
    assert finish_steps.old_notes_status(results) is None
    assert finish_steps.old_notes_status(results, removed=[{'name': 'Studio'}])['state'] == 'done'


def test_the_review_step_removes_only_after_the_person_confirms(loc, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    root = notes_project(loc, 'section', name='ready')
    window = SetupWindow(loc, hosts=[Host('codex', 'codex', True)], auto_hook_check=False)
    window.project_job.wait(3000); app.processEvents()
    window.selected_projects = [inspect_project(root)]; window.selected = ['codex']
    state = {'format': 2, 'project_results': [{'name': 'ready', 'project': str(root), 'state': 'installed', 'changed': True}]}
    write_json(loc.state_file, state); window.installed(state); window.show(); app.processEvents()
    assert window.step_notes.isVisible() and window.step_notes.state == 'todo'
    before = (root / 'AGENTS.md').read_bytes()
    monkeypatch.setattr(QMessageBox, 'exec', lambda self: 0)
    monkeypatch.setattr(QMessageBox, 'clickedButton', lambda self: None)       # Not now
    window.review_old_notes(); assert (root / 'AGENTS.md').read_bytes() == before
    monkeypatch.setattr(QMessageBox, 'clickedButton',
                        lambda self: next(b for b in self.buttons() if b.text() == 'Remove these lines'))
    window.review_old_notes(); app.processEvents()
    assert old_instructions.old_instruction_notes(root) == []
    assert window.step_notes.state == 'done' and 'Removed them from ready' in window.step_notes.detail.text()
    window.close(); app.processEvents()


# F44 (Windows VM, 19 Oct 2026): the status-line review asked for "the matching shell" of a
# command that was Setup's own earlier wrapper (an encoded PowerShell command).

@pytest.mark.parametrize('system', ['Darwin', 'Windows'])
@pytest.mark.parametrize('inner', [True, False])
def test_an_earlier_setups_status_line_is_unwrapped_not_chained(loc, system, inner):
    import hashlib
    from pmsetup import statusline_setup
    from pmsetup.ownership import Ownership
    loc.system = system
    shell = (['C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive', '-Command']
             if system == 'Windows' else ['/bin/zsh', '-c'])
    original = '& "C:/tools/line.ps1"' if system == 'Windows' else "cat | sed 's/a/b/'"
    argv = shell + [original] if inner else []
    content = (json.dumps(argv, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
    sha = hashlib.sha256(content).hexdigest()
    descriptor = loc.data / 'status-lines' / ('previous-' + sha + '.json')
    descriptor.parent.mkdir(parents=True); descriptor.write_bytes(content)
    older = loc.data / 'releases/6.6.5'
    wrapper = hook_command([older / 'python', '-B', older / 'app/statusline.py', '--previous-argv-file', descriptor,
                            '--previous-argv-sha256', sha], system)
    settings = loc.home / '.claude/settings.json'
    write_json(settings, {'statusLine': {'type': 'command', 'command': wrapper}, 'custom': {'kept': True}})
    proposed = statusline_setup.plan(loc, Ownership(loc.data, {}))        # no shell asked for
    assert json.loads(proposed['content']) == argv
    assert proposed['journal']['previous_command'] == (original if inner else None)
    if inner:
        assert proposed['original'] == {'present': True, 'value': original} and proposed['keys'] == ['statusLine', 'command']
    else:
        assert proposed['original'] == {'present': False, 'value': None} and proposed['keys'] == ['statusLine']


def test_someone_elses_status_line_still_needs_its_shell(loc):
    from pmsetup import statusline_setup
    from pmsetup.ownership import Ownership
    from pmsetup.system import SetupError
    write_json(loc.home / '.claude/settings.json', {'statusLine': {'type': 'command',
               'command': 'python3 /opt/tools/app/statusline.py --previous-argv-file /tmp/x.json --previous-argv-sha256 abc'}})
    with pytest.raises(SetupError) as caught:
        statusline_setup.plan(loc, Ownership(loc.data, {}))
    assert caught.value.code == 'STATUSLINE_SHELL_REQUIRED'


# F38 (8 GB Mac, 19 Oct 2026): a first Cowork search failed on fields nobody named.

def cowork_dispatcher(loc, root):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cowork-server'))
    from project_memory_cowork_dispatch import Dispatcher
    dispatcher = Dispatcher(loc.state_file); seen = []
    async def discover(project_root, operation, request):
        # A fresh discover of this root, as the engine answers it (the real route needs a Mac or Windows host).
        seen.append((project_root, operation))
        return {'ok': True, 'project_id': 'P-1', 'store_epoch': 'E-1',
                'data': {'registered_worktrees': [{'worktree_id': 'WT-other', 'canonical_root': str(root / 'nested'), 'observation_sha256': 'b' * 64},
                                                  {'worktree_id': 'WT-main', 'canonical_root': str(root), 'observation_sha256': 'a' * 64}]}}
    dispatcher.call = discover
    return dispatcher, seen


def test_a_cowork_search_needs_only_the_query_and_this_chat(loc):
    import asyncio
    root = loc.home / 'Cowork Project'; root.mkdir()
    dispatcher, seen = cowork_dispatcher(loc, root)
    request, refusal = asyncio.run(dispatcher.complete_search(str(root), {'query': 'invoice rates', 'host_session_key': 'cowork:chat-1'}))
    assert refusal is None and seen == [(str(root), 'discover')]
    assert request == {'project_id': 'P-1', 'store_epoch': 'E-1', 'worktree_id': 'WT-main', 'expected_worktree_sha256': 'a' * 64,
                       'agent_id': 'root', 'host_session_key': 'cowork:chat-1', 'query': 'invoice rates'}
    given, _ = asyncio.run(dispatcher.complete_search(str(root), {'query': 'x', 'host_session_key': 'cowork:chat-1',
        'project_id': 'P-1', 'store_epoch': 'E-1', 'worktree_id': 'WT-main', 'expected_worktree_sha256': 'c' * 64, 'agent_id': 'sub'}))
    assert given['expected_worktree_sha256'] == 'c' * 64 and given['agent_id'] == 'sub' and len(seen) == 1, 'given values are kept'


def test_a_cowork_search_for_an_unknown_folder_names_what_to_pass(loc):
    import asyncio
    root = loc.home / 'Cowork Project'; root.mkdir()
    dispatcher, _ = cowork_dispatcher(loc, root)
    _, refusal = asyncio.run(dispatcher.complete_search(str(loc.home / 'elsewhere'), {'query': 'x', 'host_session_key': 'cowork:c'}))
    assert refusal['ok'] is False and 'memory_discover' in refusal['error']['message'] and 'observation_sha256' in refusal['error']['message']


def test_a_cowork_search_without_this_chat_says_which_field_is_missing(loc):
    import asyncio
    root = loc.home / 'Cowork Project'; root.mkdir()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cowork-server'))
    from project_memory_cowork_dispatch import Dispatcher
    out = asyncio.run(Dispatcher(loc.state_file).call(str(root), 'search_memory', {'query': 'invoice rates'}))
    assert out['ok'] is False and 'host_session_key' in out['error']['message'] and 'cowork:' in out['error']['message']
