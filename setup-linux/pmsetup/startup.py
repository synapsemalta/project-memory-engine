# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""User-level startup for an installer-owned Ollama service; no elevation.

7.6.0: the login item was never removed. Uninstall now removes it when no
project is left, and only when it is Setup's own (the LaunchAgent with Setup's label that starts Setup's own copy of
Ollama; on Windows the Run entry whose command Setup recorded). On Windows the entry names a release folder (its
Python and search_start.py, as the Cowork plugin and the search connector do there), so Go back now points it at the
earlier release; on a Mac it starts Setup's copy of Ollama directly, which Go back does not change.
Linux (pmsetup/linux_login.py): a systemd user service, or an autostart entry where systemd does not run; like the
Mac's, it starts Setup's copy of Ollama directly.
"""
from __future__ import annotations
import json
from pathlib import Path
import plistlib
import subprocess
from .system import SetupError, atomic_write, digest

LABEL = 'com.projectmemory.ollama'
RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_NAME = 'Project Memory Search'
# Linux: the login item's name (a systemd user service, or an autostart entry where systemd does not run).
LINUX_NAME = 'project-memory-search'
LINUX_PURPOSE = "Project Memory's local search service"


def launch_agent(loc):
    return loc.home/'Library/LaunchAgents'/f'{LABEL}.plist'


class RunEntries:
    """The current user's login items on Windows (HKCU ...\\Run); no elevation."""
    def __enter__(self):
        import winreg
        self.winreg = winreg
        self.key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_WRITE)
        return self

    def __exit__(self, *exc):
        self.key.Close()

    def get(self, name):
        try:
            return self.winreg.QueryValueEx(self.key, name)[0]
        except FileNotFoundError:
            return None

    def set(self, name, value):
        self.winreg.SetValueEx(self.key, name, 0, self.winreg.REG_SZ, value)

    def delete(self, name):
        self.winreg.DeleteValue(self.key, name)


def windows_command(loc, release=None):
    # pythonw is part of the private Windows distribution and keeps startup quiet.
    release = Path(release) if release is not None else loc.release
    return subprocess.list2cmdline([str(release/'python/pythonw.exe'), str(release/'app/search_start.py'),
                                    '--data', str(loc.data)])


def configure_startup(loc, state):
    executable = state.get('ollama_managed_executable')
    if not executable:
        return {'status':'existing_ollama_preserved'}
    # Never reconfigure an existing user's Ollama installation or public endpoint.
    path = Path(executable)
    if loc.data/'ollama' not in path.parents or not path.is_file():
        raise SetupError('STARTUP_LOCATION', 'Managed Ollama is outside its installation directory.')
    logs=loc.data/'logs'; logs.mkdir(parents=True,exist_ok=True)
    if loc.system=='Linux':
        from . import linux_login
        try:
            done=linux_login.write(loc,LINUX_NAME,LINUX_PURPOSE,[str(path),'serve'],
                                   environment={'OLLAMA_HOST':'127.0.0.1:11434'},log=logs/'ollama-startup.log')
        except OSError as error:
            raise SetupError('STARTUP_WRITE','The login item for the search service could not be written.',
                             'Check that your home folder is writable, then choose Retry.') from error
        if done['status']=='conflict':
            raise SetupError('STARTUP_CONFLICT','An existing startup configuration points to another runtime.')
        return {'status':'configured_for_next_login','path':done['path'],'kind':done['kind'],'scope':'current_user',
                **({'reused':True} if done['reused'] else {})}
    if loc.system=='Darwin':
        destination=launch_agent(loc)
        value={'Label':LABEL,'ProgramArguments':[str(path),'serve'],
               'RunAtLoad':True,'EnvironmentVariables':{'OLLAMA_HOST':'127.0.0.1:11434'},
               'StandardOutPath':str(logs/'ollama-startup.log'),'StandardErrorPath':str(logs/'ollama-startup.log')}
        if destination.exists():
            try: current=plistlib.loads(destination.read_bytes())
            except Exception as error:raise SetupError('STARTUP_CONFLICT','The existing Project Memory startup file needs review.') from error
            if current.get('Label')!=LABEL or not current.get('ProgramArguments',[None])[0]==str(path):
                raise SetupError('STARTUP_CONFLICT','An existing startup configuration points to another runtime.')
            if current==value:
                return {'status':'configured_for_next_login','path':str(destination),'scope':'current_user','reused':True}
        atomic_write(destination,plistlib.dumps(value))
        return {'status':'configured_for_next_login','path':str(destination),'scope':'current_user'}
    cmd=windows_command(loc)
    with RunEntries() as entries:
        previous=entries.get(RUN_NAME)
        if previous and previous not in {cmd,state.get('search_startup',{}).get('command')}:
            raise SetupError('STARTUP_CONFLICT','An existing Project Memory startup command needs review.')
        if previous!=cmd:entries.set(RUN_NAME,cmd)
    return {'status':'configured_for_next_login','scope':'current_user','command':cmd,'reused':previous==cmd}


def _ours_on_mac(loc, destination):
    try:
        current = plistlib.loads(destination.read_bytes())
    except Exception:  # noqa: BLE001 - an unreadable file is not removed
        return False
    program = (current.get('ProgramArguments') or [None])[0] if isinstance(current, dict) else None
    return (current.get('Label') == LABEL and isinstance(program, str)
            and loc.data/'ollama' in Path(program).parents)


def remove_startup(loc, state):
    """Uninstall with no project left: remove Setup's own login item for the search service. Changes state (the
    record goes) and returns a line for the report, or None when there was nothing to remove. Never raises."""
    record = state.get('search_startup')
    if not isinstance(record, dict) or record.get('status') != 'configured_for_next_login':
        return None
    try:
        if loc.system == 'Linux':
            from . import linux_login
            outcome = linux_login.remove(loc, LINUX_NAME)
            if isinstance(outcome, tuple):
                return (f'Kept the login item {Path(outcome[1]).name}: it does not start Project Memory\'s own copy '
                        'of the search service any more. Remove it yourself if you do not need it.')
        elif loc.system == 'Darwin':
            destination = launch_agent(loc)
            if destination.exists():
                if not _ours_on_mac(loc, destination):
                    return (f'Kept the login item {destination.name}: it does not start Project Memory\'s own copy of '
                            'the search service any more. Remove it yourself if you do not need it.')
                destination.unlink()
        else:
            with RunEntries() as entries:
                current = entries.get(RUN_NAME)
                if current and current != record.get('command'):
                    return (f'Kept the login item "{RUN_NAME}": it was changed outside Setup. Remove it yourself if '
                            'you do not need it.')
                if current:
                    entries.delete(RUN_NAME)
    except (OSError, ImportError) as error:
        return f'The search service\'s login item could not be removed ({error}). It only starts the search service.'
    state.pop('search_startup', None)
    return 'Removed the login item that started Project Memory\'s search service (nothing needs it now).'


def repoint_startup(loc, state, release):
    """Go back on Windows: the Run entry names the earlier release's Python and search_start.py, as that release's own
    Install / update would. Only Setup's recorded entry; never raises. Returns a line for the report, or None."""
    record = state.get('search_startup')
    if loc.system in ('Darwin', 'Linux') or not isinstance(record, dict) or not record.get('command'):
        return None
    try:
        command = windows_command(loc, release)
        with RunEntries() as entries:
            current = entries.get(RUN_NAME)
            if current != record['command'] or current == command:
                return None
            entries.set(RUN_NAME, command)
    except (OSError, ImportError) as error:
        return f'The search service\'s login item still names the newer version ({error}).'
    record['command'] = command
    return None
