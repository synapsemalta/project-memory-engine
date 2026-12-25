# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.5 for Linux: Setup's Linux branches, played on any system (Setup's code follows loc.system, never the machine).

Throwaway homes only: no real login item, desktop, apps menu, dialog, browser or service manager is touched. The
programs Setup would start (systemctl, gio, zenity, xdg-open, notify-send) are played by stand-ins. The .tar.zst
unpacking has its own file (test_linux_805_zstd.py), which runs wherever a Zstandard module is present.
"""
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from pmsetup import VERSION, background_watch, codex_cli, desktop_icon as di, linux_login, project_places, rollback
from pmsetup import search_connector, search_model, setup_copy, setup_log, startup
from pmsetup.system import Host, Locations, SetupError, detect_hosts, linux_command, read_json

ROOT = Path(__file__).resolve().parents[1]
posix = pytest.mark.skipif(os.name == 'nt', reason='file modes, links and /bin/sh of a Linux home')


def linux(tmp_path):
    home = tmp_path.resolve() / 'linuxhome'
    home.mkdir()
    return Locations('Linux', home, home / '.local/share/Project Memory', ROOT)


def tool(path, text='#!/bin/sh\necho "tool 1.0"\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def installed(loc):
    """The installed release's control panel and private Python, as Install / update leaves them."""
    panel = loc.release / 'app' / 'panel.py'
    panel.parent.mkdir(parents=True)
    panel.write_text('# panel\n')
    tool(loc.interpreter, '#!/bin/sh\necho "args: $*"\n')


def recorder():
    calls = []

    def run(args, **kwargs):
        calls.append(list(args))
        return SimpleNamespace(returncode=0, stdout='', stderr='')
    return calls, run


