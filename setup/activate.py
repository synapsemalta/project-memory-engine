# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Installed project activation front door, using the unmodified packaged engine."""
from __future__ import annotations
import argparse
import importlib.util
from inspect import signature as callable_signature
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

# 6.6.6 (F22): agents often start Python with -I, which leaves this script's own folder
# off sys.path; Setup's package sits beside it.
_APP_FOLDER = os.path.dirname(os.path.abspath(__file__))
if _APP_FOLDER not in sys.path:
    sys.path.insert(0, _APP_FOLDER)
from pmsetup.system import SetupError, Locations, plain, read_json, write_json, atomic_write, setup_lock, digest
from pmsetup import ENGINE_VERSION
from pmsetup.project_links import CLAUDE_START, CLAUDE_END, LEGACY_CLAUDE_START

# 6.6.7 (F48): every Setup module this helper loads, now or later (most only when a step needs
# them). The build, the frozen self-test and Install / update load them all in the private Python
# first (pmsetup.RUNTIME_PROBE), so a missing part stops there, not halfway through a project's
# update. tests/test_runtime_imports_667.py keeps this list complete.
RUNTIME_MODULES = ('pmsetup.claude_connection', 'pmsetup.downloads', 'pmsetup.families', 'pmsetup.legacy', 'pmsetup.legacy_schema',
                   'pmsetup.linked_files', 'pmsetup.memory_v65_storage', 'pmsetup.memory_v67_location', 'pmsetup.old_instructions',
                   'pmsetup.project_links',
                   'pmsetup.project_setup', 'pmsetup.projects', 'pmsetup.readiness', 'pmsetup.search_model',
                   'pmsetup.system')


LEGACY_CLAUDE_TEXT = (LEGACY_CLAUDE_START + "\nRead project_memory/BOOT.md and use the project-local API 2 helper with "
                      "MEMORY_DIRECT_IO=1. Keep handoff disabled and preserve both stores.\n" + CLAUDE_END)
CLAUDE_TEXT = (CLAUDE_START + "\nProject Memory: follow the rules in AGENTS.md, imported below, and read "
               "project_memory/BOOT.md. Use the project-local API 2 helper with MEMORY_DIRECT_IO=1. Keep handoff "
               "disabled and preserve both stores.\n@AGENTS.md\n" + CLAUDE_END)


def write_claude_instructions(project):
    """6.6.1: Claude Code reads CLAUDE.md, not AGENTS.md (LIVE-TEST-10), so the managed
    block imports AGENTS.md. An unchanged 6.3 pointer block is replaced in place; an
    edited one is kept and the new block is added after it."""
    instructions = project / "CLAUDE.md"
    existing = instructions.read_text(encoding='utf-8') if instructions.exists() else ""
    if CLAUDE_START in existing:
        return 'kept'
    if LEGACY_CLAUDE_TEXT in existing:
        atomic_write(instructions, existing.replace(LEGACY_CLAUDE_TEXT, CLAUDE_TEXT, 1).encode())
        return 'replaced_legacy'
    atomic_write(instructions, (existing.rstrip() + "\n\n" + CLAUDE_TEXT + "\n").encode())
    return 'appended'


def project_current(package, project, interpreter, host, home=None):
    """Read-only exact-file/config check. A matching setup is not host approval."""
    source=package/'codex-skills-folder/project-memory';memory=project/'project_memory'
    manifest=read_json(package/'SOURCE-MANIFEST.json').get('files',{})
    paths=[p for folder in ('scripts','references') for p in (source/folder).rglob('*')
           if p.is_file() and p.relative_to(package).as_posix() in manifest]
    paths += [source/name for name in ('BOOT.md','SKILL.md','RELEASE-SCOPE.json')]
    try:
        if any(not (memory/p.relative_to(source)).is_file() or digest(memory/p.relative_to(source))!=digest(p) for p in paths):return False
        server=package/'codex-plugin-folder/project-memory/mcp-server'
        if any(not (memory/'mcp-server'/p.name).is_file() or digest(memory/'mcp-server'/p.name)!=digest(p)
               for p in server.iterdir() if p.is_file() and p.relative_to(package).as_posix() in manifest):return False
        if host=='codex':
            import tomllib
            config=tomllib.loads((project/'.codex/config.toml').read_text(encoding='utf-8'))
            entry=config.get('mcp_servers',{}).get('project-memory',{})
            return (entry.get('command')==str(interpreter) and entry.get('args')==[str(memory/'mcp-server/project_memory_server.py'),'--root',str(project)]
                    and entry.get('env',{}).get('MEMORY_DIRECT_IO')=='1'
                    and '# BEGIN PROJECT MEMORY '+ENGINE_VERSION in (project/'AGENTS.md').read_text(encoding='utf-8'))
        from pmsetup.claude_connection import prepare, moved_from
        connection=prepare(project,interpreter,home=home,moved=moved_from(project))
        # 6.6.8 (F58): a working connection under the old "621" name is current too; it is
        # renamed when the project is next updated, never by itself.
        return (connection.action in ('preserve','rename')
                and CLAUDE_START in (project/'CLAUDE.md').read_text(encoding='utf-8'))
    except (OSError,ValueError,SetupError):return False


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


