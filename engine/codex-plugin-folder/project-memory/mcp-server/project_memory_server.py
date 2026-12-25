#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""
project-memory-server — the v6 Continuity Guard MCP server.

Mechanism, not policy. This server exposes Project Memory's operations as MCP tools so
an agent can save and recall without shelling out. The *policy* — when to save, how to
tag, boot etiquette — stays in the skill, which is where judgement belongs.

It is a thin adapter: every tool builds the same argument namespace the CLI would build
and calls the same `cmd_*` function in `memory_db.py`. There is no second implementation
to drift, which is exactly why `memory_db.py` was kept library-first from v4 onwards.

Two things differ from the CLI:

  * **Direct IO.** The server runs on the host with real file access, so it uses SQLite
    WAL journaling and OS file locks instead of the CLI's copy-operate-writeback (which
    is now restricted to offline rollback-journal storage). All callers must select
    direct mode for a WAL project. Copy mode refuses WAL/live journals. Status reads
    honor the selected mode without bootstrapping or changing database journaling.

  * **A path allowlist.** The server is registered with one or more project roots and
    refuses to touch anything outside them. Paths are resolved with realpath first, so
    `..` and symlinks cannot escape.

Usage:
    project-memory-server --root /path/to/project [--root /another] [--no-direct-io]

Environment:
    MEMORY_PROJECT_ROOTS    os.pathsep-separated roots (same effect as --root)
    MEMORY_EMBED_ENDPOINT   passed through to the embedding code in memory_db
    MEMORY_DIRECT_IO        set to 0 to force copy-writeback

stdout belongs to the MCP protocol; everything else goes to stderr.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import sys
import tempfile

__version__ = '8.3.1'

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import memory_db as mdb  # noqa: E402  (deliberate: the server ships its own copy)

ALLOWED_ROOTS: list[str] = []
DIRECT_IO = None
# Application-owned capabilities, never registered as a tool or accepted in JSON.
ADAPTER_CAPABILITIES = {}
# The calls that check the captured current turn themselves, besides prepare_context: each one is
# given its own single-use observer. 8.0.3: consolidation_disposition is one of them, because a
# "promote" or a "propose" prepares its own save inside that call (the tidy-up's own
# prepare_context). Without the observer that prepare was refused with
# CURRENT_REQUEST_CAPTURE_REQUIRED and a tidy-up pass could save nothing through this server.
OBSERVED_OPERATIONS = frozenset({'request_complete', 'resume_task', 'consolidation_disposition'})


def needs_current_turn(operation, request):
    """Whether this call is given a current-request observer. A call that asks for a form never is."""
    # 8.1.0: a checkpoint that says what to "remember" prepares one save of its own.
    return (operation in OBSERVED_OPERATIONS or (operation == 'checkpoint_task' and bool(request.get('remember'))) or
            (operation == 'prepare_context' and request.get('input_mode') != 'human_confirmation'))

from memory_v65_mcp_health import ServerHealth, attach_report
SERVER_HEALTH = ServerHealth()


def register_adapter_capabilities(*, recovery_input_attestor=None,
                                  action_evidence_registry=None,
                                  recovery_evidence_attestors=None, request_acceptance_attestor=None):
    """Embedding host registration. An MCP client cannot self-attest via arguments."""
    global ADAPTER_CAPABILITIES
    ADAPTER_CAPABILITIES={k:v for k,v in {
        'recovery_input_attestor':recovery_input_attestor,
        'action_evidence_registry':action_evidence_registry,
        'recovery_evidence_attestors':recovery_evidence_attestors,
        'request_acceptance_attestor':request_acceptance_attestor}.items() if v is not None}

def register_host_input_provider(*, adapter_id, source_sha256, read_current_input, confirm_current_input):
    """Trusted embedding-host startup only; this function is never an MCP tool."""
    from memory_v621_host_input import registration
    ADAPTER_CAPABILITIES['recovery_input_attestor']=registration(
        adapter_id=adapter_id, source_sha256=source_sha256,
        read_current_input=read_current_input, confirm_current_input=confirm_current_input)

MEMORY_DIRNAME = 'project_memory' 
DB_RELPATH = os.path.join(MEMORY_DIRNAME, 'memory.sqlite')
V6_CONSENT_QUESTION = (
    "Upgrade this project's memory system to v6.0.4? It adds compaction-safe working "
    "checkpoints, strict session binding, recovery for stranded portable checkpoints, "
    "and a failure-safe durable INDEX projection. Durable schema becomes 6; backups "
    "are taken before anything changes."
)
PATCH_CONSENT_QUESTION = (
    "Upgrade this project's Project Memory helper to v6.0.4? It prevents automatic "
    "checkpoints from attaching to the wrong or portable session while native hooks "
    "are active, adds dry-run recovery for already stranded portable checkpoints, and "
    "keeps durable schema 6, continuity schema 1, search, and embeddings unchanged. "
    "Backups are taken first."
)


def log(msg: str) -> None:
    # Headless hosts may have no stderr. print(file=None) would corrupt MCP stdout.
    stream = sys.stderr
    if stream is None:
        return
    try:
        print(f'[project-memory-server] {msg}', file=stream, flush=True)
    except (OSError, ValueError, UnicodeError):
        pass  # Diagnostics must never terminate the protocol or fall back to stdout.


# ── Path allowlist ─────────────────────────────────────────────────────────

class AccessDenied(ValueError):
    pass


def resolve_project(project_root: str | None) -> str:
    """Resolve a project root and prove it sits inside the allowlist.

    realpath() is applied before the check, so `..` segments and symlinks are
    normalised away rather than trusted.
    """
    if not ALLOWED_ROOTS:
        raise AccessDenied(
            'This server was started without any allowed project roots, so it will not '
            'touch the filesystem. Register it with --root /path/to/project.')

    if project_root is None:
        if len(ALLOWED_ROOTS) == 1:
            return ALLOWED_ROOTS[0]
        raise AccessDenied(
            'project_root is required: this server is registered with '
            f'{len(ALLOWED_ROOTS)} roots ({", ".join(ALLOWED_ROOTS)}).')

    candidate = os.path.realpath(os.path.expanduser(str(project_root)))
    # 7.2.1: the most specific allowed root decides. When that root is a project (it holds its own
    # project_memory/, as Setup registers every project), a folder inside it that holds another project_memory/
    # (another project's memory, or a backup copy of one) is refused: a project's connection opens its own memory
    # only, and the project's other subfolders resolve as before. A root that is not itself a project, registered
    # to serve the projects inside it, works as before.
    for root in sorted(ALLOWED_ROOTS, key=len, reverse=True):
        if candidate == root:
            return candidate
        if candidate.startswith(root + os.sep):
            nested = nested_memory(root, candidate) if os.path.isdir(os.path.join(root, 'project_memory')) else None
            if nested is not None:
                raise AccessDenied(
                    f'{project_root!r} is inside {root!r} but {nested!r} holds its own Project Memory. A project\'s '
                    'connection opens only its own memory: open that project from its own folder. Refusing.')
            return candidate
    raise AccessDenied(
        f'{project_root!r} resolves to {candidate!r}, which is outside every allowed '
        f'root ({", ".join(ALLOWED_ROOTS)}). Refusing.')


def nested_memory(root: str, candidate: str) -> str | None:
    """The folder from candidate up to (not including) root that holds a project_memory/ folder, or None."""
    path = candidate
    while path != root and path.startswith(root + os.sep):
        if os.path.isdir(os.path.join(path, 'project_memory')):
            return path
        path = os.path.dirname(path)
    return None


def db_path_for(project_root: str | None) -> str:
    return os.path.join(resolve_project(project_root), DB_RELPATH)


# ── CLI-identical invocation ───────────────────────────────────────────────

ARG_DEFAULTS = {
    'boot_load_steps': None, 'summary_path': None, 'type': None, 'summary': None,
    'details': None, 'files': None, 'task': None, 'decision': None, 'tags': None,
    'id': None, 'status': None, 'rationale': None, 'path': None, 'description': None,
    'query': None, 'limit': 20, 'scope': 'all', 'tier': 'auto', 'query_vector': None,
    'batch': 16, 'force_backup': False, 'model': None, 'from_json': None, 'keep': False,
    'force': False, 'quiet': False, 'clear': False, 'key': None, 'value': None,
    'no_repair_index': False, 'repair_index': False, 'adopt_index_defaults': False,
    'snapshot_from_json': None, 'kind': None, 'visibility': None, 'group': None,
    'clear_group': False, 'index_visibility': None, 'index_group': None,
    'trigger': None, 'host': None, 'host_session_id': None,
    'host_turn_id': None, 'agent_id': None, 'agent_type': None,
    'idempotency_key': None, 'format': 'markdown', 'max_chars': None,
    'phase': None, 'compact_summary_file': None, 'count': 1,
    'hook_event': None, 'capabilities': None,
    'checkpoint_id': None, 'dry_run': False, 'confirm': False,
}