# ------------------------------------------------------------------------------------------- where things are
def test_data_folder_is_the_accounts_own_local_share(tmp_path, monkeypatch):
    from pmsetup import system
    home = tmp_path.resolve()
    monkeypatch.setattr(system.platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    monkeypatch.setenv('XDG_DATA_HOME', str(home / 'elsewhere'))       # never followed: the engine would not
    loc = Locations.current()
    assert (loc.system, loc.platform_key) == ('Linux', 'linux')
    assert loc.data == home / '.local/share/Project Memory'
    assert loc.interpreter == loc.release / 'python/bin/python3'


def test_unknown_systems_are_still_refused(monkeypatch):
    from pmsetup import system
    monkeypatch.setattr(system.platform, 'system', lambda: 'FreeBSD')
    with pytest.raises(SetupError) as raised:
        Locations.current()
    assert raised.value.code == 'UNSUPPORTED_OS' and 'Linux' in str(raised.value)


@posix
def test_linux_offers_the_two_command_lines_and_no_cowork(tmp_path):
    loc = linux(tmp_path)
    claude = tool(loc.home / '.local/bin/claude')
    tool(loc.home / '.nvm/versions/node/v9.11.2/bin/codex')
    newest = tool(loc.home / '.nvm/versions/node/v22.3.0/bin/codex')
    hosts = detect_hosts(loc, which=lambda name: None, probe_versions=False)
    assert [h.key for h in hosts] == ['codex', 'claude-code']
    found = {h.key: h for h in hosts}
    assert found['claude-code'].detected and found['claude-code'].location == str(claude)
    assert found['codex'].detected and found['codex'].location == str(newest)


@posix
def test_a_command_on_the_path_comes_first(tmp_path):
    loc = linux(tmp_path)
    tool(loc.home / '.local/bin/codex')
    hosts = detect_hosts(loc, which=lambda name: '/opt/tools/' + name, probe_versions=False)
    assert {h.key: h.location for h in hosts} == {'codex': '/opt/tools/codex', 'claude-code': '/opt/tools/claude'}


@posix
def test_linux_command_looks_in_the_accounts_folders_newest_node_first(tmp_path):
    home = tmp_path.resolve()
    name = 'pm-linux-805-probe'
    assert linux_command(home, name) is None
    tool(home / '.nvm/versions/node/v9.11.2/bin' / name)
    newest = tool(home / '.nvm/versions/node/v20.1.0/bin' / name)
    assert linux_command(home, name) == str(newest), 'v20 is newer than v9 by number, not by text'
    local = tool(home / '.local/bin' / name)
    assert linux_command(home, name) == str(local)
    local.chmod(0o644)
    assert linux_command(home, name) == str(newest), 'a file that cannot run is passed over'


def test_external_and_network_drives_are_risky_places(tmp_path):
    home = Path('/home/someone')
    for place in ('/media/someone/USB/app', '/mnt/data/app', '/run/media/someone/Disk/app'):
        assert 'external or network drive' in project_places.risk(place, home, 'Linux')
    assert project_places.risk('/home/someone/Projects/app', home, 'Linux') is None
    assert 'outside your home folder' in project_places.risk('/srv/app', home, 'Linux')
    assert project_places.recommendation(home, 'Linux').count('/home/someone/Projects') == 1


# ------------------------------------------------------------------------------------------- downloads
def test_ollama_download_follows_the_chip(tmp_path):
    loc = linux(tmp_path)
    assert search_model.ollama_platform(loc, native='aarch64') == 'linux-arm64'
    assert search_model.ollama_platform(loc, native='arm64') == 'linux-arm64'
    assert search_model.ollama_platform(loc, native='x86_64') == 'linux-amd64'
    manifest = read_json(ROOT / 'release.json')
    for key in ('linux-amd64', 'linux-arm64'):
        entry = manifest['ollama'][key]
        assert entry['file'] == f'ollama-{key}.tar.zst' and entry['url'].endswith('/v0.35.1/' + entry['file'])
        assert len(entry['sha256']) == 64 and entry['version'] == '0.35.1'


def test_manifest_has_both_chips_for_python_and_codex():
    manifest = read_json(ROOT / 'release.json')
    for key, chip in (('linux-x64', 'x86_64'), ('linux-arm64', 'aarch64')):
        runtime = manifest['runtimes'][key]
        assert runtime['file'] == f'cpython-3.13.16+20261003-{chip}-unknown-linux-gnu-install_only_stripped.tar.gz'
        assert runtime['url'].endswith(runtime['file'].replace('+', '%2B')) and len(runtime['sha256']) == 64
        codex = manifest['codex_cli'][key]
        assert codex['file'] == f'codex-{chip}-unknown-linux-musl.tar.gz' and codex['binary'] == f'codex-{chip}-unknown-linux-musl'
        assert codex['version'] == manifest['codex_cli']['mac-arm64']['version'] and len(codex['sha256']) == 64
    assert 'zstandard==0.26.0; sys_platform == "linux"' in (ROOT / 'requirements.txt').read_text().splitlines()


def test_codex_helper_download_follows_the_chip(tmp_path, monkeypatch):
    loc = linux(tmp_path)
    seen = []

    class Stop(Exception):
        pass

    def download(url, path, sha256, emit, cancel):
        seen.append(Path(path).name)
        raise Stop
    monkeypatch.setattr(codex_cli, 'download', download)
    for machine in ('aarch64', 'x86_64'):
        monkeypatch.setattr(codex_cli.platform, 'machine', lambda value=machine: value)
        with pytest.raises(Stop):
            codex_cli.install_private_cli(loc, lambda *args: None, threading.Event())
    assert seen == ['codex-aarch64-unknown-linux-musl.tar.gz', 'codex-x86_64-unknown-linux-musl.tar.gz']


# ------------------------------------------------------------------------------------------- login items
def systemd_words(value):
    """One ExecStart= value read back as systemd does: specifiers (%%), then the quoting with C escapes, then $$."""
    text, words, i = value.replace('%%', '%'), [], 0
    while i < len(text):
        if text[i] == ' ':
            i += 1
            continue
        assert text[i] == '"', text
        i, word = i + 1, []
        while text[i] != '"':
            if text[i] == '\\':
                word.append(text[i + 1])
                i += 2
            else:
                word.append(text[i])
                i += 1
        words.append(''.join(word).replace('$$', '$'))
        i += 1
    return words


def desktop_words(value):
    """One Exec= value read back as the Desktop Entry Specification says (and GLib does): the string escape first,
    then %%, then the quoting (inside double quotes a backslash escapes ", `, $ and itself)."""
    plain, i = [], 0
    while i < len(value):
        if value[i] == '\\' and i + 1 < len(value):
            plain.append({'s': ' ', 'n': '\n', 't': '\t', 'r': '\r', '\\': '\\'}.get(value[i + 1], '\\' + value[i + 1]))
            i += 2
        else:
            plain.append(value[i])
            i += 1
    text, words, i = ''.join(plain).replace('%%', '%'), [], 0
    while i < len(text):
        if text[i] == ' ':
            i += 1
            continue
        if text[i] != '"':
            end = text.find(' ', i)
            end = len(text) if end < 0 else end
            words.append(text[i:end])
            i = end
            continue
        i, word = i + 1, []
        while text[i] != '"':
            if text[i] == '\\' and text[i + 1] in '"`$\\':
                word.append(text[i + 1])
                i += 2
            else:
                word.append(text[i])
                i += 1
        words.append(''.join(word))
        i += 1
    return words


ODD = '/home/u/.local/share/Project Memory/odd $HOME %u "q" `c` back\\slash/run.sh'


def test_odd_folder_names_survive_both_kinds_of_quoting():
    assert systemd_words(' '.join(linux_login.systemd_quote(part) for part in [ODD, 'serve'])) == [ODD, 'serve']
    assert desktop_words('/bin/sh ' + linux_login.desktop_quote(ODD)) == ['/bin/sh', ODD]
    assert linux_login.systemd_environment('OLLAMA_HOST=127.0.0.1:11434') == '"OLLAMA_HOST=127.0.0.1:11434"'
    assert linux_login.systemd_environment('A=$b%c') == '"A=$b%%c"', 'Environment= expands no variables'


def test_unit_and_autostart_texts(tmp_path):
    loc = linux(tmp_path)
    argv = [str(loc.data / 'ollama/0.35.1/bin/ollama'), 'serve']
    log = loc.data / 'logs/ollama-startup.log'
    unit = linux_login.unit_text('project-memory-search', "Project Memory's local search service", argv,
                                 environment={'OLLAMA_HOST': '127.0.0.1:11434'}, log=log).splitlines()
    assert unit[0] == linux_login.MARKER + " Project Memory's local search service"
    assert 'Environment="OLLAMA_HOST=127.0.0.1:11434"' in unit
    assert systemd_words(next(line for line in unit if line.startswith('ExecStart='))[len('ExecStart='):]) == argv
    assert f'StandardOutput=append:{log}' in unit and f'StandardError=append:{log}' in unit
    assert 'WantedBy=default.target' in unit and 'Restart=on-failure' not in unit
    watcher = linux_login.unit_text('project-memory-watcher', 'Project Memory Watcher', ['/bin/sh', '/x.sh'],
                                    restart=True, background=True).splitlines()
    assert {'Restart=on-failure', 'RestartSec=60', 'Nice=10', 'IOSchedulingClass=idle', 'StandardOutput=null'} <= set(watcher)
    entry = linux_login.desktop_text('project-memory-search', "Project Memory's local search service", argv,
                                     environment={'OLLAMA_HOST': '127.0.0.1:11434'}).splitlines()
    assert entry[0] == '[Desktop Entry]' and 'NoDisplay=true' in entry and 'X-GNOME-Autostart-enabled=true' in entry
    assert linux_login.DESKTOP_MARKER + 'project-memory-search' in entry
    exec_line = next(line for line in entry if line.startswith('Exec='))[len('Exec='):]
    assert desktop_words(exec_line) == ['env', 'OLLAMA_HOST=127.0.0.1:11434', *argv]


@posix
def test_systemd_item_written_reused_and_removed(tmp_path):
    loc = linux(tmp_path)
    calls, runner = recorder()
    argv = ['/bin/sh', str(loc.data / 'bin/project-memory-watcher.sh')]
    write = lambda: linux_login.write(loc, 'project-memory-watcher', 'Project Memory Watcher', argv,  # noqa: E731
                                      restart=True, background=True, systemd=True, runner=runner)
    unit = loc.home / '.config/systemd/user/project-memory-watcher.service'
    link = loc.home / '.config/systemd/user/default.target.wants/project-memory-watcher.service'
    assert write() == {'status': 'configured', 'kind': 'systemd', 'path': str(unit), 'reused': False}
    assert link.is_symlink() and os.readlink(link) == str(unit), 'what systemctl --user enable makes'
    assert oct(unit.stat().st_mode & 0o777) == oct(0o644)
    assert calls == [['systemctl', '--user', 'daemon-reload']]
    assert write()['reused'] is True and len(calls) == 1, 'unchanged: nothing written, nothing reloaded'
    link.unlink()
    assert write()['reused'] is False and link.is_symlink(), 'a missing link is made again'
    assert linux_login.remove(loc, 'project-memory-watcher', runner=runner) == 'removed'
    assert not unit.exists() and not link.is_symlink()
    assert linux_login.remove(loc, 'project-memory-watcher', runner=runner) == 'none'


@posix
def test_someone_elses_item_is_never_overwritten_or_removed(tmp_path):
    loc = linux(tmp_path)
    calls, runner = recorder()
    unit = loc.home / '.config/systemd/user/project-memory-search.service'
    unit.parent.mkdir(parents=True)
    unit.write_text('[Service]\nExecStart=/usr/bin/ollama serve\n')
    out = linux_login.write(loc, 'project-memory-search', 'x', ['/usr/bin/ollama', 'serve'], systemd=True, runner=runner)
    assert out == {'status': 'conflict', 'path': str(unit)}
    assert linux_login.remove(loc, 'project-memory-search', runner=runner) == ('kept', str(unit))
    # another Setup's (another data folder's) item is not this one's either
    other = Locations('Linux', loc.home, loc.home / 'other-data', ROOT)
    unit.write_text(linux_login.unit_text('project-memory-search', 'x', [str(other.data / 'ollama/bin/ollama'), 'serve']))
    assert linux_login.write(loc, 'project-memory-search', 'x', [str(loc.data / 'ollama/bin/ollama'), 'serve'],
                             systemd=True, runner=runner)['status'] == 'conflict'
    assert unit.read_text().count(str(other.data)) == 1 and calls == []


@posix
def test_the_kind_follows_systemd_and_the_old_kind_goes(tmp_path):
    loc = linux(tmp_path)
    calls, runner = recorder()
    argv = [str(loc.data / 'ollama/0.35.1/bin/ollama'), 'serve']
    first = linux_login.write(loc, 'project-memory-search', 'x', argv, systemd=True, runner=runner)
    second = linux_login.write(loc, 'project-memory-search', 'x', argv, systemd=False, runner=runner)
    assert second['kind'] == 'autostart' and second['path'] == str(loc.home / '.config/autostart/project-memory-search.desktop')
    assert not Path(first['path']).exists()
    assert not (loc.home / '.config/systemd/user/default.target.wants/project-memory-search.service').is_symlink()
    assert linux_login.remove(loc, 'project-memory-search', runner=runner) == 'removed'
    assert not Path(second['path']).exists()


@posix
def test_search_service_login_item(tmp_path, monkeypatch):
    loc = linux(tmp_path)
    monkeypatch.setattr(linux_login, 'uses_systemd', lambda root='/': True)
    monkeypatch.setattr(linux_login, '_reload', lambda runner=None: None)
    executable = loc.data / 'ollama/0.35.1/bin/ollama'
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b'ollama')
    state = {'ollama_managed_executable': str(executable)}
    out = startup.configure_startup(loc, state)
    assert out['status'] == 'configured_for_next_login' and out['kind'] == 'systemd' and out['scope'] == 'current_user'
    lines = Path(out['path']).read_text().splitlines()
    assert systemd_words(next(line for line in lines if line.startswith('ExecStart='))[10:]) == [str(executable), 'serve']
    assert startup.configure_startup(loc, state)['reused'] is True
    assert startup.repoint_startup(loc, state, loc.release) is None
    state['search_startup'] = out
    assert startup.remove_startup(loc, state).startswith('Removed the login item')
    assert not Path(out['path']).exists() and 'search_startup' not in state
    # an Ollama Setup did not install is never given a login item
    assert startup.configure_startup(loc, {}) == {'status': 'existing_ollama_preserved'}
    with pytest.raises(SetupError) as raised:
        startup.configure_startup(loc, {'ollama_managed_executable': '/usr/local/bin/ollama'})
    assert raised.value.code == 'STARTUP_LOCATION'