CODEX_SANDBOX_ALLOWED=[]


def admit_project_storage(package, memory):
    # Admission belongs to this installer too, including when inspecting an
    # older payload whose updater has no Mac shared-filesystem guard.
    from pmsetup.memory_v65_storage import assert_local_storage
    validator=None
    if os.name=='nt':
        fs=load('pm_setup_admission_fs',package/'codex-skills-folder/project-memory/scripts/memory_v62_fs.py')
        validator=fs.validate_prefix
    try:
        observed=assert_local_storage([memory/'memory.sqlite',memory/'runtime/continuity.sqlite'],windows_validator=validator)
    except OSError as error:
        # 6.7.0 Windows build 2 (W23): the Windows check says why, where and what to do; this
        # used to show only "Unable to verify local storage: WindowsStorageError".
        plain=getattr(error.__cause__,'plain',None)
        words=plain() if callable(plain) else None
        if words:
            raise SetupError(getattr(error,'code','STORAGE_LOCATION_UNVERIFIED'),words[0],words[1]) from error
        raise
    # 6.7.0 Windows build 2 (W25): Setup names any Codex sandbox account it allowed on the way.
    if validator is not None and hasattr(fs,'codex_principals_admitted'):
        CODEX_SANDBOX_ALLOWED[:]=fs.codex_principals_admitted()
    return observed


def same_project(recorded, project):
    """6.7.0 Windows build 2 (W24): the same folder, however Windows spelled it (case, 8.3 names)."""
    if not isinstance(recorded, str) or not recorded:
        return False
    if recorded == str(project) or os.path.normcase(os.path.abspath(recorded)) == os.path.normcase(os.path.abspath(str(project))):
        return True
    try:
        return os.path.samefile(recorded, str(project))
    except OSError:
        return False


def unfinished_holds_saves(memory):
    """True or None (cannot tell) when an unfinished first setup may already hold saved work.

    A first setup that stopped before it finished has only the setup's own records; anything
    else (a task, a request, a checkpoint, a saved note) means the folder was used, and it is
    never moved without the person."""
    import contextlib
    import sqlite3
    database = memory / 'memory.sqlite'
    if not database.exists():
        return False
    try:
        # closing(): sqlite3's own "with" does not close, and on Windows an open handle keeps
        # the folder from being moved aside (seen on a hosted test run).
        with contextlib.closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'pm_commits' not in tables:
                return None if tables - {'sqlite_sequence'} else False
            used = conn.execute("SELECT COUNT(*) FROM pm_commits WHERE operation_type NOT IN "
                                "('migrate_project','migrate_project_v8','maintenance')").fetchone()[0]
            return used > 0
    except sqlite3.Error:
        return None


def set_aside_unfinished(project, memory):
    """Move an unfinished first setup out of the way, keeping every file (W24)."""
    import time
    target = project / ('project_memory-unfinished-' + time.strftime('%Y%m%d-%H%M%S'))
    try:
        memory.rename(target)
    except OSError as error:
        raise SetupError('FRESH_RESUME_IDENTITY',
                         'This project has an unfinished setup from an earlier Setup, and it could not be moved aside '
                         '(' + type(error).__name__ + ').',
                         'Quit any app using this project and run Install / update again. Or rename the project_memory '
                         'folder yourself (for example to project_memory-old) and run it again.') from error
    return target.name


def move_module(package):
    """6.7.5: the packaged engine's move module (where a memory is; this computer)."""
    path = package / 'codex-skills-folder/project-memory/scripts/memory_v67_move.py'
    return load('pm_setup_move', path) if path.is_file() else None


