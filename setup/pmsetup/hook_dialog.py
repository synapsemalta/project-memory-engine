# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Human-facing Codex hook review. Opening it never grants permissions."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QTextBrowser, QProgressBar

from .gui import show_done, Job, label, button, card
from .hook_review import HookReview, EVENT_LABELS


class HookReviewDialog(QDialog):
    def __init__(self, loc, host, parent=None, *, service_factory=HookReview, auto_check=True, project_roots=()):
        super().__init__(parent)
        self.loc, self.host, self.service_factory = loc, host, service_factory
        self.project_roots = list(project_roots)
        self.review = None
        self.job = None
        self.busy = False
        self.close_requested = False
        self.trusted = False
        self.setWindowTitle('Connect Project Memory to Codex')
        self.resize(760, 690); self.setMinimumSize(640, 540)
        layout = QVBoxLayout(self); layout.setContentsMargins(26, 24, 26, 22); layout.setSpacing(14)
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QLabel
        icon=QLabel();icon.setPixmap(QIcon(str(loc.bundle/'assets/codex-hooks.svg')).pixmap(36,36));icon.setAccessibleName('Codex hooks icon');layout.addWidget(icon)
        layout.addWidget(label('Allow automatic memory checks', 'title'))
        layout.addWidget(label('Codex needs your permission before Project Memory can run automatically. Review the checks below, then choose Allow.', 'subtitle'))
        self.helper = label('Setup finds Codex’s included helper or an existing CLI. If neither works, it downloads a verified private copy. No terminal or Node.js setup is needed.', 'muted')
        layout.addWidget(self.helper)
        frame, body = card()
        self.status = label('Ready to check Codex', 'subtitle'); body.addWidget(self.status)
        self.events = label('These checks help Project Memory keep track of your current work and recover after a long chat is condensed.')
        body.addWidget(self.events)
        layout.addWidget(frame)
        self.progress = QProgressBar(); self.progress.setTextVisible(False); self.progress.hide(); layout.addWidget(self.progress)
        self.explanation = label('Allowing hooks changes only the Project Memory definitions shown here. Project activation and permission to save protected memory are separate steps.', 'muted')
        layout.addWidget(self.explanation)
        self.details_button = button('Show technical details', self.toggle_details)
        layout.addWidget(self.details_button)
        self.details = QTextBrowser(); self.details.setOpenExternalLinks(False); self.details.hide(); layout.addWidget(self.details, 1)
        layout.addStretch()
        row = QHBoxLayout()
        self.close_button = button('Not now', self.reject); row.addWidget(self.close_button)
        self.check_button = button('Check again', self.check); row.addWidget(self.check_button); row.addStretch()
        self.allow_button = button('Allow Project Memory', self.allow, True); self.allow_button.setEnabled(False); row.addWidget(self.allow_button)
        layout.addLayout(row)
        if auto_check:
            QTimer.singleShot(0, self.check)

    def toggle_details(self):
        show = not self.details.isVisible()
        self.details.setVisible(show)
        self.details_button.setText('Hide technical details' if show else 'Show technical details')

    def _start(self, operation):
        if self.busy:
            return
        self.busy = True
        self.allow_button.setEnabled(False); self.check_button.setEnabled(False)
        self.progress.show(); self.progress.setRange(0, 0)
        self.job = Job(operation, self)
        self.job.progress.connect(self.on_progress)
        self.job.done.connect(self.on_result)
        self.job.failed.connect(self.on_failure)
        self.job.finished.connect(self.on_finished)
        self.job.start()

    def check(self):
        self.review = None; self.trusted = False
        self.status.setText('Checking Codex and the installed Project Memory hooks…')
        self._start(lambda emit, cancel: self.service_factory(self.loc, self.host, emit=emit, cancel=cancel, project_roots=self.project_roots).inspect())

    def allow(self):
        if self.busy or not self._can_allow():
            return
        reviewed = self.review
        self.status.setText('Saving the permissions you reviewed…')
        self._start(lambda emit, cancel: self.service_factory(self.loc, self.host, emit=emit, cancel=cancel, project_roots=self.project_roots).allow(reviewed))

    def _can_allow(self):
        # 6.6.7 (F40): Allow also replaces older Project Memory hooks inside projects,
        # which matters even when Codex already allows the new global hooks.
        return bool(self.review and (self.review['status'] == 'review_required' or self.review.get('old_project_hooks')))

    def on_progress(self, stage, message, percent):
        self.status.setText(message)
        if percent is None:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100); self.progress.setValue(max(0, min(100, int(percent))))

    def on_result(self, review):
        self.review = review
        self.trusted = review['status'] == 'trusted'
        source = {'desktop':'Using the helper included with your Codex desktop app.',
                  'existing':'Using the Codex CLI already on this computer.',
                  'setup':'Using the verified private Codex helper downloaded by setup.'}.get(review['cli']['source'], 'Codex helper found.')
        self.helper.setText(source + ' Version ' + review['cli']['version'] + '.')
        self.events.setText('\n'.join('• ' + EVENT_LABELS.get(h['eventName'], h['eventName']) for h in review['hooks']))
        self.status.setText('Allowed by Codex: reopen your project' if self.trusted
                            else f'Ready for your review · {len(review["hooks"])} Project Memory checks')
        self.explanation.setText('Codex confirms that these definitions are trusted. Reopen your configured project to load its connection and check actual execution. If setup did not configure a project, use its activation prompt.' if self.trusted else
                                'Allow runs these installed scripts automatically in Codex. Disabled Project Memory entries shown here will be enabled. Other hooks and Codex permissions keep their current settings.')
        lines = [review['cli']['path'], '', 'Exact hook definitions reviewed:']
        for hook in review['hooks']:
            lines += ['', EVENT_LABELS.get(hook['eventName'],hook['eventName']),
                      'Current state: '+hook['trustStatus']+('' if hook['enabled'] else ' / disabled'),
                      hook['sourcePath'], hook['command'], hook['currentHash']]
        self.details.setPlainText('\n'.join(lines))
        old=[p for p in review.get('project_reviews',[]) if p.get('old_hook_count')]
        if old:self.explanation.setText(self.explanation.text()+' '+str(len(old))+' project(s) still have older Project Memory hooks, so the new ones stand down there. Allow replaces them (backed up first); other hooks are kept.')
        replaced=[r for r in review.get('old_hooks_replaced') or [] if r.get('state')=='replaced']
        if replaced:self.explanation.setText(self.explanation.text()+' Replaced older Project Memory hooks in '+str(len({r['project'] for r in replaced}))+' project(s) (backed up first).')
        extra=[p for p in review.get('project_reviews',[]) if p['status'] in ('review_required','unverified')]
        if extra:self.explanation.setText(self.explanation.text()+' '+str(len(extra))+' project(s) also need a hook check in Codex. Open the project and use the hooks icon shown above; setup has not approved those definitions.')
        self.close_button.setText('Done' if self.trusted else 'Not now')
        if self.trusted:show_done(self.allow_button,'Allowed')  # 6.7.2 (S2)

    def on_failure(self, code, message, remedy, action='retry'):
        self.review = None; self.trusted = False
        self.status.setText(message)
        self.explanation.setText(remedy or 'Choose Check again or save a setup diagnostic report for help.')
        self.details.setPlainText(code+'\n'+message+'\n'+remedy)

    def on_finished(self):
        self.busy = False; self.progress.hide(); self.check_button.setEnabled(True)
        if self.allow_button.objectName()!='done':self.allow_button.setEnabled(self._can_allow())
        if self.close_requested:
            super().reject()

    def reject(self):
        if self.busy:
            self.close_requested = True
            self.job.cancel.set()
            self.status.setText('Finishing this check before closing…')
            return
        super().reject()

    def closeEvent(self, event):
        if self.busy:
            self.reject(); event.ignore()
        else:
            event.accept()
