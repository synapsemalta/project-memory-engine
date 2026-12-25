# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: search by meaning on computers without a strong graphics card (Setup side).

- Every caller asks Ollama for the same 2,048-token context (Setup's check, the picker's Measure, the Cowork bridge;
  the engine sends the same), so the model is never loaded again with other options.
- Diagnostics says where the search model runs (Ollama's size_vram against size) and, when an NVIDIA card is there
  but the processor does the work, why and what to do (Windows lists the card and its driver: PowerShell's
  Get-CimInstance Win32_VideoController, no new dependency).
- The install never waits for the notes: about a minute here, the rest handed to each project's background step, with
  each project's speed (the search model's own recent rate) kept for the time left the progress card shows.
Fakes only: nothing here talks to a real Ollama or a real PowerShell.
"""
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import json

import pytest

from pmsetup import downloads, search_model as sm, search_vectors

GB = 1024 ** 3


def test_every_setup_request_asks_for_the_same_context():
    assert downloads.EMBED_OPTIONS == {'num_ctx': 2048}
    assert downloads.embed_body('m', ['a'])['options'] == {'num_ctx': 2048}
    assert downloads.unload_body('m') == {'model': 'm', 'input': [], 'options': {'num_ctx': 2048}, 'keep_alive': 0}
    bridge = (Path(downloads.__file__).resolve().parents[1] / 'cowork-bridge' / 'project_memory_bridge.py').read_text()
    assert "EMBED_OPTIONS = {'num_ctx': 2048}" in bridge


def ps(*models):
    def request(endpoint, route, payload, timeout):
        assert route == 'ps' and payload is None, 'read only: the list of loaded models'
        return {'models': list(models)}
    return request


MODEL = 'qwen3-embedding:0.6b'


@pytest.mark.parametrize('loaded, where', [
    ({'name': MODEL, 'size': 1300 * 1024 ** 2, 'size_vram': 1300 * 1024 ** 2}, 'graphics_card'),
    ({'name': MODEL + ':latest', 'size': 1300 * 1024 ** 2, 'size_vram': 0}, 'processor'),
    ({'model': MODEL, 'size': 1300 * 1024 ** 2, 'size_vram': 650 * 1024 ** 2}, 'split'),
    ({'name': 'other:1b', 'size': 10, 'size_vram': 10}, 'not_loaded'),
    ({'name': MODEL, 'size': 'big', 'size_vram': 0}, 'unknown'),
])
def test_where_the_model_runs_comes_from_the_loaded_models_list(loaded, where):
    assert sm.model_placement('http://x', MODEL, request=ps(loaded))['where'] == where


def test_no_answer_means_unknown():
    def down(*args, **kwargs):
        raise OSError('refused')
    assert sm.model_placement('http://x', MODEL, request=down) == {'where': 'unknown', 'size': None, 'size_vram': None}


def test_nvidias_driver_number_from_the_version_windows_lists():
    assert sm.nvidia_driver('31.0.15.3623') == '536.23'
    assert sm.nvidia_driver('27.21.14.5671') == '456.71'
    assert sm.nvidia_driver('32.0.15.6094') == '560.94'
    assert sm.nvidia_driver('n/a') is None and sm.nvidia_driver(None) is None


def test_windows_lists_its_cards_without_new_dependencies():
    seen = []

    def runner(command, **kwargs):
        seen.append((command, kwargs))
        out = [{'Name': 'NVIDIA GeForce GT 1030', 'AdapterCompatibility': 'NVIDIA', 'DriverVersion': '27.21.14.5671',
                'AdapterRAM': 2 * GB},
               {'Name': 'Intel(R) HD Graphics 4600', 'AdapterCompatibility': 'Intel Corporation',
                'DriverVersion': '20.19.15.4531', 'AdapterRAM': 1 * GB}]
        return SimpleNamespace(returncode=0, stdout=json.dumps(out))
    cards = sm.graphics_cards(system='Windows', runner=runner)
    assert [(c['name'], c['nvidia'], c['nvidia_driver'], c['memory_bytes']) for c in cards] == [
        ('NVIDIA GeForce GT 1030', True, '456.71', 2 * GB), ('Intel(R) HD Graphics 4600', False, None, 1 * GB)]
    command = seen[0][0]
    assert command[0].lower().endswith('powershell.exe') and '-NoProfile' in command
    assert 'Win32_VideoController' in command[-1] and 'ConvertTo-Json' in command[-1]
    single = lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps({'Name': 'Only card'}))  # noqa: E731
    assert [c['name'] for c in sm.graphics_cards(system='Windows', runner=single)] == ['Only card']
    assert sm.graphics_cards(system='Windows', runner=lambda *a, **k: SimpleNamespace(returncode=1, stdout='')) == []
    assert sm.graphics_cards(system='Darwin', runner=runner) == [] and len(seen) == 1, 'Windows only'


def gt1030(driver, memory=2 * GB):
    return [{'name': 'NVIDIA GeForce GT 1030', 'nvidia': True, 'nvidia_driver': driver, 'driver_version': 'x',
             'memory_bytes': memory}]


def on_processor(size=1300 * 1024 ** 2):
    return ps({'name': MODEL, 'size': size, 'size_vram': 0})


def test_diagnostics_says_graphics_card_or_processor_in_plain_words():
    on_card = sm.placement_check('http://x', MODEL, system='Windows', cards=[],
                                 request=ps({'name': MODEL, 'size': 10, 'size_vram': 10}))
    assert on_card['component'] == 'Where the search model runs' and on_card['status'] == 'graphics_card'
    assert 'runs on the graphics card' in on_card['detail']
    mac = sm.placement_check('http://x', MODEL, system='Darwin', request=ps({'name': MODEL, 'size': 10, 'size_vram': 10}))
    assert "the Mac's graphics chip" in mac['detail']
    split = sm.placement_check('http://x', MODEL, system='Windows', cards=[],
                               request=ps({'name': MODEL, 'size': 100, 'size_vram': 40}))
    assert split['status'] == 'partly_on_the_graphics_card' and 'About 40%' in split['detail']
    plain = sm.placement_check('http://x', MODEL, system='Windows', cards=[], request=on_processor())
    assert plain['status'] == 'processor' and 'NVIDIA' not in plain['detail'] and 'graphics_cards' not in plain
    idle = sm.placement_check('http://x', MODEL, system='Windows', cards=[], request=ps())
    assert idle['status'] == 'not_loaded'


def test_an_unused_nvidia_card_gets_a_reason_and_what_to_do():
    old = sm.placement_check('http://x', MODEL, system='Windows', cards=gt1030('456.71'), request=on_processor())
    assert old['status'] == 'processor'
    assert 'driver (456.71) is older than the local search service needs (531 or newer)' in old['detail']
    assert 'Update the graphics driver' in old['detail'] and old['graphics_cards'][0]['nvidia_driver'] == '456.71'
    # A card smaller than the model itself: said as it is, with no advice that could not help.
    small = sm.placement_check('http://x', MODEL, system='Windows', cards=gt1030('560.94', memory=1 * GB),
                               request=on_processor())
    assert 'needs more graphics memory than the card has (1.3 GB while loaded)' in small['detail']
    assert 'Closing apps' not in small['detail'] and '1.0 GB)' in small['detail']
    # A card the model would only just fit on: what Windows keeps there is the reason, and closing apps can help.
    tight = sm.placement_check('http://x', MODEL, system='Windows', cards=gt1030('560.94', memory=1536 * 1024 ** 2),
                               request=on_processor())
    assert 'does not fit beside what Windows already keeps on it' in tight['detail'] and 'Closing apps' in tight['detail']
    other = sm.placement_check('http://x', MODEL, system='Windows', cards=gt1030('560.94', memory=4 * GB),
                               request=on_processor())
    assert 'is not using it' in other['detail'] and 'ollama-runtime.log' in other['detail']
    for row in (old, small, tight, other):
        assert '\u2014' not in row['detail'], 'no long dashes in what the person reads'


# ── the install never waits for the notes ────────────────────────────────────────────────────────────────

def projects(tmp_path, *names):
    out = []
    for name in names:
        (tmp_path / name / 'project_memory').mkdir(parents=True)
        (tmp_path / name / 'project_memory/config.yaml').write_text('embeddings:\n  model: "qwen3-embedding:0.6b"\n')
        out.append({'name': name, 'project': str(tmp_path / name), 'state': 'installed'})
    return out


def test_the_install_prepares_for_about_a_minute_then_hands_the_rest_over(tmp_path):
    results = projects(tmp_path, 'A', 'B', 'C', 'D', 'E')
    now = [0.0]
    calls, shown = [], []

    def runner(loc, project, action, *, model, seconds, on_event, cancel):
        calls.append((Path(project).name, action, round(seconds, 1)))
        if action == 'plan':
            return {'state': 'handed_over'}
        now[0] += seconds                                    # a slow computer uses every second it is given
        return {'state': 'time_up', 'model': MODEL, 'records': 2500, 'already_searchable': 0, 'published': int(seconds),
                'seconds_per_note': 1.0}
    search_vectors.prepare_projects(None, results, MODEL, lambda *a: shown.append(a), Event(), runner=runner,
                                    clock=lambda: now[0])
    assert search_vectors.INSTALL_BUDGET_SECONDS == 60
    assert now[0] <= search_vectors.INSTALL_BUDGET_SECONDS, 'never more than the budget in all'
    assert [c[1] for c in calls].count('plan') >= 1, 'what has no time left goes to the background chores'
    assert all(r['search_vectors']['state'] in ('partly_ready', 'later') for r in results)
    assert results[0]['search_vectors']['seconds_per_note'] == 1.0 and results[0]['search_vectors']['notes_timed'] >= 8
    assert shown[-1][0] == 'vectors' and 'search by keywords works meanwhile' in shown[-1][1]
    assert 'while each project is used (not while it stays closed)' in shown[-1][1]


def test_a_small_project_finishes_inside_the_install(tmp_path):
    results = projects(tmp_path, 'A')
    now = [0.0]

    def runner(loc, project, action, *, model, seconds, on_event, cancel):
        now[0] += 6.0                                         # 2 s for the helper to start, 4 s for the notes
        return {'state': 'complete', 'model': MODEL, 'records': 120, 'already_searchable': 0, 'published': 120,
                'to_fill': 120, 'skipped': 0, 'seconds_per_note': 0.033}
    shown = []
    search_vectors.prepare_projects(None, results, MODEL, lambda *a: shown.append(a), Event(), runner=runner,
                                    clock=lambda: now[0])
    assert results[0]['search_vectors']['state'] == 'ready'
    assert results[0]['search_vectors']['seconds_per_note'] == 0.033, "the model's own rate, without the start-up"
    assert not any('a little at a time' in str(line[1]) for line in shown), 'nothing was left for later'


def test_the_install_bounds_a_helper_that_does_not_stop(monkeypatch, tmp_path):
    results = projects(tmp_path, 'A')
    seen = []

    def run_worker(*args, **kwargs):
        seen.append(kwargs)
        return {'state': 'complete', 'model': MODEL, 'records': 1, 'published': 1, 'to_fill': 1, 'skipped': 0}
    monkeypatch.setattr(search_vectors, 'run_worker', run_worker)
    search_vectors.prepare_projects(None, results, MODEL, lambda *a: None, Event())
    assert seen[0]['limit'] == search_vectors.INSTALL_WORKER_LIMIT_SECONDS == 120


def test_this_computers_speed_and_the_time_left():
    state = {'project_results': [
        {'search_vectors': {'model': MODEL, 'seconds_per_note': 0.9, 'notes_timed': 30}},
        {'search_vectors': {'model': MODEL, 'seconds_per_note': 1.1, 'notes_timed': 10}},
        {'search_vectors': {'model': 'qwen3-embedding:4b', 'seconds_per_note': 9.0}}]}
    assert search_vectors.computer_speed(state, MODEL) == 0.95, 'weighted by the notes each rate comes from'
    measured = {'search_model': {'measurements': {MODEL: {'seconds_per_note': 0.2}}}}
    assert search_vectors.computer_speed(measured, MODEL) == 0.2
    assert search_vectors.computer_speed({}, MODEL) is None
    assert search_vectors.time_left_text(100, 2500, 1.0) == (
        'About 40 minutes of preparing left with Finish now; otherwise the notes get ready a little at a time, only '
        'while this project is used.')
    assert search_vectors.time_left_text(0, 9000, 1.0).startswith('About 2.5 hours')
    assert search_vectors.time_left_text(2440, 2500, 1.0).startswith('About a minute')
    assert search_vectors.time_left_text(2490, 2500, 1.0).startswith('Less than a minute')
    assert search_vectors.time_left_text(10, 10, 1.0) is None and search_vectors.time_left_text(None, 10, 1.0) is None
    assert search_vectors.time_left_text(1, 10, None) is None
    assert search_vectors.live_left_text(100, 1300, 100.0) == 'Preparing now: about 20 minutes left.'
    assert search_vectors.live_left_text(0, 1300, 5.0) == 'Preparing now.'
    assert search_vectors.notes_prepared({'state': 'switched', 'prepare': {'published': 30}, 'catch_up': {'published': 2}}) == 32
