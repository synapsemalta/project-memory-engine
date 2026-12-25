# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.7: choose the search model, with what it gains and what it costs on this computer."""
from PySide6.QtWidgets import (QButtonGroup, QDialog, QHBoxLayout, QMessageBox, QProgressBar, QRadioButton,
                               QScrollArea, QVBoxLayout, QWidget, QFrame)

from .gui import Job, button, card, label
from . import search_model as sm

ENDPOINT = 'http://127.0.0.1:11434'


def measure_models(models, emit, cancel, *, endpoint=ENDPOINT, installed=None, pull=None, measure=None):
    """Measure each model on this computer, downloading the ones not installed (the person agreed)."""
    from .downloads import pull_model
    from .system import Cancelled, SetupError
    have = (installed or sm.installed_models)(endpoint)
    if have is None:
        raise SetupError('OLLAMA_NOT_RUNNING', 'The local search service is not running.',
                         'Run Install / update with local semantic search first, then measure.')
    results = {}
    for index, model in enumerate(models):
        if cancel.is_set():
            raise Cancelled()
        if model not in have:
            (pull or pull_model)(endpoint, model, emit, cancel)
        results[model] = (measure or sm.measure)(endpoint, model, emit=emit, unload_after=index > 0)
    return results


class SearchModelDialog(QDialog):
    def __init__(self, loc, current, parent=None, *, computer=None, measured=None, installed=None, runner=None):
        super().__init__(parent)
        self.loc, self.current = loc, current
        self.computer = computer if computer is not None else sm.this_computer()
        self.measured = dict(measured or {})
        self.installed = installed
        self.runner = runner or measure_models
        self.advice = sm.recommendation(self.computer)
        self.choice = current
        self.job = None
        self.setWindowTitle('Search model')
        self.resize(780, 720); self.setMinimumSize(640, 560)
        layout = QVBoxLayout(self); layout.setContentsMargins(26, 24, 26, 22); layout.setSpacing(12)
        layout.addWidget(label('Choose the search model', 'title'))
        layout.addWidget(label('It finds your saved notes by meaning, not only by their words. It runs on this '
                               'computer; nothing leaves it.', 'subtitle'))
        memory = self.computer.get('memory_gb')
        about = 'This computer: ' + ', '.join(x for x in (self.computer.get('chip'),
                                                         f'{memory} GB of memory' if memory else None) if x) + '.'
        layout.addWidget(label(about + ' ' + self.advice['reason'], 'muted'))
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame)
        holder = QWidget(); cards = QVBoxLayout(holder); cards.setContentsMargins(0, 0, 6, 0); cards.setSpacing(10)
        self.group = QButtonGroup(self); self.radios = {}; self.details = {}
        for model in sm.MODELS:
            frame, body = card()
            title = model['name'] + ' · ' + model['tagline']
            if model['id'] == self.advice['suggested']:
                title += ' · suggested for this computer'
            if model['id'] == current:
                title += ' · in use'
            radio = QRadioButton(title); radio.setObjectName('model_' + model['id'])
            self.group.addButton(radio); self.radios[model['id']] = radio; body.addWidget(radio)
            detail = label('', 'muted'); self.details[model['id']] = detail; body.addWidget(detail)
            reason = self.advice['unavailable'].get(model['id'])
            if reason:
                radio.setEnabled(False); radio.setToolTip(reason)
            radio.toggled.connect(lambda on, m=model['id']: on and self.pick(m))
            cards.addWidget(frame)
        cards.addStretch(); scroll.setWidget(holder); layout.addWidget(scroll, 1)
        layout.addWidget(label(sm.SCORE_SOURCE, 'muted'))
        self.note = label('Changing the model prepares every note for it first; search keeps working with the '
                          'current model meanwhile. The projects you tick switch when you choose Install / update. '
                          'Switching back is quick: each model keeps what it prepared.', 'muted')
        layout.addWidget(self.note)
        self.status = label('', 'muted'); layout.addWidget(self.status)
        self.progress = QProgressBar(); self.progress.setTextVisible(False); self.progress.hide(); layout.addWidget(self.progress)
        row = QHBoxLayout()
        self.measure_button = button('Measure on this computer', self.measure); row.addWidget(self.measure_button)
        row.addStretch()
        self.cancel_button = button('Cancel', self.reject); row.addWidget(self.cancel_button)
        self.use_button = button('Use this model', self.accept, True); row.addWidget(self.use_button)
        layout.addLayout(row)
        self.radios[current if current in self.radios else sm.DEFAULT_MODEL].setChecked(True)
        self.refresh()

    def pick(self, model):
        self.choice = model
        self.refresh()

    def refresh(self):
        for model in sm.MODELS:
            lines = sm.describe(model['id'], self.computer, self.measured.get(model['id']))
            compared = sm.compare(self.measured, model['id'])
            if compared and compared.get('line'):
                lines.append(compared['line'])
            reason = self.advice['unavailable'].get(model['id'])
            if reason:
                lines.append('Not offered here: ' + reason + '.')
            self.details[model['id']].setText('\n'.join(lines))
        self.use_button.setText('Keep this model' if self.choice == self.current else 'Use this model')

    def to_measure(self):
        models = [self.current]
        if self.choice != self.current:
            models.append(self.choice)
        return models

    def measure(self):
        if self.job is not None and self.job.isRunning():
            return
        models = self.to_measure()
        have = (self.installed or sm.installed_models)(ENDPOINT) or set()
        missing = [m for m in models if m not in have]
        if missing:
            sizes = ', '.join(f'{sm.BY_ID[m]["name"]} ({sm.BY_ID[m]["download_gb"]} GB)' for m in missing)
            answer = QMessageBox.question(self, 'Download to measure?',
                                          f'Measuring needs {sizes} on this computer. Download it now? '
                                          'It stays installed; nothing is switched until you choose Install / update.')
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.status.setText('Measuring… this takes about a minute per model.')
        self.progress.show(); self.progress.setRange(0, 0)
        self.measure_button.setEnabled(False); self.use_button.setEnabled(False)
        self.job = Job(lambda emit, cancel: self.runner(models, emit, cancel), self)
        self.job.progress.connect(lambda stage, message, percent: self.status.setText(message))
        self.job.done.connect(self.measured_done)
        self.job.failed.connect(self.measure_failed)
        self.job.finished.connect(self.measure_finished)
        self.job.start()

    def measured_done(self, results):
        self.measured.update(results)
        sm.remember_choice(self.loc, self.current, results)
        self.status.setText('Measured on this computer. The numbers are shown under each model.')
        self.refresh()

    def measure_failed(self, code, message, remedy, action='retry'):
        if code == 'CANCELLED':   # 7.8.0: stopped here, in this window's own words (not Setup's run)
            self.status.setText('Measuring stopped. Nothing was switched.'); return
        self.status.setText(message + ' ' + (remedy or ''))

    def measure_finished(self):
        self.progress.hide(); self.measure_button.setEnabled(True); self.use_button.setEnabled(True)

    def reject(self):
        if self.job is not None and self.job.isRunning():
            self.job.cancel.set(); self.status.setText('Stopping the measurement…')
            return
        super().reject()
