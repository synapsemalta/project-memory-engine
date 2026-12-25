# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.0 Windows build 2: W23 (plain storage reasons) and W25 (Codex's sandbox accounts).

These run everywhere: they check the words Setup shows and the Codex file reading without
touching real Windows permissions. The native permission cases are in the engine's
test_windows_ntfs_670.py (Windows only).
"""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_fs():
    spec = importlib.util.spec_from_file_location('pm_storage_words_fs', ROOT / 'cowork-server/pm_cowork_windows_fs.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_folder_under_c_explains_who_and_how_to_fix():
    fs = load_fs()
    error = fs.WindowsStorageError('Storage grants access to an untrusted principal.', reason='untrusted_principal',
                                   path='C:\\Lighthouse', principal='"Authenticated Users"')
    message, remedy = error.plain()
    assert 'C:\\Lighthouse' in message and '"Authenticated Users"' in message
    assert 'C:\\Users\\<you>' in remedy and 'Properties > Security' in remedy
    # The original technical message is kept for logs and older callers.
    assert str(error).endswith('Storage grants access to an untrusted principal.')


@pytest.mark.parametrize('reason,words', [
    ('reparse', 'OneDrive'), ('not_fixed', 'removable'), ('not_ntfs', 'NTFS'),
    ('case_sensitive', 'setCaseSensitiveInfo'), ('owner', 'another account'),
    ('path_form', 'normal drive path'), ('dacl_unsupported', 'unusual Windows permissions')])
def test_every_refusal_has_plain_words_and_a_next_step(reason, words):
    message, remedy = load_fs().plain_reason(reason, 'C:\\Work\\p', '"Someone"')
    assert words in message + remedy
    assert remedy


def test_unknown_reason_keeps_the_old_message():
    assert load_fs().plain_reason(None) is None
    assert load_fs().plain_reason('something_new') is None


def refusing_package(tmp_path, error):
    """A stand-in package whose Windows check refuses with `error` (what activation loads)."""
    scripts = tmp_path / 'package/codex-skills-folder/project-memory/scripts'
    scripts.mkdir(parents=True)
    source = (ROOT / 'cowork-server/pm_cowork_windows_fs.py').read_text(encoding='utf-8')
    source += '\n\ndef validate_prefix(path):\n    raise ' + error + '\n'
    (scripts / 'memory_v62_fs.py').write_text(source, encoding='utf-8')
    return tmp_path / 'package'


def test_setup_shows_the_plain_reason_and_remedy(tmp_path, monkeypatch):
    import activate
    from pmsetup.system import SetupError
    package = refusing_package(tmp_path, "WindowsStorageError('Storage grants access to an untrusted principal.', "
                                         "reason='untrusted_principal', path='C:\\\\Lighthouse', "
                                         "principal='an account that no longer exists (S-1-5-21-1-2-3-4)')")
    monkeypatch.setattr(activate.os, 'name', 'nt')
    with pytest.raises(SetupError) as caught:
        activate.admit_project_storage(package, tmp_path / 'project/project_memory')
    assert caught.value.code == 'STORAGE_LOCATION_UNVERIFIED'
    assert 'no longer exists' in str(caught.value) and 'WindowsStorageError' not in str(caught.value)
    assert 'Properties > Security' in caught.value.remedy
    assert activate.failure(caught.value)['remedy'] == caught.value.remedy


def test_setup_keeps_the_old_words_for_errors_without_a_reason(tmp_path, monkeypatch):
    import activate
    package = refusing_package(tmp_path, "OSError('no reason')")
    monkeypatch.setattr(activate.os, 'name', 'nt')
    with pytest.raises(OSError, match='Unable to verify local storage: OSError'):
        activate.admit_project_storage(package, tmp_path / 'project/project_memory')


def test_codex_capability_sids_are_read_from_codex_home_only(tmp_path, monkeypatch):
    fs = load_fs()
    home = tmp_path / 'codex-home'; home.mkdir()
    monkeypatch.setenv('CODEX_HOME', str(home))
    assert fs._codex_capability_sids() == frozenset()
    (home / 'cap_sid').write_text(json.dumps({
        'workspace': 'S-1-5-21-1-2-3-4', 'readonly': 'S-1-5-21-9-9-9-9',
        'workspace_by_cwd': {'c:/work/a': 'S-1-5-21-11-12-13-14', 'c:/work/b': 'not a sid'},
        'writable_root_by_path': {'c:/extra': 'S-1-5-21-21-22-23-24'}}))
    # Workspace-write SIDs only: the read-only one never needs write access, so it is not admitted.
    assert fs._codex_capability_sids() == {'S-1-5-21-1-2-3-4', 'S-1-5-21-11-12-13-14', 'S-1-5-21-21-22-23-24'}
    (home / 'cap_sid').write_text('{broken')
    assert fs._codex_capability_sids() == frozenset()


def test_codex_capability_file_is_bounded(tmp_path, monkeypatch):
    fs = load_fs()
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    (tmp_path / 'cap_sid').write_text(json.dumps({'workspace': 'S-1-5-21-1-2-3-4', 'pad': 'x' * (1024 * 1024)}))
    assert fs._codex_capability_sids() == frozenset()


def test_codex_sandbox_note_on_the_project_line():
    from pmsetup import finish_steps
    outcome, note = finish_steps.result_row({'state': 'installed', 'changed': True,
                                             'codex_sandbox_allowed': ['PC\\CodexSandboxUsers']}, {})
    assert outcome == 'Updated and checked'
    assert "Codex's sandbox account" in note and 'private' in note
    _, plain = finish_steps.result_row({'state': 'installed', 'changed': True}, {})
    assert "Codex" not in plain
