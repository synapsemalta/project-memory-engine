# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""What's left after Install / update, worked out from Setup's own state.

Plain data for the finish page and the project list; no Qt, no host access and
no memory store is opened here.
"""
from __future__ import annotations
import hashlib
import os
from pathlib import Path

from .cowork_grant import cowork_projects
from . import VERSION, claude_grant
from .project_links import project_name, registry_key
from .system import SetupError, read_json, setup_lock, write_json

PLUGIN_ZIP = 'plugins/project-memory-cowork.zip'
SHORT = {'codex': 'Codex', 'claude-code': 'Claude Code', 'cowork': 'Cowork'}
SAVING_MEANS = ('Cowork saves checkpoints, progress and task records there without asking. '
                'Decisions and rules still need your OK.')
CLAUDE_SAVING_MEANS = ('Claude Code saves progress, task records and proposals there without asking. '
                       'Decisions and rules still need your OK.')


def registry(state):
    """Setup's activation entries, keyed by normalized project path."""
    projects = state.get('projects') if isinstance(state, dict) else None
    if not isinstance(projects, dict):
        return {}
    return {os.path.normcase(key): value for key, value in projects.items() if isinstance(value, dict)}


# 6.7.4: after an update, each project Setup set up for Codex or Claude Code should run its
# hooks once with the new version. The engine knows this message: it answers it and does not record
# it as a request (hook outcome "prompt_check").
NEW_VERSION_TITLE = "These projects haven't used the new version yet"
NEW_VERSION_DONE_TITLE = 'These projects use the new version'
CHECK_PROMPT = ('[Project Memory check] Please confirm Project Memory is working in this project. '
                'This is a check from Project Memory Setup, not a new task.')
CHECK_HINT = ('Open a new chat in each project and paste the check prompt. In Codex, the first chat may ask you to '
              'allow Project Memory first.')
HOOK_APPS = ('codex', 'claude-code')


def new_version_lines(data, state, results, *, since, now=None):
    """One line per project set up in this run and per app of it with hooks (Codex, Claude Code):
    whether its hooks have run with the new version since this run set it up ('seen'), not at all
    yet ('none'), or only from the older hook program ('older'). From the hook records Diagnostics
    reads. `since` stands in for a result without its own time (results from before 6.7.4)."""
    from .hook_outcomes import new_version_run, project_key
    summary = state.get('changes_summary') if isinstance(state, dict) else None
    updated = set((summary or {}).get('integrations_updated') or []) if isinstance(summary, dict) else set()
    lines = []
    for result in results or []:
        if not isinstance(result, dict) or result.get('state') != 'installed' or not result.get('project'):
            continue
        hosts = [host for host in HOOK_APPS if host in (result.get('hosts') or {})]
        key = registry_key(state, result['project']) or result['project']
        started = result.get('checked_at') if type(result.get('checked_at')) in (int, float) else since
        for host in hosts:
            # Nothing of this project or app changed in this run (Setup run again): it was already on
            # this version, so a run from before this one counts too.
            changed = result.get('changed', True) is not False or host in updated
            seen, at = new_version_run(data, host, project_key(key), started if changed else 0, now=now)
            lines.append({'project': result['project'], 'name': result.get('name') or project_name(state, key),
                          'host': host, 'app': SHORT[host], 'state': seen, 'at': at})
    return lines


def new_version_status(lines):
    """The step for those lines, or None when there are none (no Codex or Claude Code project)."""
    if not lines:
        return None
    text = []
    for line in lines:
        where = f'{line["name"]} in {line["app"]}'
        if line['state'] == 'seen':
            text.append(f'✓  {where}')
        elif line['state'] == 'older':
            # The older hook program runs in a chat that was open before the update.
            text.append(f'○  {where}: its last run used the older version')
        else:
            text.append(f'○  {where}: not used yet')
    if all(line['state'] == 'seen' for line in lines):
        return {'state': 'done', 'title': NEW_VERSION_DONE_TITLE, 'detail': '\n'.join(text)}
    return {'state': 'todo', 'title': NEW_VERSION_TITLE, 'detail': '\n'.join(text)}


