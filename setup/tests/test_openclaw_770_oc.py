# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: OpenClaw in full: Setup's side (the plugin and the memory connection, through a stand-in `openclaw` command
that keeps OpenClaw's settings in a JSON file and records every call), the dispatcher's OpenClaw rule, and the plugin
itself (run by Node with a stand-in dispatcher). Disposable homes and made-up projects only; never the real OpenClaw.
"""
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import pytest

from pmsetup import openclaw_cli as cli
from pmsetup import openclaw_setup as oc
from pmsetup.openclaw_identity import openclaw_issue
from pmsetup.system import read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'openclaw-plugin'
SESSION = '3f1c2b7a-0d4e-4c8b-9a6f-1e2d3c4b5a69'
REVISION = '9b8a7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d'
RUN = '0b1c2d3e-4f50-4617-8293-a4b5c6d7e8f9'
MARK = {'format': 1, 'source': 'project-memory-openclaw', 'plugin_version': '7.7.0', 'run_id': RUN}

FAKE_OPENCLAW = r'''#!/usr/bin/env python3
import json, os, sys
store = os.environ['FAKE_OPENCLAW_STORE']
config = json.load(open(store)) if os.path.exists(store) else {}
args = sys.argv[1:]
with open(store + '.calls', 'a') as log: log.write(json.dumps(args) + '\n')
def save(): json.dump(config, open(store, 'w'), indent=1)
def find(path):
    node = config
    for part in path.split('.'):
        if not isinstance(node, dict) or part not in node: return False, None
        node = node[part]
    return True, node
def put(path, value):
    node = config; parts = path.split('.')
    for part in parts[:-1]: node = node.setdefault(part, {})
    node[parts[-1]] = value
def drop(path):
    node = config; parts = path.split('.')
    for part in parts[:-1]: node = node.get(part, {})
    node.pop(parts[-1], None)
if args[:1] == ['--version']: print('OpenClaw ' + os.environ.get('FAKE_OPENCLAW_VERSION', '2026.11.1') + ' (fake)'); sys.exit(0)
if args[:2] == ['config', 'file']: print(store); sys.exit(0)
if args[:2] == ['config', 'get']:
    found, value = find(args[2])
    if not found: print('Config path is valid but unset: ' + args[2], file=sys.stderr); sys.exit(1)
    print(json.dumps(value)); sys.exit(0)
if args[:2] == ['config', 'set']:
    path, value = args[2], json.loads(args[3])
    found, current = find(path)
    if '--expect-current-absent' in args and found or ('--expect-current-json' in args and
            (not found or current != json.loads(args[args.index('--expect-current-json') + 1]))):
        print('Config change declined (conditional config set expectation did not match the authored config).', file=sys.stderr); sys.exit(1)
    put(path, value); save(); sys.exit(0)
if args[:2] == ['config', 'unset']:
    found, _ = find(args[2])
    if not found: print('Config path not found: ' + args[2], file=sys.stderr); sys.exit(1)
    drop(args[2]); save(); sys.exit(0)
if args[:1] == ['mcp']:
    servers = config.setdefault('mcp', {}).setdefault('servers', {})
    if args[1] == 'show':
        if args[2] not in servers: print('No MCP server named "' + args[2] + '" in ' + store, file=sys.stderr); sys.exit(1)
        print(json.dumps(servers[args[2]])); sys.exit(0)
    if os.environ.get('FAKE_OPENCLAW_GATEWAY') == '1':
        print('Cannot admit mcp.' + args[1] + ': This operation requires exclusive offline state ownership. Stop the Gateway.', file=sys.stderr); sys.exit(1)
    if args[1] == 'set': servers[args[2]] = json.loads(args[3])
    elif args[1] == 'unset': servers.pop(args[2], None)
    save(); sys.exit(0)
if args[:1] == ['plugins']:
    plugins = config.setdefault('_plugins', {})
    verb = args[1]
    if verb == 'inspect':
        if args[2] not in plugins: print('{"ok": false, "error": {"message": "Plugin not found: ' + args[2] + '"}}'); sys.exit(1)
        print(json.dumps({'plugin': plugins[args[2]]})); sys.exit(0)
    if verb == 'install':
        if os.environ.get('FAKE_OPENCLAW_REFUSE_INSTALL') == '1': print('refused', file=sys.stderr); sys.exit(1)
        folder = args[args.index('-l') + 1]
        pid = json.load(open(os.path.join(folder, 'openclaw.plugin.json')))['id']
        plugins[pid] = {'id': pid, 'rootDir': folder, 'source': os.path.join(folder, 'index.js')}
        load = config.setdefault('plugins', {}).setdefault('load', {}).setdefault('paths', [])
        if folder not in load: load.append(folder)
        config['plugins'].setdefault('entries', {}).setdefault(pid, {})['enabled'] = True
        save(); sys.exit(0)
    if verb == 'uninstall':
        pid = args[2]
        if pid not in plugins: print('not associated with a tracked package install', file=sys.stderr); sys.exit(1)
        folder = plugins.pop(pid)['rootDir']
        config['plugins']['load']['paths'] = [p for p in config['plugins']['load']['paths'] if p != folder]
        config['plugins']['entries'][pid] = {'enabled': False}
        save(); sys.exit(0)
    if verb == 'reload': sys.exit(0)
sys.exit(2)
'''


def install_fake(bin_dir):
    program = FAKE_OPENCLAW.split('\n', 1)[1]
    if os.name == 'nt':
        script = bin_dir / 'openclaw-stand-in.py'
        script.write_text(program, encoding='utf-8')
        path = bin_dir / 'openclaw.cmd'
        path.write_text('@"' + sys.executable + '" "' + str(script) + '" %*\r\n', encoding='utf-8')
        return path
    path = bin_dir / 'openclaw'
    path.write_text('#!' + sys.executable + '\n' + program)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture
def lab(loc, monkeypatch, tmp_path):
    """A disposable Setup data folder with an installed-release layout and a stand-in OpenClaw."""
    bin_dir = tmp_path / 'bin'; bin_dir.mkdir()
    monkeypatch.setenv('PATH', str(bin_dir) + os.pathsep + '/usr/bin' + os.pathsep + '/bin')
    store = tmp_path / 'openclaw.json'
    store.write_text(json.dumps({'gateway': {'mode': 'local'}, 'agents': {'defaults': {'workspace': '/elsewhere'}}}))
    monkeypatch.setenv('FAKE_OPENCLAW_STORE', str(store))
    monkeypatch.delenv('OPENCLAW_NIX_MODE', raising=False)
    for name in ('FAKE_OPENCLAW_VERSION', 'FAKE_OPENCLAW_GATEWAY', 'FAKE_OPENCLAW_REFUSE_INSTALL'):
        monkeypatch.delenv(name, raising=False)
    app = loc.release / 'app'
    shutil.copytree(PLUGIN, app / oc.PLUGIN_DIR)
    (app / 'hook.py').write_text('# fixture dispatcher\n')
    (app / 'cowork-server').mkdir(); (app / 'cowork-server/project_memory_cowork_server.py').write_text('# fixture\n')
    loc.interpreter.parent.mkdir(parents=True, exist_ok=True); loc.interpreter.write_text('# fixture python\n')
    write_json(loc.state_file, {'format': 2, 'projects': {}, 'integrations': {}})
    install_fake(bin_dir)
    return loc, store


def config(store):
    return json.loads(store.read_text())


def calls(store):
    path = Path(str(store) + '.calls')
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def changes(store):
    return [c for c in calls(store) if c[:2] in (['config', 'set'], ['config', 'unset']) or
            c[:2] in (['plugins', 'install'], ['plugins', 'uninstall'])]


# ------------------------------------------------------------------------------------------- the dispatcher's rule
def plugin_event(name='UserPromptSubmit', **extra):
    return {'hook_event_name': name, 'session_id': SESSION, 'cwd': '/Users/alex/garden', 'openclaw': dict(MARK), **extra}


def test_only_the_plugins_own_events_are_openclaws():
    for name in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'PostCompact'):
        assert openclaw_issue(plugin_event(name)) is None
    assert openclaw_issue(plugin_event(session_id=SESSION + '.' + REVISION)) is None
    assert openclaw_issue(plugin_event(cwd='C:\\Users\\alex\\garden')) is None
    claude = {'hook_event_name': 'UserPromptSubmit', 'session_id': SESSION, 'cwd': '/Users/alex/garden',
              'transcript_path': '/Users/alex/.claude/projects/p/' + SESSION + '.jsonl', 'prompt': 'made-up'}
    assert openclaw_issue(claude) == 'other_app_event'
    assert openclaw_issue(plugin_event(prompt='made-up words')) == 'other_app_event'      # the plugin never sends text
    assert openclaw_issue(plugin_event(openclaw={'format': 1, 'source': 'someone'})) == 'not_the_openclaw_plugin'
    assert openclaw_issue(plugin_event('Notification')) == 'not_an_openclaw_event'
    assert openclaw_issue(plugin_event(session_id='chat-1')) == 'no_session'
    assert openclaw_issue(plugin_event(cwd='garden')) == 'no_workspace'
    assert openclaw_issue(['not an event']) == 'not_an_event'


def load_dispatcher():
    spec = importlib.util.spec_from_file_location('pm770_oc_dispatcher', ROOT / 'hook.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def run_dispatcher(monkeypatch, tmp_path, event, host='openclaw', stdout=b''):
    hook = load_dispatcher()
    import pmsetup.system as system
    import pmsetup.engine_trust as trust
    import pmsetup.legacy as legacy
    root = tmp_path.resolve() / 'Garden'
    (root / 'project_memory/scripts').mkdir(parents=True, exist_ok=True)
    (root / 'project_memory/scripts/continuity_hook.py').write_text('# fixture helper\n')
    ran, outcomes = [], []

    class Finished:
        returncode, stderr = 0, b''
    Finished.stdout = stdout
    monkeypatch.setattr(hook.subprocess, 'run', lambda args, **kw: ran.append((args, kw)) or Finished())
    monkeypatch.setattr(system, 'read_json', lambda path: {'projects': {str(root): {'hosts': [host], 'engine_scripts': {}}}})
    monkeypatch.setattr(trust, 'verify_helpers', lambda *a, **k: 'recorded')
    monkeypatch.setattr(legacy, 'active_project_plugins', lambda *a: [])
    monkeypatch.setattr(legacy, 'local_hook_present', lambda *a: False)
    monkeypatch.setattr(legacy, 'existing_global_hook_present', lambda *a: False)
    monkeypatch.setattr(system.Locations, 'current', classmethod(lambda cls, data=None: None))
    monkeypatch.setattr(hook, 'note', lambda *a, **k: None)
    monkeypatch.setattr(hook, '_watch', lambda *a, **k: None)
    monkeypatch.setattr(hook, '_dispatcher_outcome', lambda host, status, code: outcomes.append((host, status, code)))
    monkeypatch.setattr(hook, '__file__', str(tmp_path / 'pmdata/releases/test/app/hook.py'))
    monkeypatch.setattr(sys, 'argv', ['hook.py', '--host', host])
    event = dict(event, cwd=str(root))
    monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(json.dumps(event).encode())))
    assert hook.main() == 0
    return ran, outcomes


def test_the_dispatcher_runs_the_openclaw_hook_only_for_the_plugin(monkeypatch, tmp_path, capsys):
    claude = {'hook_event_name': 'UserPromptSubmit', 'session_id': SESSION, 'prompt': 'made-up',
              'transcript_path': '/Users/alex/.claude/projects/p/' + SESSION + '.jsonl'}
    for event in (claude, plugin_event(openclaw={}), plugin_event(session_id='x')):
        ran, outcomes = run_dispatcher(monkeypatch, tmp_path, event)
        assert ran == [] and outcomes == [('openclaw', 'skipped', 'not_openclaw')]
        assert capsys.readouterr().out == ''
    ran, outcomes = run_dispatcher(monkeypatch, tmp_path, plugin_event())
    assert len(ran) == 1 and outcomes == []
    args, kw = ran[0]
    assert args[-2:] == ['--host', 'openclaw']
    assert json.loads(kw['input'])['openclaw']['source'] == 'project-memory-openclaw'
    assert 'SessionStart' in kw['env']['PROJECT_MEMORY_REGISTERED_EVENTS'].split(',')


def test_a_new_chat_gets_its_place_line_in_the_plugins_shape(monkeypatch, tmp_path, capsys):
    hook = load_dispatcher()
    monkeypatch.setattr('pmsetup.families.place_line', lambda state, project: 'Memory: Garden.')
    monkeypatch.setattr('pmsetup.families.family', lambda state, project: None)
    out = json.loads(hook.with_place_line(b'{"openclaw": {"format": 1, "context": "PROJECT MEMORY RECOVERY"}}\n',
                                          {}, '/x', 'openclaw'))
    assert out == {'openclaw': {'format': 1, 'context': 'Project Memory for this chat. Memory: Garden.\nPROJECT MEMORY RECOVERY'}}
    out = json.loads(hook.with_place_line(b'', {}, '/x', 'openclaw'))
    assert out['openclaw']['context'] == 'Project Memory for this chat. Memory: Garden.'
    revise = b'{"openclaw": {"format": 1, "revise": "x"}}'
    assert hook.with_place_line(revise, {}, '/x', 'openclaw') == revise


# ------------------------------------------------------------------------------------------- Setup's side in OpenClaw
def test_found_needs_a_supported_version(lab, monkeypatch):
    loc, store = lab
    assert oc.host(loc).detected is True and oc.host(loc).version == '2026.11.1'
    monkeypatch.setenv('FAKE_OPENCLAW_VERSION', '2026.9.36')
    found = oc.host(loc)
    assert found.detected is False and '2026.11.1 or newer' in found.detail
    result = oc.install(loc, read_json(loc.state_file))
    assert result['status'] == 'needs_attention' and '2026.11.1' in result['next'] and changes(store) == []
    monkeypatch.setenv('FAKE_OPENCLAW_VERSION', '2026.12.3')
    assert oc.found(loc)['newer_than_tested'] is True


def test_npms_command_file_on_windows_is_started_without_cmd(tmp_path, monkeypatch):
    """Windows: npm's openclaw.cmd hands every argument to cmd.exe, which can misread a JSON value's quotes and
    brackets; Setup starts the Node script that file names with Node directly, as the file itself would."""
    npm = tmp_path / 'npm'
    script = npm / 'node_modules' / 'openclaw' / 'openclaw.mjs'
    script.parent.mkdir(parents=True); script.write_text('#!/usr/bin/env node\n')
    (npm / 'node.exe').write_bytes(b'')
    shim = npm / 'openclaw.cmd'                       # as npm 7 and later write it
    shim.write_text('@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\n'
                    'CALL :find_dp0\r\n\r\nIF EXIST "%dp0%\\node.exe" (\r\n  SET "_prog=%dp0%\\node.exe"\r\n) ELSE (\r\n'
                    '  SET "_prog=node"\r\n  SET PATHEXT=%PATHEXT:;.JS;=;%\r\n)\r\n\r\nendLocal & goto #_undefined_# 2>NUL || '
                    'title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\openclaw\\openclaw.mjs" %*\r\n')
    assert cli.start_words(str(shim), windows=True) == [str(npm / 'node.exe'), str(script)]
    older = npm / 'older.cmd'                         # as older npm wrote it
    older.write_text('@IF EXIST "%~dp0\\node.exe" (\r\n  "%~dp0\\node.exe"  "%~dp0\\node_modules\\openclaw\\openclaw.mjs" %*\r\n'
                     ') ELSE (\r\n  @SETLOCAL\r\n  node  "%~dp0\\node_modules\\openclaw\\openclaw.mjs" %*\r\n)\r\n')
    assert cli.start_words(str(older), windows=True) == [str(npm / 'node.exe'), str(script)]
    stand_in = npm / 'other.cmd'
    stand_in.write_text('@"C:\\Tools\\python.exe" "C:\\Tools\\run.py" %*\r\n')
    assert cli.start_words(str(stand_in), windows=True) == [str(stand_in)]       # not npm's: started as it is
    assert cli.start_words(str(shim), windows=False) == [str(shim)]              # elsewhere nothing changes
    (npm / 'node.exe').unlink()
    monkeypatch.setattr(cli.shutil, 'which', lambda name: str(tmp_path / 'nodejs' / name))
    assert cli.start_words(str(shim), windows=True) == [str(tmp_path / 'nodejs' / 'node.exe'), str(script)]
    monkeypatch.setattr(cli.shutil, 'which', lambda name: None)
    assert cli.start_words(str(shim), windows=True) == [str(shim)]               # no Node found: started as it is
    script.unlink()
    monkeypatch.setattr(cli.shutil, 'which', lambda name: str(tmp_path / 'nodejs' / name))
    assert cli.start_words(str(shim), windows=True) == [str(shim)]               # its script is gone: as it is


def test_install_adds_only_setups_own_entries_after_a_backup(lab):
    loc, store = lab
    before = store.read_bytes()
    state = read_json(loc.state_file)
    result = oc.install(loc, state)
    assert result['status'] == 'installed', result
    folder = str(oc.plugin_folder(loc))
    after = config(store)
    assert after['_plugins']['project-memory']['rootDir'] == folder
    assert after['plugins']['entries']['project-memory'] == {'enabled': True, 'hooks': {'allowConversationAccess': True},
                                                            'config': {'dataFolder': str(loc.data)}}
    assert after['mcp']['servers']['project-memory'] == oc.connection(loc)
    assert after['agents'] == {'defaults': {'workspace': '/elsewhere'}}                  # never the person's agents
    # The plugin's files and its launcher, from the installed release
    for name in oc.PLUGIN_FILES:
        assert (oc.plugin_folder(loc) / name).read_bytes() == (PLUGIN / name).read_bytes()
    launcher = json.loads((loc.data / oc.LAUNCHER).read_text())
    assert launcher == {'format': 1, 'python': str(loc.interpreter), 'hook': str(loc.release / 'app/hook.py'),
                        'release': launcher['release']}
    # The backup was taken before the first change, of the file OpenClaw names
    record = state['openclaw']
    assert Path(record['backup']['path']).read_bytes() == before
    order = [c[:2] for c in calls(store)]
    assert order.index(['config', 'file']) < order.index(['plugins', 'install'])
    if loc.system == 'Darwin':
        script = (loc.data / oc.CONNECTOR).read_text()
        assert '--host openclaw' in script and str(loc.state_file) in script
        assert os.access(loc.data / oc.CONNECTOR, os.X_OK)
    # Install / update again: nothing new is changed in OpenClaw
    state['integrations'] = {'openclaw': result}
    write_json(loc.state_file, state)
    assert oc.current(loc, state) is True
    count = len(changes(store))
    again = oc.install(loc, state)
    assert again['status'] == 'installed' and len(changes(store)) == count


def test_a_plugin_or_connection_of_that_name_that_is_not_setups_is_left_alone(lab, tmp_path):
    loc, store = lab
    value = config(store)
    value['_plugins'] = {'project-memory': {'id': 'project-memory', 'rootDir': str(tmp_path / 'someone-else')}}
    value['mcp'] = {'servers': {'project-memory': {'command': 'their-own-server'}}}
    store.write_text(json.dumps(value))
    result = oc.install(loc, read_json(loc.state_file))
    assert result['status'] == 'needs_attention'
    text = ' '.join(result['notes'])
    assert 'plugin named "project-memory" that Setup did not install' in text
    assert 'memory connection named "project-memory" that Setup did not add' in text
    after = config(store)
    assert after['_plugins']['project-memory']['rootDir'] == str(tmp_path / 'someone-else')
    assert after['mcp']['servers']['project-memory'] == {'command': 'their-own-server'}
    assert 'entries' not in after.get('plugins', {})


def test_a_setting_the_person_changed_is_kept(lab):
    loc, store = lab
    state = read_json(loc.state_file)
    oc.install(loc, state)
    oc.cli.config_set(loc, oc.ACCESS_KEY, False, expect=True)              # the person turned conversation access off
    result = oc.install(loc, state)
    assert config(store)['plugins']['entries']['project-memory']['hooks']['allowConversationAccess'] is False
    assert any(oc.ACCESS_KEY in note for note in result['notes'])


def test_nix_managed_openclaw_is_not_changed(lab, monkeypatch):
    loc, store = lab
    monkeypatch.setenv('OPENCLAW_NIX_MODE', '1')
    result = oc.install(loc, read_json(loc.state_file))
    assert result['status'] == 'needs_attention' and 'Nix' in result['next'] and changes(store) == []


def test_remove_takes_out_only_what_setup_added(lab):
    loc, store = lab
    state = read_json(loc.state_file)
    oc.install(loc, state)
    lines = oc.remove_locked(loc, state)
    assert lines == []
    after = config(store)
    assert 'project-memory' not in after.get('_plugins', {})
    assert 'project-memory' not in after['plugins'].get('entries', {})      # its leftover {enabled: false} too
    assert 'project-memory' not in after['mcp']['servers']
    assert not oc.plugin_folder(loc).exists() and not (loc.data / oc.LAUNCHER).exists()
    assert 'openclaw' not in state
    # A connection the person changed since is kept, and said
    state = read_json(loc.state_file)
    oc.install(loc, state)
    oc.cli.config_set(loc, oc.CONNECTION_KEY, {'command': 'changed'}, expect=oc.connection(loc))
    lines = oc.remove_locked(loc, state)
    assert any('was changed since Setup added it' in line for line in lines)
    assert config(store)['mcp']['servers']['project-memory'] == {'command': 'changed'}


def test_going_back_to_a_release_without_openclaw_takes_it_out(lab, tmp_path):
    loc, store = lab
    state = read_json(loc.state_file)
    state['projects'] = {'/x/garden': {'hosts': ['codex', 'openclaw'], 'openclaw_grant': {'state': 'active'}}}
    state['integrations'] = {'openclaw': oc.install(loc, state)}
    older = tmp_path / 'releases' / '7.6.0'; (older / 'app').mkdir(parents=True)
    line = oc.repoint(loc, state, older, '7.6.0')
    assert 'no OpenClaw support' in line
    assert state['projects']['/x/garden'] == {'hosts': ['codex']} and 'openclaw' not in state['integrations']
    assert 'project-memory' not in config(store)['mcp']['servers']
    # A later release with OpenClaw support: the plugin's launcher names it
    state = read_json(loc.state_file); oc.install(loc, state)
    later = tmp_path / 'releases' / '7.7.1'; shutil.copytree(PLUGIN, later / 'app' / oc.PLUGIN_DIR)
    assert oc.repoint(loc, state, later, '7.7.1') is None
    assert json.loads((loc.data / oc.LAUNCHER).read_text())['hook'] == str(later / 'app/hook.py')
    if loc.system == 'Darwin':                    # the memory connection's launcher starts that release's connector
        launcher = (loc.data / oc.CONNECTOR).read_text()
        assert str(later / 'app/cowork-server') in launcher and str(later / 'python/bin/python3') in launcher
        assert state[oc.STATE_KEY]['files'][oc.CONNECTOR]['sha256'] == oc.digest(loc.data / oc.CONNECTOR)


def test_the_search_connector_reaches_openclaw_while_its_gateway_runs(lab, monkeypatch):
    loc, store = lab
    from pmsetup import search_connector as sc
    monkeypatch.setenv('FAKE_OPENCLAW_GATEWAY', '1')          # `mcp set` and `mcp unset` refused, as OpenClaw does
    assert sc.apply(loc, ['openclaw']) == {'openclaw': {'state': 'added'}}
    assert config(store)['mcp']['servers'][sc.NAME]['args'][-2:] == ['--app', 'openclaw']
    assert ['config', 'set'] in [c[:2] for c in calls(store)]
    assert sc.remove(loc, ['openclaw']) == []
    assert sc.NAME not in config(store)['mcp']['servers']


def test_setup_knows_openclaw_as_an_app():
    from pmsetup.integrations import EVENTS, HOST_NAMES
    assert HOST_NAMES['openclaw'] == 'OpenClaw'
    assert EVENTS['openclaw'] == list(oc.EVENTS)
    package = json.loads((PLUGIN / 'package.json').read_text())
    manifest = json.loads((PLUGIN / 'openclaw.plugin.json').read_text())
    assert manifest['id'] == oc.NAME and package['openclaw']['extensions'] == ['./index.js']
    assert package['openclaw']['compat']['minGatewayVersion'] == cli.text_version(oc.MINIMUM)
    assert 'dependencies' not in package and 'scripts' not in package
    assert set(manifest['configSchema']['properties']) == {'dataFolder'}


# ------------------------------------------------------------------------------------------- the plugin itself (Node)
HARNESS = r'''
import { pathToFileURL } from "node:url";
import { EventEmitter } from "node:events";
const [pluginPath, dataFolder, workspace, scenario] = process.argv.slice(2);
const { createPlugin, cue } = await import(pathToFileURL(pluginPath).href);
const sent = [];
const config = JSON.parse(scenario);
function spawn(python, args, options) {
  const child = new EventEmitter();
  child.exitCode = null;
  child.stdout = new EventEmitter();
  child.stdin = new EventEmitter();
  child.kill = () => { child.killed = true; };
  child.stdin.end = (body) => {
    const event = JSON.parse(body);
    sent.push({ python, args, cwd: options.cwd, windowsHide: options.windowsHide, event });
    const reply = config.replies[event.hook_event_name];
    if (reply === "hang") return;
    setTimeout(() => {
      if (reply) child.stdout.emit("data", Buffer.from(JSON.stringify(reply) + "\n"));
      child.exitCode = 0; child.emit("close", 0);
    }, 5);
  };
  return child;
}
let clock = 1000;
const plugin = createPlugin({ spawn, now: () => (config.hang ? (clock += 7000) : Date.now()) });
const hooks = {};
plugin.register({ pluginConfig: { dataFolder }, on: (name, handler) => { hooks[name] = handler; } });
const results = {};
for (const [name, event, ctx] of config.calls) {
  const value = await hooks[name](event, { ...ctx, workspaceDir: ctx.workspaceDir === undefined ? workspace : ctx.workspaceDir });
  results[name + ":" + (ctx.runId || "") + ":" + Object.keys(results).length] = value === undefined ? null : value;
}
const cues = {};
for (const text of config.cues || []) cues[text] = cue(text);
console.log(JSON.stringify({ sent, results, cues, hooks: Object.keys(hooks).sort() }));
'''

CUE_TABLE = [  # the engine's own rules give these codes (release-tests/test_v770_oc_openclaw.py checks the same table)
    ('This is important: the beds face south.', 'explicit'), ('We decided to use raised beds.', 'decision'),
    ('Is this important?', None), ('not important at all.', None), ('From now on, use metric units.', 'steer'),
    ('Name one vegetable.', None), ('> this is important\nok', None), ('```this is important``` fine', None),
    ('Milestone reached: the plan is done.', 'milestone'), ('Let\'s go with option B.', 'decision'),
    ('For the record, the shed stays.', 'explicit'), ('Remember this: water at dawn.', 'explicit'),
]


def node():
    """Node for the plugin's own tests (any Node 18 or newer runs it): on PATH, named by PROJECT_MEMORY_TEST_NODE, or in
    a usual place (the test runners start with a minimal PATH)."""
    for candidate in (os.environ.get('PROJECT_MEMORY_TEST_NODE'), shutil.which('node'), '/usr/local/bin/node',
                      '/opt/homebrew/bin/node'):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def run_plugin(tmp_path, calls_, replies=None, hang=False, cues=()):
    data = tmp_path / 'pmdata'; (data / 'bin').mkdir(parents=True)
    workspace = tmp_path / 'garden'; (workspace / 'project_memory/scripts').mkdir(parents=True)
    (workspace / 'project_memory/scripts/continuity_hook.py').write_text('# fixture\n')
    python = tmp_path / 'python3'; python.write_text(''); hook = tmp_path / 'hook.py'; hook.write_text('')
    (data / 'bin/project-memory-openclaw.json').write_text(json.dumps({'format': 1, 'python': str(python), 'hook': str(hook)}))
    harness = tmp_path / 'harness.mjs'; harness.write_text(HARNESS)
    scenario = json.dumps({'calls': calls_, 'replies': replies or {}, 'hang': hang, 'cues': list(cues)})
    done = subprocess.run([node(), str(harness), str(PLUGIN / 'index.js'), str(data), str(workspace), scenario],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout), workspace


def ctx(run=RUN, trigger='user', session=SESSION, **extra):
    return {'runId': run, 'trigger': trigger, 'sessionId': session, 'sessionKey': 'agent:main:main', 'agentId': 'main', **extra}


needs_node = pytest.mark.skipif(not node(), reason='Node is not on this computer')


@needs_node
def test_the_persons_message_is_recorded_once_without_its_text(tmp_path):
    words = 'Plant the made-up tomatoes by the south fence.'
    out, workspace = run_plugin(tmp_path, [
        ['before_model_resolve', {'prompt': words}, ctx(sessionLifecycleRevision=None)],
        ['before_prompt_build', {'prompt': words, 'messages': []}, ctx()],
        ['before_prompt_build', {'prompt': 'Before accepting the previous final answer...'}, ctx()],   # OpenClaw's own re-prompt
        ['before_prompt_build', {'prompt': words}, ctx(run='run-heartbeat', trigger='heartbeat')],
        ['before_prompt_build', {'prompt': words}, ctx(run='run-memory', trigger='memory')],
        ['before_prompt_build', {'prompt': words}, ctx(run='run-other', inputProvenance={'kind': 'inter_session'})],
        ['before_prompt_build', {'prompt': words}, ctx(run='run-inner', session='internal-session-effects-1')],
        ['before_prompt_build', {'prompt': words}, ctx(run='run-nowhere', workspaceDir='relative')],
    ], replies={'UserPromptSubmit': {'openclaw': {'format': 1, 'context': 'PROJECT MEMORY CAPTURE REQUIRED. made-up'}}})
    assert [s['event']['hook_event_name'] for s in out['sent']] == ['UserPromptSubmit']
    event = out['sent'][0]['event']
    assert event['session_id'] == SESSION and event['message_id'] == RUN and event['cwd'] == str(workspace)
    assert event['openclaw']['source'] == 'project-memory-openclaw' and 'agent_id' not in event
    assert 'tomatoes' not in json.dumps(out['sent'])                       # no message text ever leaves the plugin
    assert out['sent'][0]['args'][-2:] == ['--host', 'openclaw'] and out['sent'][0]['windowsHide'] is True
    first = [v for k, v in out['results'].items() if k.startswith('before_prompt_build')][0]
    assert first == {'prependContext': 'PROJECT MEMORY CAPTURE REQUIRED. made-up'}
    assert out['hooks'] == sorted(['after_compaction', 'after_tool_call', 'before_agent_finalize', 'before_compaction',
                                   'before_model_resolve', 'before_prompt_build', 'model_call_started', 'session_start'])


@needs_node
def test_a_new_session_or_a_reset_is_reported_and_starts_a_new_chat(tmp_path):
    out, _ = run_plugin(tmp_path, [
        ['session_start', {'sessionId': SESSION, 'sessionKey': 'agent:main:main', 'resumedFrom': SESSION}, ctx()],
        ['before_model_resolve', {'prompt': ''}, ctx(sessionLifecycleRevision=REVISION.upper())],
        ['before_prompt_build', {'prompt': 'made-up'}, ctx()],
    ])
    names = [s['event']['hook_event_name'] for s in out['sent']]
    assert names == ['SessionStart', 'UserPromptSubmit']
    assert out['sent'][0]['event']['source'] == 'clear'
    assert {s['event']['session_id'] for s in out['sent']} == {SESSION + '.' + REVISION}


@needs_node
def test_a_checkpoint_request_becomes_one_revise_pass_and_usage_is_counted(tmp_path):
    usage_message = {'role': 'assistant', 'usage': {'input': 30, 'output': 70, 'cacheRead': 30000, 'cacheWrite': 0,
                                                    'contextUsage': {'promptTokens': 30030, 'totalTokens': 30100}}}
    out, _ = run_plugin(tmp_path, [
        ['model_call_started', {'sessionId': SESSION, 'contextTokenBudget': 32768, 'contextWindowSource': 'modelsConfig',
                                'model': 'fixture-model'}, ctx()],
        ['before_prompt_build', {'prompt': 'This is important: water at dawn.'}, ctx()],
        ['after_tool_call', {'toolName': 'exec', 'toolCallId': 'call-1', 'result': {'content': 'x' * 100}}, ctx()],
        ['before_agent_finalize', {'runId': RUN, 'messages': [usage_message]}, ctx()],
        ['before_agent_finalize', {'runId': RUN, 'messages': [usage_message]}, ctx()],      # the revise pass ends
        ['before_agent_finalize', {'runId': 'never-seen'}, ctx(run='never-seen')],
    ], replies={'Stop': {'openclaw': {'format': 1, 'revise': 'PROJECT MEMORY CHECKPOINT REQUEST CPREQ-1'}}})
    names = [s['event']['hook_event_name'] for s in out['sent']]
    assert names == ['UserPromptSubmit', 'PostToolUse', 'Stop']
    prompt, tool, stop = (s['event'] for s in out['sent'])
    assert prompt['priority_cue'] == 'explicit' and 'water' not in json.dumps(prompt)
    assert (tool['tool_name'], tool['tool_call_id']) == ('exec', 'call-1') and tool['tool_response_bytes'] > 100
    assert stop['usage'] == {'used_tokens': 30100, 'window_tokens': 32768, 'window_source': 'modelsConfig',
                             'model': 'fixture-model'}
    assert stop['stop_hook_active'] is False and stop['event_id'] == 'stop-' + RUN
    finals = [v for k, v in out['results'].items() if k.startswith('before_agent_finalize')]
    assert finals[0] == {'action': 'revise', 'reason': 'PROJECT MEMORY CHECKPOINT REQUEST CPREQ-1',
                         'retry': {'instruction': finals[0]['retry']['instruction'], 'idempotencyKey': 'project-memory-checkpoint',
                                   'maxAttempts': 1}}
    assert finals[1] is None and finals[2] is None


@needs_node
def test_a_slow_or_failing_dispatcher_returns_nothing(tmp_path):
    out, _ = run_plugin(tmp_path, [['before_prompt_build', {'prompt': 'made-up'}, ctx()]],
                        replies={'UserPromptSubmit': 'hang'}, hang=True)
    assert list(out['results'].values()) == [None]
    out, _ = run_plugin(tmp_path / 'b', [['before_prompt_build', {'prompt': 'made-up'}, ctx()]],
                        replies={'UserPromptSubmit': {'not': 'the plugin shape'}})
    assert list(out['results'].values()) == [None]


@needs_node
def test_the_plugin_reads_importance_cues_by_the_engines_rules(tmp_path):
    out, _ = run_plugin(tmp_path, [], cues=[text for text, _ in CUE_TABLE])
    assert out['cues'] == {text: code for text, code in CUE_TABLE}


# ------------------------------------------------------------------------------------------- the connector's OpenClaw mode
def connector(monkeypatch):
    folder = str(ROOT / 'cowork-server')
    monkeypatch.syspath_prepend(folder)
    import project_memory_cowork_protocol as protocol
    import project_memory_cowork_roots as roots
    return protocol, roots


def test_the_connector_serves_openclaw_chats_and_projects_only(monkeypatch, tmp_path):
    protocol, roots = connector(monkeypatch)
    assert protocol.not_openclaw_chat({'host_session_key': 'openclaw:' + SESSION}) is False
    for key in ('claude-code:' + SESSION, 'cowork:x', 'codex:y', 'openclaw:', 7):
        assert protocol.not_openclaw_chat({'host_session_key': key}) is True, key
    assert protocol.not_openclaw_chat({}) is False                   # discover and health name no chat
    assert protocol.OPENCLAW_KEY_REASON in protocol.TRANSPORT_REASONS
    grant = {'state': 'active', 'grant_id': '5f0c8a52-2d7e-4b8e-9a43-1c6f0e9b7d21', 'granted_ms': 5}
    entry = {'hosts': ['openclaw', 'cowork'], 'openclaw_grant': grant}
    assert roots.standing_grant(entry, 'openclaw_grant') == {'grant_id': grant['grant_id'], 'granted_ms': 5}
    assert roots.standing_grant(entry) is None                       # Cowork's own grant is a different field
    with pytest.raises(ValueError):
        roots.RootRegistry(tmp_path / 'installation.json', host='claude-code')
    assert roots.RootRegistry(tmp_path / 'installation.json', host='openclaw').host == 'openclaw'
    assert roots.RootRegistry(tmp_path / 'installation.json').host == 'cowork'


def test_the_connectors_openclaw_mode_says_how_to_turn_saving_on(monkeypatch, tmp_path):
    connector(monkeypatch)
    import project_memory_cowork_dispatch as dispatch
    router = dispatch.Dispatcher(tmp_path / 'installation.json', host='openclaw')
    assert (router.host, router.reader, router.cowork_chats_only) == ('openclaw', 'openclaw', False)
    monkeypatch.setattr(router, 'saving_allowed', lambda root: False)
    out = router.with_saving_state('/x', 'discover', {'ok': True, 'data': {}})
    assert out['data']['openclaw_saving']['active'] is False
    assert 'OpenClaw may save without asking' in out['data']['openclaw_saving']['how_to_turn_on']
    refused = {'ok': False, 'error': {'code': 'CURRENT_REQUEST_CAPTURE_REQUIRED'}, 'data': {}}
    assert 'openclaw_saving' in router.with_saving_state('/x', 'prepare_context', refused)['data']
    monkeypatch.setattr(router, 'saving_allowed', lambda root: True)
    assert 'openclaw_saving' not in router.with_saving_state('/x', 'discover', {'ok': True, 'data': {}})['data']
    import asyncio
    out = asyncio.run(router.call('/x', 'search_memory', {'host_session_key': 'claude-code:' + SESSION, 'query': 'x'}))
    assert out['error']['code'] == 'HOST_MISMATCH' and 'OpenClaw chats' in out['error']['message']
    cowork = dispatch.Dispatcher(tmp_path / 'installation.json')
    assert (cowork.host, cowork.cowork_chats_only) == ('cowork', True)
