# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Qt interactions use fake review services or disposable installation homes."""
import copy
import time
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pmsetup.statusline_dialog import StatuslineReviewDialog
from pmsetup.gui import SetupWindow
from pmsetup.system import Host,SetupError,write_json


def wait(app,predicate):
    end=time.monotonic()+4
    while not predicate() and time.monotonic()<end:app.processEvents();QTest.qWait(5)
    assert predicate()


def fake_service(*,needs_shell=False,changed=False):
    class Service:
        applied=0;inspected=0;last_shell=None
        def __init__(self,*args,**kwargs):pass
        def inspect(self,*,shell_argv=None):
            Service.inspected+=1;Service.last_shell=shell_argv
            if needs_shell and not shell_argv:
                return {'status':'matching_shell_required','current_command':'printf previous','settings_path':'fixture/settings.json'}
            return {'status':'review_required','settings_path':'fixture/settings.json',
                'current_command':'printf previous' if needs_shell else None,
                'proposed_value':{'type':'command','command':'fixture wrapper — never executed'},
                'previous_argv':(shell_argv+['printf previous']) if shell_argv else [],
                'shell_argv':shell_argv or [],'approval_fingerprint':'fixture','native_host_qualified':False}
        def apply(self,review):
            if changed:raise SetupError('STATUSLINE_REVIEW_CHANGED','Settings changed after review.','Review again.')
            Service.applied+=1
            return {'status':'configured','native_host_qualified':False,'settings_path':'fixture/settings.json'}
    return Service


def test_opening_and_dismissing_never_applies(loc):
    app=QApplication.instance() or QApplication([]);service=fake_service()
    dialog=StatuslineReviewDialog(loc,service_factory=service);dialog.show()
    wait(app,lambda:service.inspected and not dialog.busy)
    assert service.applied==0 and dialog.apply_button.isEnabled()
    assert 'fixture wrapper' in dialog.preview.toPlainText()
    QTest.mouseClick(dialog.close_button,Qt.LeftButton);app.processEvents()
    assert service.applied==0 and not dialog.isVisible() and not loc.state_file.exists()


def test_apply_is_a_separate_click_and_never_displays_native_success(loc):
    app=QApplication.instance() or QApplication([]);service=fake_service()
    dialog=StatuslineReviewDialog(loc,service_factory=service);dialog.show()
    wait(app,lambda:service.inspected and not dialog.busy)
    QTest.mouseClick(dialog.apply_button,Qt.LeftButton)
    wait(app,lambda:service.applied and not dialog.busy)
    assert service.applied==1 and not dialog.apply_button.isEnabled()
    # 6.7.2 (S2): the button itself shows the result; the text never claims Claude Code confirmed it.
    assert dialog.apply_button.objectName()=='done' and 'Allowed' in dialog.apply_button.text()
    assert 'confirms it on that first chat' in dialog.status.text() and dialog.close_button.text()=='Done'
    dialog.close();app.processEvents()


def test_existing_command_needs_matching_shell_and_new_review_after_edit(loc):
    app=QApplication.instance() or QApplication([]);service=fake_service(needs_shell=True)
    dialog=StatuslineReviewDialog(loc,service_factory=service);dialog.show()
    wait(app,lambda:service.inspected and not dialog.busy)
    assert not dialog.apply_button.isEnabled() and 'printf previous' in dialog.preview.toPlainText()
    dialog.shell_path.setText('/bin/bash');dialog.invocation.setCurrentIndex(1)
    QTest.mouseClick(dialog.check_button,Qt.LeftButton)
    wait(app,lambda:service.inspected==2 and not dialog.busy)
    assert dialog.apply_button.isEnabled() and service.last_shell==['/bin/bash','-c']
    dialog.shell_path.setText('/bin/zsh')
    assert not dialog.apply_button.isEnabled() and dialog.review is None
    dialog.close();app.processEvents();assert service.applied==0


def test_changed_settings_require_review_and_do_not_show_configured(loc):
    app=QApplication.instance() or QApplication([]);service=fake_service(changed=True)
    dialog=StatuslineReviewDialog(loc,service_factory=service);dialog.show()
    wait(app,lambda:service.inspected and not dialog.busy)
    QTest.mouseClick(dialog.apply_button,Qt.LeftButton)
    wait(app,lambda:not dialog.busy)
    assert service.applied==0 and not dialog.configured and dialog.review is None
    # 6.7.2 (S2): a failed Allow turns red with the reason beside it; pressing it checks again first.
    assert dialog.apply_button.objectName()=='failed' and dialog.apply_button.isEnabled()
    assert 'changed' in dialog.status.text()
    QTest.mouseClick(dialog.apply_button,Qt.LeftButton)
    wait(app,lambda:service.inspected==2 and not dialog.busy)
    assert service.applied==0 and dialog.apply_button.objectName()=='primary' and dialog.apply_button.text()=='Allow'
    dialog.close();app.processEvents()


def test_the_window_speaks_plainly_and_keeps_the_exact_change_one_click_away(loc):
    app=QApplication.instance() or QApplication([]);service=fake_service()
    dialog=StatuslineReviewDialog(loc,service_factory=service);dialog.show()
    wait(app,lambda:service.inspected and not dialog.busy)
    assert dialog.apply_button.text()=='Allow' and 'Choose Allow' in dialog.status.text()
    assert not dialog.preview.isVisible() and not dialog.shell_path.isVisible()
    QTest.mouseClick(dialog.details_button,Qt.LeftButton);app.processEvents()
    assert dialog.preview.isVisible() and 'fixture wrapper' in dialog.preview.toPlainText()
    dialog.close();app.processEvents()


def test_project_finish_keeps_statusline_step_visible_and_host_scoped(loc):
    from pmsetup.projects import inspect_project
    app=QApplication.instance() or QApplication([])
    project=loc.home/'ready';project.mkdir()
    state={'format':2,'product_version':'6.4.2','integrations':{'claude-code':{'status':'installed','status_line':{'status':'awaiting_settings_review'}}},
           'project_results':[{'name':'ready','project':str(project),'state':'installed'}]}
    shown={}
    for selected in (['claude-code','cowork'],['cowork']):
        window=SetupWindow(loc,hosts=[Host('claude-code','Claude Code',True),Host('cowork','Cowork',True)],auto_hook_check=False)
        window.project_job.wait(3000);app.processEvents()
        window.selected_projects=[inspect_project(project)];window.selected=selected
        write_json(loc.state_file,state);window.installed(state);window.show();app.processEvents()
        shown[tuple(selected)]=(window.statusline_button.isVisible(),window.step_statusline.isVisible(),window.statusline_summary.text())
        window.close();app.processEvents()
    button_visible,step_visible,text=shown[('claude-code','cowork')]
    assert button_visible and step_visible and 'needs your review' in text
    assert shown[('cowork',)][:2]==(False,False)
