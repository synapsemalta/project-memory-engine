# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.7: the search model picker and search vectors for every note (F28, F31, F34, F47, W18)."""
import ast
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import types

import pytest

from pmsetup import search_model as sm

ROOT = Path(__file__).resolve().parents[1]
GB = 1024 ** 3


# ---------------------------------------------------------------- the picker's facts

def test_every_model_is_pinned_to_an_exact_tag_and_scored():
    for model in sm.MODELS:
        assert ':' in model['id'] and not model['id'].endswith(':latest')
        assert {'english', 'multilingual'} <= set(model['scores']) <= {'english', 'multilingual', 'maltese'}
    assert sm.DEFAULT_MODEL == 'qwen3-embedding:0.6b'
    assert sm.gains('qwen3-embedding:4b') == {'english': 6.7, 'multilingual': 5.0, 'maltese': 12.8}


def test_keep_alive_is_the_engines_rule(package_or_engine):
    import importlib.util
    spec = importlib.util.spec_from_file_location('pm_test_memory_db', package_or_engine / 'codex-skills-folder/project-memory/scripts/memory_db.py')
    engine = importlib.util.module_from_spec(spec); spec.loader.exec_module(engine)
    for model in [m['id'] for m in sm.MODELS] + ['other']:
        for memory in (8, 12, 16, 24, 32, 48, 64, 128):
            assert sm.keep_alive_for(model, memory * GB) == engine.keep_alive_for(model, memory * GB), (model, memory)
    for model in sm.MODELS:
        assert engine.MODEL_PROFILES[model['id']]['loaded_gb'] == model['loaded_gb']
        assert engine.MODEL_PROFILES[model['id']]['download_gb'] == model['download_gb']


@pytest.mark.parametrize('computer,suggested,preselect,unavailable', [
    ({'memory_gb': 8, 'chip': 'Apple M1'}, 'qwen3-embedding:0.6b', False, {'qwen3-embedding:4b', 'qwen3-embedding:8b'}),
    ({'memory_gb': 16, 'chip': 'Apple M2'}, 'qwen3-embedding:0.6b', False, {'qwen3-embedding:8b'}),
    ({'memory_gb': 16, 'chip': 'Apple M3 Pro'}, 'qwen3-embedding:0.6b', False, {'qwen3-embedding:8b'}),
    ({'memory_gb': 64, 'chip': 'Apple M2 Max'}, 'qwen3-embedding:4b', True, set()),
    ({'memory_gb': 32, 'chip': None}, 'qwen3-embedding:0.6b', False, {'qwen3-embedding:8b'}),
    ({'memory_gb': 48, 'chip': None}, 'qwen3-embedding:0.6b', False, set()),
    ({'memory_gb': 36, 'chip': 'Apple M3 Pro'}, 'qwen3-embedding:4b', True, {'qwen3-embedding:8b'}),
    ({'memory_gb': 12, 'chip': None}, 'qwen3-embedding:0.6b', False, {'qwen3-embedding:8b'}),
    # 8.3.0: the light model by itself with little memory, or where no graphics chip can carry the search model.
    ({'memory_gb': 4, 'chip': None}, 'embeddinggemma:300m-qat-q8_0', True, {'qwen3-embedding:4b', 'qwen3-embedding:8b'}),
    ({'memory_gb': 16, 'chip': None, 'graphics': False}, 'embeddinggemma:300m-qat-q8_0', True, {'qwen3-embedding:8b'}),
    ({'memory_gb': 16, 'chip': None, 'graphics': None}, 'qwen3-embedding:0.6b', False, {'qwen3-embedding:8b'}),
    ({'memory_gb': None, 'chip': None}, 'qwen3-embedding:0.6b', False, {'qwen3-embedding:4b', 'qwen3-embedding:8b'}),
])
def test_recommendation_by_computer(computer, suggested, preselect, unavailable):
    advice = sm.recommendation(computer)
    assert advice['suggested'] == suggested and advice['preselect'] is preselect
    assert set(advice['unavailable']) == unavailable
    assert 'qwen3-embedding:8b' != advice['suggested']


