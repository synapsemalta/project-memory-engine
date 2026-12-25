# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only review, then a separate explicit settings action; no host trust."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import threading
from . import settings_fragments as fragments, statusline_setup as setup
from .ownership import Ownership
from .system import Cancelled, SetupError, setup_lock, write_json


def signature(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()


class StatuslineReview:
    def __init__(self,loc,*,cancel=None):
        self.loc=loc;self.cancel=cancel or threading.Event()

    def check_cancel(self):
        if self.cancel.is_set():raise Cancelled()

    def _inspect(self,shell_argv=None):
        self.check_cancel()
        state,_=fragments.document(self.loc.state_file)
        if state.get('integrations',{}).get(setup.HOST,{}).get('status')!='installed':
            raise SetupError('INTEGRATION_REQUIRED','Finish the Claude Code installation before reviewing its status line.')
        application_sha=setup.verify_release(self.loc,state)
        owner=Ownership(self.loc.data,state)
        doc,_=fragments.document(self.loc.home/'.claude/settings.json')
        block=doc.get('statusLine')
        actual=block.get('command') if type(block) is dict else None
        try:proposed=setup.plan(self.loc,owner,shell_argv=shell_argv)
        except SetupError as error:
            if error.code!='STATUSLINE_SHELL_REQUIRED':raise
            return owner,None,{'status':'matching_shell_required','current_command':actual,
                'native_host_qualified':False,'settings_path':str(self.loc.home/'.claude/settings.json')}
        prefix=proposed['journal']['shell_argv']
        if prefix:
            executable=Path(prefix[0])
            if not executable.is_file() or (os.name!='nt' and not os.access(executable,os.X_OK)):
                raise SetupError('STATUSLINE_SHELL_UNAVAILABLE','The selected shell executable is unavailable.',
                                 'Choose the actual shell used for this Claude Code status line.')
        public=setup.review(proposed)
        public.update(status='configured' if setup.current(self.loc,owner,shell_argv=shell_argv) else 'review_required',
                      shell_argv=prefix,current_command=actual,
                      original_command=proposed['journal']['previous_command'])
        basis={'proposal':public,'application_sha256':application_sha,
               'selected_value':fragments.observed(doc,proposed['keys']),
               'fragment_owner':state.get('settings_fragments',{}).get(setup.FRAGMENT),
               'descriptor_owner':state['files'].get(str(proposed['descriptor'])),
               'chaining':state.get('status_lines',{}).get(setup.HOST)}
        public['approval_fingerprint']=signature(basis)
        self.check_cancel()
        return owner,proposed,public

    def inspect(self,*,shell_argv=None):
        return self._inspect(shell_argv)[2]

    def apply(self,reviewed):
        self.check_cancel()
        if type(reviewed) is not dict or reviewed.get('status')!='review_required':
            raise SetupError('STATUSLINE_REVIEW_REQUIRED','Review the exact change before applying it.')
        with setup_lock(self.loc.data/'batch'),setup_lock(self.loc.data):
            owner,proposed,current=self._inspect(reviewed.get('shell_argv') or None)
            if (current.get('status')!='review_required' or
                    current.get('approval_fingerprint')!=reviewed.get('approval_fingerprint') or
                    signature(current)!=signature(reviewed)):
                raise SetupError('STATUSLINE_REVIEW_CHANGED','The status-line change no longer matches your review.',
                                 'Review the current settings again. They have been preserved.')
            self.check_cancel()
            result=setup.apply(owner,proposed)
            owner.state['integrations'][setup.HOST]['status_line']=result
            write_json(self.loc.state_file,owner.state)
        return {'status':'configured','native_host_qualified':False,
                'settings_path':str(proposed['path']),'result':result}
