# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import contextlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import time

import pytest

from pmsetup import embedding_probe as probe
from pmsetup.system import Cancelled, SetupError


@contextlib.contextmanager
def service(*, vectors=None, wait=None, entered=None):
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append(value)
            if not value['input']:
                if entered:
                    entered.set()
                if wait:
                    wait.wait(10)
                result = {'model': value['model'], 'embeddings': []}
            else:
                result = {'model': value['model'], 'embeddings': vectors if vectors is not None else [[1, 0, 0], [.95, .1, 0], [0, 0, 1]]}
            body = json.dumps(result).encode()
            try:
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', calls
    finally:
        if wait:
            wait.set()
        server.shutdown(); server.server_close(); thread.join(2)


def run(endpoint, cancel=None, emit=None):
    return probe.verify_with_warmup(sys.executable, Path(__file__).resolve().parents[1],
        endpoint, 'fixture', emit or (lambda *args: None), cancel or threading.Event())


def test_worker_loads_before_unchanged_vector_and_similarity_check():
    progress = []
    with service() as (endpoint, calls):
        result = run(endpoint, emit=lambda *args: progress.append(args))
    # 6.6.6 (F29, F30): the engine's runner options and 30-minute keep-alive on both requests.
    assert calls[0] == {'model': 'fixture', 'input': [], 'options': {'num_ctx': 2048}, 'keep_alive': '30m'}
    assert len(calls) == 2 and len(calls[1]['input']) == 3
    assert calls[1]['options'] == {'num_ctx': 2048} and calls[1]['keep_alive'] == '30m'
    assert result['status'] == 'verified' and result['dimensions'] == 3
    assert result['model_load_seconds'] >= 0 and result['embedding_check_seconds'] >= 0
    assert result['host_connection'] == 'not_yet_verified'
    assert any('Loading' in row[1] for row in progress)
    assert any('similarity' in row[1] for row in progress)


@pytest.mark.parametrize('vectors,code', [([], 'EMBEDDING_TEST'),
    ([[1, 0], [1], [0, 1]], 'EMBEDDING_TEST'),
    ([[1, 0], [float('nan'), 0], [0, 1]], 'EMBEDDING_TEST'),
    ([[1, 0], [0, 1], [1, 0]], 'SEARCH_TEST')])
def test_loaded_model_does_not_bypass_vector_checks(vectors, code):
    with service(vectors=vectors) as (endpoint, calls):
        with pytest.raises(SetupError) as error:
            run(endpoint)
    assert error.value.code == code
    assert len(calls) == 2


def test_loading_and_inference_have_distinct_deadlines(monkeypatch):
    phases = []
    def load(*args, **kwargs):
        assert kwargs['timeout'] == 300
        return {'model': 'fixture', 'embeddings': []}
    monkeypatch.setattr(probe, 'ollama_request', load)
    monkeypatch.setattr(probe, 'verify_embeddings', lambda *args: (_ for _ in ()).throw(TimeoutError()))
    with pytest.raises(SetupError) as error:
        probe.check('fixture', 'fixture', phases.append)
    assert error.value.code == 'EMBEDDING_TIMEOUT'
    assert [p['phase'] for p in phases] == ['loading', 'checking']


def test_load_timeout_does_not_attempt_inference(monkeypatch):
    monkeypatch.setattr(probe, 'ollama_request', lambda *args, **kw: (_ for _ in ()).throw(TimeoutError()))
    monkeypatch.setattr(probe, 'verify_embeddings', lambda *args: pytest.fail('Inference after failed load'))
    with pytest.raises(SetupError) as error:
        probe.check('fixture', 'fixture', lambda value: None)
    assert error.value.code == 'MODEL_LOAD_TIMEOUT'


def test_pause_stops_only_worker_and_cannot_record_a_late_pass(monkeypatch):
    release, entered, cancel = threading.Event(), threading.Event(), threading.Event()
    processes = []
    original = probe.subprocess.Popen
    def spawn(*args, **kwargs):
        p = original(*args, **kwargs); processes.append(p); return p
    monkeypatch.setattr(probe.subprocess, 'Popen', spawn)
    with service(wait=release, entered=entered) as (endpoint, calls):
        timer = threading.Thread(target=lambda: (entered.wait(5), cancel.set()), daemon=True)
        timer.start(); started = time.monotonic()
        with pytest.raises(Cancelled):
            run(endpoint, cancel)
        assert entered.is_set() and time.monotonic() - started < 5
        assert len(processes) == 1 and processes[0].poll() is not None
        assert len(calls) == 1
        release.set(); timer.join(2)


def test_worker_without_result_is_not_a_pass(tmp_path):
    worker = tmp_path/'pmsetup/embedding_probe.py'; worker.parent.mkdir()
    worker.write_text('print(\'{"event":"phase","phase":"loading"}\')\n')
    with pytest.raises(SetupError) as error:
        probe.verify_with_warmup(sys.executable, tmp_path, 'unused', 'fixture', lambda *args: None, threading.Event())
    assert error.value.code == 'SEARCH_CHECK_FAILED'