def apps_text(entry):
    hosts = (entry or {}).get('hosts') or []
    named = [SHORT[key] for key in ('codex', 'claude-code', 'cowork') if key in hosts]
    return ', '.join(named) if named else '—'


def saving_active(entry):
    grant = (entry or {}).get('cowork_grant')
    return isinstance(grant, dict) and grant.get('state') == 'active'


def saving_text(entry, *, cowork_selected, default_on, project_selected):
    """The Cowork saving column: what is true now, or what this run will do."""
    entry = entry or {}
    if saving_active(entry):
        return 'On'
    in_cowork = 'cowork' in (entry.get('hosts') or [])
    joining = project_selected and cowork_selected
    if entry.get('cowork_grant_history'):
        # Switched off by the person before: Setup never turns it back on.
        return 'Off' if in_cowork or joining else '—'
    if joining and default_on:
        return 'On after setup'
    return 'Off' if in_cowork else '—'


def claude_saving_text(entry, *, claude_selected, default_on, project_selected):
    """The Claude Code saving column (6.6.2): what is true now, or what this run will do."""
    entry = entry or {}
    if claude_grant.active(entry):
        return 'On'
    in_claude = claude_grant.HOST in (entry.get('hosts') or [])
    joining = project_selected and claude_selected
    if entry.get(claude_grant.HISTORY):
        # Switched off by the person before: Setup never turns it back on.
        return 'Off' if in_claude or joining else '—'
    if joining and default_on:
        return 'On after setup'
    return 'Off' if in_claude else '—'


def claude_saving_status(state):
    """The Claude Code saving step on What's left (information, never a to-do)."""
    rows = claude_grant.claude_projects(state)
    if not rows:
        return {'state': 'info', 'title': 'Claude Code saving',
                'detail': 'No project is set up for Claude Code yet, so there is nothing to switch on.'}
    on = [row for row in rows if row['allowed']]
    off = [row for row in rows if not row['allowed']]
    if not off:
        lead = (f'On for all {len(rows)} Claude Code projects. ' if len(rows) > 1
                else 'On for your Claude Code project. ')
        return {'state': 'info', 'title': 'Claude Code saving is on', 'detail': lead + CLAUDE_SAVING_MEANS}
    names = ', '.join(row['name'] for row in off[:3]) + ('…' if len(off) > 3 else '')
    if not on:
        return {'state': 'info', 'title': 'Claude Code saving is off',
                'detail': f'Off for {names}: Claude Code can search memory and keep checkpoints there, but '
                          'cannot save records (progress, tasks, proposals). Change… turns it on per project.'}
    return {'state': 'info', 'title': 'Claude Code saving is on for some projects',
            'detail': f'On for {len(on)} of {len(rows)} Claude Code projects. Off for {names}: Claude Code '
                      'can search memory and keep checkpoints there, but cannot save records.'}


# 6.6.8 (F56): Claude keeps an uploaded plugin with the account, not the computer: one
# computer's upload replaced the other's. Said wherever Setup offers or makes a new plugin file.
PLUGIN_ACCOUNT_NOTE = ('Uploading it replaces the Project Memory plugin on every computer that uses the same '
                       'Claude account.')


def statusline_review_pending(state):
    """6.6.8: one answer for What's left and Diagnostics: the Claude Code status-line change still
    waits for review (it is applied once its status is awaiting_host_verification)."""
    integration = ((state or {}).get('integrations') or {}).get('claude-code') or {}
    return (integration.get('status_line') or {}).get('status') != 'awaiting_host_verification'


NO_PROMPT_NEEDED = 'no activation prompt is needed'
CHAT_COPY_ASKED = 'continuity.chat_copy_asked'


