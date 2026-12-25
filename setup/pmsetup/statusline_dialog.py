# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""A concrete review of the Claude Code status-line change before applying it."""
from __future__ import annotations
import json
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QLineEdit,QComboBox,QPlainTextEdit,QFileDialog
from .gui import Job,label,button,card,show_done,show_failed,show_ready
from .statusline_review import StatuslineReview

# 6.7.2 (S1): plain words for the failures a person can actually meet while allowing.
PLAIN={'STATUSLINE_REVIEW_CHANGED':'your Claude Code settings changed while this window was open, so nothing was changed.'}


class StatuslineReviewDialog(QDialog):
    def __init__(self,loc,parent=None,*,service_factory=StatuslineReview,auto_check=True):
        super().__init__(parent)
        self.loc=loc;self.service_factory=service_factory;self.review=None;self.job=None
        self.busy=False;self.close_requested=False;self.configured=False
        # 6.7.2 (S1): plain words first, one clear button; the exact change stays one click away.
        self.setWindowTitle('Claude Code: chat fullness reading')
        layout=QVBoxLayout(self);self.setMinimumWidth(680)
        layout.setContentsMargins(26,24,26,22);layout.setSpacing(12)
        layout.addWidget(label('Let Project Memory see how full your Claude Code chats are','title'))
        layout.addWidget(label('Claude Code shows a status line under each chat. Allowing this adds a small reading to it, so '
                               'Project Memory can tell when a chat is getting full and save your work before Claude Code '
                               'shortens the chat. If you already have your own status line, it keeps working.','subtitle'))
        frame,body=card()
        self.status=label('Checking your Claude Code settings…','subtitle');body.addWidget(self.status)
        layout.addWidget(frame)
        self.shell_note=label('Pick the shell your status line runs in (for example /bin/zsh) and how it is started, then '
                              'choose Check again.','muted')
        layout.addWidget(self.shell_note)
        row=QHBoxLayout();self.shell_path=QLineEdit();self.shell_path.setPlaceholderText('The shell your status line uses, for example /bin/zsh');self.shell_path.setAccessibleName('Matching shell executable')
        row.addWidget(self.shell_path,1);self.browse_button=button('Browse…',self.browse);row.addWidget(self.browse_button);layout.addLayout(row)
        self.invocation=QComboBox();self.invocation.setAccessibleName('Shell invocation')
        self.invocation.addItem('How it is started…',None)
        for title,args in [('Bash / Zsh: command',['-c']),('Bash / Zsh: login command',['-lc']),
                           ('Bash / Zsh: separate login flag',['-l','-c'])]:self.invocation.addItem(title,args)
        if loc.system=='Windows':
            self.invocation.addItem('PowerShell: command',['-Command'])
            self.invocation.addItem('PowerShell: no profile',['-NoLogo','-NoProfile','-NonInteractive','-Command'])
        layout.addWidget(self.invocation)
        self.check_button=button('Check again',self.check);layout.addWidget(self.check_button)
        # Only an existing command needs its matching shell (6.6.0): hidden until a review finds one.
        self.shell_widgets=(self.shell_note,self.shell_path,self.browse_button,self.invocation,self.check_button);self.show_shell(False)
        self.details_button=button('Show the exact change',self.toggle_details);self.details_button.setObjectName('link');layout.addWidget(self.details_button)
        self.preview=QPlainTextEdit();self.preview.setReadOnly(True);self.preview.setAccessibleName('Exact status-line proposal')
        self.note=label('Claude Code confirms the reading the first time a chat in your project shows it. This setting does '
                        'not allow any other automatic checks.','muted')
        self.preview.hide();self.note.hide();layout.addWidget(self.preview,1);layout.addWidget(self.note)
        layout.addStretch()
        row=QHBoxLayout();self.close_button=button('Not now',self.reject);row.addWidget(self.close_button);row.addStretch()
        self.apply_button=button('Allow',self.apply,True);self.apply_button.setEnabled(False);row.addWidget(self.apply_button);layout.addLayout(row)
        self.shell_path.textChanged.connect(self.invalidate);self.invocation.currentIndexChanged.connect(self.invalidate)
        self.fit()
        if auto_check:QTimer.singleShot(0,self.check)

    def fit(self):
        # Grow or shrink to the content: no squashed text, no big empty gap. Wrapped text needs its
        # height for the actual width, which a plain size hint does not give.
        width=max(self.width(),680);layout=self.layout();self.resize(width,self.height());layout.activate()
        # The status sits inside a padded card, whose wrapped height Qt underestimates: pin it.
        inner=width-2*(26+22+1)
        self.status.setMinimumHeight(0);self.status.setMinimumHeight(self.status.heightForWidth(inner)+4);layout.activate()
        height=layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else layout.totalSizeHint().height()
        self.setMinimumHeight(height);self.resize(width,height)

    def show_shell(self,visible):
        for widget in self.shell_widgets:widget.setVisible(visible)
        self.fit()

    def toggle_details(self):
        show=not self.preview.isVisible()
        self.preview.setVisible(show);self.note.setVisible(show)
        self.details_button.setText('Hide the exact change' if show else 'Show the exact change')
        self.fit()

    def invalidate(self,*_):
        self.review=None;self.configured=False;show_ready(self.apply_button,'Allow');self.apply_button.setEnabled(False)
        self.status.setText('Shell selection changed. Choose Check again before allowing.');self.fit()

    def browse(self):
        path,_=QFileDialog.getOpenFileName(self,'Choose the matching shell executable')
        if path:self.shell_path.setText(path)

    def _start(self,operation):
        if self.busy:return
        self.busy=True;self.apply_button.setEnabled(False);self.check_button.setEnabled(False)
        self.shell_path.setEnabled(False);self.invocation.setEnabled(False);self.browse_button.setEnabled(False)
        self.job=Job(operation,self);self.job.done.connect(self.on_result)
        self.job.failed.connect(self.on_failure);self.job.finished.connect(self.on_finished);self.job.start()

    def check(self):
        if self.busy:return
        path=self.shell_path.text().strip();args=self.invocation.currentData()
        if bool(path)!=bool(args):
            self.on_failure('STATUSLINE_SHELL','Select both the shell and its matching invocation.','Your current command has not changed.');return
        shell=[path,*args] if path and args else None
        self.review=None;self.configured=False;self.status.setText('Checking your Claude Code settings…')
        self._start(lambda emit,cancel:self.service_factory(self.loc,cancel=cancel).inspect(shell_argv=shell))

    def apply(self):
        if not self.busy and self.review is None and self.apply_button.objectName()=='failed':
            show_ready(self.apply_button,'Allow');self.apply_button.setEnabled(False);self.check();return
        if self.busy or not self.review or self.review.get('status')!='review_required':return
        reviewed=self.review;self.status.setText('Allowing…')
        self._start(lambda emit,cancel:self.service_factory(self.loc,cancel=cancel).apply(reviewed))

    def on_result(self,result):
        self.review=result;self.configured=result['status']=='configured'
        self.show_shell(bool(result.get('current_command')) or result['status']=='matching_shell_required')
        if self.configured:
            self.status.setText('Done. Start or reopen a Claude Code chat in your project and the reading starts '
                                '(Claude Code confirms it on that first chat).')
            self.show_shell(False);show_done(self.apply_button,'Allowed')
            self.close_button.setText('Done')
            if 'proposed_value' not in result:self.fit();return
        elif result['status']=='matching_shell_required':
            self.status.setText('You already have your own status line, and it keeps working. Project Memory just needs to '
                                'know which shell runs it.')
            self.preview.setPlainText('Current command\n'+(result.get('current_command') or '(none)'));self.fit()
            return
        else:
            self.status.setText('Ready. Choose Allow to turn it on.');show_ready(self.apply_button,'Allow')
        lines=['Settings file',result['settings_path'],'','Current command',result.get('current_command') or '(none)',
               '','Proposed setting',json.dumps(result.get('proposed_value'),indent=2,ensure_ascii=False)]
        if result.get('previous_argv'):lines+=['','Existing command will run through',json.dumps(result['previous_argv'],indent=2,ensure_ascii=False)]
        self.preview.setPlainText('\n'.join(lines));self.fit()

    def on_failure(self,code,message,remedy,action='retry'):
        applying=self.review is not None and self.review.get('status')=='review_required'
        self.configured=False
        if applying:
            self.status.setText("That didn't go through: "+(PLAIN.get(code) or message+(' '+remedy if remedy else ''))+
                                ' Choose the red button to check again.')
        else:self.status.setText(message+(' '+remedy if remedy else ''))
        self.preview.setPlainText(code+'\n'+message+'\n'+remedy)
        self.review=None
        # A failed Allow turns red; pressing it again checks the settings afresh before anything changes.
        if applying:show_failed(self.apply_button,'Not allowed: check again')
        else:self.apply_button.setEnabled(False)
        self.fit()

    def on_finished(self):
        self.busy=False;self.check_button.setEnabled(True)
        for widget in (self.shell_path,self.invocation,self.browse_button):widget.setEnabled(True)
        if not self.configured and self.apply_button.objectName()!='failed':
            self.apply_button.setEnabled(bool(self.review and self.review.get('status')=='review_required'))
        if self.close_requested:super().reject()

    def reject(self):
        if self.busy:
            self.close_requested=True;self.job.cancel.set()
            self.status.setText('Finishing the current operation before closing…');return
        super().reject()

    def closeEvent(self,event):
        if self.busy:self.reject();event.ignore()
        else:event.accept()