@posix
def test_background_watcher_login_item(tmp_path, monkeypatch):
    monkeypatch.setenv('PROJECT_MEMORY_BACKGROUND_WATCH', 'on')
    loc = linux(tmp_path)
    monkeypatch.setattr(linux_login, 'uses_systemd', lambda root='/': False)      # a desktop without systemd
    spawned = []
    out = background_watch.install(loc, {}, spawn=lambda args: spawned.append(args) or True)
    assert out['status'] == 'configured' and out['kind'] == 'autostart' and out['version'] == VERSION
    entry = Path(out['path'])
    assert entry == loc.home / '.config/autostart/project-memory-watcher.desktop'
    exec_line = next(line for line in entry.read_text().splitlines() if line.startswith('Exec='))[5:]
    launcher = background_watch.launcher_path(loc)
    assert desktop_words(exec_line) == ['/bin/sh', str(launcher)] == background_watch.command_args(loc)
    assert os.access(launcher, os.X_OK) and str(loc.release / 'app' / background_watch.SCRIPT) in launcher.read_text()
    # Go back to a release that has the watcher (7.6.0 or later): on Linux, as on a Mac, the launcher names the
    # release, so the login item itself stays as it is
    assert background_watch.repoint(loc, {'watch_service': out}, loc.release, '8.0.5') is None
    state = {'watch_service': out}
    assert background_watch.remove(loc, state) == 'Removed the background watcher (it stops at its next check).'
    assert not entry.exists() and not launcher.exists() and 'watch_service' not in state


