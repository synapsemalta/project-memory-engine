# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0 (Mac): message windows are drawn by Setup itself: on macOS 27 the system's own ones end the program."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# In a process of its own: the change is to the toolkit's class and would stay for the other tests.
LOOK = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
from pmsetup.message_box import draw_our_own
app = QApplication([]); no = QMessageBox.Option.DontUseNativeDialog; out = {}
out['elsewhere'] = [draw_our_own('Windows'), draw_our_own('Linux'), QMessageBox().testOption(no)]
out['mac'] = [draw_our_own('Darwin'), draw_our_own('Darwin')]
parent = QWidget()
box = QMessageBox(parent); box.setText('Move it?'); go = box.addButton('Move', QMessageBox.AcceptRole)
out['made'] = [box.testOption(no), box.parent() is parent, QMessageBox(QMessageBox.Warning, 'Title', 'Text').testOption(no)]
seen = []
def answer(role):
    top = QApplication.activeModalWidget()
    seen.append([type(top).__name__, top.testOption(no), top.windowTitle(), top.text(), top.icon().name, top.parent() is parent, sorted(b.text().replace('&', '') for b in top.buttons())])
    (top.button(role) if role is not None else top.buttons()[0]).click()
for name, role, more in (('question', QMessageBox.StandardButton.Yes, []), ('question', QMessageBox.StandardButton.No, []), ('information', QMessageBox.StandardButton.Ok, []),
                         ('warning', QMessageBox.StandardButton.Cancel, [QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel]), ('critical', QMessageBox.StandardButton.Ok, [])):
    QTimer.singleShot(50, lambda role=role: answer(role))
    seen[-1:] = seen[-1:]; got = getattr(QMessageBox, name)(parent, 'Title of ' + name, 'Text of ' + name, *more); seen[-1].append(got == role)
out['shown'] = seen
print(json.dumps(out))
'''


def test_every_message_window_is_drawn_by_setup_on_a_mac_and_nothing_changes_elsewhere():
    done = subprocess.run([sys.executable, '-B', '-c', LOOK, str(ROOT)], capture_output=True, text=True, timeout=60,
                          env=dict(os.environ, QT_QPA_PLATFORM='offscreen'))
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out['elsewhere'] == [False, False, False]
    assert out['mac'] == [True, True] and out['made'] == [True, True, True]
    names = ('question', 'question', 'information', 'warning', 'critical')
    assert [s[3] for s in out['shown']] == ['Text of ' + n for n in names]
    assert [s[2] for s in out['shown']] == ['' if sys.platform == 'darwin' else 'Title of ' + n for n in names]      # a Mac shows no title there
    assert all(s[1] and s[5] and s[-1] for s in out['shown']), out['shown']      # our own window, over its parent, with the answer given
    assert out['shown'][0][4] == 'Question' and out['shown'][0][6] == ['No', 'Yes'] and out['shown'][3][6] == ['Cancel', 'OK']


def test_setup_calls_it_before_its_first_window():
    text = (ROOT / 'main.py').read_text(encoding='utf-8')
    start, first = text.index('draw_our_own()'), text.index('helper_guard.blocking_copy(loc)')
    assert text.index('app = QApplication(') < start < first
