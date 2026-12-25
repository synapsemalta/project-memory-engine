# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: where to keep projects.

New people are told once to keep each project in one Projects folder in their home folder; Setup makes it only on
Create it, and Add a project folder… starts there. A project in a risky place gets one plain reason, with Move offered;
nothing moves by itself. Folder names only.
"""
import os
from pathlib import Path

import pytest

from pmsetup import project_places as places

HOME = Path('/Users/lena')


@pytest.mark.parametrize('folder,words', [
    ('/Users/lena/Projects/Shop', None),
    ('/Users/lena/Desktop/Codex', None),                                   # iCloud does not keep this Mac's Desktop
    # A Mac path: on Windows Path() turns it into \Volumes\..., and risk() sees 'Darwin' only on a Mac (a hosted test run)
    pytest.param('/Volumes/Backup/Shop', 'external or network drive',
                 marks=pytest.mark.skipif(os.name == 'nt', reason='a Mac drive path, checked on a Mac')),
    ('//nas/share/Shop', 'network drive'),
    ('/Users/lena/Library/CloudStorage/OneDrive-Personal/Shop', 'sync service'),
    ('/Users/lena/Library/Mobile Documents/com~apple~CloudDocs/Shop', 'sync service'),
    ('/Users/lena/Dropbox/Shop', 'sync service'),
    ('/opt/work/Shop', 'outside your home folder'),
])
def test_risky_places_on_a_mac(folder, words):
    reason = places.risk(folder, HOME, 'Darwin', icloud_desktop=False)
    assert (reason is None) if words is None else (words in reason and 'Move' in reason)


def test_icloud_desktop_and_documents_make_them_risky():
    assert 'iCloud keeps' in places.risk('/Users/lena/Desktop/Codex', HOME, 'Darwin', icloud_desktop=True)
    assert places.risk('/Users/lena/Projects/Codex', HOME, 'Darwin', icloud_desktop=True) is None


def test_risky_places_on_windows():
    home = Path('C:\\Users\\lena')
    assert 'every user of this PC' in places.risk('C:\\Projects\\Shop', home, 'Windows')
    assert 'another drive' in places.risk('D:\\Work\\Shop', home, 'Windows')
    assert 'sync service' in places.risk('C:\\Users\\lena\\OneDrive\\Shop', home, 'Windows')


def test_the_folder_is_made_only_on_the_persons_click(tmp_path):
    home = tmp_path / 'home'; home.mkdir()
    assert places.start_folder(home, 'Darwin') == home and not (home / 'Projects').exists()
    assert '/Users/home/Projects' in places.recommendation(home, 'Darwin')
    path, made = places.create(home, 'Darwin')
    assert made and path == home / 'Projects' and path.is_dir()
    assert places.create(home, 'Darwin') == (path, False)                 # already there: nothing changes
    assert places.start_folder(home, 'Darwin') == path


def test_the_first_page_tells_someone_new(loc):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(5000); app.processEvents()
    assert not window.where_row.isHidden() and 'one Projects folder in your home folder' in window.where_note.text()
    assert not (loc.home / 'Projects').exists()
    window.where_button.click(); app.processEvents()
    assert (loc.home / 'Projects').is_dir() and window.where_button.isHidden()
    window.close(); app.processEvents()