# ------------------------------------------------------------------------------------------- the desktop icon
@posix
def test_control_panel_icon_on_the_desktop_and_in_the_apps_menu(tmp_path, monkeypatch):
    loc = linux(tmp_path)
    installed(loc)
    monkeypatch.setattr(di.shutil, 'which', lambda name: '/usr/bin/gio' if name == 'gio' else None)
    calls, runner = recorder()
    state = {}
    assert 'is on your desktop' in di.create(loc, state, runner=runner)
    target = loc.home / 'Desktop' / 'Project Memory Control Panel.desktop'
    menu = loc.home / '.local/share/applications/project-memory-control-panel.desktop'
    assert target.read_bytes() == menu.read_bytes() == di.linux_entry(loc)
    assert os.access(target, os.X_OK), 'other desktops than GNOME go by the run permission'
    assert calls == [['gio', 'set', '-t', 'string', str(target), 'metadata::trusted', 'true']]
    lines = target.read_text().splitlines()
    assert desktop_words(next(line for line in lines if line.startswith('Exec='))[5:]) == ['/bin/sh', str(di.shell_path(loc))]
    icon = loc.data / 'bin/project-memory-control-panel.png'
    assert f'Icon={icon}' in lines and icon.read_bytes() == (ROOT / 'assets/project-memory-icon.png').read_bytes()
    assert icon.read_bytes()[:8] == b'\x89PNG\r\n\x1a\n'
    assert not any(VERSION in line for line in lines), 'the entry never names a version'
    assert state['desktop_icon']['kind'] == 'linux_desktop_entry' and state['desktop_icon']['menu'] == str(menu)
    assert di.status(loc, state, runner=runner)['state'] == 'present'
    assert 'apps menu' in di.finish_status(di.status(loc, state, runner=runner), 'Linux')['detail']
    # the launcher starts the installed release's panel; without it, it says so
    ran = subprocess.run(['/bin/sh', str(di.shell_path(loc))], capture_output=True, text=True,
                         env={'PATH': '/usr/bin:/bin'}, timeout=30)
    assert ran.stdout.strip() == f'args: -I -B {di.script_path(loc)}'
    loc.interpreter.unlink()
    ran = subprocess.run(['/bin/sh', str(di.shell_path(loc))], capture_output=True, text=True,
                         env={'PATH': '/usr/bin:/bin'}, timeout=30)
    assert ran.returncode == 0 and di.MISSING in ran.stderr
    assert di.remove(loc, state) == 'Removed the Control panel icon from the desktop.'
    assert not target.exists() and not menu.exists() and not icon.exists() and di.FIELD not in state