@contextlib.contextmanager
def captured():
    """Capture everything memory_db prints.

    This is not merely tidiness. On stdio transport, stdout IS the JSON-RPC channel —
    a single stray `print()` from the library corrupts the stream. Every call into
    memory_db, including `get_conn` (which announces schema bootstrapping), must happen
    inside this block.
    """
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


def invoke(project_root, command, **flags):
    """Run one memory_db command exactly as the CLI would, and capture its output."""
    db = db_path_for(project_root)
    if command == 'upgrade':
        os.makedirs(os.path.dirname(db), exist_ok=True)
    ns = argparse.Namespace(db_path=db, command=command, direct_io=DIRECT_IO,
                            **{**ARG_DEFAULTS, **flags})
    ns._direct_io = DIRECT_IO

    rc = 0
    execution = None
    with captured() as (out, err):
        try:
            execution = mdb.execute_command(ns)
        except SystemExit as error:
            rc = int(error.code or 0)
        except mdb.ProjectionRefreshError:
            rc = 8
        except Exception as e:  # noqa: BLE001 — a tool error, never a dead server
            rc = 1
            print(f'{type(e).__name__}: {e}', file=sys.stderr)

    execution = execution or getattr(ns, '_execution_result', None)
    if execution and execution.get('api_version') in (1,2):
        return execution
    result = {'command': command, 'ok': rc == 0, 'rc': rc, 'stdout': out.getvalue(),
              'stderr': err.getvalue()}
    if execution:
        result['ok'] = bool(execution.get('ok', rc == 0)) and rc == 0
        result['durable_committed'] = execution.get('durable_committed', False)
        result['projection'] = execution.get('projection')
        result['commit_state'] = execution.get('commit_state', 'unknown')
        result['retry_safe'] = execution.get('retry_safe', False)
        if 'follow_up' in execution:
            result['follow_up'] = execution['follow_up']
        if execution.get('warnings'):
            result['warnings'] = execution['warnings']
    return result


@contextlib.contextmanager
def json_payload_file(project_root, payload, prefix):
    """Materialise an MCP object for the shared CLI implementation, then erase it."""
    root = resolve_project(project_root)
    runtime = os.path.join(root, MEMORY_DIRNAME, 'runtime')
    os.makedirs(runtime, exist_ok=True)
    try:
        os.chmod(runtime, 0o700)
    except OSError:
        pass
    fd, path = tempfile.mkstemp(prefix=prefix, suffix='.json', dir=runtime)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(mdb.redact_value(payload), f, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        yield path
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def allowed_file(project_root, path):
    """Resolve an optional file argument without allowing an allowlist escape."""
    if path is None:
        return None
    root = resolve_project(project_root)
    candidate = os.path.realpath(os.path.expanduser(path))
    try:
        inside = os.path.commonpath([root, candidate]) == root
    except ValueError:
        inside = False
    if not inside:
        raise AccessDenied(f'{path!r} is outside the allowed project root.')
    return candidate


def require_db(project_root):
    """Every tool but memory_upgrade refuses to conjure a database into existence."""
    db = db_path_for(project_root)
    if not os.path.exists(db):
        raise FileNotFoundError(
            f'No memory database at {db}. Call memory_upgrade with confirmed=true to '
            f'create and initialise one (ask the user first).')
    return db


def upgrade_state(project_root):
    """What, if anything, this folder needs before it can be used."""
    root = resolve_project(project_root)
    db = os.path.join(root, DB_RELPATH)
    if not os.path.exists(db):
        return {'project_root': root, 'database_exists': False, 'needs_upgrade': True,
                'reason': 'no database yet',
                'consent_question': V6_CONSENT_QUESTION}
    db_dir = os.path.dirname(db)
    if os.path.isfile(os.path.join(os.path.dirname(mdb.__file__), 'memory_v61.py')):
        import uuid
        observed = invoke_v61(project_root, 'discover', {'api_version':1,'request_id':str(uuid.uuid4())})
        if observed.get('data', {}).get('durable_schema') == '7' and observed['data'].get('migration_state') == 'ready':
            return {'project_root':root,'database_exists':True,'needs_upgrade':False,'database_is_newer_than_server':False,'schema_version':'7','skill_version':'6.1.0','continuity_schema_version':observed['data'].get('continuity_schema'),'interface':observed}
        if not observed.get('ok'):
            if (observed.get('error') or {}).get('code') == 'UNSAFE_COPY_MODE':
                raise mdb.StorageModeError(observed['error']['message'])
            raise ValueError((observed.get('error') or {}).get('code','Observer failed'))
    with captured():
        conn = mdb.get_observer_conn(db, direct_io=DIRECT_IO)
        try:
            schema = mdb._get_meta(conn, 'schema_version')
            skill = mdb._get_meta(conn, 'skill_version')
            newer = mdb.db_is_newer_than_script(conn)
            steps = conn.execute('SELECT COUNT(*) AS c FROM steps').fetchone()['c']
            schema6_tables = {
                name: mdb._has_table(conn, name)
                for name in ('index_snapshot', 'index_item_policy',
                             'index_projection_state')
            }
            expected_triggers = set(mdb._index_trigger_names())
            present_triggers = {
                row['name'] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                ).fetchall()
            }
            missing_triggers = sorted(expected_triggers - present_triggers)
            projection_row = mdb._index_projection_state(conn)
            policy = mdb.index_config(db_dir)
            projection_trusted = False
            projection_reasons = []
            if all(schema6_tables.values()) and not missing_triggers:
                try:
                    freshness = mdb.projection_freshness(conn, db)
                    projection_trusted = bool(freshness['trusted'])
                    projection_reasons = list(freshness['reasons'])
                except Exception as error:  # noqa: BLE001 - diagnostic only
                    projection_reasons = [f'{type(error).__name__}: {error}']
            cpath = mdb.continuity_db_path(db)
            continuity_schema = None
            continuity_skill = None
            if os.path.exists(cpath):
                cconn = mdb.get_observer_conn(cpath, direct_io=DIRECT_IO)
                try:
                    continuity_schema = mdb._cmeta_get(cconn, 'schema_version')
                    continuity_skill = mdb._cmeta_get(cconn, 'skill_version')
                finally:
                    mdb.finish_conn(cconn, wrote_data=False)
        finally:
            mdb.finish_conn(conn, wrote_data=False)

    continuity_config = mdb.read_config_block(db_dir, 'continuity')
    # 7.0.2: settings added since 6.5 are read-time defaults, never written into an existing project's
    # config (memory_db.CONTINUITY_OPTIONAL_DEFAULTS). As in memory_db's own check, their absence does not
    # make the configuration incomplete; before, memory_boot asked for an upgrade memory_upgrade never does.
    optional = getattr(mdb, 'CONTINUITY_OPTIONAL_DEFAULTS', {})
    missing_continuity_config = sorted(
        key for key in mdb.CONTINUITY_DEFAULTS if key not in continuity_config and key not in optional
    )
    boot_path = os.path.join(db_dir, 'BOOT.md')
    try:
        with open(boot_path, encoding='utf-8') as handle:
            boot_text = handle.read()
    except OSError:
        boot_text = ''
    boot_match = re.search(
        r'## Critical Continuity Contract \(v([^)]+)\)', boot_text
    )
    boot_contract_version = boot_match.group(1) if boot_match else None
    boot_contract_current = bool(
        getattr(mdb, '_BOOT_CONTRACT', '').strip() and
        getattr(mdb, '_BOOT_CONTRACT').strip() in boot_text
    )

    present_policy_keys = policy['present']
    if all(present_policy_keys.values()):
        policy_state = 'complete'
    elif any(present_policy_keys.values()):
        policy_state = 'legacy_explicit'
    else:
        policy_state = 'missing'
    projection = {
        'state_present': projection_row is not None,
        'source_revision': (
            projection_row['source_revision'] if projection_row is not None else None
        ),
        'projected_revision': (
            projection_row['projected_revision'] if projection_row is not None else None
        ),
        'format_version': (
            projection_row['format_version'] if projection_row is not None else None
        ),
        'generator_version': (
            projection_row['generator_version'] if projection_row is not None else None
        ),
        'config_sha256': (
            projection_row['config_sha256'] if projection_row is not None else None
        ),
        'effective_config_sha256': policy['config_sha256'],
        'format_current': bool(
            projection_row is not None and
            projection_row['format_version'] == mdb.INDEX_FORMAT_VERSION
        ),
        'generator_current': bool(
            projection_row is not None and
            projection_row['generator_version'] == mdb.SKILL_VERSION
        ),
        'config_current': bool(
            projection_row is not None and
            projection_row['config_sha256'] == policy['config_sha256']
        ),
        'trusted': projection_trusted,
        'reasons': projection_reasons,
    }

    state = {'project_root': root, 'database_exists': True, 'schema_version': schema,
             'skill_version': skill, 'server_schema_version': mdb.SCHEMA_VERSION,
             'server_skill_version': mdb.SKILL_VERSION, 'steps': steps,
             'continuity_schema_version': continuity_schema,
             'continuity_skill_version': continuity_skill,
             'database_is_newer_than_server': newer, 'needs_upgrade': False,
             'schema6_tables': schema6_tables,
             'schema6_tables_current': all(schema6_tables.values()),
             'dirty_trigger_count': len(expected_triggers) - len(missing_triggers),
             'dirty_trigger_expected': len(expected_triggers),
             'missing_dirty_triggers': missing_triggers,
             'projection': projection,
             'projection_needs_refresh': not projection_trusted,
             'index_format_version': mdb.INDEX_FORMAT_VERSION,
             'index_policy_state': policy_state,
             'index_policy_complete': policy_state == 'complete',
             'index_policy_legacy_explicit': policy_state == 'legacy_explicit',
             'index_policy': {
                 'target_lines': policy['target_lines'],
                 'review_lines': policy['review_lines'],
                 'max_lines': policy['max_lines'],
                 'legacy_explicit_60': policy['legacy_explicit_60'],
                 'warnings': policy['warnings'],
             },
             'continuity_config_complete': not missing_continuity_config,
             'missing_continuity_config': missing_continuity_config,
             'boot_contract_version': boot_contract_version,
             'boot_contract_current': boot_contract_current}

    if newer:
        state['reason'] = 'the database is NEWER than this server — writes are blocked'
        return state
    reasons = []
    if schema != mdb.SCHEMA_VERSION:
        reasons.append(f'schema v{schema or "1"} -> v{mdb.SCHEMA_VERSION}')
    if skill != mdb.SKILL_VERSION:
        reasons.append(f'skill stamp {skill} -> {mdb.SKILL_VERSION}')
    if continuity_schema != mdb.CONTINUITY_SCHEMA_VERSION:
        reasons.append(
            f'continuity schema {continuity_schema or "missing"} -> '
            f'v{mdb.CONTINUITY_SCHEMA_VERSION}'
        )
    if continuity_skill != mdb.SKILL_VERSION:
        reasons.append(
            f'continuity skill stamp {continuity_skill} -> {mdb.SKILL_VERSION}'
        )
    if not all(schema6_tables.values()):
        reasons.append('schema 6 INDEX tables are incomplete')
    if missing_triggers:
        reasons.append(
            f'{len(missing_triggers)} of {len(expected_triggers)} dirty triggers missing'
        )
    if policy_state == 'missing':
        reasons.append('INDEX policy is missing from context_budget')
    if policy['warnings']:
        reasons.append('INDEX policy contains invalid values')
    if missing_continuity_config:
        reasons.append('continuity configuration is incomplete')
    if not boot_contract_current:
        reasons.append('BOOT continuity contract is missing or outdated')

    if reasons:
        state['needs_upgrade'] = True
        state['reason'] = '; '.join(reasons)
        state['consent_question'] = (
            PATCH_CONSENT_QUESTION if str(skill or '').startswith('6.')
            else V6_CONSENT_QUESTION
        )
    elif not projection_trusted:
        state['reason'] = 'INDEX projection needs refresh'
        state['recommended_action'] = 'memory_refresh_index'
    return state


