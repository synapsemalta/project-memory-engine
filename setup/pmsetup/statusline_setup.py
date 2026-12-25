# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Reviewable status-line settings, immutable chaining descriptor and ownership.

An existing shell command needs an explicitly selected matching shell argv.
Neither PATH guesses nor the status-line JSON select an interpreter for it.
"""
from __future__ import annotations
import copy
import hashlib
import json
from pathlib import Path
from . import settings_fragments as fragments
from .system import SetupError, plain, write_json

HOST = 'claude-code'
FRAGMENT = 'claude-code-statusline'


def verify_release(loc, state):
    from . import APPLICATION_FILES, VERSION
    from .readiness import check_installer_version
    from .statusline_dispatch import bounded_file
    check_installer_version(state, VERSION)
    expected = {p.relative_to(loc.bundle).as_posix(): hashlib.sha256(bounded_file(p, 8*1024*1024)).hexdigest()
                for p in (loc.bundle/'pmsetup').glob('*.py')}
    expected.update({name: hashlib.sha256(bounded_file(loc.bundle/name, 8*1024*1024)).hexdigest()
                     for name in APPLICATION_FILES})
    try:
        from .adapter_inventory import verify_application
        expected=verify_application(loc,expected)
        if not loc.interpreter.is_file():
            raise ValueError('The installed interpreter is missing.')
    except (OSError, ValueError, SetupError) as error:
        raise SetupError('STATUSLINE_RELEASE_REQUIRED', 'Install and verify this setup release before changing the status line.',
                         'Keep the existing command and runtime. The status-line helper must belong to the installed release.') from error
    return hashlib.sha256(json.dumps(expected,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def shell_prefix(value, system):
    if (type(value) is not list or not 2 <= len(value) <= 8 or
            any(type(x) is not str or '\0' in x or len(x) > 8192 for x in value)):
        raise SetupError('STATUSLINE_SHELL', 'A bounded explicit shell argv is required.')
    # Judge the path by the selected system's rules, not the inspecting host's, so
    # cross-platform build fixtures get the same answer as the real host.
    from pathlib import PurePosixPath, PureWindowsPath
    path = PureWindowsPath(value[0]) if system == 'Windows' else PurePosixPath(value[0])
    if not path.is_absolute():
        raise SetupError('STATUSLINE_SHELL', 'Select the absolute host shell executable.')
    name = path.name.lower()
    if name in {'bash', 'zsh', 'bash.exe', 'zsh.exe'}:
        allowed = value[1:] in (['-c'], ['-lc'], ['-l', '-c'])
    elif system == 'Windows' and name in {'powershell.exe', 'pwsh.exe'}:
        allowed = value[1:] in (['-Command'], ['-NoLogo', '-NoProfile', '-NonInteractive', '-Command'])
    else:
        allowed = False
    if not allowed:
        raise SetupError('STATUSLINE_SHELL', 'This shell invocation is not a supported chaining profile.')
    return list(value)


def original(doc, record):
    if record:
        keys = record['keys']; before = record['original']
        if keys == ['statusLine', 'command']:
            if type(doc.get('statusLine')) is not dict or doc['statusLine'].get('type') != 'command':
                raise SetupError('LOCAL_SETTINGS_CHANGES', 'The status-line type changed; review it before setup.')
            value = before['value'] if before['present'] else None
            if type(value) is not str:
                raise SetupError('SETTINGS_JOURNAL', 'The saved original command is incomplete.')
            return keys, value
        if keys == ['statusLine'] and (not before['present'] or before['value'] is None):
            return keys, None
        raise SetupError('SETTINGS_JOURNAL', 'The saved status-line fragment has an unsupported scope.')
    block = doc.get('statusLine')
    if block is None:
        return ['statusLine'], None
    if (type(block) is not dict or block.get('type') != 'command' or
            type(block.get('command')) is not str or len(block['command']) > 16384 or '\0' in block['command']):
        raise SetupError('STATUSLINE_FORMAT', 'The existing status line is not a supported command.',
                         'Review its format first. Setup has preserved it.')
    return ['statusLine', 'command'], block['command']


def own_wrapper(loc, command):
    """6.6.7 (F44): (shell argv, the person's command or None) when `command` is the status
    line an earlier Setup release wrote (statusline.py with its saved prior-command file),
    else None. Windows Setup writes it as an encoded PowerShell command; the saved file under
    Setup's own data folder still holds the exact original command and its shell."""
    from .legacy import _payloads, _arguments
    from .statusline_dispatch import bounded_file
    if type(command) is not str:
        return None
    for payload in _payloads(command)[1:] or _payloads(command):
        args = [a.strip().strip('"').strip("'") for a in _arguments(payload)]
        if '--previous-argv-file' not in args or '--previous-argv-sha256' not in args:
            continue
        if not any(a.replace('\\', '/').endswith('/app/statusline.py') for a in args):
            continue
        try:
            descriptor = Path(args[args.index('--previous-argv-file') + 1])
            sha = args[args.index('--previous-argv-sha256') + 1]
            folder = plain(loc.data / 'status-lines')
            if plain(descriptor).parent != folder or descriptor.name != 'previous-' + sha + '.json':
                return None
            body = bounded_file(plain(descriptor), 65536)
            if hashlib.sha256(body).hexdigest() != sha:
                return None
            argv = json.loads(body.decode('utf-8'))
        except (IndexError, OSError, ValueError, SetupError):
            return None
        if type(argv) is not list or any(type(x) is not str for x in argv):
            return None
        if not argv:
            return [], None
        return argv[:-1], argv[-1]
    return None


def plan(loc, owner, *, shell_argv=None):
    fragments.validate_journal(owner)
    path = plain(loc.home / '.claude/settings.json')
    doc, _ = fragments.document(path)
    record = owner.state.get('settings_fragments', {}).get(FRAGMENT)
    if record and (record['owner'] != HOST or record['path'] != str(path)):
        raise SetupError('OWNERSHIP_CONFLICT', 'The status line belongs to a different owner or location.')
    keys, previous = original(doc, record)
    carried = None
    if record is None and previous is not None:
        # An earlier Setup's own wrapper is not a command to chain: unwrap it (6.6.7, F44).
        unwrapped = own_wrapper(loc, previous)
        if unwrapped is not None:
            inner_shell, previous = unwrapped
            if shell_argv is None and previous is not None:
                shell_argv = inner_shell
            if previous is None:
                keys = ['statusLine']; carried = {'present': False, 'value': None}
            else:
                carried = {'present': True, 'value': previous}
    saved = owner.state.get('status_lines', {}).get(HOST)
    if saved:
        if (type(saved) is not dict or saved.get('format') != 1 or saved.get('settings_path') != str(path)
                or saved.get('keys') != keys or saved.get('previous_command') != previous):
            raise SetupError('SETTINGS_JOURNAL', 'The status-line chaining journal does not match its original setting.')
        if shell_argv is None:
            shell_argv = saved.get('shell_argv') or None
    if previous and shell_argv is None:
        raise SetupError('STATUSLINE_SHELL_REQUIRED', 'The existing status-line command needs its matching host shell.',
                         'Use statusline_setup.py to review a shell argv and the proposed change. The existing command is preserved.')
    shell = shell_prefix(shell_argv, loc.system) if shell_argv is not None else []
    argv = shell + [previous] if previous else []
    content = (json.dumps(argv, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
    if len(content) > 65536:
        raise SetupError('STATUSLINE_SIZE', 'The chained command exceeds its configuration allowance.')
    sha = hashlib.sha256(content).hexdigest()
    descriptor = plain(loc.data / 'status-lines' / ('previous-' + sha + '.json'))
    from .integrations import hook_command
    launch = hook_command([loc.interpreter, '-B', loc.release / 'app/statusline.py',
        '--previous-argv-file', descriptor, '--previous-argv-sha256', sha], loc.system)
    value = launch if len(keys) == 2 else {'type': 'command', 'command': launch}
    owner.settings_fragment(FRAGMENT, path, keys, value, HOST, dry_run=True, original=carried)
    # An existing mutable descriptor must not be silently replaced on reinstall.
    file_record = owner.state['files'].get(str(descriptor))
    if descriptor.exists():
        from .statusline_dispatch import bounded_file
        body = bounded_file(descriptor,65536)
        # 6.6.7 (F44): the exact file an earlier Setup wrote for the wrapper just unwrapped is
        # adopted (same name, same bytes, its hash checked); anything else stays refused.
        adopted = carried is not None and body == content and not file_record
        if not adopted and (body != content or not file_record or file_record.get('owner') != HOST):
            raise SetupError('LOCAL_CHANGES', 'The prior-command descriptor changed or is not owned by this integration.')
    journal = {'format': 1, 'settings_path': str(path), 'keys': keys,
               'previous_command': previous, 'shell_argv': shell,
               'descriptor_path': str(descriptor), 'descriptor_sha256': sha}
    return {'path': path, 'keys': keys, 'value': value, 'descriptor': descriptor,
            'content': content, 'journal': journal, 'requires_host_review': True,
            'native_host_qualified': False, 'original': carried}


def apply(owner, proposed):
    # The immutable descriptor exists before settings can start the wrapper.
    # Publish its plan first so retries recover the same original shell command.
    owner.state.setdefault('status_lines', {})[HOST] = copy.deepcopy(proposed['journal'])
    write_json(owner.data / 'installation.json', owner.state)
    owner.put(proposed['descriptor'], proposed['content'], HOST, restore_original=False)
    owner.settings_fragment(FRAGMENT, proposed['path'], proposed['keys'], proposed['value'], HOST,
                            original=proposed.get('original'))
    return {'status': 'awaiting_host_verification', 'settings_path': str(proposed['path']),
            'descriptor_sha256': proposed['journal']['descriptor_sha256'],
            'previous_command_chained': bool(proposed['journal']['previous_command']),
            'native_host_qualified': False,
            'next': 'Review this status-line change in Claude Code and verify observed meter updates. Higher-priority settings may override it.'}


def current(loc, owner, *, shell_argv=None):
    try:
        proposed = plan(loc, owner, shell_argv=shell_argv)
        record = owner.state['files'].get(str(proposed['descriptor']))
        return bool(record and not record.get('pending') and record.get('owner') == HOST and
                    record.get('sha256') == proposed['journal']['descriptor_sha256'] and
                    fragments.current(owner, FRAGMENT, proposed['path'], proposed['keys'], proposed['value'], HOST))
    except (OSError, ValueError, TypeError, SetupError):
        return False


def review(proposed):
    return {'settings_path': str(proposed['path']), 'keys': proposed['keys'],
            'proposed_value': proposed['value'], 'previous_argv': json.loads(proposed['content']),
            'descriptor_path': str(proposed['descriptor']),
            'requires_host_review': True, 'native_host_qualified': False,
            'note': 'Inspect the matching shell and invocation before applying. This does not approve host trust or prove execution.'}