@posix
def test_someone_elses_entry_is_left_alone(tmp_path, monkeypatch):
    loc = linux(tmp_path)
    installed(loc)
    monkeypatch.setattr(di.shutil, 'which', lambda name: None)
    menu = loc.home / '.local/share/applications/project-memory-control-panel.desktop'
    menu.parent.mkdir(parents=True)
    menu.write_text('[Desktop Entry]\nName=Mine\nExec=mine\n')
    state = {}
    di.create(loc, state)
    assert menu.read_text() == '[Desktop Entry]\nName=Mine\nExec=mine\n', 'the apps menu slot is someone else\'s'
    target = Path(state['desktop_icon']['path'])
    assert target.is_file()
    di.remove(loc, state)
    assert menu.is_file() and not target.exists()
    target.write_text('[Desktop Entry]\nName=Someone else\n')
    with pytest.raises(SetupError) as raised:
        di.create(loc, {})
    assert raised.value.code == 'DESKTOP_ICON_TAKEN'


def test_desktop_folder_follows_the_xdg_user_folders(tmp_path):
    home = tmp_path.resolve()
    assert di._linux_desktop(home) is None
    (home / '.config').mkdir()
    (home / '.config/user-dirs.dirs').write_text('# written by xdg-user-dirs-update\nXDG_DESKTOP_DIR="$HOME/Bureau"\n')
    assert di._linux_desktop(home) == home / 'Bureau'
    (home / '.config/user-dirs.dirs').write_text('XDG_DESKTOP_DIR="/data/desk"\n')
    assert di._linux_desktop(home) == Path('/data/desk')
    loc = Locations('Linux', home, home / 'data', ROOT)                   # not the real home: always <home>/Desktop
    assert di.desktop_folder(loc) == home / 'Desktop' and di.item_name('Linux') == 'Project Memory Control Panel.desktop'