def test_windows_on_arm_gets_ollamas_arm64_build():
    windows = types.SimpleNamespace(system='Windows', platform_key='windows')
    mac = types.SimpleNamespace(system='Darwin', platform_key='mac')
    assert sm.ollama_platform(windows, native='arm64') == 'windows-arm64'
    assert sm.ollama_platform(windows, native='x64') == 'windows'
    assert sm.ollama_platform(windows, native=None) == 'windows'
    assert sm.ollama_platform(mac, native='arm64') == 'mac'
    release = json.loads((ROOT / 'release.json').read_text())
    entry = release['ollama']['windows-arm64']
    assert entry['file'] == 'ollama-windows-arm64.zip' and entry['version'] == release['ollama']['windows']['version']
    assert entry['url'].endswith('/v' + entry['version'] + '/ollama-windows-arm64.zip') and len(entry['sha256']) == 64


def test_the_trade_off_is_said_plainly():
    computer = {'memory_gb': 16, 'chip': 'Apple M2'}
    lines = sm.describe('qwen3-embedding:4b', computer)
    assert lines[0] == 'Finds the right note more often than 0.6B: English +6.7, many languages +5.0, Maltese +12.8 points.'
    # Measured on a real project: the gain is real but smaller than the benchmarks'.
    assert lines[1] == ('On a real project (1,356 notes) it put 66% of the right notes in the top five results, '
                        'against 63% with 0.6B.')
    assert 'Download 2.5 GB' in lines[2] and 'about 4.4 GB of memory' in lines[2] and 'released 5 minutes after' in lines[2]
    assert '(estimate)' not in lines[2]
    assert 'about 7.0 GB (estimate)' in sm.describe('qwen3-embedding:8b', computer)[1]
    base = sm.describe('qwen3-embedding:0.6b', computer)
    assert base[0].startswith('Benchmark scores: English 61.8') and 'Uses 1.0 to 2.4 GB of memory' in base[1]
    measured = {'qwen3-embedding:0.6b': {'query_seconds': 0.05, 'cold_seconds': 1.2, 'seconds_per_note': 0.02},
                'qwen3-embedding:4b': {'query_seconds': 0.16, 'cold_seconds': 4.8, 'seconds_per_note': 0.09,
                                       'loaded_bytes': int(5.1 * GB)}}
    with_time = sm.describe('qwen3-embedding:4b', computer, measured['qwen3-embedding:4b'])
    assert '5.1 GB (measured)' in with_time[2]
    # 6.6.8 (F54): the short note test no longer claims a preparation time (it said 1 minute for 8).
    assert with_time[3] == 'On this computer: a search takes 0.16 s, the first one after a pause 4.8 s.'
    line = sm.compare(measured, 'qwen3-embedding:4b')['line']
    assert line == ('On this computer: each search about 3.2 times as long (0.16 s instead of 0.05 s); '
                    'the first search after a pause 4.8 s instead of 1.2 s.')
    assert sm.compare(measured, 'qwen3-embedding:0.6b') is None


def test_the_light_model_is_described_fairly():
    computer = {'memory_gb': 8, 'chip': 'Apple M1'}
    lines = sm.describe(sm.LIGHT_MODEL, computer)
    # Lower on the public benchmarks, and said so; higher on real projects' notes; no score that nobody published.
    assert lines[0] == ('On the public benchmarks it finds a little less than 0.6B: English -6.1, many languages -2.1 points.')
    assert lines[1] == ('On 4 real projects (26,845 notes and checkpoint texts) it put 80% of the right notes in the top five '
                        'results, against 71% with 0.6B.')
    assert lines[2] == 'On a computer without a graphics chip it is two to five times faster than 0.6B.'
    assert 'Download 0.34 GB' in lines[3] and 'Uses 0.4 to 0.6 GB of memory' in lines[3] and 'released 30 minutes after' in lines[3]
    assert 'Maltese' not in ' '.join(lines)
    measured = {'qwen3-embedding:0.6b': {'query_seconds': 0.9, 'cold_seconds': 6.0},
                sm.LIGHT_MODEL: {'query_seconds': 0.2, 'cold_seconds': 2.5}}
    assert sm.compare(measured, sm.LIGHT_MODEL)['line'] == (
        'On this computer: each search 0.20 s instead of 0.90 s; the first search after a pause 2.5 s instead of 6.0 s.')


