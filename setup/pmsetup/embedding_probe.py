# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Cancellable model loading followed by the unchanged semantic verification.

The worker runs in setup's private Python. Stopping it closes only this check's
client connection; it never stops a shared Ollama service or downloads a model.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pmsetup.downloads import embed_body, ollama_request, verify_embeddings
from pmsetup.system import Cancelled, SetupError

LOAD_TIMEOUT = 300
CHECK_TIMEOUT = 90
STARTUP_ALLOWANCE = 30


def check(endpoint, model, emit):
    """Use Ollama's empty embed request to load, then verify real vectors."""
    emit({'event': 'phase', 'phase': 'loading'})
    started = time.monotonic()
    try:
        loaded = ollama_request(endpoint, 'embed', embed_body(model, []), timeout=LOAD_TIMEOUT)
    except TimeoutError as error:
        raise SetupError('MODEL_LOAD_TIMEOUT', 'The search model did not finish loading within five minutes.',
                         'Keep the diagnostic report. Check available memory and the Ollama runtime log, then choose Retry.') from error
    except (OSError, ValueError) as error:
        raise SetupError('MODEL_LOAD_FAILED', f'The search model could not load: {error}',
                         'Check the Ollama runtime log and connection, then choose Retry.') from error
    if not isinstance(loaded, dict) or loaded.get('model') != model or loaded.get('embeddings') != [] or loaded.get('error'):
        raise SetupError('MODEL_LOAD_FAILED', 'Ollama did not confirm that the selected model loaded.')
    load_seconds = time.monotonic() - started
    emit({'event': 'phase', 'phase': 'checking', 'load_seconds': round(load_seconds, 3)})
    started = time.monotonic()
    try:
        result = verify_embeddings(endpoint, model)
    except TimeoutError as error:
        raise SetupError('EMBEDDING_TIMEOUT', 'The model loaded, but the embedding check exceeded 90 seconds.',
                         'Keep the diagnostic report. Check the Ollama runtime log before retrying; search has not been marked verified.') from error
    result.update(model_load_seconds=round(load_seconds, 3),
                  embedding_check_seconds=round(time.monotonic() - started, 3))
    return result


def verify_with_warmup(python, application, endpoint, model, emit, cancel):
    """Run one bounded attempt, with real elapsed progress and prompt cancellation."""
    if cancel.is_set():
        raise Cancelled()
    worker = Path(application) / 'pmsetup/embedding_probe.py'
    if not Path(python).is_file() or not worker.is_file():
        raise SetupError('RUNTIME_MISSING', 'The private search-check runtime is unavailable.',
                         'Use the complete setup package or repair the installed runtime.')
    process = subprocess.Popen([str(python), '-I', '-B', '-u', str(worker), '--worker',
                                '--endpoint', endpoint, '--model', model],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding='utf-8',
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    messages = queue.Queue()
    errors = []

    def read_output():
        try:
            for line in process.stdout:
                if len(line) > 65536:
                    messages.put({'event': 'protocol_error'})
                    break
                try:
                    messages.put(json.loads(line))
                except ValueError:
                    messages.put({'event': 'protocol_error'})
                    break
        finally:
            messages.put(None)

    def read_error():
        # Drain stderr to prevent a blocked child, retaining only a bounded hint.
        for line in process.stderr:
            if sum(len(item) for item in errors) < 4096:
                errors.append(line[:1024])

    reader = threading.Thread(target=read_output, daemon=True)
    stderr_reader = threading.Thread(target=read_error, daemon=True)
    reader.start(); stderr_reader.start()
    started = phase_started = time.monotonic()
    deadline = started + LOAD_TIMEOUT + CHECK_TIMEOUT + STARTUP_ALLOWANCE
    phase = 'loading'
    next_progress = 0
    result = None
    failure = None
    try:
        while True:
            if cancel.is_set():
                raise Cancelled()
            now = time.monotonic()
            if now >= deadline:
                raise SetupError('SEARCH_CHECK_TIMEOUT', 'The local search check exceeded its bounded time limit.',
                                 'Keep the diagnostic report and inspect the Ollama runtime log before retrying.')
            if now >= next_progress:
                text = 'Loading the search model' if phase == 'loading' else 'Checking embeddings and semantic similarity'
                emit('search', f'{text} · {int(now - phase_started)} seconds', None)
                next_progress = now + 5
            try:
                packet = messages.get(timeout=.2)
            except queue.Empty:
                continue
            if packet is None:
                break
            if not isinstance(packet, dict):
                raise SetupError('SEARCH_CHECK_RESPONSE', 'The search check returned an invalid response.')
            event = packet.get('event')
            if event == 'phase' and packet.get('phase') in ('loading', 'checking'):
                phase = packet['phase']; phase_started = time.monotonic(); next_progress = 0
            elif event == 'result':
                result = packet.get('result')
            elif event == 'error':
                failure = packet
            else:
                raise SetupError('SEARCH_CHECK_RESPONSE', 'The search check returned an invalid response.')
        process.wait(timeout=5)
        if cancel.is_set():
            raise Cancelled()
        if failure:
            raise SetupError(failure.get('code', 'EMBEDDING_TEST'), failure.get('message', 'The search check failed.'),
                             failure.get('remedy', 'Open diagnostics and inspect the Ollama runtime log.'))
        if process.returncode or not isinstance(result, dict) or result.get('status') != 'verified' or result.get('model') != model:
            raise SetupError('SEARCH_CHECK_FAILED', 'The private search check did not complete successfully.',
                             'Open diagnostics and inspect the Ollama runtime log. No search pass was recorded.')
        return result
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(timeout=5)
        reader.join(timeout=1); stderr_reader.join(timeout=1)
        process.stdout.close(); process.stderr.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--worker', action='store_true', required=True)
    parser.add_argument('--endpoint', required=True)
    parser.add_argument('--model', required=True)
    args = parser.parse_args()
    def emit(value):
        print(json.dumps(value), flush=True)
    try:
        emit({'event': 'result', 'result': check(args.endpoint, args.model, emit)})
        return 0
    except Exception as error:
        emit({'event': 'error', 'code': getattr(error, 'code', 'EMBEDDING_TEST'),
              'message': str(error), 'remedy': getattr(error, 'remedy', 'Inspect the Ollama runtime log and run diagnostics.')})
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