def test_messages_use_the_desktops_own_dialogs():
    calls = []

    def runner(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0)
    assert di._linux_tell('Gone.', True, which=lambda name: name == 'zenity', runner=runner) is True
    assert calls[-1][:3] == ['zenity', '--question', '--no-markup'] and 'Open Setup' in calls[-1]
    assert di._linux_tell('Gone.', False, which=lambda name: name == 'zenity', runner=runner) is False
    assert calls[-1][:2] == ['zenity', '--warning']
    assert di._linux_tell('Gone.', True, which=lambda name: name == 'kdialog', runner=runner) is True
    assert calls[-1][3] == '--yesno'
    assert di._linux_tell('Gone.', True, which=lambda name: name == 'notify-send', runner=runner) is False
    assert calls[-1] == ['notify-send', di.NAME, 'Gone.']
    assert di._linux_tell('Gone.', True, which=lambda name: False, runner=runner) is False and len(calls) == 4


def test_links_open_with_xdg_open_without_waiting_for_the_browser(monkeypatch):
    class Process:
        def __init__(self, result):
            self.result = result

        def wait(self, timeout):
            if self.result is None:
                raise subprocess.TimeoutExpired('xdg-open', timeout)
            return self.result
    opened = []
    for result, expected in ((None, True), (0, True), (4, False)):
        popen = lambda args, **kw: opened.append(args) or Process(result)  # noqa: E731
        assert di._linux_open('http://127.0.0.1:5555/', which=lambda name: '/usr/bin/xdg-open', popen=popen) is expected
    assert opened[0] == ['xdg-open', 'http://127.0.0.1:5555/']
    import webbrowser
    monkeypatch.setattr(webbrowser, 'open', lambda url: opened.append(['webbrowser', url]) or True)
    assert di._linux_open('http://127.0.0.1:5555/', which=lambda name: None) is True
    assert opened[-1] == ['webbrowser', 'http://127.0.0.1:5555/']


# ------------------------------------------------------------------------------------------- Setup's own copy
def test_setup_copy_is_the_start_script_of_the_unpacked_download(tmp_path, monkeypatch):
    loc = linux(tmp_path)
    top = tmp_path.resolve() / 'Downloads/Project-Memory-8.0.5-Linux'
    program = top / 'x86_64/Project Memory Setup/Project Memory Setup'
    program.parent.mkdir(parents=True)
    program.write_bytes(b'')
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(program))
    assert setup_copy.running_copy(loc) == str(program)
    (top / 'project-memory-setup').write_text('#!/bin/sh\n')
    assert setup_copy.running_copy(loc) == str(top / 'project-memory-setup')