def chat_copy_answered(loc):
    """8.0.0: the project folders (real paths, case folded as the system compares them) whose person has answered
    the control panel's question "keep a copy of what you and the AI say?". Read from Setup's own settings file,
    where the control panel saves the answer; no project and no memory is opened. Empty when nothing can be read."""
    try:
        data = read_json(Path(loc.state_file).with_name('settings.json'), {})
    except Exception:   # an unreadable settings file answers for no project: the row then says a choice is waiting
        return set()
    projects = data.get('projects') if isinstance(data, dict) else None
    return {os.path.normcase(os.path.realpath(key)) for key, entry in (projects if isinstance(projects, dict) else {}).items()
            if isinstance(key, str) and isinstance(entry, dict) and isinstance(entry.get('values'), dict)
            and entry['values'].get(CHAT_COPY_ASKED) is True}


def chat_copy_status(loc, folders):
    """8.0.0: the row on What's left that points at that question. `folders`: the projects whose memory is here and
    on this version (the ones the control panel asks about). None when there is no such project: no row."""
    folders = [str(folder) for folder in folders]
    if not folders:
        return None
    answered = chat_copy_answered(loc)
    waiting = [folder for folder in folders if os.path.normcase(os.path.realpath(folder)) not in answered]
    if not waiting:
        return {'state': 'done', 'title': 'Copy of your chats', 'waiting': 0, 'button': 'Open the control panel',
                'detail': 'You have answered for every project here. To change your answer, or to forget what was '
                          "kept, open a project's page in the control panel."}
    count = len(waiting)
    return {'state': 'info', 'title': 'Keep a copy of your chats?', 'waiting': count, 'button': 'Answer in the control panel',
            'detail': 'New in 8.0: a project can keep its own copy of what you and the AI say, word for word, so a '
                      'later chat can look up exactly what was said. Nothing is kept until you say yes. '
                      f'{count} project{"s" if count != 1 else ""} wait{"" if count != 1 else "s"} for your answer '
                      'in the control panel.'}


def activation_status(state):
    """6.6.8: Diagnostics' "Project activation" line, from the projects Setup set up (the record
    What's left also reads): those need no activation prompt, only a new chat."""
    projects = state.get('projects') if isinstance(state, dict) else None
    names = sorted({project_name(state, key) for key, entry in (projects if isinstance(projects, dict) else {}).items()
                    if isinstance(entry, dict) and entry.get('hosts')}, key=str.casefold)
    if not names:
        return {'status': 'per_project_check_required',
                'detail': 'No project is set up by Setup yet. Select projects in Install / update, or paste a '
                          'project\'s activation prompt into a new chat in your app (What\'s left has a Copy prompt '
                          'button for each app).'}
    shown = ', '.join(names[:3]) + ('…' if len(names) > 3 else '')
    return {'status': 'set_up_by_setup',
            'detail': f'Setup set up {len(names)} project{"s" if len(names) != 1 else ""} ({shown}): start a new chat '
                      f'in each; {NO_PROMPT_NEEDED}. Only a project Setup did not set up needs its activation prompt.'}


def plugin_digest(loc):
    path = loc.data / PLUGIN_ZIP
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    except OSError:
        return None


OLD_PLUGIN_NOTE = ('Then, in the same list, remove the earlier plugin named "project-memory" (Setup 6.6.5 or '
                   'earlier): while it is installed, Claude Code\'s automatic saving can stay off.')


def old_cowork_plugin(loc):
    """6.6.6 (W20): an earlier Setup's Cowork plugin, uploaded as "project-memory", is still installed."""
    from .legacy import setup_cowork_plugin
    try:
        return setup_cowork_plugin(loc.home / '.claude/plugins', 'project-memory@local-desktop-app-uploads')
    except (OSError, ValueError):
        return False


MAYBE_OLD_PLUGIN_NOTE = ('If that list also shows an earlier plugin named "project-memory" (from Setup 6.6.5 or '
                         'earlier), remove it too: while it is installed, Claude Code\'s automatic saving can stay off.')


PLUGIN_NAME = 'project-memory-cowork'   # as pmsetup.cowork_plugin names it


def _version_key(value):
    try:
        return tuple(int(part) for part in str(value).split('+', 1)[0].split('.'))
    except ValueError:
        return ()