def invoke_v61(project_root, operation, request, capabilities=None):
    """Same guarded core; per-call host capabilities never enter model JSON."""
    root = resolve_project(project_root)
    return mdb.execute_v61(os.path.join(root, DB_RELPATH), operation, request,
                          direct_io=DIRECT_IO, allowed_roots=ALLOWED_ROOTS,
                          adapter_capabilities=capabilities if capabilities is not None else ADAPTER_CAPABILITIES)


def kick_background(root):
    """6.6.8 (F61): after a tool call, start this project's background chores when they are
    due (one stat when not; a detached low-priority process; never a tool error). Not for a
    server started in offline-copy mode, nor with PROJECT_MEMORY_BACKGROUND=0 (nothing loaded)."""
    if DIRECT_IO is False or os.environ.get('PROJECT_MEMORY_BACKGROUND', '').strip().lower() in ('0', 'false', 'off', 'no'):
        return
    try:
        import memory_v65_background
        memory_v65_background.kick(os.path.join(root, MEMORY_DIRNAME), 'mcp')
    except Exception:  # noqa: BLE001 - best effort
        pass


async def invoke_native(project_root, operation, request, *, compact_recovery=False):
    if operation in {'discover', 'status', 'health_status'} and isinstance(request, dict) and 'request_id' not in request:
        import uuid
        # This is a transport correlation ID, not an effect ID or attestation.
        # Bootstrap reads (discover, status, health) may omit it; explicit
        # invalid IDs still reach validation.
        request = {**request, 'request_id': str(uuid.uuid4())}
    if operation in {'recovery_package','recovery_end'} and not compact_recovery:
        return {'ok':False,'error':{'code':'CAPABILITY_UNAVAILABLE',
            'message':'Bounded recovery needs the registered compact response format.'},
            'data':{'mutation_ready':False,'recovery_complete':False}}
    import asyncio
    from functools import partial
    import anyio
    from memory_v621_mcp_input import registration, deferred, host_identity
    capabilities = dict(ADAPTER_CAPABILITIES)
    capabilities['recovery_transport']='compact_mcp' if compact_recovery else 'unqualified_mcp'
    available = False
    provider = None
    native_identity = None
    registration_diagnostic = None
    try:
        from mcp.server.lowlevel.server import request_ctx
        from memory_v641_current_input import registration as current_registration
        native_context = request_ctx.get()
        native_identity = host_identity(native_context.meta)
        capabilities['native_request_identity'] = native_identity
        # Completion, resume and a tidy-up's disposition verify the same captured current turn
        # as preparation; each call registers its own single-use observer.
        if needs_current_turn(operation, request):
            capabilities['current_request_observer'] = current_registration(native_context)
    except (ImportError, LookupError, AttributeError, TypeError, ValueError):
        pass
    try:
        from mcp.server.lowlevel.server import request_ctx
        context = request_ctx.get()
        native_identity = host_identity(context.meta)
        provider = registration(context, asyncio.get_running_loop())
        available = True
        # prepare_context already performs full recovery and reconciliation. One
        # form is enough; status/resume reads must not create repeated dialogs.
        if operation == 'prepare_context' and request.get('input_mode') == 'human_confirmation' and 'recovery_input_attestor' not in capabilities:
            capabilities['recovery_input_attestor'] = provider
    except (ImportError, LookupError, AttributeError, TypeError, ValueError) as error:
        registration_diagnostic = getattr(error,'diagnostic',{
            'code':'native_mcp_context_unavailable','form_request_sent':False,
            'ui_displayed':'unknown','human_decline_observed':False,
            'current_input_confirmed':False,'exception_type':type(error).__name__,
            # 6.6.6 (F24): expected, not a fault, for hosts that send no chat identity
            # with tool calls (Claude Code, Cowork).
            'note':('This host sent no native chat identity with the call, which is expected for '
                    'Claude Code and Cowork; saving uses the project\'s standing grant or an '
                    'explicit confirmation instead.')})
    if native_identity is not None and request.get('host_session_key') is not None and request['host_session_key'] != 'codex:' + native_identity['thread_id']:
        raise AccessDenied('The request belongs to another chat. Use this native chat identity and an explicit task binding; no global latest task is selected.')
    if operation in {'prepare_context', 'search_memory'}:
        request = dict(request); request.setdefault('deadline_ms', 30000)
    root = resolve_project(project_root)
    # 6.6.2: Claude Code saving. Claude Code's memory calls carry no verified chat
    # identity (Codex calls do, above). While the person's Setup switch "Claude Code
    # may save without asking" is on for exactly this project, the standing-grant
    # observer is registered for this one call; it covers claude-code: chats only,
    # claims no human confirmation, and every receipt names the grant. Read again on
    # every call, so switching it off stops the next save.
    claude_switch = None
    if native_identity is None:
        from memory_v651_standing_grant import (claude_code_switch, registration as grant_registration,
                                                CLAUDE_CODE_MODE, TURN_ON)
        claude_switch = claude_code_switch(root)
        if claude_switch['active']:
            capabilities['standing_grant'] = dict(claude_switch['grant'])
            capabilities['standing_grant_mode'] = CLAUDE_CODE_MODE
            if needs_current_turn(operation, request):
                capabilities['current_request_observer'] = grant_registration(claude_switch['grant'], CLAUDE_CODE_MODE)
    health_invoke = partial(invoke_v61, capabilities={'recovery_internal':True})
    def run_with_health():
        import copy
        ticket=SERVER_HEALTH.begin(health_invoke,root,request,native_identity)
        finalized=[False]
        def finalize(result,*,maximum_bytes=None):
            if finalized[0]:
                raise RuntimeError('A native reply can be finalized only once.')
            finalized[0]=True
            SERVER_HEALTH.complete(ticket)
            health=SERVER_HEALTH.finish(health_invoke,root,request,native_identity,ticket)
            if operation in {'recovery_package','recovery_end'}:return result
            original=copy.deepcopy(result)
            if provider is not None and hasattr(provider['attest'],'failure_reason'):
                result.setdefault('data',{})['native_confirmation_reason']=provider['attest'].failure_reason
                result['data']['native_confirmation_diagnostic']=dict(provider['attest'].diagnostic)
            elif operation=='prepare_context' and request.get('input_mode')=='human_confirmation' and not result.get('ok') and registration_diagnostic:
                result.setdefault('data',{})['native_confirmation_diagnostic']=registration_diagnostic
            if operation=='discover':
                result.setdefault('data',{}).update(native_mcp_confirmation_available=available,
                    native_confirmation_workflow='prepare_context_once',terminal_fallback_automatic=False,
                    native_form_ui_verified=False,native_confirmation_diagnostic=registration_diagnostic or {
                    'code':'native_form_capability_advertised','ui_displayed':'unknown',
                    'meaning':'The host advertises a form channel; this does not prove a form can be displayed or that a human has responded.'})
                if native_identity is not None:
                    result['data']['native_session_observation']={'host':'codex',
                        'host_session_key':'codex:'+native_identity['thread_id'],'turn_id':native_identity['turn_id'],
                        # The chat's main agent; its hooks use this ID. A task opened
                        # under another agent_id is a run those hooks never reach.
                        'main_agent_id':'root',
                        'source':'native_mcp_request_metadata','input_coverage':'identity_only_unverified'}
            if (claude_switch is not None and not claude_switch['active'] and
                    (operation=='discover' or (not result.get('ok') and
                     (result.get('error') or {}).get('code')=='CURRENT_REQUEST_CAPTURE_REQUIRED'))):
                # Why a Claude Code chat cannot save here, and how the person turns it on.
                result.setdefault('data',{})['claude_code_saving']={'active':False,
                    'reason':claude_switch['reason'],'how_to_turn_on':TURN_ON}
            effective=copy.deepcopy(request)
            if maximum_bytes is not None:
                effective['budget']={**(effective.get('budget') or {}),'max_bytes':maximum_bytes}
            result=deferred(attach_report(result,health,operation,effective))
            if maximum_bytes is not None:
                adapter=mdb._v61_adapter();module=adapter.core_module(mdb)
                if len(adapter.serialize(module,result).encode('utf-8'))>maximum_bytes:
                    # Only optional transport diagnostics are projected. Required
                    # intent, policies and context evidence remain byte-for-byte.
                    result=original
                    result.setdefault('data',{})['native_diagnostics_complete']=False
                    if health.get('state')=='unavailable':
                        result['data']['automatic_checkpointing']='unavailable'
                        reason=str(health.get('reason','unknown')).encode('utf-8')[:160].decode('utf-8','ignore')
                        result['data']['server_health_reason']=reason
                    if len(adapter.serialize(module,result).encode('utf-8'))>maximum_bytes:
                        raise RuntimeError('Mandatory response leaves no room for bounded native diagnostics.')
            return result
        scoped=dict(capabilities);scoped['recovery_response_finalize']=finalize
        try:
            result=invoke_v61(root,operation,request,scoped)
            return result if finalized[0] else finalize(result)
        finally:
            if not finalized[0]:SERVER_HEALTH.complete(ticket)
    result = await anyio.to_thread.run_sync(run_with_health)
    kick_background(root)   # 6.6.8 (F61): after the call's own work, never before it
    return result


