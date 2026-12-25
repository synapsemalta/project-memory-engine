# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.5: installed file names are POSIX on every system (a hosted test run).

On Windows the release marker used to record nested application files with
backslashes ('cowork-server\\x.py') while every verifier names them with '/', so
reopening Setup, the Codex hook review and the status-line setup all refused.
These checks run on every system: the marker shape is the same everywhere.
"""
import json
import shutil
from dataclasses import replace

import pytest

from pmsetup import APPLICATION_FILES
from pmsetup.adapter_inventory import expected_bundle, verify_application
from pmsetup.system import digest, write_json


def install_app(loc, *, windows_separators=False):
    app = loc.release/'app'; app.mkdir(parents=True)
    shutil.copytree(loc.bundle/'pmsetup', app/'pmsetup', ignore=shutil.ignore_patterns('__pycache__'))
    for name in APPLICATION_FILES:
        (app/name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(loc.bundle/name, app/name)
    files = {p.relative_to(app).as_posix(): digest(p) for p in app.rglob('*') if p.is_file()}
    if windows_separators:
        files = {name.replace('/', '\\'): value for name, value in files.items()}
    write_json(loc.release/'installed-bundle.json', {'application_files': files})
    return files


def test_application_files_include_nested_names_that_need_one_spelling():
    nested = [name for name in APPLICATION_FILES if '/' in name]
    assert nested and all('\\' not in name for name in APPLICATION_FILES)


def test_posix_marker_verifies_with_nested_connector_files(loc):
    files = install_app(loc)
    assert any(name.startswith('cowork-server/') for name in files)
    effective = verify_application(loc, expected_bundle(loc))
    assert set(effective) == set(files)


def test_windows_marker_from_an_earlier_release_still_verifies_on_windows(loc):
    windows = replace(loc, system='Windows')
    install_app(windows, windows_separators=True)
    effective = verify_application(windows, expected_bundle(windows))
    assert all('\\' not in name for name in effective)
    assert any(name.startswith('cowork-server/') for name in effective)


def test_backslash_names_are_not_reinterpreted_on_other_systems(loc):
    mac = replace(loc, system='Darwin')
    install_app(mac, windows_separators=True)
    with pytest.raises(ValueError):
        verify_application(mac, expected_bundle(mac))


def test_a_marker_naming_one_file_twice_is_refused_on_windows(loc):
    windows = replace(loc, system='Windows')
    files = install_app(windows)
    name = next(n for n in files if n.startswith('cowork-server/'))
    files[name.replace('/', '\\')] = files[name]
    write_json(windows.release/'installed-bundle.json', {'application_files': files})
    with pytest.raises(ValueError):
        verify_application(windows, expected_bundle(windows))


def test_changed_installed_code_is_still_detected_with_windows_names(loc):
    windows = replace(loc, system='Windows')
    install_app(windows, windows_separators=True)
    target = next(name for name in APPLICATION_FILES if name.startswith('cowork-server/'))
    path = windows.release/'app'/target
    path.write_bytes(path.read_bytes() + b'\n# changed\n')
    with pytest.raises(ValueError):
        verify_application(windows, expected_bundle(windows))


def test_setup_records_posix_names_for_every_installed_file():
    # The release marker and every expected inventory are built with as_posix();
    # a str() of a Windows relative path would reintroduce the backslash names.
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]/'pmsetup'
    for module in ('engine.py', 'adapter_inventory.py', 'hook_review.py', 'statusline_setup.py'):
        text = (root/module).read_text(encoding='utf-8')
        assert 'str(p.relative_to(' not in text, module
        assert '.as_posix()' in text, module