@posix
def test_go_back_finds_and_starts_an_unpacked_linux_setup(tmp_path, monkeypatch):
    loc = linux(tmp_path)
    top = loc.home / 'Downloads/old/Project-Memory-8.0.4-Linux'
    (top / 'x86_64').mkdir(parents=True)
    assert rollback.find_setup(loc, '8.0.4') is None, 'no start script: not a Setup'
    tool(top / 'project-memory-setup')
    assert rollback.find_setup(loc, '8.0.4') == top / 'project-memory-setup'
    assert rollback.find_setup(loc, '8.0.3') is None
    started = []
    monkeypatch.setattr(rollback.subprocess, 'Popen', lambda args, **kw: started.append((args, kw)))
    rollback.open_setup(loc, top / 'project-memory-setup')
    assert started[0][0] == ['/bin/sh', str(top / 'project-memory-setup')] and started[0][1]['start_new_session']


# ------------------------------------------------------------------------------------------- the rest
def test_setup_log_describes_a_linux_computer(tmp_path):
    root = tmp_path.resolve()
    assert setup_log._linux_name(root) is None and setup_log._linux_processor(root) is None
    (root / 'usr/lib').mkdir(parents=True)
    (root / 'usr/lib/os-release').write_text('NAME="Fedora Linux"\nPRETTY_NAME="Fedora Linux 41 (Workstation Edition)"\n')
    assert setup_log._linux_name(root) == 'Fedora Linux 41 (Workstation Edition)'
    (root / 'etc').mkdir()
    (root / 'etc/os-release').write_text('NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 24.04.1 LTS"\n')
    assert setup_log._linux_name(root) == 'Ubuntu 24.04.1 LTS'
    (root / 'proc').mkdir()
    (root / 'proc/cpuinfo').write_text('processor\t: 0\nmodel name\t: AMD Ryzen 7 5800X 8-Core Processor\n')
    assert setup_log._linux_processor(root) == 'AMD Ryzen 7 5800X 8-Core Processor'
    (root / 'proc/cpuinfo').write_text('processor\t: 0\nBogoMIPS\t: 108.00\n\nModel\t\t: Raspberry Pi 5 Model B Rev 1.0\n')
    assert setup_log._linux_processor(root) == 'Raspberry Pi 5 Model B Rev 1.0'
    lines = setup_log.computer(linux(tmp_path))
    assert [label for label, _ in lines][:3] == ['System', 'Processor', 'Memory']


def test_watcher_notifies_through_notify_send(monkeypatch):
    from pmsetup import watcher
    import shutil
    calls = []
    monkeypatch.delenv('PROJECT_MEMORY_WATCH_NOTIFY', raising=False)
    monkeypatch.setattr(watcher.sys, 'platform', 'linux')
    monkeypatch.setattr(watcher.os, 'name', 'posix')
    monkeypatch.setattr(shutil, 'which', lambda name: '/usr/bin/notify-send' if name == 'notify-send' else None)
    monkeypatch.setattr(watcher.subprocess, 'Popen', lambda args, **kw: calls.append((args, kw)))
    watcher._send('Project Memory', 'A rule turned red; see the panel.')
    assert calls[0][0] == ['/usr/bin/notify-send', '--app-name=Project Memory', 'Project Memory',
                           'A rule turned red see the panel.']
    assert calls[0][1]['start_new_session'] is True
    monkeypatch.setattr(shutil, 'which', lambda name: None)
    watcher._send('Project Memory', 'Again.')
    assert len(calls) == 1, 'no notify-send: nothing, silently'


def test_no_other_apps_are_offered_the_search_connector(tmp_path):
    loc = linux(tmp_path)
    (loc.home / '.cursor').mkdir()
    (loc.home / '.codeium/windsurf').mkdir(parents=True)
    assert search_connector.found_apps(loc, {}) == []


