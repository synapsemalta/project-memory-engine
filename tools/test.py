# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Run the tests on packages put together from this repository (tools/assemble.py runs first).

    python3 tools/test.py engine                                  the memory engine (about 5,000 tests; about two hours)
    python3 tools/test.py engine release-tests/test_continuity_core.py release-tests/test_v830_ranking.py
    python3 tools/test.py setup                                   Setup and the control panel's server (about 1,750 tests, 10 minutes)
    python3 tools/test.py setup tests/test_help_menu_674.py
    python3 tools/test.py panel                                   the control panel in a real browser (needs Node.js and Playwright with Chromium)
    python3 tools/test.py codex                                   fetches the Codex program that the tests of Codex's own hook review talk to
                                                                  (once, a large download from Codex's releases); without it "setup" leaves them out

Needs Python 3.13 with setup/requirements-build.txt and pytest-timeout installed. Everything runs in a folder and a home folder made
for the run: no project of yours, none of your settings and no memory you really use is touched.
"""
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'build/codex-test-helper'
PYTEST = [sys.executable, '-B', '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-rfE', '--timeout=600']


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ('engine', 'setup', 'panel', 'codex'):
        raise SystemExit(__doc__)
    part, chosen = sys.argv[1], sys.argv[2:]
    if sys.version_info[:2] != (3, 13):
        raise SystemExit('The tests need Python 3.13; this is ' + platform.python_version() + '.')
    here = {'Darwin': 'mac', 'Windows': 'windows'}.get(platform.system(), 'linux')
    with tempfile.TemporaryDirectory(prefix='project-memory-tests-', ignore_cleanup_errors=True) as folder:
        work = Path(folder).resolve()
        subprocess.run([sys.executable, '-B', str(ROOT / 'tools/assemble.py'), '--out', str(work)], check=True)
        home = work / 'home'
        home.mkdir()
        # without what this terminal inherited from an AI app, from another Qt program or for another Python
        env = {k: v for k, v in os.environ.items() if not k.startswith(('CLAUDE', 'CODEX', 'OPENCLAW', 'PROJECT_MEMORY', 'MEMORY_', 'PYTEST', 'PYTHON',
                                                                       'QT_', 'QML', 'PYSIDE', '_PYI', 'DYLD_', 'LD_'))}
        env.update(HOME=str(home), USERPROFILE=str(home), MEMORY_DIRECT_IO='1', PYTHONDONTWRITEBYTECODE='1', QT_QPA_PLATFORM='offscreen')
        node = shutil.which('node')
        if here == 'windows':
            env.update(LOCALAPPDATA=str(home / 'AppData/Local'), APPDATA=str(home / 'AppData/Roaming'))
        else:       # the system's own programs only: no test may find your Claude Code, Codex or Ollama
            env['PATH'] = os.pathsep.join([str(Path(sys.executable).parent), '/usr/bin', '/bin', '/usr/sbin', '/sbin'])
        if part == 'engine':
            # one test compares the package with the one of the other system
            env.update(PROJECT_MEMORY_WINDOWS_RELEASE_ROOT=str(work / 'engine-windows'), PROJECT_MEMORY_MAC_LINUX_RELEASE_ROOT=str(work / 'engine-mac'))
            return subprocess.run([*PYTEST, *(chosen or ['release-tests'])], cwd=work / ('engine-' + here), env=env).returncode
        if part == 'codex':
            for name in ('pmsetup', 'tools'):
                shutil.copytree(work / 'application' / name, HELPER / name, dirs_exist_ok=True)
            shutil.copy2(work / 'application/release.json', HELPER / 'release.json')
            return subprocess.run([sys.executable, '-B', str(HELPER / 'tools/prepare_codex_test_helper.py')], cwd=HELPER, env=env).returncode
        if part == 'setup':
            env.update(PROJECT_MEMORY_TEST_PYTHON=sys.executable, **({'PROJECT_MEMORY_TEST_NODE': node} if node else {}))
            if (HELPER / '.native-codex/cli-info.json').is_file():
                env['PROJECT_MEMORY_TEST_CODEX_ROOT'] = str(HELPER)
            elif not chosen:
                chosen = ['tests', '--ignore=tests/test_hook_review.py']
                print('Left out: tests/test_hook_review.py. It talks to a real Codex program: "python3 tools/test.py codex" fetches it once.')
            return subprocess.run([*PYTEST, *(chosen or ['tests'])], cwd=work / 'application', env=env).returncode
        if not node:
            raise SystemExit('The control panel is tested in a browser: install Node.js, then "npm install playwright" and "npx playwright install chromium".')
        shutil.copytree(ROOT / 'panel/test', work / 'panel-test')
        (work / 'panel-test/package.json').write_text('{"type": "commonjs"}\n', encoding='utf-8')
        # npm looks for modules beside the script and above it, so the repository's own node_modules is named here
        env.update(PM_PYTHON=sys.executable, PM_APP=str(work / 'application'), PM_ENGINE=str(work / ('engine-' + here)),
                   NODE_PATH=os.pathsep.join(filter(None, [str(ROOT / 'node_modules'), os.environ.get('NODE_PATH', '')])),
                   PLAYWRIGHT_BROWSERS_PATH=os.environ.get('PLAYWRIGHT_BROWSERS_PATH') or str(browsers()), ONLY='|'.join(chosen))
        return subprocess.run([node, 'ui_test.js'], cwd=work / 'panel-test', env=env).returncode


def browsers():
    """Where Playwright keeps its browsers (the tests' own home folder has none)."""
    if platform.system() == 'Darwin':
        return Path.home() / 'Library/Caches/ms-playwright'
    if platform.system() == 'Windows':
        return Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local')) / 'ms-playwright'
    return Path.home() / '.cache/ms-playwright'


if __name__ == '__main__':
    sys.exit(main())
