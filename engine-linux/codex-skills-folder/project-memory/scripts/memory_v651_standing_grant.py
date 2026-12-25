# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Saving under a person's standing per-project grant (Cowork, Claude Code, OpenClaw), without a form.

Project Memory Setup on the host records the grant in its own activation registry.
The trusted host-side connector (the Cowork connector outside the VM, from 6.6.2 the
project's Claude Code memory server, and from 7.7.0 the same host-side connector in
its OpenClaw mode) reads it again on every call and
registers this observer only while the grant is active. The model can request
saves but can never create, extend or widen a grant: nothing here reads
model-supplied JSON as authority. The grant binds no human confirmation
(current_input_confirmed stays false) and is not an approval: accepting or
changing operative knowledge still needs a separate attributable approval, which
this path never supplies. Each grant covers only its own host's chats.
"""
import copy
import hashlib
import json
from pathlib import Path
import re

MODE = 'cowork_standing_grant'
CLAUDE_CODE_MODE = 'claude_code_standing_grant'
OPENCLAW_MODE = 'openclaw_standing_grant'
# Coverage mode -> the only chats a grant of that mode covers, and its name for people.
HOSTS = {MODE: ('cowork:', 'Cowork'), CLAUDE_CODE_MODE: ('claude-code:', 'Claude Code'),
         OPENCLAW_MODE: ('openclaw:', 'OpenClaw')}
MODES = frozenset(HOSTS)
ADAPTERS = {MODE: 'cowork-standing-grant-v1', CLAUDE_CODE_MODE: 'claude-code-standing-grant-v1',
            OPENCLAW_MODE: 'openclaw-standing-grant-v1'}
UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_grant(grant):
    require(type(grant) is dict and set(grant) == {'grant_id', 'granted_ms'}, 'Invalid standing grant.')
    require(type(grant['grant_id']) is str and UUID.fullmatch(grant['grant_id']) is not None, 'Invalid standing grant ID.')
    require(type(grant['granted_ms']) is int and 0 < grant['granted_ms'] < 2**53, 'Invalid standing grant time.')
    return {'grant_id': grant['grant_id'], 'granted_ms': grant['granted_ms']}


def validate_mode(mode):
    require(type(mode) is str and mode in MODES, 'Unknown standing grant mode.')
    return mode


def off_message(mode):
    """What to say when a save prepared under this kind of grant is refused."""
    name = HOSTS[validate_mode(mode)][1]
    return (f'{name} saving is off for this project, or its grant changed. Turn it on in Project Memory Setup, '
            'then prepare a fresh context.')


def coverage_basis(challenge, grant, mode=MODE):
    grant = validate_grant(grant)
    prefix, name = HOSTS[validate_mode(mode)]
    require(type(challenge.get('host_session_key')) is str and challenge['host_session_key'].startswith(prefix),
            f'A standing {name} grant covers only {name} chats.')
    keys = ('project_id', 'store_epoch', 'host_session_key', 'agent_id', 'task_run_id',
            'worktree_id', 'context_generation', 'input_revision', 'binding_revision',
            'selected_request_ref', 'snapshot_sha256', 'invocation_nonce')
    return {'format': 1, 'mode': mode, 'grant': grant,
            'basis': {k: copy.deepcopy(challenge[k]) for k in keys},
            'saved_request_sha256': digest(challenge['saved_request']),
            'coverage': 'standing_project_grant_captured_request_unseen_input_unverified'}


def validate_coverage(coverage, challenge):
    require(type(coverage) is dict, 'Missing standing-grant observation.')
    require(canonical(coverage) == canonical(coverage_basis(challenge, coverage.get('grant'), coverage.get('mode'))),
            'Standing-grant observation changed binding, scope or invocation.')
    return digest(coverage)


def registration(grant, mode=MODE):
    """The trusted host-side connector's observer for one call; never model-supplied."""
    grant = validate_grant(grant)
    mode = validate_mode(mode)
    state = None

    def observe(challenge):
        nonlocal state
        coverage = coverage_basis(challenge, grant, mode)
        revision = validate_coverage(coverage, challenge)
        if challenge['phase'] == 'initial':
            require(state is None, 'Standing-grant observation cannot be replayed.')
            state = revision
        else:
            require(challenge['phase'] == 'final' and state == revision, 'Standing-grant observation is stale.')
        return {'challenge_sha256': digest(challenge), 'current_input_confirmed': False,
                'current_request_bound': True, 'coverage_revision': revision, 'host_coverage': coverage}

    return {'adapter_id': ADAPTERS[mode],
            'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'coverage': mode, 'attest': observe}


def active_mode(core):
    """The kind of grant the trusted connector registered for this call (Cowork when unnamed)."""
    mode = getattr(core, 'standing_grant_mode', None)
    return mode if mode in MODES else MODE


def require_active(core, confirmation):
    """A save prepared under a grant needs that same grant, for the same host, to be active now."""
    active = getattr(core, 'standing_grant', None)
    saved = confirmation.get('grant')
    return (type(active) is dict and type(saved) is dict and active.get('grant_id') == saved.get('grant_id')
            and confirmation.get('coverage') == active_mode(core))


# ── 6.6.2: the Claude Code switch, read by the project's own memory server ──────
# Setup keeps the switch in its private state file in the person's home folder,
# never in the project (Claude Code can edit project files). The server reads it
# again on every call, so turning it off stops the next save. Anything unexpected
# reads as "off" (fail closed); the reason is reported, never the file's content.

SETUP_STATE_MAX_BYTES = 8 * 1024 * 1024
TURN_ON = ('Turn on "Claude Code may save without asking" for this project in Project Memory Setup '
           '(Claude Code saving), then prepare a fresh context.')
OPENCLAW_TURN_ON = ('Turn on "OpenClaw may save without asking" for this project in Project Memory Setup '
                    '(OpenClaw saving), then prepare a fresh context.')


def setup_state_file(platform=None, home=None, environ=None):
    """Project Memory Setup's state file for this account, or None where Setup does not run."""
    import os
    import sys
    platform = sys.platform if platform is None else platform
    if home is None:
        if os.name == 'nt':
            home = Path.home()
        else:
            # The account's own home folder, not $HOME from the launching configuration.
            import pwd
            home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    home = Path(home)
    if platform == 'darwin':
        return home / 'Library/Application Support/Project Memory/installation.json'
    if platform == 'win32':
        environ = os.environ if environ is None else environ
        return Path(environ.get('LOCALAPPDATA', str(home / 'AppData/Local'))) / 'Project Memory/installation.json'
    if platform.startswith('linux'):
        # Linux: Setup keeps its data in the account's own ~/.local/share, never where XDG_DATA_HOME points, so
        # Setup and every process that reads the switch (each with its own environment) agree on one place.
        return home / '.local/share/Project Memory/installation.json'
    return None


def _strict_json(raw):
    def pairs(items):
        out = {}
        for key, value in items:
            require(key not in out, 'Duplicate Setup state key.')
            out[key] = value
        return out

    def constant(_):
        raise ValueError('Nonfinite Setup state value.')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=constant)