def memory_location(package, project):
    """6.7.5: a memory moved out of this computer, or copied here without Move in, is never
    updated or connected: it would not save. Setup says so and names the Move tab."""
    module = move_module(package)
    if module is None:
        return None
    place = module.inspect_project(project)
    state = place.get('state')
    if state == 'moved_out':
        import time
        at = place.get('moved_out_at_ms')
        when = time.strftime('%d %b %Y', time.localtime(at / 1000)).lstrip('0') if type(at) is int else 'an earlier date'
        raise SetupError('MOVED_OUT', f'This project was moved to another computer on {when} (Move out), so Setup '
                         'leaves it as it is.', 'To use it on this computer again, choose Undo the move on the Move tab.')
    if state in ('copied', 'other_computer'):
        raise SetupError('MEMORY_COPIED', "This project's memory was copied here from another folder or computer "
                         "and hasn't been moved in, so it can't save.",
                         'Open the Move tab and use Move in: with the move file, or Use this copy here.')
    return place


def record_this_computer(package, project):
    """6.7.5: after an install or update here, the memory remembers this computer (once).
    Never stops an activation: a memory without it simply skips the other-computer check."""
    try:
        module = move_module(package)
        return module.record_computer(project) if module is not None else None
    except Exception as error:
        return {'recorded': False, 'reason': type(error).__name__}


def core_for(package, memory):
    scripts = package / 'codex-skills-folder/project-memory/scripts'
    sys.path.insert(0, str(scripts))
    legacy = load('pm_setup_legacy', scripts / 'memory_db.py')
    api = load('pm_setup_core', scripts / 'memory_v61.py')
    return api.Core(legacy, str(memory / 'memory.sqlite'), direct_io=True)


