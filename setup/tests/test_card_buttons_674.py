# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.4: a button inside a card keeps its own colour.

"QFrame#card QWidget { background: transparent }" outranked "QPushButton#primary", so a teal button
placed in a card was drawn transparent with white text: invisible on the white card. Checked here
on the real pixels (offscreen), for every kind of button and every container of the same pattern.
"""
import pytest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from pmsetup.gui import STYLE, card, show_done, show_failed

TEAL, DISABLED_TEAL, GREEN, RED, WHITE = '#0b626b', '#a6c4c7', '#2e7d32', '#c62828', '#ffffff'


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def frame(name):
    if name == 'card':
        return card()
    holder = QFrame(); holder.setObjectName(name)
    layout = QVBoxLayout(holder); layout.setContentsMargins(18, 14, 18, 14)
    return holder, layout


def buttons(app, container, style=STYLE):
    """A window styled like Setup's, with one of each kind of button inside `container`."""
    window = QWidget(); window.setStyleSheet(style)
    outer = QVBoxLayout(window)
    box, layout = frame(container); outer.addWidget(box)
    row = QHBoxLayout(); layout.addLayout(row)
    made = {}
    for kind in ('plain', 'primary', 'primary_disabled', 'done', 'failed'):
        widget = QPushButton('Review removal'); row.addWidget(widget); made[kind] = widget
    made['primary'].setObjectName('primary')
    made['primary_disabled'].setObjectName('primary'); made['primary_disabled'].setEnabled(False)
    show_done(made['done'], 'Saved')
    show_failed(made['failed'], 'Try again')
    window.resize(900, 160); window.show()
    for _ in range(5):
        app.processEvents()
    return window, made


def colour(window, widget):
    """The background a person sees on the button: a point between its border and its text."""
    image = window.grab().toImage()
    point = widget.mapTo(window, widget.rect().center())
    return QColor(image.pixel(point.x(), widget.mapTo(window, widget.rect().topLeft()).y() + 4)).name()


@pytest.mark.parametrize('container', ['card', 'searchcard', 'step', 'attention'])
def test_every_button_keeps_its_colour_inside_a_container(app, container):
    window, made = buttons(app, container)
    seen = {kind: colour(window, widget) for kind, widget in made.items()}
    assert seen == {'plain': WHITE, 'primary': TEAL, 'primary_disabled': DISABLED_TEAL, 'done': GREEN, 'failed': RED}
    window.close()


def test_a_primary_button_in_a_card_is_not_transparent(app):
    window, made = buttons(app, 'card')
    box = made['primary'].parentWidget()
    assert box.objectName() == 'card'
    background = colour(window, made['primary'])
    assert background != WHITE and background == TEAL, 'the teal button must not disappear into the white card'
    # The white text stands out against it.
    assert QColor(background).lightness() < 128
    window.close()


def test_the_check_reads_the_old_bug(app):
    """The same check on 6.7.3's style shows the transparent button, so the test above means something."""
    old = '\n'.join(line for line in STYLE.splitlines() if not line.startswith('QFrame#card QPushButton'))
    window, made = buttons(app, 'card', old)
    assert colour(window, made['primary']) == WHITE
    window.close()


def test_the_apps_contrast_sheet_agrees_with_the_fix(app):
    """main.py appends assets/button-contrast.qss (6.4.0): it set the card's primary colours already
    and gives a disabled primary button darker text; with it, every kind still shows."""
    from pathlib import Path
    extra = (Path(__file__).resolve().parents[1] / 'assets/button-contrast.qss').read_text(encoding='utf-8')
    window, made = buttons(app, 'card', STYLE + '\n' + extra)
    assert {kind: colour(window, widget) for kind, widget in made.items()} == {
        'plain': WHITE, 'primary': TEAL, 'primary_disabled': '#d8e7e9', 'done': GREEN, 'failed': RED}
    window.close()


def test_the_uninstall_pages_buttons_are_visible(loc, app):
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(5000); window.resize(1080, 820); window.show(); app.processEvents()
    window.choose_mode('uninstall'); app.processEvents(); app.processEvents()
    assert window.remove_button.parentWidget() is window.remove_card
    assert colour(window, window.remove_button) == TEAL
    assert colour(window, window.remove_locate_button) == WHITE
    window.close(); app.processEvents()
