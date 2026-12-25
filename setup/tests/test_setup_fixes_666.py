# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.6 Setup fixes found in live tests on Windows.

W19: adding Cowork to a project that already had Claude Code changed nothing (its plan is
     already current), so Setup never recorded the Cowork link and Cowork saving could not be
     switched on.
W20: Setup's Cowork plugin was named "project-memory", the name of the older plugins with
     hooks; once imported into the Claude app (which enables it in the settings Claude Code
     reads too), Setup's hook dispatcher stood Claude Code's hooks down in every project.
W21: the plugin's embedding bridge needed uvx, which ordinary computers do not have.
W16: an earlier build of the same version was refused with a generic message.
F22: agents ran the activation helper with `python -I`, which could not import Setup's package.
F29, F30: Setup's search check and the Cowork bridge send the engine's embedding options.
"""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import zipfile

import pytest

from pmsetup import cowork_plugin, downloads, finish_steps, legacy
from pmsetup.project_setup import ProjectSetup
from pmsetup.projects import inspect_project
from pmsetup.system import read_json, write_json
from fixture_paths import engine_root

ROOT = Path(__file__).resolve().parents[1]
OLD_UPLOAD = 'project-memory@local-desktop-app-uploads'


def project(loc, name='one'):
    root = loc.home / name; root.mkdir()
    return inspect_project(root)


def current_runner(calls):
    def runner(args, **kw):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout='{"ok":true,"state":"already_current"}')
    return runner


def earlier_cowork_upload(loc, *, hooks=False):
    """The folder the Claude app keeps an uploaded 6.6.5 Cowork plugin in, enabled for Claude Code."""
    folder = loc.home / '.claude/plugins/marketplaces/local-desktop-app-uploads/project-memory'
    (folder / 'mcp-host').mkdir(parents=True)
    (folder / 'mcp-host/project_memory_cowork_server.py').write_text('# Setup Cowork host\n', encoding='utf-8')
    if hooks:
        (folder / 'hooks').mkdir()
    write_json(loc.home / '.claude/settings.json', {'enabledPlugins': {OLD_UPLOAD: True}})
    return folder


# W19

def test_cowork_on_a_claude_code_project_is_linked_without_changing_the_project(loc):
    row = project(loc); write_json(loc.state_file, {'format': 2, 'projects': {}}); calls = []
    service = ProjectSetup(loc, idle_probe=lambda *a: pytest.fail('a link changes nothing, so it waits for nothing'),
                           runner=current_runner(calls))
    result = service.apply([row], ['claude-code', 'cowork'])
    assert result[0]['state'] == 'installed', result
    assert result[0]['hosts']['cowork'] == {'state': 'already_current', 'installation_verified': True, 'linked': True}
    assert result[0]['hosts']['claude-code'] == {'state': 'already_current', 'installation_verified': True}
    assert all('--apply' not in args for args in calls)
    assert read_json(loc.state_file)['projects'][row.path]['hosts'] == ['cowork']
    again = ProjectSetup(loc, idle_probe=lambda *a: [], runner=current_runner(calls)).apply([row], ['cowork'])
    assert 'linked' not in again[0]['hosts']['cowork']
    assert read_json(loc.state_file)['projects'][row.path]['hosts'] == ['cowork']


def test_the_cowork_link_lets_the_default_cowork_saving_grant_apply(loc):
    from pmsetup.cowork_grant import apply_defaults, cowork_projects
    row = project(loc); write_json(loc.state_file, {'format': 2, 'projects': {}})
    ProjectSetup(loc, idle_probe=lambda *a: [], runner=current_runner([])).apply([row], ['claude-code', 'cowork'])
    apply_defaults(loc, [row.path])
    rows = cowork_projects(read_json(loc.state_file))
    assert len(rows) == 1


# W20

def test_the_cowork_plugin_has_its_own_name(loc):
    with zipfile.ZipFile(io.BytesIO(cowork_plugin.package(loc))) as archive:
        manifest = json.loads(archive.read('.claude-plugin/plugin.json'))
        readme = archive.read('README.md').decode()
    assert manifest['name'] == 'project-memory-cowork'
    assert not legacy.memory_plugin('project-memory-cowork@local-desktop-app-uploads')
    assert 'remove that one' in readme


def test_an_earlier_setups_cowork_plugin_never_stands_claude_code_hooks_down(loc):
    folder = earlier_cowork_upload(loc)
    selected = loc.home / 'proj'; selected.mkdir()
    assert legacy.active_project_plugins(loc, selected, 'claude-code') == []
    assert legacy.inspect_legacy(loc, ['claude-code']) == []
    assert legacy.project_plan(loc, selected, 'claude-code')['changes'] == []
    (folder / 'hooks').mkdir()      # a plugin with hooks under that name is a real legacy plugin
    assert legacy.active_project_plugins(loc, selected, 'claude-code') == [OLD_UPLOAD]


def test_a_cached_copy_of_the_earlier_plugin_is_recognised_too(loc):
    write_json(loc.home / '.claude/settings.json', {'enabledPlugins': {OLD_UPLOAD: True}})
    cached = loc.home / '.claude/plugins/cache/local-desktop-app-uploads/project-memory/6.6.5'
    (cached / 'mcp-host').mkdir(parents=True); (cached / 'mcp-host/project_memory_cowork_server.py').write_text('#\n')
    assert legacy.active_project_plugins(loc, loc.home, 'claude-code') == []


def test_other_project_memory_plugins_are_still_legacy_plugins(loc):
    write_json(loc.home / '.claude/settings.json', {'enabledPlugins': {'project-memory@pm-marketplace': True,
                                                                     OLD_UPLOAD: True}})
    assert legacy.active_project_plugins(loc, loc.home, 'claude-code') == [OLD_UPLOAD, 'project-memory@pm-marketplace']
    for name in ('project-memory@../x', 'project-memory@a/b', 'project-memory', 'other@local-desktop-app-uploads'):
        assert not legacy.setup_cowork_plugin(loc.home / '.claude/plugins', name)


def test_setup_asks_to_remove_the_earlier_cowork_plugin(loc):
    zip_path = loc.data / finish_steps.PLUGIN_ZIP; zip_path.parent.mkdir(parents=True); zip_path.write_bytes(b'zip')
    digest = hashlib.sha256(b'zip').hexdigest()
    folder = earlier_cowork_upload(loc)
    status = finish_steps.plugin_status(loc, {'cowork_plugin_imported': digest})
    assert status['state'] == 'todo' and status['title'] == 'Remove the earlier Cowork plugin'
    assert 'project-memory-cowork' in status['detail']
    fresh = finish_steps.plugin_status(loc, {'changes_summary': {'integrations_updated': ['cowork']}})
    assert fresh['title'] == 'Import the Cowork plugin' and 'remove the earlier plugin' in fresh['detail']
    import shutil; shutil.rmtree(folder)
    assert finish_steps.plugin_status(loc, {'cowork_plugin_imported': digest})['state'] == 'done'


# W21

@pytest.mark.parametrize('system', ['Darwin', 'Windows'])
def test_the_embedding_bridge_runs_with_setups_private_python(loc, system):
    loc.system = system
    bridge = cowork_plugin.configuration(loc)['mcpServers']['project-memory-embed-bridge']
    # 6.6.8 (F56): on a Mac through the launcher in Setup's data folder, which starts that same Python.
    if system == 'Darwin':
        assert bridge['command'] == str(loc.data / 'bin/project-memory-python.sh')
        assert str(loc.interpreter) in cowork_plugin.launcher_script(loc).decode()
    else:
        assert bridge['command'] == str(loc.interpreter)
    assert bridge['args'] == ['-I', '-B', '${CLAUDE_PLUGIN_ROOT}/mcp-bridge/project_memory_bridge.py']
    assert 'uvx' not in json.dumps(cowork_plugin.configuration(loc))


def test_the_bridge_needs_nothing_beside_itself():
    run = subprocess.run([sys.executable, '-I', '-B', str(ROOT / 'cowork-bridge/project_memory_bridge.py'), '--version'],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert 'project-memory-bridge' in run.stdout


# F22

@pytest.mark.parametrize('script', ['activate.py', 'statusline_setup.py', 'adapter_setup.py', 'move.py'])
def test_the_helpers_run_with_python_isolated_mode(script):
    run = subprocess.run([sys.executable, '-I', str(ROOT / script), '--help'], capture_output=True, text=True, timeout=120)
    assert 'ModuleNotFoundError' not in run.stderr, run.stderr
    assert run.returncode == 0, run.stderr


# F29, F30

def test_setup_and_the_bridge_send_the_engines_embedding_options():
    # 7.8.0: a 2,048-token context everywhere (the engine, Setup's check and the Cowork bridge): Ollama loads the
    # model again whenever two callers send different options.
    engine = (engine_root() / 'codex-skills-folder/project-memory/scripts/memory_db.py').read_text(encoding='utf-8')
    assert "EMBED_OPTIONS = {'num_ctx': 2048}" in engine and "EMBED_KEEP_ALIVE = '30m'" in engine
    assert downloads.EMBED_OPTIONS == {'num_ctx': 2048} and downloads.EMBED_KEEP_ALIVE == '30m'
    assert downloads.embed_body('m', []) == {'model': 'm', 'input': [], 'options': {'num_ctx': 2048}, 'keep_alive': '30m'}
    assert downloads.unload_body('m') == {'model': 'm', 'input': [], 'options': {'num_ctx': 2048}, 'keep_alive': 0}
    bridge = (ROOT / 'cowork-bridge/project_memory_bridge.py').read_text(encoding='utf-8')
    assert "EMBED_OPTIONS = {'num_ctx': 2048}" in bridge and "EMBED_KEEP_ALIVE = '30m'" in bridge
    probe = (ROOT / 'pmsetup/embedding_probe.py').read_text(encoding='utf-8')
    assert "embed_body(model, [])" in probe and "'5m'" not in probe


# W16

def test_an_earlier_build_of_the_same_version_is_named_plainly():
    text = (ROOT / 'pmsetup/engine.py').read_text(encoding='utf-8')
    assert 'An earlier build of Project Memory {VERSION} is already installed, with different files.' in text
    assert 'Your memories are safe.' in text