def claude_plugin_versions(loc, *, limit=200):
    """7.6.0: versions of the Cowork plugin that Claude itself keeps (its synced copies), read-only.
    Setup once said "You imported this version" (the person's word) while Claude's copy was 7.4.0."""
    import json
    if loc.system == 'Darwin':
        bases = [loc.home / 'Library/Application Support/Claude/local-agent-mode-sessions']
    else:
        bases = [loc.home / 'AppData/Roaming/Claude/local-agent-mode-sessions',
                 loc.home / 'AppData/Local/Claude/local-agent-mode-sessions']
    found = []
    for base in bases:
        try:
            for index, path in enumerate(base.glob('*/*/rpm/plugin_*/.claude-plugin/plugin.json')):
                if index >= limit:
                    break
                try:
                    if path.is_symlink() or path.stat().st_size > 64 * 1024:
                        continue
                    value = json.loads(path.read_text(encoding='utf-8'))
                except (OSError, ValueError, UnicodeError):
                    continue
                if isinstance(value, dict) and value.get('name') == PLUGIN_NAME and isinstance(value.get('version'), str):
                    found.append(value['version'].split('+', 1)[0])
        except OSError:
            continue
    return found


OLDER_PLUGIN_REFUSES = ('Until then, Cowork cannot use the memory of a project that was updated to this version: '
                        'the older plugin only serves the versions it knew.')


def older_plugin_refuses(loc):
    """8.0.0: Claude's own copy of the Cowork plugin is from before this release's first number. Its connector
    serves only the versions it knew, so a project updated to this version gets no memory in Cowork until the plugin
    is imported again. False when Claude keeps no copy Setup can read."""
    copies = [key for key in map(_version_key, claude_plugin_versions(loc)) if key]
    this = _version_key(VERSION)
    return bool(copies and this) and max(copies)[0] < this[0]


def plugin_status(loc, state, digest=None):
    """Whether Claude still needs the current plugin ZIP imported."""
    status = _plugin_step(loc, state, digest)
    if status.get('state') == 'todo' and older_plugin_refuses(loc):
        status = dict(status, detail=status['detail'] + ' ' + OLDER_PLUGIN_REFUSES)
    return status


def _plugin_step(loc, state, digest=None):
    status = _plugin_status(loc, state, digest)
    if status.get('state') == 'done':
        copies = [v for v in claude_plugin_versions(loc) if _version_key(v)]
        newest = max(copies, key=_version_key) if copies else None
        if newest is not None and _version_key(newest) < _version_key(VERSION):
            return {'state': 'todo', 'digest': status.get('digest'),
                    'title': 'Claude still uses an older Cowork plugin',
                    'detail': f'Claude\'s own copy of the plugin is {newest}, not {VERSION}. In Claude, open Cowork, then '
                              'Customize → Plugins, remove project-memory-cowork and upload project-memory-cowork.zip '
                              'again (Show plugin ZIP opens its folder). Then click Done.'}
    if (status.get('state') == 'todo' and status.get('digest') and state.get('cowork_plugin_imported')
            and loc.system != 'Windows' and not old_cowork_plugin(loc)):
        # 6.6.7 (F32): the Mac Claude app keeps Cowork plugins where Setup cannot look, so an
        # earlier "project-memory" upload is mentioned whenever an earlier import is on record.
        return dict(status, detail=status['detail'] + ' ' + MAYBE_OLD_PLUGIN_NOTE)
    if old_cowork_plugin(loc) and status.get('digest'):
        if status['state'] == 'done':
            return {'state': 'todo', 'digest': status['digest'], 'title': 'Remove the earlier Cowork plugin',
                    'detail': 'In Claude, open Cowork, then Customize → Plugins, and remove the plugin named '
                              '"project-memory" (keep "project-memory-cowork"). While it is installed, Claude '
                              'Code\'s automatic saving can stay off. Then click Done.'}
        status = dict(status, detail=status['detail'] + ' ' + OLD_PLUGIN_NOTE)
    return status