def test_built_setup_hands_programs_the_library_path_it_was_started_with(monkeypatch):
    import main
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setattr(sys, '_MEIPASS', '/opt/pm/_internal', raising=False)
    monkeypatch.setenv('LD_LIBRARY_PATH', '/opt/pm/_internal')
    monkeypatch.setenv('LD_LIBRARY_PATH_ORIG', '/usr/local/cuda/lib64')
    main.linux_child_environment()
    assert os.environ['LD_LIBRARY_PATH'] == '/usr/local/cuda/lib64' and 'LD_LIBRARY_PATH_ORIG' not in os.environ
    monkeypatch.setenv('LD_LIBRARY_PATH', '/opt/pm/_internal')
    main.linux_child_environment()
    assert 'LD_LIBRARY_PATH' not in os.environ, 'none before Setup started: none for its programs'
    monkeypatch.setenv('LD_LIBRARY_PATH', '/home/u/lib')
    main.linux_child_environment()
    assert os.environ['LD_LIBRARY_PATH'] == '/home/u/lib', 'not the packaging\'s value: kept'
    monkeypatch.setenv('QT_PLUGIN_PATH', '/opt/pm/_internal/PySide6/Qt/plugins')
    monkeypatch.setenv('QML2_IMPORT_PATH', '/opt/pm/_internal/PySide6/Qt/qml')
    main.linux_child_environment(after_qt=True)
    assert 'QT_PLUGIN_PATH' not in os.environ and 'QML2_IMPORT_PATH' not in os.environ
    monkeypatch.setattr(sys, 'frozen', False)
    monkeypatch.setenv('LD_LIBRARY_PATH', '/opt/pm/_internal')
    main.linux_child_environment()
    assert os.environ['LD_LIBRARY_PATH'] == '/opt/pm/_internal', 'a source run changes nothing'


def test_built_setup_asks_for_x11_first_and_its_programs_never_hear_of_it(monkeypatch):
    import main
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.delenv('QT_QPA_PLATFORM', raising=False)
    main.linux_child_environment()
    assert os.environ['QT_QPA_PLATFORM'] == 'xcb;wayland', 'X11, and Wayland where X11 does not answer'
    main.linux_child_environment(after_qt=True)
    assert 'QT_QPA_PLATFORM' not in os.environ, 'Qt has read it: a file manager or browser Setup opens does not get it'
    monkeypatch.setenv('QT_QPA_PLATFORM', 'wayland')
    main.linux_child_environment(); main.linux_child_environment(after_qt=True)
    assert os.environ['QT_QPA_PLATFORM'] == 'wayland', 'the person\'s own choice stands, for Setup and its programs'
    monkeypatch.setattr(sys, 'frozen', False)
    monkeypatch.delenv('QT_QPA_PLATFORM')
    main.linux_child_environment()
    assert 'QT_QPA_PLATFORM' not in os.environ, 'a source run changes nothing'


def test_setup_window_on_linux_offers_no_cowork_or_openclaw(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QLabel
    from pmsetup import gui
    app = QApplication.instance() or QApplication([])
    loc = linux(tmp_path)
    monkeypatch.setattr(gui, 'detect_hosts', lambda loc: [Host('codex', 'Codex', True), Host('claude-code', 'Claude Code', True)])
    monkeypatch.setattr(gui, 'openclaw_host', lambda loc: Host('openclaw', 'OpenClaw', True))
    window = gui.SetupWindow(loc, auto_hook_check=False)
    try:
        window.project_job.wait(5000)
        assert [h.key for h in window.hosts] == ['codex', 'claude-code']
        assert window.projects_table.isColumnHidden(3) and window.projects_table.columnCount() == 6
        assert window.cowork_button.isHidden()
        assert window.openclaw_saving_button.isHidden() and not window.claude_saving_button.isHidden()
        shown = [w.text() for w in window.findChildren(QLabel)]
        assert any('Works between Linux, Mac and Windows computers.' in text for text in shown)
        assert not any('Macs and Windows PCs' in text for text in shown)
        window.refresh_search_apps()
        assert window.step_search_apps.isHidden()
        assert gui.opened_in('Linux') == 'Opened in your file manager'
    finally:
        window.close()
        app.processEvents()
