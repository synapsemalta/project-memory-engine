# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.5 Windows build 2: Windows can keep freshly written files busy for a moment; Setup waits it out.

The first live Windows install (6.6.5) stopped while
moving the prepared release into place: [WinError 5] Access is denied. The same
move worked by hand a few minutes later. Setup now retries only that kind of
refusal, only on Windows and within a limit, and a Retry continues from the
files it already prepared instead of extracting a second copy.
"""
import os
from pathlib import Path
import shutil
import subprocess
import threading
import zipfile

import pytest

from pmsetup import APPLICATION_FILES
from pmsetup.system import SetupError, digest, read_json, replace_with_retry

REAL_REPLACE = os.replace


def busy(code=5):
    error = PermissionError(13, 'Access is denied')
    error.winerror = code
    return error


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def scripted_replace(monkeypatch, failures):
    real = REAL_REPLACE
    calls = []

    def fake(source, target):
        # Only folder moves are refused; Setup's small state-file writes go through.
        if not os.path.isdir(source):
            return real(source, target)
        calls.append((Path(source).name, Path(target).name))
        if failures:
            raise failures.pop(0)
        return real(source, target)

    monkeypatch.setattr(os, 'replace', fake)
    return calls


def folder(tmp_path, name='stage'):
    path = tmp_path / name
    path.mkdir()
    (path / 'python.exe').write_bytes(b'runtime')
    return path


def test_a_busy_windows_move_is_retried_until_it_succeeds(tmp_path, monkeypatch):
    source, target = folder(tmp_path), tmp_path / 'release'
    calls = scripted_replace(monkeypatch, [busy(5), busy(32)])
    clock, waits = Clock(), []
    replace_with_retry(source, target, windows=True, sleep=clock.sleep, clock=clock,
                       on_wait=lambda: waits.append(True))
    assert (target / 'python.exe').read_bytes() == b'runtime' and not source.exists()
    assert len(calls) == 3 and clock.sleeps == [0.25, 0.5] and waits == [True]


def test_other_systems_and_other_errors_fail_at_once(tmp_path, monkeypatch):
    source, target = folder(tmp_path), tmp_path / 'release'
    calls = scripted_replace(monkeypatch, [busy(5)])
    clock = Clock()
    with pytest.raises(PermissionError):
        replace_with_retry(source, target, windows=False, sleep=clock.sleep, clock=clock)
    assert len(calls) == 1 and clock.sleeps == []
    missing = FileNotFoundError(2, 'The system cannot find the file specified')
    missing.winerror = 2
    calls = scripted_replace(monkeypatch, [missing])
    with pytest.raises(FileNotFoundError):
        replace_with_retry(source, target, windows=True, sleep=clock.sleep, clock=clock)
    assert len(calls) == 1 and clock.sleeps == []


def test_an_existing_target_folder_is_never_waited_for(tmp_path, monkeypatch):
    source, target = folder(tmp_path), folder(tmp_path, 'release')
    calls = scripted_replace(monkeypatch, [busy(5)])
    clock = Clock()
    with pytest.raises(PermissionError):
        replace_with_retry(source, target, windows=True, sleep=clock.sleep, clock=clock)
    assert len(calls) == 1 and clock.sleeps == []


def test_the_wait_has_a_limit(tmp_path, monkeypatch):
    source, target = folder(tmp_path), tmp_path / 'release'
    scripted_replace(monkeypatch, [busy(5) for _ in range(200)])
    clock = Clock()
    with pytest.raises(PermissionError):
        replace_with_retry(source, target, seconds=10, windows=True, sleep=clock.sleep, clock=clock)
    assert 0 < sum(clock.sleeps) <= 10 and max(clock.sleeps) == 2.0
    assert source.exists() and not target.exists()


@pytest.mark.skipif(os.name != 'nt', reason='a real Windows hold on a file')
def test_a_real_windows_hold_on_a_file_inside_the_folder_is_waited_out(tmp_path):
    source, target = folder(tmp_path), tmp_path / 'release'
    # Python opens files without FILE_SHARE_DELETE, like a scanner holding a new file:
    # Windows then refuses to move the folder around it, as on the first live install.
    stream = open(source / 'python.exe', 'rb')
    try:
        with pytest.raises(OSError) as refused:
            os.replace(source, target)
        assert getattr(refused.value, 'winerror', None) in (5, 32)
        timer = threading.Timer(1.5, stream.close)
        timer.start()
        replace_with_retry(source, target, seconds=30)
        timer.join()
    finally:
        stream.close()
    assert (target / 'python.exe').read_bytes() == b'runtime' and not source.exists()


def fixture_engine(loc, monkeypatch, events):
    import pmsetup.engine as module
    original = loc.bundle
    bundle = loc.home / 'fixture-setup-bundle'
    bundle.mkdir()
    shutil.copytree(original / 'pmsetup', bundle / 'pmsetup', ignore=shutil.ignore_patterns('__pycache__'))
    for name in APPLICATION_FILES:
        target = bundle / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original / name, target)
    binary = bundle / 'runtime/python' / ('python.exe' if loc.system == 'Windows' else 'bin/python3')
    binary.parent.mkdir(parents=True)
    binary.write_text('fixture runtime is never executed')
    archive = bundle / 'payloads/fixture.zip'
    archive.parent.mkdir()
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('engine/VERIFY-PACKAGE.py', '# fixture verifier never executed\n')
    monkeypatch.setattr(loc, 'bundle', bundle)
    engine = module.Engine(loc, emit=lambda stage, message, percent=None: events.append(message))
    monkeypatch.setattr(engine, 'manifest', lambda: {'payloads': {loc.platform_key: {
        'file': archive.name, 'sha256': digest(archive), 'root': 'engine'}}})
    monkeypatch.setattr(module, 'run', lambda argv, **kw: subprocess.CompletedProcess(argv, 0, '', ''))
    real = module.replace_with_retry

    def as_on_windows(source, target, **kw):
        return real(source, target, **{**kw, 'windows': True, 'sleep': lambda seconds: None})

    monkeypatch.setattr(module, 'replace_with_retry', as_on_windows)
    return engine


def test_setup_waits_out_a_busy_release_move(loc, monkeypatch):
    events = []
    engine = fixture_engine(loc, monkeypatch, events)
    calls = scripted_replace(monkeypatch, [busy(5), busy(5)])
    assert engine.prepare_release() == loc.release / 'package/engine'
    assert len(calls) == 3 and 'Waiting for Windows to finish checking the new files' in events
    assert 'release_staging' not in engine.state
    assert read_json(loc.release / 'installed-bundle.json')['application_files']
    assert not any((loc.data / 'staging').iterdir())


def test_a_retry_continues_from_the_files_already_prepared(loc, monkeypatch):
    events = []
    engine = fixture_engine(loc, monkeypatch, events)
    import pmsetup.engine as module
    real = module.replace_with_retry
    monkeypatch.setattr(module, 'replace_with_retry',
                        lambda source, target, **kw: real(source, target, **{**kw, 'seconds': 1}))
    scripted_replace(monkeypatch, [busy(5) for _ in range(50)])
    with pytest.raises(SetupError) as error:
        engine.prepare_release()
    assert error.value.code == 'FILES_BUSY'
    stage = Path(engine.state['release_staging'])
    assert stage.is_dir() and not loc.release.exists()
    events.clear()
    monkeypatch.setattr(os, 'replace', REAL_REPLACE)
    assert engine.prepare_release() == loc.release / 'package/engine'
    assert 'Continuing with the files prepared by the last attempt' in events
    assert 'Installing the private runtime' not in events
    assert not stage.exists() and 'release_staging' not in engine.state
    assert [p.name for p in (loc.data / 'staging').iterdir()] == []


def test_a_changed_prepared_file_is_discarded_and_prepared_again(loc, monkeypatch):
    events = []
    engine = fixture_engine(loc, monkeypatch, events)
    import pmsetup.engine as module
    real = module.replace_with_retry
    monkeypatch.setattr(module, 'replace_with_retry',
                        lambda source, target, **kw: real(source, target, **{**kw, 'seconds': 1}))
    scripted_replace(monkeypatch, [busy(5) for _ in range(50)])
    with pytest.raises(SetupError):
        engine.prepare_release()
    stage = Path(engine.state['release_staging'])
    (stage / 'app/hook.py').write_text('# changed while waiting\n')
    events.clear()
    monkeypatch.setattr(os, 'replace', REAL_REPLACE)
    assert engine.prepare_release() == loc.release / 'package/engine'
    assert 'Installing the private runtime' in events
    assert 'Continuing with the files prepared by the last attempt' not in events
    assert not stage.exists()
    assert (loc.release / 'app/hook.py').read_bytes() == (loc.bundle / 'hook.py').read_bytes()
