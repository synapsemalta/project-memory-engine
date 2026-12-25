# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: Setup's Control panel button, how it starts the panel, and what an update does with settings.

The button starts the installed release's app/panel.py with Setup's private Python (or the running
panel hands out a new one-time link) and opens the link in the browser; the panel outlives Setup.
Install / update gives each project its entry in settings.json once, carrying the values its
config.yaml chose, and never changes config.yaml (going back to 6.7.x finds it as it was).
"""
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pmsetup import VERSION, APPLICATION_FILES, PANEL_FILES, control_panel  # noqa: E402
from pmsetup.system import Locations, SetupError  # noqa: E402

LINK = 'http://127.0.0.1:5555/open?t=' + 'a' * 43


@pytest.fixture(scope='module')
def engine_tree(request):
    configured = os.environ.get('PM_PANEL_TEST_ENGINE')
    return Path(configured) if configured else Path(request.getfixturevalue('package'))


class FakeProcess:
    def __init__(self, line=None, block=False):
        self.block, self.killed = block, False
        self.stdout = self if block else io.StringIO(line)

    def readline(self):            # a panel that never answers
        time.sleep(5)
        return ''

    def close(self):
        pass

    def wait(self):
        return 0

    def kill(self):
        self.killed = True


def installed(loc):
    (loc.release / 'app').mkdir(parents=True)
    (loc.release / 'app' / 'panel.py').write_text('')
    loc.interpreter.parent.mkdir(parents=True)
    loc.interpreter.write_text('')


def test_the_panel_files_travel_with_every_release():
    assert 'panel.py' in APPLICATION_FILES
    for name in PANEL_FILES:
        assert 'panel/' + name in APPLICATION_FILES and (ROOT / 'panel' / name).is_file(), name
    page = (ROOT / 'panel' / 'index.html').read_text(encoding='utf-8')
    assert '<script src="app.js"></script>' in page
    assert '__PM' not in page and 'pm-csrf' not in page, 'the page holds no secret: its tab trades the link for a session key'
    assert 'googleapis' not in page and 'gstatic' not in page, 'nothing is fetched from anywhere else'
    assert {p.relative_to(ROOT / 'panel').as_posix() for p in (ROOT / 'panel').rglob('*') if p.is_file()} == set(PANEL_FILES), 'every file of the page is on the list'
    for family in ('dm-sans', 'space-grotesk'):
        assert 'SIL Open Font License' in (ROOT / 'panel' / 'fonts' / ('LICENSE-' + family + '.txt')).read_text(encoding='utf-8')


def test_before_install_it_says_what_to_do(loc):
    with pytest.raises(SetupError) as raised:
        control_panel.command(loc)
    assert raised.value.code == 'PANEL_NOT_INSTALLED' and 'Install / update' in raised.value.remedy


def test_it_starts_the_installed_panel_with_the_private_python_and_returns_the_link(loc):
    installed(loc)
    seen = {}

    def popen(args, **options):
        seen.update(args=args, options=options)
        return FakeProcess(json.dumps({'ok': True, 'url': LINK, 'port': 5555}) + '\n')
    assert control_panel.start(loc, popen=popen) == LINK
    assert seen['args'] == [str(loc.interpreter), '-I', '-B', str(loc.release / 'app' / 'panel.py'), '--data', str(loc.data)]
    assert seen['options']['stdin'] is subprocess.DEVNULL and seen['options']['stderr'] is subprocess.DEVNULL
    if os.name != 'nt':
        assert seen['options']['start_new_session'] is True, 'closing Setup does not close the panel'


@pytest.mark.parametrize('line,code', [
    ('', 'PANEL_RESPONSE'),
    ('Traceback (most recent call last)\n', 'PANEL_RESPONSE'),
    (json.dumps({'ok': False, 'code': 'PACKAGE_MISSING', 'message': 'The package was not found.', 'remedy': 'Run Diagnostics.'}) + '\n',
     'PACKAGE_MISSING'),
    (json.dumps({'ok': True, 'url': 'http://evil.example/open?t=' + 'a' * 43, 'port': 5555}) + '\n', 'PANEL_RESPONSE'),
    (json.dumps({'ok': True, 'url': 'http://127.0.0.1:5555/', 'port': 5555}) + '\n', 'PANEL_RESPONSE'),
    # a host dressed up as 127.0.0.1 (the part before @ is a user name), another port, or no port named
    (json.dumps({'ok': True, 'url': 'http://127.0.0.1:5555@phish.example/open?t=' + 'a' * 43, 'port': 5555}) + '\n', 'PANEL_RESPONSE'),
    (json.dumps({'ok': True, 'url': 'http://127.0.0.1:5556/open?t=' + 'a' * 43, 'port': 5555}) + '\n', 'PANEL_RESPONSE'),
    (json.dumps({'ok': True, 'url': 'http://127.0.0.1:5555/open?t=' + 'a' * 43}) + '\n', 'PANEL_RESPONSE'),
    (json.dumps({'ok': True, 'url': 'http://127.0.0.1:5555/open?t=abc#x', 'port': 5555}) + '\n', 'PANEL_RESPONSE'),
])
def test_answers_it_wont_open(loc, line, code):
    installed(loc)
    with pytest.raises(SetupError) as raised:
        control_panel.start(loc, popen=lambda args, **options: FakeProcess(line))
    assert raised.value.code == code


def test_a_panel_that_never_answers_is_stopped(loc):
    installed(loc)
    process = FakeProcess(block=True)
    with pytest.raises(SetupError) as raised:
        control_panel.start(loc, popen=lambda args, **options: process, seconds=0.2)
    assert raised.value.code == 'PANEL_START_TIMEOUT' and process.killed


@pytest.mark.skipif(os.name == 'nt', reason='the release layout here uses a POSIX launcher script')
def test_the_real_panel_starts_once_and_hands_out_new_links(tmp_path, engine_tree):
    """A release laid out the way Install / update leaves it: app/, package/<engine>, python/."""
    from pmsetup.engine import copy_application
    data = tmp_path / 'data'
    release = data / 'releases' / VERSION
    release.mkdir(parents=True)
    copy_application(ROOT, release / 'app')
    (release / 'package').mkdir()
    os.symlink(engine_tree, release / 'package' / engine_tree.name)
    launcher = release / 'python' / 'bin' / 'python3'
    launcher.parent.mkdir(parents=True)
    launcher.write_text('#!/bin/sh\nexec ' + sys.executable + ' "$@"\n')
    launcher.chmod(0o755)
    (data / 'installation.json').write_text(json.dumps({'format': 2, 'projects': {}}))
    os.chmod(data / 'installation.json', 0o600)
    loc = Locations('Darwin', tmp_path / 'home', data, ROOT)
    url = control_panel.start(loc)
    try:
        port = int(url.split('127.0.0.1:', 1)[1].split('/', 1)[0])
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
        conn.request('GET', url.split(str(port), 1)[1], headers={'Host': '127.0.0.1:' + str(port)})
        response = conn.getresponse(); response.read()
        assert response.status == 303 and response.getheader('Location').startswith('/#launch=')
        assert response.getheader('Set-Cookie') is None, 'no cookie: the page keeps its session key in its own tab'
        again = control_panel.start(loc)
        assert again != url and again.startswith('http://127.0.0.1:' + str(port) + '/open?t='), 'one panel, a new link'
        state = json.loads((data / 'panel' / 'panel.json').read_text())
        assert state['port'] == port and oct((data / 'panel' / 'panel.json').stat().st_mode & 0o777) == '0o600'
    finally:
        pid = json.loads((data / 'panel' / 'panel.json').read_text())['pid']
        os.kill(pid, signal.SIGTERM)


def test_the_real_panel_starts_with_this_systems_own_options(tmp_path, engine_tree, monkeypatch):
    """The same on every system, Windows included: Setup's own start options (on Windows no window and a
    process group of its own), the panel answering on 127.0.0.1 with the engine loaded in its own process,
    one panel per account and a new link on the second click. The Python running these tests stands in for
    Setup's private one, and the engine is copied (a link needs extra rights on Windows)."""
    from pmsetup.engine import copy_application
    data = tmp_path / 'data'
    release = data / 'releases' / VERSION
    release.mkdir(parents=True)
    copy_application(ROOT, release / 'app')
    shutil.copytree(engine_tree, release / 'package' / engine_tree.name,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.pytest_cache'))
    (data / 'installation.json').write_text(json.dumps({'format': 2, 'projects': {}}), encoding='utf-8')
    os.chmod(data / 'installation.json', 0o600)
    loc = Locations('Windows' if os.name == 'nt' else 'Darwin', tmp_path / 'home', data, ROOT)
    monkeypatch.setattr(Locations, 'interpreter', property(lambda self: Path(sys.executable)))
    seen = []

    def popen(args, **options):
        seen.append(options)
        return subprocess.Popen(args, **options)
    url = control_panel.start(loc, popen=popen)
    try:
        if os.name == 'nt':
            flags = seen[0]['creationflags']
            assert flags & subprocess.CREATE_NO_WINDOW and flags & subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            assert seen[0]['start_new_session'] is True
        port = int(url.split('127.0.0.1:', 1)[1].split('/', 1)[0])
        host = '127.0.0.1:' + str(port)
        token = url.split('t=', 1)[1]

        def call(method, path, headers, body=None):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
            conn.request(method, path, body=body, headers=dict(headers, Host=host))
            response = conn.getresponse()
            raw = response.read()
            conn.close()
            return response, raw
        response, _ = call('GET', '/open?t=' + token, {})
        assert response.status == 303 and response.getheader('Location') == '/#launch=' + token
        response, raw = call('POST', '/api/session', {'X-PM-Launch': token, 'Origin': 'http://' + host,
                                                      'Content-Type': 'application/json'}, b'{}')
        assert response.status == 200, raw
        key = json.loads(raw)['session']
        response, raw = call('GET', '/api/workspace', {'X-PM-Session': key})
        assert response.status == 200, raw
        again = control_panel.start(loc, popen=popen)
        assert again != url and again.startswith('http://' + host + '/open?t='), 'one panel, a new link'
        assert json.loads((data / 'panel' / 'panel.json').read_text(encoding='utf-8'))['port'] == port
    finally:
        try:
            os.kill(json.loads((data / 'panel' / 'panel.json').read_text(encoding='utf-8'))['pid'], signal.SIGTERM)
        except (OSError, ValueError, KeyError):
            pass


def test_the_header_button_opens_the_link_in_the_browser(loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup import gui
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    installed(loc)
    opened, alerts = [], []
    monkeypatch.setattr(control_panel, 'start', lambda where: LINK)
    monkeypatch.setattr(gui.QDesktopServices, 'openUrl', lambda url: opened.append(url.toString()) or True)
    monkeypatch.setattr(gui, '_alert', lambda title, text: alerts.append((title, text)))
    window = gui.SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    try:
        window.project_job.wait(5000)
        assert window.panel_button.text() == 'Control panel' and window.panel_button.objectName() == 'panel'
        window.panel_button.click()
        window.panel_job.wait(5000)
        for _ in range(5):
            app.processEvents()
        assert opened == [LINK] and alerts == []
        assert window.panel_button.isEnabled() and window.panel_button.text() == 'Control panel'
    finally:
        window.close(); app.processEvents()


def test_before_install_the_button_says_so(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup import gui
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    home = tmp_path / 'home'; home.mkdir()
    loc = Locations('Darwin', home, home / 'setup-data', ROOT)
    alerts = []
    monkeypatch.setattr(gui, '_alert', lambda title, text: alerts.append((title, text)))
    window = gui.SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    try:
        window.project_job.wait(5000)
        window.panel_button.click(); app.processEvents()
        assert len(alerts) == 1 and 'isn’t installed yet' in alerts[0][1] and window.panel_job is None
    finally:
        window.close(); app.processEvents()


def test_an_update_gives_the_project_its_settings_once(loc, engine_tree, tmp_path):
    import activate
    loc.data.mkdir(parents=True)
    project = tmp_path / 'Tide Notes'
    memory = project / 'project_memory'
    memory.mkdir(parents=True)
    config = 'continuity:\n  checkpoint_interval_divisor: 4\n  checkpoint_target_bytes: 999999\nembeddings:\n  mode: off\n'
    (memory / 'config.yaml').write_text(config)
    assert activate.adopt_settings(loc, engine_tree, project) == 'adopted'
    saved = json.loads((loc.data / 'settings.json').read_text())
    entry = saved['projects'][os.path.realpath(project)]
    # valid values are carried; an out-of-range one is not (the engine would refuse it anyway)
    assert entry['values'] == {'continuity.checkpoint_interval_divisor': 4, 'embeddings.mode': 'off'}
    assert entry['updated_by'] == 'setup_update'
    if os.name != 'nt':      # Windows has no POSIX mode bits; Setup's data folder is the account's own
        assert (loc.data / 'settings.json').stat().st_mode & 0o777 == 0o600
    assert (memory / 'config.yaml').read_text() == config, 'config.yaml is never changed'
    (memory / 'config.yaml').write_text('continuity:\n  checkpoint_interval_divisor: 9\n')
    assert activate.adopt_settings(loc, engine_tree, project) == 'kept'
    assert json.loads((loc.data / 'settings.json').read_text())['projects'][os.path.realpath(project)]['values'] == entry['values']


def test_an_update_that_cant_adopt_leaves_the_project_as_it_was(loc, engine_tree, tmp_path):
    import activate
    loc.data.mkdir(parents=True)
    (loc.data / 'settings.json').write_text('{not json')
    os.chmod(loc.data / 'settings.json', 0o600)
    project = tmp_path / 'Website'
    (project / 'project_memory').mkdir(parents=True)
    assert activate.adopt_settings(loc, engine_tree, project) == 'not_adopted'
    assert (loc.data / 'settings.json').read_text() == '{not json', 'an unreadable file is never overwritten'
    assert activate.adopt_settings(loc, tmp_path / 'no-engine', project) == 'not_adopted'


def test_a_new_project_starts_on_the_engines_own_index_sizes():
    source = (ROOT / 'activate.py').read_text(encoding='utf-8')
    assert "'  index_target_lines: 100\\n  index_review_lines: 120\\n  index_max_lines: 150\\n'" in source