# ── 7.3.0: the family search, through Project Memory Setup ──────────────────────────────
# This connection never opens another project's memory (7.2.1's fence stays). Its family tools hand the read to
# Project Memory Setup's family search (search-server/project_memory_family.py), which reads, read-only and in a
# worker per project, only what this project may read: its family, and separate projects the person allowed.

FAMILY_TIMEOUT_SECONDS = 120
FAMILY_REPLY_BYTES = 4 * 1024 * 1024


def family_refusal(code, message):
    return {'ok': False, 'status': 'not_read', 'read_only': True, 'commit_state': 'not_committed',
            'error': {'code': code, 'message': message}}


def setup_family_command():
    """[python, args...] for Project Memory Setup's family search on this computer, or None. From Setup's own state
    file (its current release), read as the Claude Code saving switch reads it; never from the project folder."""
    from memory_v651_standing_grant import setup_state_file, _read_private, _strict_json
    try:
        state_file = setup_state_file()
        if state_file is None:
            return None
        state = _strict_json(_read_private(state_file))
        version = state.get('product_version') if isinstance(state, dict) else None
        if not isinstance(version, str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
            return None
        data = state_file.parent.resolve()
        release = data / 'releases' / version
        python = release / 'python' / ('python.exe' if os.name == 'nt' else 'bin/python3')
        helper = release / 'app' / 'search-server' / 'project_memory_family.py'
        for path in (python, helper):
            real = path.resolve()
            if not real.is_file() or data not in real.parents:
                return None
        return [str(python), '-I', '-B', str(helper)]
    except (OSError, ValueError, TypeError, RuntimeError, UnicodeError):
        return None


async def family_call(project_root, request):
    """One family-search call for this project's chat; a plain refusal when Setup's family search is not there."""
    import asyncio
    try:
        root = resolve_project(project_root)
    except AccessDenied as error:
        return family_refusal('ROOT_DENIED', str(error))
    command = setup_family_command()
    if command is None:
        return family_refusal('FAMILY_UNAVAILABLE', 'Reading other projects needs Project Memory Setup 7.3.0 or later on '
                              'this computer. This project\'s own memory works as before (memory_search_saved).')
    body = json.dumps({'format': 1, 'reader': root, **request}, ensure_ascii=False).encode('utf-8')
    child = None
    try:
        child = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={key: value for key, value in os.environ.items() if not key.startswith('PROJECT_MEMORY_TEST')})
        out, _ = await asyncio.wait_for(child.communicate(body), FAMILY_TIMEOUT_SECONDS)
        if len(out) > FAMILY_REPLY_BYTES:
            return family_refusal('FAMILY_REPLY_TOO_LARGE', 'The family search reply was too large. Ask for less (max_bytes).')
        reply = json.loads(out.decode('utf-8'))
        return reply if isinstance(reply, dict) else family_refusal('FAMILY_UNAVAILABLE', 'The family search did not answer.')
    except asyncio.TimeoutError:
        return family_refusal('FAMILY_TIMEOUT', 'The family search took too long. Try again in a moment; nothing was changed.')
    except (OSError, ValueError, UnicodeError):
        return family_refusal('FAMILY_UNAVAILABLE', 'The family search did not answer. Nothing was changed.')
    finally:
        if child is not None and child.returncode is None:
            try:
                child.kill()
                await child.wait()
            except (OSError, ProcessLookupError):
                pass


def _register_family_tools(register):
    from mcp.types import ToolAnnotations
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    @register(name='memory_family', annotations=read, description=(
        '7.3: which memory this chat uses and its family. A project inside another project, or linked under it by hand '
        'on the control panel (linked_by_hand), is its child; inside a family, chats may read each other\'s memory, '
        'read-only (saving never crosses). Returns this project, its family (name, relation, folder), separate projects '
        'the person allowed it to read, and the other projects it could ask about. Read-only.'))
    async def memory_family(project_root: str | None = None) -> dict:
        return await family_call(project_root, {'operation': 'family'})

    @register(name='memory_family_search', annotations=read, description=(
        '7.3: search this project\'s family (parent, children, then further), read-only, after this project\'s own memory '
        '(memory_search_saved) did not have the answer. Each result names the project it came from: say so when you use '
        'it. query: what to look for. also: the same question in one or two more wordings (saved text often uses other '
        'words). intent: auto, conceptual, history, implementation or exact. max_bytes: 2,048 to '
        '65,536 for the whole reply. host_session_key (optional): this chat\'s, as the hook notice gives it.'))
    async def memory_family_search(query: str, intent: str = 'auto', max_bytes: int = 16000,
                                   host_session_key: str | None = None, project_root: str | None = None,
                                   also: list[str] | None = None) -> dict:
        return await family_call(project_root, {'operation': 'family_search', 'query': query, 'intent': intent,
                                                'max_bytes': max_bytes, 'chat': host_session_key,
                                                **({'also': also} if also else {})})

    @register(name='memory_project_search', annotations=read, description=(
        '7.3: search one other project by name or folder, read-only. Its family is read at once; a separate project is '
        'read only after the person allows it in Project Memory Setup or the control panel (once, or always for the two '
        'projects): until then this refuses with ASK_FIRST and records the ask. Then tell the person which project you '
        'think holds the answer and why; never ask them to type an approval in the chat. A private project is never read. '
        'also: the same question in one or two more wordings.'))
    async def memory_project_search(project: str, query: str, intent: str = 'auto', max_bytes: int = 16000,
                                    host_session_key: str | None = None, project_root: str | None = None,
                                    also: list[str] | None = None) -> dict:
        return await family_call(project_root, {'operation': 'project_search', 'project': project, 'query': query,
                                                'intent': intent, 'max_bytes': max_bytes, 'chat': host_session_key,
                                                **({'also': also} if also else {})})