def _read_private(path):
    """The whole file, only if it is this account's own regular, unlinked, unshared file."""
    import os
    import stat
    text = os.fspath(path)
    require(Path(text).is_absolute() and '\0' not in text, 'Setup state path must be absolute.')
    for parent in (Path(text), *Path(text).parents):
        require(not parent.is_symlink(), 'Linked Setup state locations are not admitted.')
    before = os.lstat(text)
    require(stat.S_ISREG(before.st_mode) and before.st_size <= SETUP_STATE_MAX_BYTES, 'Setup state must be a bounded regular file.')
    if os.name != 'nt':
        require(before.st_uid == os.getuid() and not before.st_mode & 0o022 and before.st_nlink == 1,
                'Setup state must belong to this account and exclude other writers.')
    with os.fdopen(os.open(text, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)), 'rb') as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(SETUP_STATE_MAX_BYTES + 1)
        after = os.fstat(stream.fileno())

    def identity(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
    require(len(raw) <= SETUP_STATE_MAX_BYTES and identity(opened) == identity(before) == identity(after),
            'Setup state changed while it was read.')
    return raw


def claude_code_switch(project_root, state_file=None):
    """{'active': True, 'grant': {...}} while Setup's Claude Code switch is on for exactly this project.

    Otherwise {'active': False, 'reason': <short code>}. Never raises; never returns file content.
    """
    return _switch(project_root, state_file, 'claude-code', 'claude_code_grant', 'project_not_set_up_for_claude_code')


def openclaw_switch(project_root, state_file=None):
    """7.7.0: the same for "OpenClaw may save without asking" (Setup's field openclaw_grant), read by the host-side
    connector in its OpenClaw mode on every call. A grant of its own: no other app's switch covers OpenClaw chats."""
    return _switch(project_root, state_file, 'openclaw', 'openclaw_grant', 'project_not_set_up_for_openclaw')


def _switch(project_root, state_file, host, field, not_set_up):
    import os
    try:
        path = setup_state_file() if state_file is None else Path(state_file)
        if path is None:
            return {'active': False, 'reason': 'setup_not_supported_on_this_system'}
        try:
            raw = _read_private(path)
        except FileNotFoundError:
            return {'active': False, 'reason': 'setup_state_missing'}
        state = _strict_json(raw)
        require(type(state) is dict and type(state.get('projects')) is dict, 'Setup state has no project list.')
        named = os.path.normcase(os.path.realpath(os.fspath(project_root)))
        matches = [entry for key, entry in state['projects'].items()
                   if type(key) is str and os.path.normcase(key) == named]
        if len(matches) != 1 or type(matches[0]) is not dict:
            return {'active': False, 'reason': 'project_not_set_up_in_setup'}
        entry = matches[0]
        if type(entry.get('hosts')) is not list or host not in entry['hosts']:
            return {'active': False, 'reason': not_set_up}
        value = entry.get(field)
        if type(value) is not dict or value.get('state') != 'active':
            return {'active': False, 'reason': 'switch_off'}
        grant = validate_grant({'grant_id': value.get('grant_id'), 'granted_ms': value.get('granted_ms')})
        return {'active': True, 'grant': grant}
    except (OSError, ValueError, UnicodeError, RecursionError, TypeError, KeyError):
        return {'active': False, 'reason': 'setup_state_unreadable'}
