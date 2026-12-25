# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2: READ ME FIRST - Mac.txt travels next to the app in the Mac tester zip.

A Mac refused the unsigned 6.7.1 app and the fix was a Terminal line
(xattr -dr com.apple.quarantine ...). Setup cannot run it itself, so the zip now unpacks to one
folder with a fixed name holding the app and a plain note with the exact line to paste.
"""
import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('mac_readme', ROOT / 'tools/mac_readme.py')
mac_readme = importlib.util.module_from_spec(spec); spec.loader.exec_module(mac_readme)


def test_the_note_has_an_obvious_name_and_the_exact_line_to_paste():
    assert mac_readme.NAME == 'READ ME FIRST - Mac.txt'
    text = mac_readme.text('6.7.2', 'mac-arm64')
    assert '\n   ' + mac_readme.COMMAND + '\n' in text and 'quotes included' in text
    assert 'Project Memory Setup 6.7.2' in text and 'Apple silicon (M1 or newer)' in text
    assert 'No such file or directory' in text and 'Open Anyway' in text
    assert '—' not in text and '–' not in text  # no em or en dashes in tester copy
    assert 'Intel Macs' in mac_readme.text('6.7.2', 'mac-x64')


def test_the_line_names_the_folder_the_zip_unpacks_to(tmp_path):
    # The shell expands ~ and keeps the quoted folder name as one argument (zsh and bash alike).
    line = mac_readme.COMMAND.replace('xattr -dr com.apple.quarantine', "printf '%s\\n'")
    out = subprocess.run(['bash', '-c', line], capture_output=True, text=True, env={'HOME': str(tmp_path)}, check=True)
    assert out.stdout.splitlines() == [str(tmp_path / 'Downloads' / mac_readme.FOLDER)]


def test_the_mac_build_zips_the_folder_with_the_app_and_the_note():
    source = (ROOT / 'tools/build.py').read_text(encoding='utf-8')
    assert 'import mac_readme' in source
    assert "package=tester/mac_readme.FOLDER" in source
    assert "checked(['ditto',artifact,package/artifact.name])" in source
    assert "(package/mac_readme.NAME).write_text(note" in source
    assert "checked(['ditto','-c','-k','--sequesterRsrc','--keepParent',package,archive])" in source
