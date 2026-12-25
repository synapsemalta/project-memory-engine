# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import os
from pathlib import Path
import sys
import zipfile
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['MEMORY_DIRECT_IO'] = '1'
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
# 7.6.0: test runs never add a login item or start the background watcher (its own tests switch this back).
os.environ['PROJECT_MEMORY_BACKGROUND_WATCH'] = 'off'


@pytest.fixture
def loc(tmp_path):
    from pmsetup.system import Locations
    root = tmp_path.resolve()
    home = root/'home'; home.mkdir()
    return Locations('Windows' if sys.platform=='win32' else 'Darwin', home, home/'setup-data', ROOT)


@pytest.fixture(scope='session')
def package(tmp_path_factory):
    if (ROOT/'APPLICATION-CANDIDATE.json').is_file():
        # Share the exact sealed payload used by import-time integration tests.
        # Loading a second copy in this process correctly trips the updater's
        # foreign-dependency guard, so do not manufacture a different runtime.
        from fixture_paths import engine_root
        return engine_root()
    from pmsetup import ENGINE_VERSION
    target=tmp_path_factory.mktemp('engine').resolve()
    name=('WINDOWS' if sys.platform=='win32' else 'MAC')+'_Project_Memory_'+ENGINE_VERSION
    with zipfile.ZipFile(ROOT/'payloads'/f'{name}.zip') as z:
        z.extractall(target)
    return target/name


@pytest.fixture(scope='session')
def private_python():
    configured=os.environ.get('PROJECT_MEMORY_TEST_PYTHON')
    target=Path(configured) if configured else ROOT/'.runtime/python'/('python.exe' if sys.platform=='win32' else 'bin/python3')
    assert target.is_file(), 'Prepare the private runtime before running acceptance tests.'
    return target