def _plugin_status(loc, state, digest=None):
    digest = digest or plugin_digest(loc)
    if digest is None:
        return {'state': 'attention', 'digest': None, 'title': 'Cowork plugin ZIP not found',
                'detail': 'Run Install / update again with Claude Cowork selected; it rebuilds the ZIP. '
                          'Your memories are not affected.'}
    imported = state.get('cowork_plugin_imported')
    updated = 'cowork' in ((state.get('changes_summary') or {}).get('integrations_updated') or [])
    if imported == digest:
        return {'state': 'done', 'digest': digest, 'title': 'Cowork plugin imported',
                'detail': 'You imported this version. Nothing more to do here.'}
    if not updated and imported is None:
        return {'state': 'done', 'digest': digest, 'title': 'Cowork plugin unchanged',
                'detail': 'The plugin did not change in this update, so there is nothing to re-import. If Cowork '
                          'does not list the Project Memory tools, import the ZIP again (Show plugin ZIP).'}
    steps = ('In Claude, open Cowork, then Customize → Plugins, and upload project-memory-cowork.zip '
             '(Show plugin ZIP opens its folder). Then click Done. ' + PLUGIN_ACCOUNT_NOTE)
    if imported is None:
        # 6.6.5 Windows build 3 (W12): nothing was imported before, so nothing "changed".
        return {'state': 'todo', 'digest': digest, 'title': 'Import the Cowork plugin', 'detail': steps}
    return {'state': 'todo', 'digest': digest, 'title': 'Re-import the Cowork plugin',
            'detail': 'The plugin changed. ' + steps}


