# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import copy
import time

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pmsetup.hook_dialog import HookReviewDialog
from pmsetup.hook_review import EVENT_LABELS
from pmsetup.system import Host, SetupError
from pmsetup.setup_help import HELP


def wait(app, predicate):
    deadline=time.monotonic()+3
    while not predicate() and time.monotonic()<deadline:
        app.processEvents();QTest.qWait(5)
    assert predicate()


def fixture_service():
    class Service:
        allowed=0
        inspected=0
        def __init__(self,*args,**kwargs):pass
        def inspect(self):
            Service.inspected+=1
            return {'status':'review_required','cli':{'source':'desktop','version':'0.160.1','path':'fixture/Codex'},
                    'hooks':[{'eventName':event,'trustStatus':'untrusted','enabled':True,'sourcePath':'fixture/hooks.json',
                              'command':'fixture command, never executed','currentHash':'fixture hash'} for event in EVENT_LABELS]}
        def allow(self,review):
            Service.allowed+=1
            result=copy.deepcopy(review);result['status']='trusted'
            for hook in result['hooks']:hook['trustStatus']='trusted'
            return result
    return Service


def test_opening_and_dismissing_review_never_allows_hooks(loc):
    app=QApplication.instance() or QApplication([]);service=fixture_service()
    dialog=HookReviewDialog(loc,Host('codex','Codex',True),service_factory=service)
    dialog.show();wait(app,lambda: service.inspected==1 and not dialog.busy)
    assert dialog.allow_button.isEnabled() and service.allowed==0
    QTest.mouseClick(dialog.close_button,Qt.MouseButton.LeftButton);app.processEvents()
    assert service.allowed==0 and not loc.state_file.exists()


def test_only_explicit_allow_click_starts_approval_and_shows_native_verification(loc):
    app=QApplication.instance() or QApplication([]);service=fixture_service()
    dialog=HookReviewDialog(loc,Host('codex','Codex',True),service_factory=service)
    dialog.show();wait(app,lambda: service.inspected==1 and not dialog.busy)
    assert service.allowed==0
    QTest.mouseClick(dialog.allow_button,Qt.MouseButton.LeftButton)
    wait(app,lambda: service.allowed==1 and not dialog.busy)
    assert dialog.trusted and 'Allowed by Codex' in dialog.status.text()
    assert not dialog.allow_button.isEnabled()
    assert 'actual execution' in dialog.explanation.text()
    dialog.close();app.processEvents()


def test_failed_check_has_retry_and_no_enabled_allow_button(loc):
    class Failed:
        def __init__(self,*args,**kwargs):pass
        def inspect(self):raise SetupError('FIXTURE_ERROR','Could not check','Retry the check')
    app=QApplication.instance() or QApplication([])
    dialog=HookReviewDialog(loc,Host('codex','Codex',True),service_factory=Failed)
    dialog.show();wait(app,lambda: 'Could not check' in dialog.status.text() and not dialog.busy)
    assert dialog.check_button.isEnabled() and not dialog.allow_button.isEnabled()
    assert 'Retry' in dialog.explanation.text()
    dialog.close();app.processEvents()


def test_help_describes_native_gui_and_each_host_without_plugin_authoring_link():
    assert 'Review hooks' in HELP['codex'][1] and 'yellow dot' in HELP['codex'][1]
    assert 'Allow all' in HELP['codex'][1] and 'every displayed entry' in HELP['codex'][1]
    assert '/hooks' in HELP['claude-code'][1]
    assert 'Customize → Plugins' in HELP['cowork'][1]
    assert all('plugins/build/plugins' not in text for _,text in HELP.values())