def migrate_pair(package, project, *, allow_resume=False):
    """Use the engine's existing backup-first migrations with stable effect IDs."""
    memory = project / 'project_memory'
    journal = memory / 'runtime/setup-6.3-migration.json'
    core = core_for(package, memory)
    state = read_json(journal)
    package_sha = digest(package / 'SOURCE-MANIFEST.json')
    if state:
        if state.get('project') != str(project) or state.get('package_sha256') != package_sha:
            raise SetupError('MIGRATION_IDENTITY', 'An interrupted migration belongs to a different package or project.')
    else:
        identity = 'installer:' + str(uuid.uuid4())
        state = {'project': str(project), 'package_sha256': package_sha, 'complete': False,
                 'first': {'api_version': 1, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
                           'host_session_key': identity, 'agent_id': 'setup', 'confirmed': True,
                           'quiesced': True, 'deadline_ms': 30000}}
        write_json(journal, state)
    if state.get('complete'):
        return
    if 'first_result' not in state:
        first = core.execute('migrate_project', state['first'])
        if not first['ok']:
            raise SetupError('SCHEMA_MIGRATION', first['error']['message'], 'Keep callers stopped and retry with this same installer. Preserve the migration journal and paired backups.')
        state['first_result'] = {'project_id': first['project_id'], 'store_epoch': first['store_epoch']}
        state['second'] = {**state['first'], **state['first_result'], 'api_version': 2,
                           'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4())}
        write_json(journal, state)
    second = core.execute('migrate_project', state['second'])
    if not second['ok']:
        raise SetupError('SCHEMA_MIGRATION', second['error']['message'], 'Keep callers stopped and retry with this same installer. Do not restore one database or old scripts alone.')
    state['complete'] = True; write_json(journal, state)


def activate(package: Path, project: Path, interpreter: Path, host: str, *, apply=False, quiesced=False, model=None,
             home=None):
    project = plain(project)
    if not project.is_dir():
        raise SetupError("PROJECT_NOT_FOUND", "Select an existing local project folder.")
    memory = project / "project_memory"
    source = package / "codex-skills-folder/project-memory"
    admit_project_storage(package,memory)
    connection=None
    if host in {'claude-code','cowork'}:
        from pmsetup.claude_connection import prepare, moved_from
        # Conflicts must be visible before migrations, file installation or any
        # store upgrade. Compatible older runtime selections stay byte-exact.
        # 6.7.5: after a Move in, this project's own entry for its old folder is re-pointed.
        connection=prepare(project,interpreter,home=home,moved=moved_from(project))
    os.environ["MEMORY_DIRECT_IO"] = "1"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    fresh_marker = memory / 'setup-activation.json'
    fresh_state = read_json(fresh_marker) if fresh_marker.exists() else {}
    fresh_resume = fresh_state.get('state') == 'initializing'
    set_aside = None
    if fresh_resume and not (same_project(fresh_state.get('project'), project)
                             and fresh_state.get('package_sha256') == digest(package/'SOURCE-MANIFEST.json')):
        # 6.7.0 Windows build 2 (W24): a first setup that an earlier Setup (or a different copy of
        # this folder) started and never finished used to stop here for good, with no way out.
        # When it holds nothing saved, it is moved aside whole and the project starts fresh.
        holds = unfinished_holds_saves(memory)
        if holds is not False:
            raise SetupError('FRESH_RESUME_IDENTITY',
                             'This project has an unfinished setup from an earlier Setup'
                             + (', and it may already hold saved work.' if holds else ' that Setup cannot read safely.'),
                             'Rename the project_memory folder in this project (for example to project_memory-old) so '
                             'nothing in it is lost, then run Install / update again. Send Diagnostics if you need '
                             'anything from the old folder.')
        if not apply:
            return {'mode': 'fresh_after_unfinished', 'project': str(project), 'host': host, 'engine': ENGINE_VERSION,
                    'schemas': [8, 3], 'state': 'plan',
                    'unfinished_setup': 'An unfinished earlier setup will be moved aside (nothing is deleted).'}
        if not quiesced:
            raise SetupError('CALLERS_ACTIVE', 'An unfinished setup needs callers stopped before it is moved aside.',
                             'Retry with --quiesced after checking for active callers.')
        set_aside = set_aside_unfinished(project, memory)
        fresh_state, fresh_resume = {}, False
    if memory.exists() and not fresh_resume:
        memory_location(package, project)
        from pmsetup.legacy_schema import inspect, bridge, JOURNAL
        updater = load('pm_setup_upgrade', package / 'UPGRADE.py')
        updater.check_installed_version(memory)
        journals = updater.check_prior_upgrades(memory)
        legacy_format = inspect(memory)
        legacy_pending = read_json(memory / 'runtime' / JOURNAL).get('complete') is False
        schema = legacy_format['schema']
        schemas = {}
        if not legacy_format['legacy_bridge']:
            discovery = core_for(package, memory).execute('discover', {'api_version': 2, 'request_id': str(uuid.uuid4())})
            if not discovery['ok']:
                raise SetupError('PROJECT_INSPECTION', discovery['error']['message'])
            schemas = discovery.get('data', {}).get('stores', {})
        durable=schemas.get('durable') or {};continuity=schemas.get('continuity') or {}
        matching_pair=(continuity.get('schema_version')=='3' and bool(durable.get('pm_project_id'))
                       and all(durable.get(key)==continuity.get(key) for key in ('pm_project_id','pm_store_epoch')))
        if schema=='8' and matching_pair and not legacy_pending and all(value['state']=='complete' for _,value in journals) and project_current(package,project,interpreter,host,home):
            return {'mode':'already_current','state':'already_current','project':str(project),'engine':ENGINE_VERSION,
                    'files_changed':False,'database_content_changed':False,'hooks':'existing_configuration_preserved',
                    'memory_context':'awaiting_request_bound_context',
                    'next':'This project already has these exact engine and connection files. Continue its existing workflow; no reinstall or database upgrade was performed.'}
        migration_pending = read_json(memory/'runtime/setup-6.3-migration.json').get('complete') is False
        if legacy_format['legacy_bridge'] or legacy_pending or schema in {'6', '7'} or migration_pending:
            if not apply:
                return {'mode': 'migrate_and_upgrade', 'project': str(project), 'from_schema': schema,
                        'to_schemas': [8, 3], 'requires_quiesced_callers': True,
                        'migration_route': legacy_format.get('route', [schema, '8/3']),
                        'legacy_backup_and_trial_required': legacy_format['legacy_bridge'] or legacy_pending,
                        'configuration': 'Existing values preserved; legacy migration may append runtime defaults.', 'state': 'plan'}
            if not quiesced:
                raise SetupError('CALLERS_ACTIVE', 'Close other memory callers before migrating this project.', 'Retry with --quiesced only once callers have stopped.')
            subprocess.run([str(interpreter), str(package/'VERIFY-PACKAGE.py')], check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if legacy_format['legacy_bridge'] or legacy_pending:
                legacy = load('pm_setup_bridge_legacy', source/'scripts/memory_db.py')
                bridge(package, project, legacy)
            # The bridge admits actual older layouts; API 1 then handles 6/1 and
            # 7/2, and API 2 advances to 8/3 using their original stable receipts.
            migrate_pair(package, project)
        # Read-only plan and paired backups remain owned by the original updater.
        updater = load("pm_setup_upgrade", package / "UPGRADE.py")
        result = updater.upgrade(package, project, apply=apply, quiesced=quiesced,
                                 mcp_python=str(interpreter), install_mcp=(host == "codex"),
                                 resume=any(path.name=="upgrade-"+updater.VERSION+".json" and value["state"]!="complete" for path,value in journals),
                                 **({'install_server':True} if 'install_server' in callable_signature(updater.upgrade).parameters else {}))
        if not apply:
            return {"mode": "upgrade", **result, **({'claude_connection':connection.public()} if connection else {})}
    else:
        if not apply:
            return {"mode": "resume_fresh" if fresh_resume else "fresh", "project": str(project), "host": host,
                    "engine": ENGINE_VERSION, "schemas": [8, 3], "state": "plan"}
        # The fresh marker is written first. An interrupted fresh initialization
        # stays explicit; do not mistake its partial databases for an old project.
        if fresh_resume:
            if fresh_state.get('project') != str(project) or fresh_state.get('package_sha256') != digest(package/'SOURCE-MANIFEST.json'):
                raise SetupError('FRESH_RESUME_IDENTITY', 'This unfinished setup belongs to a different project or package.')
            if not quiesced:
                raise SetupError('CALLERS_ACTIVE', 'An interrupted setup needs callers stopped before recovery.', 'Retry with --quiesced after checking for active callers.')
        else:
            if os.name=='nt':
                # 6.7.0 Windows build 2 (W25b): the notebook folder starts private, so grants the
                # project root hands down (Codex's sandbox, C:\\ defaults) never reach it.
                load('pm_setup_private_fs',package/'codex-skills-folder/project-memory/scripts/memory_v62_fs.py').private_directory(memory)
            else:
                memory.mkdir(mode=0o700)
            write_json(memory / "setup-activation.json", {"state": "initializing", "host": host,
                'project': str(project), 'package_sha256': digest(package/'SOURCE-MANIFEST.json')})
        for item in ("scripts", "references"):
            if not (memory/item).exists():
                shutil.copytree(source / item, memory / item)
        for item in ("BOOT.md", "SKILL.md", "RELEASE-SCOPE.json"):
            shutil.copy2(source / item, memory / item)
        # 6.6.7: a new project starts on the search model chosen in Setup (the default otherwise).
        config = ('project_name: ' + json.dumps(project.name) + '\nembeddings:\n  mode: auto\n  model: '
                  + json.dumps(model or 'qwen3-embedding:0.6b') + '\n  endpoint: "http://localhost:11434"\ncontext_budget:\n'
                  '  index_target_lines: 100\n  index_review_lines: 120\n  index_max_lines: 150\n')   # 7.0: the engine's own defaults
        if not (memory/'config.yaml').exists():
            atomic_write(memory / "config.yaml", config.encode())
        migrate_pair(package, project, allow_resume=fresh_resume)
        updater = load("pm_setup_upgrade", package / "UPGRADE.py")
        result = updater.upgrade(package, project, apply=True, quiesced=True,
                                 mcp_python=str(interpreter), install_mcp=(host == "codex"),
                                 **({'install_server':True} if 'install_server' in callable_signature(updater.upgrade).parameters else {}))
        write_json(memory / "setup-activation.json", {"state": "installed", "host": host, "engine": ENGINE_VERSION})
    computer = record_this_computer(package, project)
    if host in {"claude-code", "cowork"}:
        # Claude project config is separate from Codex and preserves other servers.
        server = memory / "mcp-server"
        if not server.exists():
            shutil.copytree(package / "claude-plugin-folder/project-memory/mcp-server", server)
        connection.apply()
        write_claude_instructions(project)
    return {"state": "installed", "project": str(project), "engine": ENGINE_VERSION,
            **({'claude_connection':connection.public()} if connection else {}),
            **({'unfinished_setup_set_aside': set_aside} if set_aside else {}),
            **({'computer_recorded': computer.get('recorded')} if isinstance(computer, dict) else {}),
            "hooks": "awaiting_host_verification", "memory_context": "awaiting_request_bound_context",
            "next": "Reopen the project chat to load its memory connection, approve hooks if asked, and follow BOOT.md."}


def adopt_settings(loc, package, project):
    """7.0: the settings only the person changes (in the control panel) move to Setup's settings.json once,
    carrying the values the project's config.yaml already chose. An existing entry is kept as it is; config.yaml
    is never changed, so going back to 6.7.x finds it as it was. 'adopted', 'kept' or 'not_adopted'; when it can't
    be done the project keeps reading config.yaml as before, and the first save in the control panel does it."""
    scripts = package / 'codex-skills-folder/project-memory/scripts'
    if not (scripts / 'memory_v70_settings.py').is_file():
        return 'not_adopted'
    try:
        settings = load('pm_setup_person_settings', scripts / 'memory_v70_settings.py')
        memory_db = load('pm_setup_settings_config', scripts / 'memory_db.py')
        path = loc.data / settings.FILE_NAME
        had = isinstance(settings.entry_for(project, path), dict)
        entry = settings.adopt(project, memory_db.read_config_file_block, path=path)
    except Exception:  # noqa: BLE001 - the update itself is done; settings stay where they were
        return 'not_adopted'
    if not isinstance(entry, dict):
        return 'not_adopted'
    return 'kept' if had else 'adopted'


def activate_selected_project(loc, package, project, interpreter, host, *, apply=False, quiesced=False):
    # 7.6.0: a file the update would change that also has a second name (a hard link,
    # for example a file attached to a Claude chat) stops the update here, before anything changes, with the file
    # named and a way out (Make separate copies on What's left). The engine's own check came only after the legacy
    # migration had already run.
    from pmsetup.linked_files import linked_files, refusal
    linked = linked_files(project)
    if linked:
        message, remedy = refusal(linked)
        raise SetupError('LINKED_FILES', message, remedy)
    from pmsetup.search_model import chosen
    model = chosen(read_json(loc.state_file))
    from pmsetup.legacy import project_plan, apply_project_plan, journal_path
    from pmsetup.project_links import remember_project
    project=plain(project)
    migration=project_plan(loc,project,host)
    pending=read_json(journal_path(loc,project,host))
    interrupted=bool(pending and pending.get('state')!='complete')
    if apply and (migration['changes'] or interrupted) and (project/'project_memory').exists() and not quiesced:
        raise SetupError('CALLERS_ACTIVE','Close other memory callers before switching this project’s legacy integration.',
                         'Run the plan first. Use --quiesced only after the callers have stopped. Global plugins stay unchanged.')
    if apply and interrupted:
        apply_project_plan(loc,project,host,migration)
    result=activate(package,project,interpreter,host,apply=apply,quiesced=quiesced,model=model,home=loc.home)
    if not apply:
        return {**result,'legacy_migration':migration,'requires_quiesced_callers':bool((project/'project_memory').exists())}
    result={**result,'person_settings':adopt_settings(loc,package,project)}
    migration=project_plan(loc,project,host)
    changed=apply_project_plan(loc,project,host,migration)
    # Project hook entries naming a deleted runtime can never run; they would only
    # fail on every event. Remove just those (backed up first).
    from pmsetup.legacy import prune_broken_memory_hooks, replace_old_claude_hooks, old_project_hooks
    pruned=prune_broken_memory_hooks(loc,project,host)
    # 6.6.7 (F40): older Project Memory hooks inside the project make the global hooks stand
    # down there. Claude Code's are replaced now (backed up first); Codex's when Codex trusts
    # the new global hooks (Allow Project Memory), so one set always works.
    replaced=replace_old_claude_hooks(loc,project,[host])
    waiting=old_project_hooks(project,host) if host=='codex' else []
    state=read_json(loc.state_file)
    remember_project(state,project,host)
    state['projects'][str(project)].setdefault('legacy_migration',{})[host]=changed
    write_json(loc.state_file,state)
    approvals=[]
    if host in {'claude-code','cowork'}:
        # 6.6.8 (F58): the person's approvals for the old "621" name follow the renamed connection,
        # so Claude Code asks nothing again. Only added, beside the old entries; never raises.
        from pmsetup.claude_connection import carry_approvals
        approvals=carry_approvals(project,loc.home,data=loc.data)
    user_settings=str(loc.home/'.claude/settings.json')
    if replaced:hooks_note=' Older Project Memory hooks in this project were backed up and replaced by the global hooks; other hooks are kept.'
    elif waiting:hooks_note=' Older Project Memory hooks in this project are replaced when you click Allow Project Memory (backed up first); other hooks are kept.'
    else:hooks_note=' Other project hooks are kept.'
    return {**result,'legacy_migration':changed,'stale_project_hooks_removed':pruned,'old_project_hooks_replaced':replaced,
            'old_project_hooks_waiting':waiting,
            'global_settings_changed':any(a.get('path')==user_settings and a['state']=='carried' for a in approvals),
            **({'claude_approvals':approvals} if approvals else {}),
            'next':result.get('next','')+' Legacy plugins remain available in other projects. Reopen this project to load its scoped settings.'+hooks_note}


def live_memory_helpers(project, host):
    """6.6.7 (F23): memory helper processes bound to this project, seen by the helper itself.

    `--quiesced` is the caller's word that no other memory caller runs; on the Windows VM a
    closed Codex window still had five Project Memory servers running for the project. The
    apps themselves are not counted (the caller usually runs inside one); only the
    project's own memory helpers are. Observe only: nothing is stopped."""
    from pmsetup.project_setup import process_blockers, APP_NAMES
    from types import SimpleNamespace
    found = process_blockers([SimpleNamespace(path=str(project))], [host])
    return [item for item in found if (item.get('name') or '').lower() not in APP_NAMES]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--project", required=True); p.add_argument("--host", choices=["codex", "claude-code", "cowork"], required=True)
    p.add_argument("--settings-home", type=Path, help="Local settings root used by the setup app")
    p.add_argument("--apply", action="store_true"); p.add_argument("--quiesced", action="store_true")
    a = p.parse_args()
    release = Path(__file__).resolve().parent.parent
    packages = list((release / "package").glob("*"))
    if len(packages) != 1:
        raise SystemExit("Verified release package not found. Reopen Project Memory Setup and run diagnostics.")
    try:
        with setup_lock(release.parent.parent):
            loc=Locations.current(data=release.parent.parent)
            if a.settings_home is not None: loc.home=plain(a.settings_home)
            from pmsetup.readiness import check_installer_version
            check_installer_version(read_json(loc.state_file), ENGINE_VERSION)
            if a.apply and a.quiesced:
                live = live_memory_helpers(Path(a.project), a.host)
                if live:
                    raise SetupError('CALLERS_ACTIVE', 'Project Memory helpers for this project are still running: '
                                     + ', '.join(f"{item['name']} (process {item['pid']})" for item in live[:5]) + '.',
                                     'Quit the app that started them (for Codex, quit it from the menu bar or tray too), '
                                     'then run the activation again. Nothing was changed.')
            result = activate_selected_project(loc,packages[0],Path(a.project),Path(sys.executable),a.host,apply=a.apply,quiesced=a.quiesced)
        if CODEX_SANDBOX_ALLOWED and isinstance(result, dict):
            result = {**result, 'codex_sandbox_allowed': list(CODEX_SANDBOX_ALLOWED)}
        print(json.dumps({"ok": True, **result}, indent=2)); return 0
    except Exception as error:
        print(json.dumps(failure(error), indent=2)); return 1


def failure(error):
    """What Setup shows when an activation stops: a code, what happened and what to do next.

    6.6.7 (F48): an unexpected failure (such as a missing part of the private Python, which
    showed only "No module named 'psutil'") says so in plain words and always has a next step."""
    code, message, remedy = getattr(error, "code", None), str(error), getattr(error, "remedy", None)
    if code is None:
        code = "ACTIVATION_FAILED"
        message = f"Setup hit an unexpected problem while updating this project ({type(error).__name__}: {error})."
    if not remedy:
        remedy = ("Keep the project's project_memory folder as it is. Run Install / update again for this project; "
                  "if the same problem comes back, choose Check setup again and send the Diagnostics report.")
    return {"ok": False, "code": code, "message": message, "remedy": remedy}


if __name__ == "__main__":
    raise SystemExit(main())