def acknowledge_plugin(loc, digest):
    """Record that the person imported this exact ZIP (their word; Claude is not inspected)."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        state['cowork_plugin_imported'] = digest
        write_json(loc.state_file, state)


def saving_status(state):
    rows = cowork_projects(state)
    if not rows:
        return {'state': 'info', 'title': 'Cowork saving',
                'detail': 'No project is set up for Cowork yet, so there is nothing to switch on.'}
    on = [row for row in rows if row['allowed']]
    off = [row for row in rows if not row['allowed']]
    if not off:
        lead = f'On for all {len(rows)} Cowork projects. ' if len(rows) > 1 else 'On for your Cowork project. '
        return {'state': 'info', 'title': 'Cowork saving is on', 'detail': lead + SAVING_MEANS}
    names = ', '.join(row['name'] for row in off[:3]) + ('…' if len(off) > 3 else '')
    if not on:
        return {'state': 'info', 'title': 'Cowork saving is off',
                'detail': f'Off for {names}: Cowork can search memory there but cannot save to it. '
                          'Change… turns it on per project.'}
    return {'state': 'info', 'title': 'Cowork saving is on for some projects',
            'detail': f'On for {len(on)} of {len(rows)} Cowork projects. Off for {names}: Cowork can search '
                      'memory there but cannot save to it.'}


def projects_status(results, engine_version):
    """The first finish step: what happened to the selected projects."""
    if not results:
        return {'state': 'done', 'title': 'Apps connected',
                'detail': 'No project files were changed. Select projects and run Install / update when you '
                          'want memory in them.'}
    good = [r for r in results if r.get('state') == 'installed']
    bad = [r for r in results if r.get('state') != 'installed']
    changed = sum(1 for r in good if r.get('changed', True))
    if bad:
        names = ', '.join(r.get('name', '?') for r in bad[:3]) + ('…' if len(bad) > 3 else '')
        title = 'Projects: ' + ('1 needs' if len(bad) == 1 else f'{len(bad)} need') + ' attention'
        return {'state': 'attention', 'title': title,
                'detail': f'{len(good)} of {len(results)} updated and checked. Needs attention: {names}. '
                          'The details below say why and what to do; their memories are untouched.' + replaced_hooks_text(results)
                          + moved_skills_text(results)}
    same = len(good) - changed
    if changed and same:
        detail = (f'{changed} updated to {engine_version} (each backed up first) and {same} already up to date. '
                  'All passed their checks.')
    elif changed:
        detail = (f'{changed} project{"s" if changed != 1 else ""} updated to {engine_version} and checked. '
                  'Each was backed up before its update.')
    else:
        detail = f'All {same} already up to date and passed their checks.' if same != 1 else \
            'Already up to date and passed its checks.'
    return {'state': 'done', 'title': 'Projects updated' if changed else 'Projects checked',
            'detail': detail + search_ready_text(good) + replaced_hooks_text(results) + moved_skills_text(results)}


def search_ready_text(good):
    """7.3.0: one sentence on the card, since the per-project lines sit behind Show details."""
    searched = [r.get('checkpoint_search') for r in good if isinstance(r.get('checkpoint_search'), dict)]
    with_cps = [s for s in searched if s.get('checkpoints')]
    if not with_cps:
        return ''
    ready = sum(1 for s in with_cps if s.get('state') == 'ready')
    if ready == len(with_cps):
        return ' Search by words now reaches all their checkpoints.' if len(with_cps) != 1 else \
            ' Search by words now reaches all its checkpoints.'
    return (f' Search by words reaches every checkpoint in {ready} of them; the rest are added while the projects '
            'are in use.')


def linked_status(results, separated=()):
    """7.6.0: projects whose update stopped because some of their files are also stored
    under another name (hard links, for example files attached to a Claude chat). None when there are none."""
    waiting = [r for r in results or [] if r.get('state') != 'installed' and r.get('code') == 'LINKED_FILES']
    if not waiting:
        return None
    names = ', '.join(dict.fromkeys(r.get('name', '?') for r in waiting))
    title = 'Files shared with another place'
    if all(r.get('project') in set(separated) for r in waiting):
        return {'state': 'todo', 'title': title,
                'detail': f'Done: each file now has its own copy. Choose Run Setup again to finish updating {names}.'}
    return {'state': 'attention', 'title': title,
            'detail': (f'{names}: some files are also stored under another name on this computer (for example files '
                       'attached to a Claude chat), so Setup left the project as it was. Make separate copies gives '
                       'the project its own copy of each; the other copy stays as it is.')}


def old_notes_status(results, *, kept=False, removed=()):
    """6.6.7 (F41): older Project Memory notes left in AGENTS.md or CLAUDE.md of updated projects.

    Read live from the files, so the step ticks itself off once they are gone. None when
    there is nothing to show."""
    from .old_instructions import old_instruction_notes
    found = []
    for result in results or []:
        if result.get('state') != 'installed':
            continue
        try:
            notes = [n for n in old_instruction_notes(result['project']) if n['state'] == 'found']
        except (OSError, ValueError, SetupError):
            continue
        if notes:
            found.append({'project': result['project'], 'name': result.get('name', '?'), 'files': notes})
    if not found:
        if removed:
            names = ', '.join(dict.fromkeys(r['name'] for r in removed))
            return {'state': 'done', 'title': 'Older Project Memory notes removed', 'found': [],
                    'detail': f'Removed them from {names}. Copies are in each project\'s '
                              'project_memory/upgrade-audits folder.'}
        return None
    where = []
    for item in found[:3]:
        spans = ', '.join(f"{n['file']} lines {note['first_line']}-{note['last_line']}"
                          for n in item['files'] for note in n['notes'][:2])
        where.append(f"{item['name']} ({spans})")
    listed = '; '.join(where) + ('…' if len(found) > 3 else '')
    if kept:
        return {'state': 'info', 'title': 'Older Project Memory notes kept', 'found': found,
                'detail': f'Kept in {listed}. The current instructions tell the AI to ignore them.'}
    return {'state': 'todo', 'title': 'Remove older Project Memory notes', 'found': found,
            'detail': f'Older Project Memory notes are still in {listed}. They name an older version, its manual or '
                      'its hooks and contradict the current instructions. Review… shows the exact lines; Setup '
                      'removes only those (backed up first). Your own rules are kept.'}


def replaced_hooks_text(results):
    """6.6.7 (F40): name the projects whose older Project Memory hooks Setup replaced."""
    names = [r.get('name', '?') for r in results or []
             if any(item.get('state') == 'replaced' for item in r.get('old_hooks_replaced') or [])]
    if not names:
        return ''
    shown = ', '.join(names[:3]) + ('…' if len(names) > 3 else '')
    return (f' Replaced older Project Memory hooks in {shown} (backed up first; other hooks kept), '
            'so the new hooks run there.')


def moved_skills_text(results):
    """6.6.7 (F41): name the projects whose older Project Memory skill folder Setup moved aside."""
    names = [r.get('name', '?') for r in results or []
             if any(item.get('state') == 'moved' for item in r.get('old_skills_moved') or [])]
    if not names:
        return ''
    shown = ', '.join(names[:3]) + ('…' if len(names) > 3 else '')
    return (f' Moved an older Project Memory skill folder out of {shown} into its '
            'project_memory/upgrade-audits folder.')


CODEX_SANDBOX_NOTE = ("Codex's sandbox account can also change this project's folder; Project Memory allows "
                      "that, and keeps its own notebook folder private.")


def result_row(result, host_names):
    if result.get('state') == 'installed':
        outcome = 'Updated and checked' if result.get('changed', True) else 'Already up to date'
        note = 'Start a fresh chat to load it.' if result.get('changed', True) else 'No change needed.'
        if result.get('codex_sandbox_allowed'):
            # 6.7.0 Windows build 2 (W25): said, not done silently.
            note += ' ' + CODEX_SANDBOX_NOTE
        if result.get('unfinished_setup_set_aside'):
            note += (' An unfinished setup from an earlier Setup was moved aside to '
                     + result['unfinished_setup_set_aside'] + ' (nothing was deleted).')
        # 7.3: how far search by words reaches in its checkpoints right after the update.
        from .checkpoint_search import row_note
        searched = row_note(result.get('checkpoint_search'))
        if searched:
            note += ' ' + searched
    else:
        outcome = 'Needs attention'
        # 6.6.7 (F48): the next step sits in the note itself; it used to be only a tooltip.
        note = ' '.join(part for part in (result.get('message') or 'Review its details before retrying.',
                                          result.get('remedy')) if part)
    return outcome, note


def search_status(results, model_name):
    """6.6.7 (F47, F28): one plain step about search by meaning in the projects just set up."""
    entries = [(r.get('name') or 'project', r['search_vectors']) for r in results if r.get('search_vectors')]
    if not entries:
        return None
    ready = [name for name, v in entries if v['state'] == 'ready']
    lines = []
    if ready:
        lines.append(f'Every saved note can be found by meaning in {len(ready)} project'
                     f'{"s" if len(ready) != 1 else ""} ({model_name}).')
    for name, v in entries:
        if v['state'] == 'partly_ready':
            lines.append(f'{name}: {v.get("ready", 0):,} of {v.get("records", 0):,} notes ready; the rest are '
                         f'prepared in the background while the project is in use (found by keywords until then).')
        elif v['state'] == 'switch_pending':
            lines.append(f'{name}: {v.get("ready", 0):,} of {v.get("records", 0):,} notes ready for the new model; the '
                         f'rest are prepared in the background while the project is in use, and it keeps its '
                         f'current model until all are.')
        elif v['state'] == 'later':
            lines.append(f'{name}: notes are prepared in the background while the project is in use (time ran out here).')
        elif v['state'] == 'needs_attention':
            lines.append(f'{name}: notes could not be prepared ({v.get("message", "see diagnostics")}). '
                         f'Search still works by keywords.')
        if v.get('own_cutoff_kept') is not None:
            lines.append(f'{name}: your own cut-off ({v["own_cutoff_kept"]}) was kept.')
    done = all(v['state'] in ('ready', 'off') for _, v in entries)
    return {'state': 'done' if done else 'info', 'title': 'Search by meaning', 'detail': '\n'.join(lines)}
