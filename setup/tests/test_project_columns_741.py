# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.4.1: the projects table's columns can be widened by dragging their edges.

Before, Project stretched and every other column sized itself, so a long project name stayed cut off unless the whole
window was made wider. Now every column is the person's to drag; they are fitted to their contents once, when the first
projects arrive, and a refresh of the list keeps the widths the person chose.
"""
from PySide6.QtWidgets import QApplication, QHeaderView

from pmsetup.gui import SetupWindow
from pmsetup.projects import inspect_project
from pmsetup.system import Host


def test_every_column_can_be_dragged_and_keeps_its_width(loc):
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)])
    window.project_job.wait(3000); app.processEvents()
    header = window.projects_table.header()
    assert all(header.sectionResizeMode(c) == QHeaderView.ResizeMode.Interactive for c in range(header.count()))
    long_name = loc.home / ('a project with a rather long name that used to be cut off ' * 2).strip()
    other = loc.home / 'short'
    long_name.mkdir(); other.mkdir()
    window.projects_discovered(([inspect_project(long_name), inspect_project(other)], []))
    assert window.projects_table.columnWidth(0) >= 240          # fitted once, roomy for names
    window.projects_table.setColumnWidth(0, 512)                # the person drags the edge
    window.projects_discovered(([inspect_project(long_name), inspect_project(other)], []))
    assert window.projects_table.columnWidth(0) == 512          # a refresh keeps it
    window.close(); app.processEvents()
