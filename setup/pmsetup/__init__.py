# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Project Memory's permanent installation and maintenance application."""
VERSION = "8.3.1"
ENGINE_VERSION = "8.3.1"
# A Windows-only respin under the same version (6.6.5 build 2: the busy-move retry and the
# long-paths switch; build 3: the engine's Git/stdin fix in the Windows package and Setup
# fixes W5, W8, W9, W10, W11, W12). Shown on Windows so builds stay distinguishable in the
# window and in diagnostics; 1 means the first build of a version (6.6.6: no label).
WINDOWS_BUILD = 1


def build_label(system):
    return f"Windows build {WINDOWS_BUILD}" if system == "Windows" and WINDOWS_BUILD > 1 else ""


COWORK_SERVER_FILES = ('project_memory_cowork_server.py', 'project_memory_cowork_dispatch.py',
    'project_memory_cowork_worker.py', 'project_memory_cowork_protocol.py',
    'project_memory_cowork_roots.py', 'project_memory_cowork_health.py', 'project_memory_cowork_job.py',
    'pm_cowork_storage.py', 'pm_cowork_windows_fs.py', 'pm_cowork_meta_probe.py',
    'memory_v65_adapter_base.py', 'memory_v65_health.py', 'memory_v65_health_tiers.py',
    'memory_v65_mcp_health.py', 'memory_v65_adapter_cowork.py', 'memory_v65_adapter_state.py',
    'memory_v65_adapter_bundle.py', 'pyproject.toml', 'README.md',
    'ADAPTER-MANIFEST.json')
COWORK_BRIDGE_FILES = ('project_memory_bridge.py', 'pyproject.toml', 'REGISTER.md')
# 7.7.0: the OpenClaw plugin Setup links into OpenClaw (plain JavaScript, no dependencies).
OPENCLAW_PLUGIN_FILES = ('package.json', 'openclaw.plugin.json', 'index.js')
# 7.2: Project Memory search for other apps (read-only), on the Cowork connector's transport.
SEARCH_SERVER_FILES = ('project_memory_search_server.py', 'project_memory_search_worker.py',
                       'project_memory_search_roots.py', 'project_memory_family.py', 'project_memory_panel_search.py',
                       'README.md')
# 7.0: the control panel's page (built from its sources by the release tools), its fonts and their licence.
PANEL_FILES = (('index.html', 'app.js') +
               tuple('fonts/' + name for name in (
                   'dm-sans-latin-400-normal.woff2', 'dm-sans-latin-500-normal.woff2', 'dm-sans-latin-600-normal.woff2',
                   'space-grotesk-latin-600-normal.woff2', 'LICENSE-dm-sans.txt', 'LICENSE-space-grotesk.txt')))
APPLICATION_FILES = (('activate.py', 'hook.py', 'core_acceptance.py', 'search_start.py',
                      'statusline.py', 'statusline_setup.py', 'adapter_setup.py', 'move.py', 'panel.py',
                      'watch_service.py') +
                     tuple('panel/' + name for name in PANEL_FILES) +
                     tuple('cowork-server/' + name for name in COWORK_SERVER_FILES) +
                     tuple('cowork-bridge/' + name for name in COWORK_BRIDGE_FILES) +
                     tuple('search-server/' + name for name in SEARCH_SERVER_FILES) +
                     tuple('openclaw-plugin/' + name for name in OPENCLAW_PLUGIN_FILES))

# 6.6.7 (F48): everything Project Memory's private Python carries (mcp brings anyio, httpx and
# certifi with it); tools/build.py installs exactly these. The activation helper's check for
# running memory helpers (F23) needs psutil, which the first 6.6.7 builds left out: the QA
# project's update stopped with "No module named 'psutil'". Code the private
# Python runs may import only the standard library, its own files, the engine's modules and
# these; tests/test_runtime_imports_667.py holds every such script to that.
RUNTIME_REQUIREMENTS = ('mcp==1.30.0', 'tzdata==2026.5', 'psutil==7.0.0')
# One check, run as  <private python> -I -B -c RUNTIME_PROBE [application folder]  by the build,
# the frozen self-test and Install / update: SQLite FTS5, exactly the packages above and, given
# the folder, the activation helper plus every module it loads later. A private Python that
# lacks a part fails there, before any project is touched. -B writes nothing, so the signed Mac
# app and the installed release stay byte-identical. Prints one line of JSON.
RUNTIME_PROBE = (
    "import sys,json,sqlite3,importlib,importlib.metadata as m\n"
    "sqlite3.connect(':memory:').execute('CREATE VIRTUAL TABLE t USING fts5(body)')\n"
    f"pins=dict(r.split('==') for r in {RUNTIME_REQUIREMENTS!r})\n"
    "found={n:m.version(n) for n in pins}\n"
    "if found!=pins:raise SystemExit('private Python packages %r, expected %r'%(found,pins))\n"
    "import psutil;psutil.Process().pid\n"
    "if len(sys.argv)>1:\n"
    "    sys.path.insert(0,sys.argv[1]);import activate,panel\n"
    "    for n in activate.RUNTIME_MODULES:importlib.import_module(n)\n"
    "print(json.dumps({'python':sys.version.split()[0],**found}))\n")