def test_diagnostics_names_the_light_model_where_the_processor_does_the_work():
    def running(model):
        return lambda endpoint, route, payload, timeout: {'models': [{'name': model, 'size': 9 * 10 ** 8, 'size_vram': 0}]}
    usual = sm.placement_check('x', 'qwen3-embedding:0.6b', system='Linux', request=running('qwen3-embedding:0.6b'), cards=[])
    assert usual['status'] == 'processor' and 'The light search model (Search model, Change) is two to five times' in usual['detail']
    light = sm.placement_check('x', sm.LIGHT_MODEL, system='Linux', request=running(sm.LIGHT_MODEL), cards=[])
    assert light['status'] == 'processor' and 'light search model' not in light['detail']


def test_measuring_times_a_cold_load_searches_and_notes():
    calls = []
    now = [0.0]

    def clock():
        return now[0]

    def request(endpoint, route, payload, timeout):
        calls.append((route, payload))
        if route == 'ps':
            return {'models': [{'name': 'qwen3-embedding:4b', 'size': 5 * GB, 'size_vram': 5 * GB}]}
        texts = payload['input']
        now[0] += 4.0 if len(calls) == 2 else 0.1 * max(1, len(texts))
        return {'embeddings': [[0.1, 0.2]] * len(texts), 'load_duration': 3_900_000_000}
    result = sm.measure('http://localhost:11434', 'qwen3-embedding:4b', request=request, clock=clock)
    # 7.8.0: the unload sends the same options too, so Ollama never loads the model again only to unload it
    assert calls[0] == ('embed', {'model': 'qwen3-embedding:4b', 'input': [], 'options': {'num_ctx': 2048}, 'keep_alive': 0})
    assert result['cold_seconds'] == 4.0 and result['load_seconds'] == 3.9
    assert result['query_seconds'] == 0.1 and result['seconds_per_note'] == 0.1
    assert result['loaded_bytes'] == 5 * GB
    sent = [payload for route, payload in calls if route == 'embed' and payload['input']]
    assert all(p['options'] == {'num_ctx': 2048} and p['keep_alive'] == sm.keep_alive_for(p['model']) for p in sent)


def test_a_projects_model_and_cutoff_are_changed_and_nothing_else(tmp_path):
    memory = tmp_path / 'project_memory'; memory.mkdir()
    original = ('project_name: "Brass"\n# my notes\nembeddings:\n  mode: auto\n  model: "qwen3-embedding:0.6b"\n'
                '  endpoint: "http://localhost:11434"   # local\ncontext_budget:\n  index_target_lines: 60\n')
    (memory / 'config.yaml').write_text(original)
    assert sm.project_model(memory) == 'qwen3-embedding:0.6b' and sm.project_cutoff(memory) is None
    done = sm.set_project_model(memory, 'qwen3-embedding:4b', 0.512, backup_dir=memory / 'audit', stamp='t1')
    text = (memory / 'config.yaml').read_text()
    assert text == original.replace('model: "qwen3-embedding:0.6b"', 'model: "qwen3-embedding:4b"').replace(
        '   # local\n', '   # local\n  vector_min_cos: 0.512  # set by Project Memory Setup for qwen3-embedding:4b\n')
    assert sm.project_cutoff(memory, owner=True) == (0.512, 'setup')
    assert (memory / 'audit/config-t1.yaml').read_text() == original and done['backup'].endswith('config-t1.yaml')
    assert sm.project_model(memory) == 'qwen3-embedding:4b' and sm.project_cutoff(memory) == 0.512
    assert sm.set_project_model(memory, 'qwen3-embedding:4b', 0.512) is None          # unchanged: no write
    sm.set_project_model(memory, 'qwen3-embedding:0.6b', 0.45)
    assert 'vector_min_cos: 0.450  # set by Project Memory Setup for qwen3-embedding:0.6b' in (memory / 'config.yaml').read_text()
    (memory / 'config.yaml').write_text(original.replace('  mode: auto\n', '  mode: auto\n  vector_min_cos: 0.6\n'))
    assert sm.project_cutoff(memory, owner=True) == (0.6, 'person')
    assert sm.project_cutoff(tmp_path / 'missing', owner=True) == (None, None)
    bare = tmp_path / 'bare'; bare.mkdir(); (bare / 'config.yaml').write_text('project_name: "x"')
    sm.set_project_model(bare, 'qwen3-embedding:4b')
    assert (bare / 'config.yaml').read_text() == 'project_name: "x"\nembeddings:\n  mode: auto\n  model: "qwen3-embedding:4b"\n'
    assert sm.project_model(tmp_path / 'missing') == sm.DEFAULT_MODEL