def _register_v61_tools(register, compact=False):
    from memory_v65_meta_probe import register_probe
    register_probe(register)
    from functools import partial
    invoke=partial(invoke_native,compact_recovery=compact)
    if compact:
        from functools import wraps
        from mcp.types import CallToolResult, TextContent
        native_register=register
        def register(**metadata):
            def decorate(function):
                @wraps(function)
                async def wrapped(*args,**kwargs):
                    result=await function(*args,**kwargs)
                    adapter=mdb._v61_adapter()
                    text=adapter.serialize(adapter.core_module(mdb),result)
                    return CallToolResult(content=[TextContent(type='text',text=text)])
                return native_register(**metadata,structured_output=False)(wrapped)
            return decorate

    @register(name='memory_call', description='Project Memory API 1/2: call a typed operation with its strict JSON request. Use discover, migrate_project, task_open, task_claim/renew/release, context_reset, prepare_context, expand_records, memory_changes, commit_memory, checkpoint_task, resume_task, jobs_run/status/retry, operation_status or confirmed maintenance. Same core and receipts as CLI.')
    async def memory_call(operation: str, request: dict, project_root: str | None = None) -> dict:
        if operation in {'recovery_package','recovery_end'}:
            return await invoke(project_root, operation, request, compact_recovery=compact)
        return await invoke(project_root, operation, request)

    from mcp.types import ToolAnnotations
    @register(name='memory_search_saved',
              description='Search saved project knowledge using API 2 without a confirmation form, task creation, input capture or memory writes. Use for ordinary recall and semantic-search verification. Discover the exact project, epoch and worktree fingerprint first. Send also with every search: the same question in one or two other wordings. Results grant no mutation or recovered-intent authority.',
              annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                          idempotentHint=True, openWorldHint=False))
    async def memory_search_saved(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'search_memory', request)

    _register_family_tools(register)

    @register(name='memory_health_status',
              description='Read current host compatibility, hook activity and checkpoint health without writing, choosing a task, or confirming input. Supply the exact project_id, store_epoch, host_session_key and agent_id (discover returns them); task_run_id is optional. The native adapter supplies an omitted transport request_id. No native qualification is inferred.',
              annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                          idempotentHint=True, openWorldHint=False))
    async def memory_health_status(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'health_status', request)

    @register(name='memory_task_lease_status', description='Read this exact task lease owner, fence and expiry without writes, input capture or a mutation context.', annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def memory_task_lease_status(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'task_lease_status', request)

    @register(name='memory_task_lease', description='Claim, renew or release an exact observed task lease. Bookkeeping only: no input capture or source authority; new claims invalidate old contexts. Supply the observed owner and fence.')
    async def memory_task_lease(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'task_lease', request)

    @register(name='memory_consolidation_status', description='Read bounded pass and batch pointers for this exact task. No global latest task, input confirmation, new pass or source effect.',
              annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def memory_consolidation_status(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_status', request)

    @register(name='memory_consolidation_prior', description='Inspect an exact checkpoint for an earlier promotion. Verify its original receipt, record versions and follow-up effects without replaying it or adopting origins.',
              annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def memory_consolidation_prior(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_prior', request)

    @register(name='memory_consolidation_review_prior', description='Explicitly review up to ten origins against an earlier ordinary promotion: covered, not covered or unresolved. Covered items need exact saved versions and completed receipt follow-up. Writes working decisions only; no source replay or new source authority.')
    async def memory_consolidation_review_prior(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_review_prior', request)

    @register(name='memory_consolidation_retire', description='Retire one pass that lost its lease to a strictly newer current fence. Preserve its owner, intent, origins and pending batches. No source replay, effect reconciliation or transfer.')
    async def memory_consolidation_retire(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_retire', request)

    @register(name='memory_consolidation_begin', description='Freeze one task-leased pass under validated limits: default10 original items, configurable1..128, and1..3 batches. The begin receipt pins ceilings; this does not promote durable records.')
    async def memory_consolidation_begin(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_begin', request)

    @register(name='memory_consolidation_plan', description='Persist an immutable promotion batch and deterministic source operation ID within pinned and current pass limits. Requires current anchor, original item mappings and declared request outputs (or the pass\'s own output memory-tidy-up); creates no source records. memory_consolidation_disposition with promote or propose makes this call itself.')
    async def memory_consolidation_plan(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_plan', request)

    @register(name='memory_consolidation_repair', description='Inspect the exact batch operation receipt and reconcile working bookkeeping. Never repeats a source effect; does not establish follow-up completion.')
    async def memory_consolidation_repair(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_repair', request)

    @register(name='memory_consolidation_follow_up', description='Drain at most ten jobs for one authenticated promotion receipt, then verify exact saved record versions and follow-up effects. No source replay or new source authority.')
    async def memory_consolidation_follow_up(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_follow_up', request)

    @register(name='memory_consolidation_end', description='Close a tidy-up pass as done or deferred. The reply counts what the pass did with its notes (promoted, proposed, kept, dropped, left). Unconfirmed batches must be repaired first; existing task lease remains separately managed.')
    async def memory_consolidation_end(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_end', request)

    @register(name='memory_consolidation_disposition',
              description='Sort up to ten checkpoint notes of the open tidy-up pass. Per note: promote (save it as a lasting step, task or artifact), propose (save a decision or rule as proposed for the person; nothing here accepts one), or kept_provisional, rejected, superseded, conflict, undecided. For promote and propose the engine makes the guarded save and reads it back; the reply names the records and returns the new active_request_ref. Requires a stable operation ID and expected item revisions; an interrupted call is sent again with the same operation ID.')
    async def memory_consolidation_disposition(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_disposition', request)

    @register(name='memory_consolidation_queue',
              description='Read at most ten checkpoint notes that wait for sorting: this exact task\'s own (the default), or with source "history" the project\'s earlier notes that never became lasting memory, grouped when they say the same, most-said first. waiting_only true leaves out the notes that are sorted already. Read-only: no promotion, task creation or input confirmation.',
              annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def memory_consolidation_queue(request: dict, project_root: str | None = None) -> dict:
        return await invoke(project_root, 'consolidation_queue', request)

    @register(name='memory_recovery_package',
              description='Read provisional working progress and relevant saved records for an exact task and compaction episode. This development operation does not prepare a context or authorize memory writes.')
    async def memory_recovery_package(request: dict, project_root: str | None = None) -> dict:
        if not compact:
            return {'ok':False,'error':{'code':'CAPABILITY_UNAVAILABLE',
                'message':'Bounded recovery is unavailable for this response format; existing read-only recall remains available.'},
                'data':{'mutation_ready':False,'recovery_complete':False}}
        return await invoke(project_root, 'recovery_package', request, compact_recovery=True)

    @register(name='memory_recovery_end',
              description='Explicitly end accounting for an exact recovery episode and current request. Preserves spent and uncertain bytes, including after preparation. Stops further episode-tagged reads. Returns only a bounded control receipt; does not restore a baseline, confirm input, or permit memory writes.')
    async def memory_recovery_end(request: dict, project_root: str | None = None) -> dict:
        if not compact:
            return {'ok':False,'error':{'code':'CAPABILITY_UNAVAILABLE',
                'message':'Recovery control needs the registered compact response format.'},
                'data':{'mutation_ready':False,'recovery_complete':False}}
        return await invoke(project_root, 'recovery_end', request, compact_recovery=True)

    def bind(operation, name, description):
        async def call(request: dict, project_root: str | None = None) -> dict:
            return await invoke(project_root, operation, request)
        call.__name__ = name
        metadata = {'annotations':ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)} if operation=='watch_status' else {}
        register(name=name, description=description, **metadata)(call)

    for operation, name, description in [
        ('discover','memory_discover','Read versions, storage profile and actual runtime without creating or migrating storage. Supply request={api_version:2}; the native adapter supplies an omitted transport request_id. This does not create a task or confirm input.'),
        ('task_bind','memory_task_bind','Persist an explicit receipt-backed hook route; no input confirmation or source-write authority.'),
        ('task_binding_status','memory_task_binding_status','Inspect the exact hook route and compare-and-swap revision without mutation.'),
        ('task_open','memory_task_open','Open an explicit owned task run; then use task_bind to persist its native hook route.'),
        ('prepare_context','memory_prepare_context','Prepare a request-bound save context. Native current-turn captures use no form and never claim human confirmation. Use input_mode=human_confirmation only for an explicitly chosen human check. Ordinary recall uses memory_search_saved. Explicit recovery_episode_id plus exact task, generation and active_request_ref keeps recovery reads within the original remaining allowance after preparation.'),
        ('commit_memory','memory_commit','Atomically validate target versions, dependencies, required knowledge and ownership, then save typed revisions, receipt and recoverable jobs.'),
        ('checkpoint_task','memory_checkpoint_task','Save provisional task continuity and an owner-scoped receipt. With "remember" (1 to 10 facts, each a kind and a summary) the same call also saves what lasts: a step, a task or an artifact as a lasting record, a decision or a constraint as proposed for the person; nothing here accepts one.'),
        ('watch_status','memory_watch_status','Read the exact task checkpoint request and readback state without writes or input confirmation; does not certify native automatic saving.'),
        ('request_notice','memory_request_notice','Persist explicit portable metadata notice; does not claim native ingress or capture meaning.'),
        ('request_capture','memory_request_capture','Capture or steer exact current user intent from the explicit pending input set.'),
        ('request_select','memory_request_select','Explicitly select the current request with expected binding revision.'),
        ('request_plan_action','memory_request_plan_action','Reserve an exact action and stable effect identity before execution.'),
        ('request_progress','memory_request_progress','Record authenticated action evidence against the current request.'),
        ('request_transfer','memory_request_transfer','Explicitly offer or accept a current request between compatible tasks.'),
        ('request_complete','memory_request_complete','Validate exact completion evidence and final jobs. When consolidation is enabled, unresolved checkpoint origins require done or explicit deferred; done requires authenticated dispositions and readback.'),
        ('request_status','memory_request_status','Read current request and unresolved input without granting authority.'),
        ('resume_task','memory_resume_task','Recover captured current intent and fresh evidence; prepare a context before mutation.'),
        ('memory_changes','memory_changes','Read an integrity-checked change cursor. Changed required knowledge or dependencies require a fresh baseline.')]:
        bind(operation,name,description)


# ── MCP server ─────────────────────────────────────────────────────────────

ROOT_ARG_DOC = ('Absolute path to the project folder (the one containing '
                'project_memory/). Optional when the server is registered with a '
                'single root.')


def build_server(include_legacy=True):
    try:                                        # mcp >= 2.0
        from mcp.server import MCPServer as ServerClass
        api = '2'
    except ImportError:                         # mcp 1.x
        from mcp.server.fastmcp import FastMCP as ServerClass  # type: ignore
        api = '1'

    kwargs = {'name': 'project-memory-server'}
    if api == '2':
        kwargs['version'] = __version__
        kwargs['instructions'] = (
            'Project Memory 6.4.0 uses API 2 for schema8 current-request operations and two stores: durable source and provisional task continuity. '
            'Discover without mutation; migrate only with explicit authorization. Bind this chat, '
            'agent and worktree with task_open. Prepare complete context before source changes; '
            'never save with an incomplete, stale or revoked context ticket. Reuse the same '
            'operation ID and identical request after uncertainty; inspect the receipt. '
            'Checkpoint meaningful progress no later than five tool calls. After context loss '
            'call context_reset, resume_task and prepare_context. Required knowledge is complete '
            'even when optional evidence is budgeted. Provider jobs run only when jobs_run is '
            'called or wait_for=follow_up is requested. Load the skill reference for JSON shapes.')
    server = ServerClass(**kwargs)
    t = server.tool
    try:
        from mcp.types import CallToolResult
        compact = CallToolResult is not None and ServerClass.__module__.startswith('mcp.')
    except ImportError:
        compact = False
    from functools import partial
    SERVER_HEALTH.startup(partial(invoke_v61, capabilities={}), ALLOWED_ROOTS)
    _register_v61_tools(t, compact=compact)
    if not include_legacy:
        log(f'using mcp SDK API v{api}.x; compact 6.1 tool catalog')
        return server

    @t(name='memory_boot',
       description='Load session context at the start of a conversation: latest session, '
                   'recent steps, active tasks, INDEX validation, file drift and the '
                   'active retrieval tier. Also reports whether the folder needs a '
                   'one-time upgrade (it never performs one).')
    def memory_boot(project_root: str | None = None,
                    boot_load_steps: int | None = None,
                    repair_index: bool = True,
                    host: str | None = None,
                    host_session_id: str | None = None,
                    agent_id: str | None = None,
                    agent_type: str | None = None,
                    model: str | None = None) -> dict:
        state = upgrade_state(project_root)
        if not state['database_exists']:
            return {'ok': False, 'database_exists': False,
                    'needs_upgrade': True,
                    'consent_question': state['consent_question'],
                    'next_step': 'Ask the user, then call memory_upgrade(confirmed=true).'}
        require_db(project_root)
        result = invoke(project_root, 'boot', boot_load_steps=boot_load_steps,
                        no_repair_index=not repair_index, host=host,
                        host_session_id=host_session_id, agent_id=agent_id,
                        agent_type=agent_type, model=model)
        result['upgrade'] = state
        return result

    @t(name='memory_new_session',
       description='Open a new session row and return its id. Call this at the user\'s '
                   'first meaningful action, not at boot — memory_add_step does it for '
                   'you if you forget.')
    def memory_new_session(project_root: str | None = None) -> dict:
        require_db(project_root)
        return invoke(project_root, 'new_session')

    @t(name='memory_add_step',
       description='Record one meaningful action. ALWAYS pass 3-6 comma-separated tags '
                   '(synonyms and domain words a future search might use) — that is what '
                   'makes recall work. Pass files for every file touched; their hashes '
                   'power drift detection. Opens a session automatically if none is open. '
                   'Types: implementation, decision, task_update, reflection, human_edit, '
                   'maintenance, session_summary, setup.')
    def memory_add_step(type: str, summary: str, project_root: str | None = None,
                        details: str | None = None, files: str | None = None,
                        task: str | None = None, decision: str | None = None,
                        tags: str | None = None, host: str | None = None,
                        host_session_id: str | None = None,
                        agent_id: str | None = None,
                        agent_type: str | None = None,
                        model: str | None = None) -> dict:
        require_db(project_root)
        opened = None
        r = invoke(project_root, 'add_step', type=type, summary=summary, details=details,
                   files=files, task=task, decision=decision, tags=tags,
                   host=host, host_session_id=host_session_id, agent_id=agent_id,
                   agent_type=agent_type, model=model)
        if r['rc'] != 0 and 'No open session' in r['stderr']:
            s = invoke(project_root, 'new_session')
            opened = s['stdout'].strip()
            r = invoke(project_root, 'add_step', type=type, summary=summary,
                       details=details, files=files, task=task, decision=decision,
                       tags=tags, host=host, host_session_id=host_session_id,
                       agent_id=agent_id, agent_type=agent_type, model=model)
        if opened:
            r['session_opened'] = opened
        r['step_id'] = r['stdout'].strip() if r['ok'] else None
        return r

    @t(name='memory_upsert_task',
       description='Create or update a task. Omit id to create — the script assigns '
                   'TASK-NNNN and returns it; never invent an id. Pass id to update.')
    def memory_upsert_task(status: str, summary: str, project_root: str | None = None,
                           id: str | None = None, tags: str | None = None,
                           index_visibility: str | None = None,
                           index_group: str | None = None,
                           host: str | None = None,
                           host_session_id: str | None = None,
                           agent_id: str | None = None,
                           agent_type: str | None = None,
                           model: str | None = None) -> dict:
        require_db(project_root)
        return invoke(project_root, 'upsert_task', status=status, summary=summary,
                      id=id, tags=tags, index_visibility=index_visibility,
                      index_group=index_group, host=host,
                      host_session_id=host_session_id, agent_id=agent_id,
                      agent_type=agent_type, model=model)

    @t(name='memory_upsert_decision',
       description='Create or update a decision, with the rationale. Omit id to create.')
    def memory_upsert_decision(status: str, summary: str,
                               project_root: str | None = None,
                               rationale: str | None = None, id: str | None = None,
                               tags: str | None = None,
                               index_visibility: str | None = None,
                               index_group: str | None = None,
                               host: str | None = None,
                               host_session_id: str | None = None,
                               agent_id: str | None = None,
                               agent_type: str | None = None,
                               model: str | None = None) -> dict:
        require_db(project_root)
        return invoke(project_root, 'upsert_decision', status=status, summary=summary,
                      rationale=rationale, id=id, tags=tags,
                      index_visibility=index_visibility, index_group=index_group,
                      host=host, host_session_id=host_session_id, agent_id=agent_id,
                      agent_type=agent_type, model=model)

    @t(name='memory_upsert_artifact',
       description='Register a deliverable the user might want to find later (document, '
                   'deck, code file, export). Omit id to create.')
    def memory_upsert_artifact(path: str, project_root: str | None = None,
                               description: str | None = None, id: str | None = None,
                               tags: str | None = None,
                               index_visibility: str | None = None,
                               index_group: str | None = None,
                               host: str | None = None,
                               host_session_id: str | None = None,
                               agent_id: str | None = None,
                               agent_type: str | None = None,
                               model: str | None = None) -> dict:
        require_db(project_root)
        return invoke(project_root, 'upsert_artifact', path=path,
                      description=description, id=id, tags=tags,
                      index_visibility=index_visibility, index_group=index_group,
                      host=host, host_session_id=host_session_id, agent_id=agent_id,
                      agent_type=agent_type, model=model)

    @t(name='memory_search',
       description='Hybrid ranked search across everything ever logged. EXPAND THE QUERY '
                   'with synonyms first — "how do we handle passwords" should be searched '
                   'as "password auth login credentials hashing". Use this before telling '
                   'the user you do not remember something. scope: all|steps|tasks|'
                   'decisions|artifacts. tier: auto|fts|like|vector (leave on auto).')
    def memory_search(query: str, project_root: str | None = None,
                      scope: str = 'all', limit: int = 20, tier: str = 'auto') -> dict:
        require_db(project_root)
        return invoke(project_root, 'search', query=query, scope=scope, limit=limit,
                      tier=tier)

    @t(name='memory_end_session',
       description='Close the current session at wrap-up, optionally recording the path '
                   'of the session summary written under project_memory/SUMMARIES/.')
    def memory_end_session(project_root: str | None = None,
                           summary_path: str | None = None,
                           snapshot_bullets: list[str] | None = None,
                           snapshot_as_of_step_id: str | None = None) -> dict:
        require_db(project_root)
        if snapshot_bullets is None:
            if snapshot_as_of_step_id is not None:
                raise ValueError(
                    'snapshot_as_of_step_id requires snapshot_bullets'
                )
            return invoke(project_root, 'end_session', summary_path=summary_path)
        payload = {
            'bullets': snapshot_bullets,
            'as_of_step_id': snapshot_as_of_step_id,
        }
        with json_payload_file(project_root, payload, '.index-snapshot-') as path:
            return invoke(project_root, 'end_session', summary_path=summary_path,
                          snapshot_from_json=path)

    @t(name='memory_healthcheck',
       description='Verify the memory system: integrity, schema version, tables, FTS '
                   'sync, active retrieval tier, INDEX budget and pointers, orphaned '
                   'sessions, backup and lock hygiene, file drift, and possible '
                   'portable checkpoints stranded while native hooks were active.')
    def memory_healthcheck(project_root: str | None = None,
                           repair_index: bool = False) -> dict:
        require_db(project_root)
        return invoke(project_root, 'healthcheck', repair_index=repair_index)

    @t(name='memory_reindex',
       description='Rebuild search indexes. what="fts" after rows were written by an '
                   'older script, "embeddings" to backfill vectors when tier 2 becomes '
                   'available, "both" for everything. Safe to interrupt and re-run.')
    def memory_reindex(project_root: str | None = None, what: str = 'fts') -> dict:
        require_db(project_root)
        if what not in ('fts', 'embeddings', 'both'):
            raise ValueError('what must be one of: fts, embeddings, both')
        results = {}
        if what in ('fts', 'both'):
            results['fts'] = invoke(project_root, 'reindex_fts')
        if what in ('embeddings', 'both'):
            results['embeddings'] = invoke(project_root, 'reindex_embeddings')
        return {'ok': all(r['ok'] for r in results.values()), 'results': results}

    @t(name='memory_close_orphans',
       description='Close every open session except the current one, each at its own '
                   'last step\'s timestamp. Use when healthcheck reports orphaned open '
                   'sessions — old folders often arrive with a pile of them. Log a '
                   'maintenance step afterwards.')
    def memory_close_orphans(project_root: str | None = None) -> dict:
        require_db(project_root)
        return invoke(project_root, 'close_orphans')

    @t(name='memory_rebuild_index',
       description='Preview the exact INDEX v2 Markdown on stdout. This is read-only: '
                   'it never writes INDEX.md or durable state. Use memory_refresh_index '
                   'for atomic writeback and projection metadata updates.')
    def memory_rebuild_index(project_root: str | None = None) -> dict:
        require_db(project_root)
        return invoke(project_root, 'rebuild_index')

    @t(name='memory_refresh_index',
       description='Atomically refresh INDEX.md from durable SQLite state. By default '
                   'this is a no-op when the projection is provably current; force=true '
                   'regenerates it anyway.')
    def memory_refresh_index(project_root: str | None = None,
                             force: bool = False) -> dict:
        require_db(project_root)
        return invoke(project_root, 'refresh_index', force=force)

    @t(name='memory_set_index_snapshot',
       description='Store a curated State Snapshot and atomically refresh INDEX.md. '
                   'Pass 1-20 meaningful one-line bullets, optionally as of an existing '
                   'step. Set clear=true to delete the curated snapshot and use the '
                   'generated fallback.')
    def memory_set_index_snapshot(snapshot_bullets: list[str] | None = None,
                                  as_of_step_id: str | None = None,
                                  clear: bool = False,
                                  project_root: str | None = None,
                                  host: str | None = None,
                                  host_session_id: str | None = None,
                                  agent_id: str | None = None,
                                  agent_type: str | None = None,
                                  model: str | None = None) -> dict:
        require_db(project_root)
        if clear:
            if snapshot_bullets or as_of_step_id:
                raise ValueError(
                    'clear cannot be combined with snapshot_bullets or as_of_step_id'
                )
            return invoke(
                project_root, 'set_index_snapshot', clear=True, host=host,
                host_session_id=host_session_id, agent_id=agent_id,
                agent_type=agent_type, model=model,
            )
        payload = {'bullets': snapshot_bullets, 'as_of_step_id': as_of_step_id}
        with json_payload_file(project_root, payload, '.index-snapshot-') as path:
            return invoke(
                project_root, 'set_index_snapshot', from_json=path, host=host,
                host_session_id=host_session_id, agent_id=agent_id,
                agent_type=agent_type, model=model,
            )

    @t(name='memory_set_index_policy',
       description='Set sparse INDEX visibility/group policy for one task, decision, '
                   'or artifact. At least one mutation is required. visibility is '
                   'auto|pinned|hidden; clear_group and group_name are exclusive.')
    def memory_set_index_policy(kind: str, ref_id: str,
                                visibility: str | None = None,
                                group_name: str | None = None,
                                clear_group: bool = False,
                                project_root: str | None = None) -> dict:
        require_db(project_root)
        if kind not in ('task', 'decision', 'artifact'):
            raise ValueError('kind must be task, decision, or artifact')
        if visibility not in (None, 'auto', 'pinned', 'hidden'):
            raise ValueError('visibility must be auto, pinned, or hidden')
        if clear_group and group_name is not None:
            raise ValueError('clear_group cannot be combined with group_name')
        if visibility is None and group_name is None and not clear_group:
            raise ValueError('at least one policy mutation is required')
        return invoke(project_root, 'set_index_policy', kind=kind, id=ref_id,
                      visibility=visibility, group=group_name,
                      clear_group=clear_group)

    @t(name='memory_checkpoint',
       description='Save a redacted provisional semantic checkpoint. The payload must '
                   'include objective, current_subtask, exact_next_action, '
                   'last_completed, user_constraints, working_files, evidence, '
                   'provisional_hypotheses, open_questions, active_task_ids, and '
                   'relevant_decision_ids. This is not durable history. If host or '
                   'host_session_id is supplied, both are required. With native '
                   'evidence, an omitted or ambiguous identity is rejected with rc=6 '
                   'instead of falling back to portable.')
    def memory_checkpoint(payload: dict, trigger: str,
                          project_root: str | None = None,
                          host: str | None = None,
                          host_session_id: str | None = None,
                          host_turn_id: str | None = None,
                          agent_id: str | None = None,
                          agent_type: str | None = None,
                          model: str | None = None,
                          idempotency_key: str | None = None) -> dict:
        require_db(project_root)
        with json_payload_file(project_root, payload, '.checkpoint-') as path:
            return invoke(
                project_root, 'checkpoint', from_json=path, trigger=trigger,
                host=host, host_session_id=host_session_id,
                host_turn_id=host_turn_id, agent_id=agent_id,
                agent_type=agent_type, model=model,
                idempotency_key=idempotency_key
            )

    @t(name='memory_rebind_checkpoint',
       description='Recover a checksum-verified checkpoint stranded under a portable '
                   'session by cloning it to one explicitly selected non-portable '
                   'host/session/agent. The source row is never rewritten. The default '
                   'is a dry run; call again with confirm=true only after reviewing the '
                   'plan. The confirmed clone requires memory_resume in the destination.')
    def memory_rebind_checkpoint(checkpoint_id: str, host: str,
                                 host_session_id: str,
                                 project_root: str | None = None,
                                 agent_id: str | None = None,
                                 agent_type: str | None = None,
                                 model: str | None = None,
                                 confirm: bool = False) -> dict:
        require_db(project_root)
        return invoke(
            project_root, 'rebind_checkpoint', checkpoint_id=checkpoint_id,
            host=host, host_session_id=host_session_id, agent_id=agent_id,
            agent_type=agent_type, model=model, dry_run=not confirm,
            confirm=confirm,
        )

    @t(name='memory_resume',
       description='Return the bounded semantic recovery capsule for a host session and '
                   'agent after importing emergency snapshots and reconciling files and '
                   'Git. Reading it does not clear resume_required.')
    def memory_resume(project_root: str | None = None,
                      host: str | None = None,
                      host_session_id: str | None = None,
                      agent_id: str | None = None,
                      format: str = 'markdown',
                      max_chars: int | None = None) -> dict:
        require_db(project_root)
        if format not in ('markdown', 'json'):
            raise ValueError('format must be markdown or json')
        return invoke(project_root, 'resume', host=host,
                      host_session_id=host_session_id, agent_id=agent_id,
                      format=format, max_chars=max_chars)

    @t(name='memory_compaction_event',
       description='Record a pre, post, or recovered compaction lifecycle event using '
                   'the shared fail-open continuity implementation. Duplicate event '
                   'keys do not increment generation twice.')
    def memory_compaction_event(phase: str, trigger: str, payload: dict,
                                project_root: str | None = None,
                                compact_summary_file: str | None = None,
                                idempotency_key: str | None = None,
                                host: str | None = None,
                                host_session_id: str | None = None,
                                agent_id: str | None = None,
                                agent_type: str | None = None,
                                model: str | None = None) -> dict:
        require_db(project_root)
        if phase not in ('pre', 'post', 'recovered'):
            raise ValueError('phase must be pre, post, or recovered')
        if trigger not in ('manual', 'auto', 'unknown'):
            raise ValueError('trigger must be manual, auto, or unknown')
        summary_path = allowed_file(project_root, compact_summary_file)
        with json_payload_file(project_root, payload, '.compaction-') as path:
            return invoke(
                project_root, 'compaction_event', phase=phase, trigger=trigger,
                from_json=path, compact_summary_file=summary_path,
                idempotency_key=idempotency_key, host=host,
                host_session_id=host_session_id, agent_id=agent_id,
                agent_type=agent_type, model=model
            )

    @t(name='memory_promote_checkpoint',
       description='Idempotently promote explicitly classified checkpoint items into '
                   'durable memory. Every item needs a stable item_key and 3-6 tags; '
                   'task, decision, and artifact items may also carry index_visibility '
                   'and index_group. Provisional hypotheses are never inferred as '
                   'decisions.')
    def memory_promote_checkpoint(promotion_plan: dict,
                                  project_root: str | None = None) -> dict:
        require_db(project_root)
        with json_payload_file(project_root, promotion_plan, '.promotion-') as path:
            return invoke(project_root, 'promote_checkpoint', from_json=path)

    @t(name='memory_continuity_status',
       description='Report current checkpoint, age, tool gap, checkpoint-due flag, '
                   'resume marker, generation, pending emergency files, projection '
                   'checksum, workspace drift, active sessions, and promotion state.')
    def memory_continuity_status(project_root: str | None = None,
                                 host: str | None = None,
                                 host_session_id: str | None = None,
                                 agent_id: str | None = None) -> dict:
        require_db(project_root)
        return invoke(project_root, 'continuity_status', host=host,
                      host_session_id=host_session_id, agent_id=agent_id)

    @t(name='memory_upgrade',
       description='Initialise a new memory database, or upgrade an old folder to the '
                   'current schema (backup first, additive-only, nothing lost). '
                   'REQUIRES CONSENT: call with confirmed=false to get the exact question '
                   'to ask the user, and only call again with confirmed=true after they '
                   'say yes. Never upgrade a folder on your own initiative.')
    def memory_upgrade(project_root: str | None = None, confirmed: bool = False,
                       adopt_index_defaults: bool = False) -> dict:
        state = upgrade_state(project_root)
        if state.get('database_is_newer_than_server'):
            return {'ok': False, 'state': state,
                    'error': 'This database is newer than the server. Update the server '
                             'rather than downgrading the data.'}
        if not state['needs_upgrade'] and not adopt_index_defaults:
            return {'ok': True, 'state': state, 'performed': False,
                    'message': 'Already current. Nothing to do.'}
        if not confirmed:
            return {'ok': True, 'state': state, 'performed': False,
                    'consent_required': True,
                    'consent_question': state['consent_question'],
                    'next_step': 'Ask the user this as a yes/no question. If they agree, '
                                 'call memory_upgrade again with confirmed=true.'}
        r = invoke(project_root, 'upgrade',
                   adopt_index_defaults=adopt_index_defaults)
        r['performed'] = bool(r['ok'] or r.get('durable_committed') is True)
        try:
            r['state_after'] = upgrade_state(project_root)
        except Exception as error:
            r['state_after'] = None
            r.setdefault('warnings', []).append({
                'code': 'POSTFLIGHT_FAILED',
                'message': mdb._clip(mdb.redact_text(str(error)), 500),
                'recovery': 'Inspect upgrade status separately; do not repeat a committed upgrade.'
            })
        return r

    log(f'using mcp SDK API v{api}.x')
    return server


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog='project-memory-server',
        description='MCP server exposing Project Memory operations with direct file access.')
    p.add_argument('--root', action='append', default=[], metavar='PATH',
                   help='Allow this project root (repeatable). Required.')
    p.add_argument('--no-direct-io', action='store_true',
                   help='Use the sandbox-safe copy-writeback path instead of WAL.')
    p.add_argument('--legacy-tools', action='store_true', help='Also expose the 22 compatibility tools; schema 7 writers still require core validation.')
    p.add_argument('--version', action='version',
                   version=f'%(prog)s {__version__} (memory_db {mdb.SKILL_VERSION}, '
                           'durable schema 8, continuity schema 3)')
    p.add_argument('--selftest', action='store_true',
                   help='Print resolved configuration and exit (no MCP, no stdio).')
    a = p.parse_args(argv)

    global DIRECT_IO
    DIRECT_IO = False if a.no_direct_io else (mdb.direct_io_enabled(None) if 'MEMORY_DIRECT_IO' in os.environ else None)

    roots = list(a.root)
    env_roots = os.environ.get('MEMORY_PROJECT_ROOTS')
    if env_roots:
        roots.extend(r for r in env_roots.split(os.pathsep) if r.strip())

    seen = []
    for r in roots:
        real = os.path.realpath(os.path.expanduser(r))
        if real not in seen:
            seen.append(real)
    ALLOWED_ROOTS[:] = seen

    if a.selftest:
        import json
        print(json.dumps({'version': __version__, 'memory_db': mdb.SKILL_VERSION,
                          'schema': '8', 'direct_io': DIRECT_IO,
                          'continuity_schema': '3',
                          'adapter_mode': 'native-hooks',
                          'allowed_roots': ALLOWED_ROOTS}, indent=2))
        return 0

    if not ALLOWED_ROOTS:
        log('ERROR: no project roots allowed. Start with --root /path/to/project '
            '(or set MEMORY_PROJECT_ROOTS). Refusing to run without an allowlist.')
        return 64

    for r in ALLOWED_ROOTS:
        if not os.path.isdir(r):
            log(f'WARNING: allowed root does not exist yet: {r}')

    log(f'v{__version__} · memory_db {mdb.SKILL_VERSION} · '
        'durable schema 8 · continuity schema 3 · '
        f'io={"store profile" if DIRECT_IO is None else "direct (WAL)" if DIRECT_IO else "offline-copy"} · '
        f'roots={ALLOWED_ROOTS}')
    build_server(include_legacy=a.legacy_tools).run('stdio')
    return 0


if __name__ == '__main__':
    sys.exit(main())