# ---------------------------------------------------------------- the project worker, end to end

@pytest.fixture
def package_or_engine(request):
    configured = os.environ.get('PROJECT_MEMORY_TEST_ENGINE')
    root = Path(configured) if configured else request.getfixturevalue('package')
    if not (root / 'codex-skills-folder/project-memory/scripts/memory_v65_vector_fill.py').is_file():
        pytest.skip('needs the 6.6.7 engine package (PROJECT_MEMORY_TEST_ENGINE)')
    return root


@contextmanager
def fake_ollama():
    """/api/embed answers like Ollama: brass notes and rehearsal questions share a direction."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            seen.append(body)
            vectors = []
            for text in body.get('input') or []:
                noise = [b / 255 - 0.5 for b in hashlib.sha256(text.encode()).digest()[:4]]
                base = [1.0, 0.0] if ('brass' in text or 'rehearsal' in text) else [0.0, 1.0]
                extra = [0.3] if body['model'] == 'qwen3-embedding:4b' else []
                vectors.append(base + noise + extra)
            reply = json.dumps({'model': body['model'], 'embeddings': vectors, 'load_duration': 0}).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(reply))); self.end_headers(); self.wfile.write(reply)

        def log_message(self, *args):
            pass
    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        yield 'http://127.0.0.1:%d' % server.server_address[1], seen
    finally:
        server.shutdown(); server.server_close()


BUILD = r'''
import contextlib, importlib.util, json, sqlite3, sys, uuid
scripts, memory, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
sys.path.insert(0, scripts)
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path); module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module); return module
L = load('legacy', scripts + '/memory_db.py'); V = load('core', scripts + '/memory_v61.py')
db = memory + '/memory.sqlite'
with contextlib.closing(sqlite3.connect(db)) as c:
    c.executescript(L.DEFAULT_SCHEMA); c.execute("INSERT INTO meta(key,value) VALUES('schema_version','6')")
    c.execute("INSERT INTO sessions VALUES('S','2020-01-01',NULL,NULL)")
    for n in range(count):
        topic = 'brass section' if n % 2 == 0 else 'catering invoice'
        c.execute('INSERT INTO steps(step_id,ts,session_id,type,summary,details) VALUES(?,?,?,?,?,?)',
                  ('STEP-%02d' % n, '2020-01-01T10:00:00Z', 'S', 'note', 'Step %d on the %s' % (n, topic), 'd'))
    c.commit()
core = V.Core(L, db, direct_io=True)
who = {'host_session_key': 'test:setup', 'agent_id': 'root'}
r = core.execute('migrate_project', {'api_version': 1, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
                                     **who, 'confirmed': True, 'quiesced': True})
assert r['ok'], r
who.update(project_id=r['project_id'], store_epoch=r['store_epoch'])
r = core.execute('migrate_project', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
                                     **who, 'confirmed': True, 'quiesced': True, 'deadline_ms': 30000})
assert r['ok'], r
'''


def make_project(tmp_path, engine, endpoint, count=40):
    project = tmp_path / 'Brass Band'; memory = project / 'project_memory'
    memory.mkdir(parents=True)
    (memory / 'config.yaml').write_text('embeddings:\n  mode: off\n')
    subprocess.run([sys.executable, '-B', '-c', BUILD, str(engine / 'codex-skills-folder/project-memory/scripts'),
                    str(memory), str(count)], check=True, env=dict(os.environ, MEMORY_DIRECT_IO='1'), timeout=120)
    (memory / 'config.yaml').write_text(f'project_name: "Brass Band"\nembeddings:\n  mode: auto\n'
                                        f'  model: "qwen3-embedding:0.6b"\n  endpoint: "{endpoint}"\n')
    return project


def worker(project, engine, *args, stop_file=None):
    command = [sys.executable, '-I', '-B', '-u', str(ROOT / 'pmsetup/search_vectors.py'), '--worker',
               '--project', str(project), '--package', str(engine)]
    if stop_file:
        command += ['--stop-file', str(stop_file)]
    out = subprocess.run(command + list(args), capture_output=True, text=True, timeout=300,
                         env=dict(os.environ, MEMORY_DIRECT_IO='1'))
    events = [json.loads(line) for line in out.stdout.splitlines()]
    assert events and events[-1]['event'] == 'result', (out.stdout[-2000:], out.stderr[-2000:])
    return events[-1]['result'], events[:-1]


def test_worker_prepares_every_note_then_switches_safely(tmp_path, package_or_engine):
    with fake_ollama() as (endpoint, seen):
        project = make_project(tmp_path, package_or_engine, endpoint)
        memory = project / 'project_memory'
        before, _ = worker(project, package_or_engine, 'status')
        assert (before['records'], before['searchable']) == (40, 0)
        prepared, progress = worker(project, package_or_engine, 'prepare')
        assert (prepared['state'], prepared['published']) == ('complete', 40)
        assert progress and progress[-1]['done'] == 40
        sent = [body for body in seen if body.get('input')]
        # the engine's own options (memory_db.EMBED_OPTIONS); test_setup_fixes_666 checks every caller sends the same
        engine_options = re.search(r"^EMBED_OPTIONS = (\{.*\})$", (package_or_engine / 'codex-skills-folder/project-memory/scripts/memory_db.py')
                                   .read_text(encoding='utf-8'), re.M).group(1)
        assert all(body['model'] == 'qwen3-embedding:0.6b' and body['options'] == ast.literal_eval(engine_options)
                   for body in sent)

        switched, _ = worker(project, package_or_engine, '--model', 'qwen3-embedding:4b', 'switch')
        assert switched['state'] == 'switched' and switched['previous_model'] == 'qwen3-embedding:0.6b'
        assert switched['prepare']['published'] == 40 and switched['catch_up']['to_fill'] == 0
        assert switched['calibration']['records_compared'] == 40 and switched['cutoff'] == switched['calibration']['cutoff']
        assert sm.project_model(memory) == 'qwen3-embedding:4b'
        assert sm.project_cutoff(memory) == pytest.approx(switched['cutoff'], abs=1e-3)
        backups = list((memory / 'upgrade-audits').glob('*-search-model-*/config-*.yaml'))
        assert len(backups) == 1 and 'qwen3-embedding:0.6b' in backups[0].read_text()
        assert switched['searchable'] == 40

        back, _ = worker(project, package_or_engine, '--model', 'qwen3-embedding:0.6b', 'switch')
        assert back['state'] == 'switched' and back['prepare']['published'] == 0
        assert sm.project_model(memory) == 'qwen3-embedding:0.6b' and sm.project_cutoff(memory) == 0.45


def test_a_persons_own_cutoff_is_kept_and_a_stop_keeps_the_project_as_it_was(tmp_path, package_or_engine):
    with fake_ollama() as (endpoint, _):
        project = make_project(tmp_path, package_or_engine, endpoint, count=12)
        memory = project / 'project_memory'
        stop = tmp_path / 'stop'; stop.write_text('stop')
        stopped, _ = worker(project, package_or_engine, '--model', 'qwen3-embedding:4b', 'switch', stop_file=stop)
        assert stopped['state'] == 'not_switched' and stopped['prepare']['state'] == 'stopped'
        assert sm.project_model(memory) == 'qwen3-embedding:0.6b'
        assert 'keeps qwen3-embedding:0.6b' in stopped['line']
        with (memory / 'config.yaml').open('a') as stream:
            stream.write('  vector_min_cos: 0.52\n')
        kept, _ = worker(project, package_or_engine, '--model', 'qwen3-embedding:4b', '--setup-cutoff', '0.45', 'switch')
        assert kept['state'] == 'switched' and kept['own_cutoff_kept'] == 0.52 and kept['cutoff'] is None
        assert sm.project_cutoff(memory) == 0.52 and sm.project_model(memory) == 'qwen3-embedding:4b'


def test_runner_streams_progress_and_relays_errors(tmp_path, package_or_engine, loc):
    from pmsetup import search_vectors
    with fake_ollama() as (endpoint, _):
        project = make_project(tmp_path, package_or_engine, endpoint, count=10)
        import shutil
        loc_app = tmp_path / 'release'
        (loc_app / 'app').mkdir(parents=True)
        # An installed release's layout (copies: Windows test machines may not allow symlinks).
        shutil.copytree(ROOT / 'pmsetup', loc_app / 'app/pmsetup', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copy2(ROOT / 'activate.py', loc_app / 'app/activate.py')
        fake = types.SimpleNamespace(interpreter=Path(sys.executable), release=loc_app)
        seen = []
        result = search_vectors.run_worker(fake, project, 'prepare', on_event=seen.append, seconds=120,
                                           package=package_or_engine)
        assert result['published'] == 10 and seen and seen[-1]['state'] == 'complete'
        with pytest.raises(search_vectors.WorkerFailed) as failed:
            search_vectors.run_worker(fake, tmp_path / 'nowhere', 'status', seconds=30, package=package_or_engine)
        assert failed.value.code == 'PROJECT_NOT_SET_UP'


# ---------------------------------------------------------------- the window

def window_for(loc, monkeypatch, computer=None):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    monkeypatch.setattr(sm, 'this_computer', lambda: computer or {'system': 'Darwin', 'memory_gb': 16, 'chip': 'Apple M2'})
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)])
    return app, window


def test_the_choose_page_names_the_model_and_offers_a_change(loc, monkeypatch):
    app, window = window_for(loc, monkeypatch)
    assert window.model_choice == 'qwen3-embedding:0.6b'
    assert window.model_label.text() == 'Search model: Qwen3 Embedding 0.6B · The usual choice (0.64 GB download)'
    window.semantic.setChecked(False)
    assert not window.model_button.isEnabled()
    window.semantic.setChecked(True)
    assert window.model_button.isEnabled()
    window.close(); app.processEvents()


def test_a_big_new_mac_starts_on_4b_but_an_earlier_choice_stands(loc, monkeypatch):
    big = {'system': 'Darwin', 'memory_gb': 64, 'chip': 'Apple M3 Max'}
    app, window = window_for(loc, monkeypatch, big)
    assert window.model_choice == 'qwen3-embedding:4b'
    window.close()
    from pmsetup.system import write_json
    write_json(loc.state_file, {'format': 1, 'semantic_search': {'status': 'verified'}})
    app, window = window_for(loc, monkeypatch, big)
    assert window.model_choice == 'qwen3-embedding:0.6b', 'an existing installation keeps its model'
    window.close()
    sm.remember_choice(loc, 'qwen3-embedding:8b')
    app, window = window_for(loc, monkeypatch, big)
    assert window.model_choice == 'qwen3-embedding:8b'
    window.close(); app.processEvents()


def test_the_dialog_shows_gains_costs_and_measurements(loc, monkeypatch):
    from pmsetup.model_dialog import SearchModelDialog
    from PySide6.QtWidgets import QApplication, QMessageBox
    app = QApplication.instance() or QApplication([])
    computer = {'system': 'Darwin', 'memory_gb': 16, 'chip': 'Apple M2'}
    measured = {'qwen3-embedding:0.6b': {'query_seconds': 0.05, 'cold_seconds': 1.2, 'seconds_per_note': 0.02}}
    calls = []

    def runner(models, emit, cancel):
        calls.append(models)
        return {'qwen3-embedding:4b': {'query_seconds': 0.16, 'cold_seconds': 4.8, 'seconds_per_note': 0.09}}
    dialog = SearchModelDialog(loc, 'qwen3-embedding:0.6b', computer=computer, measured=measured,
                               installed=lambda endpoint: {'qwen3-embedding:0.6b', 'qwen3-embedding:4b'}, runner=runner)
    assert dialog.radios['qwen3-embedding:0.6b'].isChecked()
    assert not dialog.radios['qwen3-embedding:8b'].isEnabled()
    assert 'Not offered here: needs an Apple Max or Ultra chip, or at least 48 GB of memory.' in dialog.details['qwen3-embedding:8b'].text()
    assert dialog.use_button.text() == 'Keep this model'
    dialog.radios['qwen3-embedding:4b'].setChecked(True)
    assert dialog.choice == 'qwen3-embedding:4b' and dialog.use_button.text() == 'Use this model'
    assert 'English +6.7' in dialog.details['qwen3-embedding:4b'].text()
    dialog.measure()
    dialog.job.wait(5000); app.processEvents()
    assert calls == [['qwen3-embedding:0.6b', 'qwen3-embedding:4b']]
    text = dialog.details['qwen3-embedding:4b'].text()
    assert 'a search takes 0.16 s' in text and 'each search about 3.2 times as long' in text
    saved = json.loads(loc.state_file.read_text())['search_model']
    assert saved['model'] == 'qwen3-embedding:0.6b' and 'qwen3-embedding:4b' in saved['measurements']
    # A model that is not installed is downloaded only after the person agrees.
    asked = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: asked.append(a[2]) or QMessageBox.StandardButton.No)
    dialog.installed = lambda endpoint: {'qwen3-embedding:0.6b'}
    calls.clear(); dialog.measure(); app.processEvents()
    assert calls == [] and 'Qwen3 Embedding 4B (2.5 GB)' in asked[0]
    dialog.accept(); app.processEvents()


def test_the_finish_page_says_how_search_by_meaning_stands():
    from pmsetup import finish_steps
    results = [{'name': 'Greenery', 'state': 'installed', 'search_vectors': {'state': 'ready', 'records': 1350, 'ready': 1350}},
               {'name': 'Brass', 'state': 'installed', 'search_vectors': {'state': 'switch_pending', 'records': 40, 'ready': 12}},
               {'name': 'Quiet', 'state': 'installed'}]
    status = finish_steps.search_status(results, 'Qwen3 Embedding 4B')
    assert status['state'] == 'info' and status['title'] == 'Search by meaning'
    assert status['detail'].splitlines() == [
        'Every saved note can be found by meaning in 1 project (Qwen3 Embedding 4B).',
        'Brass: 12 of 40 notes ready for the new model; the rest are prepared in the background while the project is '
        'in use, and it keeps its current model until all are.']
    assert finish_steps.search_status(results[:1], 'x')['state'] == 'done'
    assert finish_steps.search_status(results[2:], 'x') is None


def test_installing_prepares_every_project_and_shares_the_time(tmp_path):
    from pmsetup import search_vectors
    from threading import Event
    for name in ('A', 'B'):
        (tmp_path / name / 'project_memory').mkdir(parents=True)
        (tmp_path / name / 'project_memory/config.yaml').write_text('embeddings:\n  model: "qwen3-embedding:0.6b"\n')
    results = [{'name': 'A', 'project': str(tmp_path / 'A'), 'state': 'installed'},
               {'name': 'B', 'project': str(tmp_path / 'B'), 'state': 'installed'},
               {'name': 'C', 'project': str(tmp_path / 'C'), 'state': 'needs_attention'}]
    calls, shown = [], []

    def runner(loc, project, action, *, model, seconds, on_event, cancel):
        calls.append((Path(project).name, action, model, seconds))
        on_event({'event': 'progress', 'state': 'filling', 'done': 5, 'total': 10})
        if action == 'switch':
            return {'state': 'switched', 'model': model, 'previous_model': 'qwen3-embedding:0.6b',
                    'records': 10, 'searchable': 10, 'prepare': {}, 'cutoff': 0.5}
        return {'state': 'complete', 'model': 'qwen3-embedding:0.6b', 'records': 10, 'already_searchable': 4, 'published': 6}
    search_vectors.prepare_projects(None, results, 'qwen3-embedding:4b', lambda *a: shown.append(a), Event(),
                                    budget=600, runner=runner)
    assert [c[:3] for c in calls] == [('A', 'switch', 'qwen3-embedding:4b'), ('B', 'switch', 'qwen3-embedding:4b')]
    assert 299 <= calls[0][3] <= 300
    assert results[0]['search_vectors']['state'] == 'ready' and results[0]['search_vectors']['switched']
    assert 'search_vectors' not in results[2]
    assert ('vectors', 'A: 5 of 10 notes prepared for Qwen3 Embedding 4B', 25) in shown
    same = [{'name': 'A', 'project': str(tmp_path / 'A'), 'state': 'installed'}]
    calls.clear()
    search_vectors.prepare_projects(None, same, 'qwen3-embedding:0.6b', lambda *a: None, Event(), runner=runner)
    assert calls[0][1:3] == ('prepare', None) and same[0]['search_vectors']['state'] == 'ready'


def test_the_review_says_what_happens_to_search(loc, monkeypatch):
    app, window = window_for(loc, monkeypatch)
    project = types.SimpleNamespace(selectable=True, path='/projects/brass', name='Brass')
    monkeypatch.setattr(window, 'selected_projects', [project], raising=False)
    from PySide6.QtWidgets import QTreeWidgetItem
    from PySide6.QtCore import Qt
    item = QTreeWidgetItem(['Brass']); item.setData(0, Qt.UserRole, project); item.setCheckState(0, Qt.Checked)
    window.projects_table.addTopLevelItem(item)
    monkeypatch.setattr('pmsetup.legacy.inspect_legacy', lambda loc, hosts: [])
    window.model_choice = 'qwen3-embedding:4b'
    assert window.review()
    assert 'Search model: Qwen3 Embedding 4B. Every saved note in the selected projects is prepared' in window.summary.text()
    window.semantic.setChecked(False)
    assert window.review() and 'Search model:' not in window.summary.text()
    window.close(); app.processEvents()


def test_notes_saved_during_a_switch_do_not_hold_it_back(tmp_path, monkeypatch):
    from pmsetup import search_vectors
    memory = tmp_path / 'project_memory'; memory.mkdir()
    (memory / 'config.yaml').write_text('embeddings:\n  model: "qwen3-embedding:0.6b"\n')
    project = types.SimpleNamespace(memory=memory)
    missing = {'n': 3}
    monkeypatch.setattr(search_vectors, 'prepare', lambda project, **kw: {'state': 'complete', 'published': 100,
                                                                          'already_searchable': 0, 'records': 103})
    monkeypatch.setattr(search_vectors, 'status', lambda project, model=None: {
        'records': 103, 'missing': missing['n'] if model else 0, 'searchable': 103 - (missing['n'] if model else 0),
        'line': 'x'})
    calls = []
    project.fill = types.SimpleNamespace(identity=lambda core, model=None: {'model_id': model},
                                         calibrate_cutoff=lambda *a, **k: calls.append(a) or None)
    project.core = lambda: None
    done = search_vectors.switch(project, 'qwen3-embedding:4b', seconds=60)
    assert done['state'] == 'switched' and sm.project_model(memory) == 'qwen3-embedding:4b'
    (memory / 'config.yaml').write_text('embeddings:\n  model: "qwen3-embedding:0.6b"\n')
    missing['n'] = 40
    held = search_vectors.switch(project, 'qwen3-embedding:4b', seconds=60)
    assert held['state'] == 'not_switched' and sm.project_model(memory) == 'qwen3-embedding:0.6b'
