# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt
from pmsetup.gui import SetupWindow
from pmsetup.system import Host, SetupError
import pytest


def test_selection_and_review_are_explicit_and_reversible(loc):
    app=QApplication.instance() or QApplication([])
    hosts=[Host('codex','Codex',True,'/example'),Host('claude-code','Claude Code',False),Host('cowork','Claude Cowork',True,'/example')]
    window=SetupWindow(loc,hosts=hosts);window.show();app.processEvents()
    assert window.checkboxes['codex'].isChecked()
    assert not window.checkboxes['claude-code'].isEnabled()
    window.checkboxes['cowork'].setChecked(False)
    window.review();app.processEvents()
    assert window.selected==['codex'] and window.pages.currentIndex()==1
    assert 'Codex' in window.summary.text() and 'Claude Cowork' not in window.summary.text()
    assert not loc.state_file.exists(), 'Reviewing the plan must not install anything'
    window.close();app.processEvents()


# 6.7.4: no Modify tab any more (it was the Setup page under another name); the Uninstall tab has its
# own page (5), and its review page (1) is checked from there instead.
@pytest.mark.parametrize('page,mode',[(0,'install'),(1,'uninstall'),(2,'install'),(2,'uninstall'),(3,'install'),(5,'uninstall')])
def test_diagnostics_back_restores_previous_screen_selection_and_progress(loc,monkeypatch,page,mode):
    app=QApplication.instance() or QApplication([])
    window=SetupWindow(loc,hosts=[Host('codex','Codex',True),Host('cowork','Claude Cowork',True)])
    monkeypatch.setattr(window,'run_diagnostics',lambda:None)
    window.mode=mode;window.checkboxes['cowork'].setChecked(False);window.selected=['codex']
    window.semantic.setChecked(False);window.activity.setPlainText('Previous setup error and instructions')
    window.progress.setValue(37);window.pages.setCurrentIndex(page)
    window.show_diagnostics();window.show_diagnostics()  # A repeat check must not replace the return target.
    QTest.mouseClick(window.diagnostic_back,Qt.MouseButton.LeftButton);app.processEvents()
    assert window.pages.currentIndex()==page and window.mode==mode
    assert window.selected==['codex'] and not window.checkboxes['cowork'].isChecked()
    assert not window.semantic.isChecked() and window.progress.value()==37
    assert window.activity.toPlainText()=='Previous setup error and instructions'
    assert next(b for key,b in window.nav if key==mode).isChecked()
    assert not loc.state_file.exists()
    window.close();app.processEvents()


def test_sidebar_diagnostics_and_failed_check_leave_original_setup_error_intact(loc,monkeypatch):
    app=QApplication.instance() or QApplication([])
    window=SetupWindow(loc,hosts=[Host('codex','Codex',True)])
    monkeypatch.setattr(window,'run_diagnostics',lambda:None)
    window.pages.setCurrentIndex(2);window.activity.setPlainText('Original install issue')
    window.stage_name.setText('Setup needs attention');window.choose_mode('diagnostics')
    window.diagnostics_failed('CHECK_ERROR','Probe unavailable','Try checking again')
    window.back_from_diagnostics()
    assert window.pages.currentIndex()==2 and window.activity.toPlainText()=='Original install issue'
    assert window.stage_name.text()=='Setup needs attention'
    window.close();app.processEvents()


def test_uninstall_only_offers_installed_integrations(loc):
    from pmsetup.system import write_json
    write_json(loc.state_file,{'format':1,'integrations':{'codex':{'status':'installed'}},'hooks':{},'files':{}})
    app=QApplication.instance() or QApplication([])
    window=SetupWindow(loc,hosts=[Host('codex','Codex',True),Host('claude-code','Claude Code',True),Host('cowork','Claude Cowork',True)])
    window.choose_mode('uninstall')
    # 6.7.4: the Uninstall tab has its own page and its own app boxes; the note says what stays.
    assert window.remove_checkboxes['codex'].isChecked()
    assert not window.remove_checkboxes['claude-code'].isEnabled()
    assert window.removal_note.text().startswith('Stays on this computer: every project’s memory')
    window.close();app.processEvents()


def test_one_setup_click_captures_only_selected_projects_without_starting_a_chat(loc,monkeypatch):
    from pmsetup.projects import inspect_project
    app=QApplication.instance() or QApplication([])
    window=SetupWindow(loc,hosts=[Host('codex','Codex',True)])
    window.project_job.wait(3000);app.processEvents()
    one=loc.home/'selected';two=loc.home/'untouched';one.mkdir();two.mkdir()
    window.projects_discovered(([inspect_project(one),inspect_project(two)],[]))
    window.projects_table.topLevelItem(0).setCheckState(0,Qt.Checked)
    calls=[];monkeypatch.setattr(window,'start_install',lambda:calls.append(list(window.selected_projects)))
    window.show();app.processEvents();QTest.mouseClick(window.next_button,Qt.LeftButton);app.processEvents()
    assert len(calls)==1 and [p.path for p in calls[0]]==[str(one)]
    assert window.selected==['codex'] and not loc.state_file.exists()
    window.close();app.processEvents()


@pytest.mark.parametrize('error', [
    SetupError(
        'COWORK_PACKAGE_INCOMPLETE', 'A connector file is missing.', 'Use a complete setup bundle.'),
    ValueError('Invalid setup metadata')])
def test_setup_click_displays_preflight_error_and_keeps_selection(loc, monkeypatch, error):
    app=QApplication.instance() or QApplication([])
    window=SetupWindow(loc,hosts=[Host('codex','Codex',True)],auto_hook_check=False)
    window.project_job.wait(3000);app.processEvents()
    messages=[];starts=[]
    def fail_review(*args):raise error
    monkeypatch.setattr('pmsetup.gui.integration_current',fail_review)
    monkeypatch.setattr('pmsetup.gui.QMessageBox.critical',lambda parent,title,message:messages.append(message))
    monkeypatch.setattr(window,'start_install',lambda:starts.append(True))
    window.show();app.processEvents();QTest.mouseClick(window.next_button,Qt.LeftButton);app.processEvents()
    assert len(messages)==1 and str(error) in messages[0] and not starts
    if hasattr(error,'remedy'):assert error.remedy in messages[0] and error.code in messages[0]
    assert window.pages.currentIndex()==0 and window.checkboxes['codex'].isChecked()
    assert not loc.state_file.exists()
    window.close();app.processEvents()


def test_project_results_do_not_offer_another_activation_prompt(loc):
    from pmsetup.projects import inspect_project
    from pmsetup.system import write_json
    app=QApplication.instance() or QApplication([])
    window=SetupWindow(loc,hosts=[Host('codex','Codex',True),Host('cowork','Cowork',True)],auto_hook_check=False)
    window.project_job.wait(3000);app.processEvents()
    project=loc.home/'ready';project.mkdir();window.selected_projects=[inspect_project(project)];window.selected=['codex','cowork']
    state={'format':2,'product_version':'6.4.2','integrations':{'codex':{'status':'installed'}},
           'project_results':[{'name':'ready','project':str(project),'state':'installed'}]}
    write_json(loc.state_file,state);window.installed(state);window.show();app.processEvents()
    assert window.pages.currentIndex()==3
    assert not window.copy_buttons['codex'].isVisible()
    assert 'no activation prompt is needed' in window.step_chats.detail.text()
    assert window.copy_buttons['cowork'].isVisible() and 'Cowork' in window.copy_buttons['cowork'].text()
    window.close();app.processEvents()


def test_tools_only_setup_offers_the_activation_prompt(loc):
    from pmsetup.system import write_json
    app=QApplication.instance() or QApplication([])
    window=SetupWindow(loc,hosts=[Host('codex','Codex',True)],auto_hook_check=False)
    window.project_job.wait(3000);app.processEvents()
    window.selected_projects=[];window.selected=['codex']
    state={'format':2,'integrations':{'codex':{'status':'installed'}}}
    write_json(loc.state_file,state);window.installed(state);window.show();app.processEvents()
    assert window.step_projects.title.text()=='Apps connected' and window.step_projects.state=='done'
    assert window.step_chats.title.text()=='Activate a project' and window.copy_buttons['codex'].isVisible()
    QTest.mouseClick(window.copy_buttons['codex'],Qt.LeftButton);app.processEvents()
    assert 'Activate Project Memory' in QApplication.clipboard().text()
    window.close();app.processEvents()


def _project(loc,name,version=None):
    folder=loc.home/name;folder.mkdir()
    if version:
        import json
        (folder/'project_memory').mkdir()
        (folder/'project_memory/RELEASE-SCOPE.json').write_text(json.dumps({'release_version':version}))
    return folder


def test_choices_show_version_apps_cowork_saving_and_a_plain_button(loc):
    from pmsetup.projects import inspect_project
    from pmsetup.system import write_json
    app=QApplication.instance() or QApplication([])
    old=_project(loc,'older','6.4.0');new=_project(loc,'fresh')
    write_json(loc.state_file,{'format':2,'projects':{str(old):{'hosts':['codex','cowork'],'blocks':{},
        'cowork_grant':{'state':'active','grant_id':'1f91dcd4-cce3-45dd-b5be-f8375868e314','granted_ms':1}}}})
    window=SetupWindow(loc,hosts=[Host('codex','Codex',True),Host('cowork','Claude Cowork',True)],auto_hook_check=False)
    window.project_job.wait(3000);app.processEvents()
    window.projects_discovered(([inspect_project(old),inspect_project(new)],[]))
    rows={window.projects_table.topLevelItem(i).text(0):window.projects_table.topLevelItem(i) for i in range(2)}
    assert rows['older'].text(1)=='6.4.0' and rows['older'].text(2)=='Codex, Cowork' and rows['older'].text(3)=='On'
    assert rows['older'].checkState(0)==Qt.Checked and rows['older'].text(5).startswith('Update to')
    assert rows['fresh'].checkState(0)==Qt.Unchecked and rows['fresh'].text(5)=='Skip'
    assert window.next_button.text()=='Install / update 1 project'
    rows['fresh'].setCheckState(0,Qt.Checked);app.processEvents()
    assert rows['fresh'].text(3)=='On after setup' and rows['fresh'].text(5)=='Install'
    # 6.6.2: Claude Code is not one of this window's apps, so its column stays empty.
    assert rows['fresh'].text(4)=='—' and window.claude_default.isHidden()
    assert window.next_button.text()=='Install / update 2 projects'
    window.cowork_default.setChecked(False);app.processEvents()
    assert rows['fresh'].text(3)=='—'
    window.checkboxes['cowork'].setChecked(False);app.processEvents()
    assert window.cowork_default.isHidden() and window.cowork_default_note.isHidden()
    for widget in (window.missing_project_button,window.refresh_button,window.cowork_button,window.locate_button):
        assert widget.objectName()!='link', 'Choices are real buttons, not links'
    assert not loc.state_file.read_text().count('setup_default')
    window.close();app.processEvents()


def _finished(loc,app,hosts,selected,state,results=True):
    from pmsetup.projects import inspect_project
    from pmsetup.system import write_json
    window=SetupWindow(loc,hosts=[Host(k,k,True) for k in hosts],auto_hook_check=False)
    window.project_job.wait(3000);app.processEvents()
    project=loc.home/'ready'
    project.mkdir(exist_ok=True)
    window.selected_projects=[inspect_project(project)] if results else [];window.selected=list(selected)
    state=dict(state)
    if results:state['project_results']=[{'name':'ready','project':str(project),'state':'installed','changed':True}]
    write_json(loc.state_file,state);window.installed(state);window.show();app.processEvents()
    return window


def test_whats_left_shows_only_the_steps_for_the_chosen_apps(loc):
    app=QApplication.instance() or QApplication([])
    codex=_finished(loc,app,['codex','cowork'],['codex'],{'format':2})
    assert codex.step_hooks.isVisible() and not codex.step_plugin.isVisible() and not codex.step_saving.isVisible()
    assert codex.step_hooks.state=='todo' and codex.hook_button.text()=='Check hooks'
    codex.close();app.processEvents()
    cowork=_finished(loc,app,['codex','cowork'],['cowork'],{'format':2})
    assert not cowork.step_hooks.isVisible() and cowork.step_plugin.isVisible() and cowork.step_saving.isVisible()
    cowork.close();app.processEvents()


def test_plugin_step_ticks_off_once_imported_and_is_remembered(loc):
    from pmsetup.system import read_json
    app=QApplication.instance() or QApplication([])
    zip_path=loc.data/'plugins/project-memory-cowork.zip';zip_path.parent.mkdir(parents=True,exist_ok=True)
    zip_path.write_bytes(b'plugin-v1')
    state={'format':2,'changes_summary':{'integrations_reused':[],'integrations_updated':['cowork']}}
    window=_finished(loc,app,['cowork'],['cowork'],state)
    assert window.step_plugin.state=='todo' and window.plugin_done_button.isVisible()
    before=window.finish_text.text()
    QTest.mouseClick(window.plugin_done_button,Qt.LeftButton);app.processEvents()
    assert window.step_plugin.state=='done' and not window.plugin_done_button.isVisible()
    assert read_json(loc.state_file)['cowork_plugin_imported']
    assert window.finish_text.text()!=before
    QTest.mouseClick(window.chats_done_button,Qt.LeftButton);app.processEvents()
    assert window.step_chats.state=='done' and window.finish_text.text().startswith('All done')
    window.close();app.processEvents()
    again=_finished(loc,app,['cowork'],['cowork'],dict(read_json(loc.state_file),changes_summary={'integrations_reused':['cowork'],'integrations_updated':[]}))
    assert again.step_plugin.state=='done'
    zip_path.write_bytes(b'plugin-v2')
    changed=_finished(loc,app,['cowork'],['cowork'],dict(read_json(loc.state_file),changes_summary={'integrations_reused':[],'integrations_updated':['cowork']}))
    assert changed.step_plugin.state=='todo', 'A changed ZIP needs importing again'
    again.close();changed.close();app.processEvents()


def test_inline_hook_check_never_approves_and_only_the_allow_button_saves(loc):
    import time
    class Service:
        allowed=0
        def __init__(self,*args,**kwargs):pass
        def inspect(self):return {'status':'trusted' if Service.allowed else 'review_required','hooks':[], 'project_reviews':[]}
        def allow(self,review):
            Service.allowed+=1
            return {'status':'trusted','hooks':[], 'project_reviews':[]}
    app=QApplication.instance() or QApplication([])
    window=SetupWindow(loc,hosts=[Host('codex','Codex',True)],hook_service_factory=Service)
    window.project_job.wait(3000);app.processEvents();window.show();window.pages.setCurrentIndex(3)
    window.check_inline_hooks();window.hook_job.wait(3000);app.processEvents()
    assert Service.allowed==0 and window.hook_button.text()=='Allow Project Memory'
    QTest.mouseClick(window.hook_button,Qt.LeftButton)
    window.hook_job.wait(3000);app.processEvents()
    assert Service.allowed==1 and not window.hook_button.isEnabled()
    window.check_inline_hooks();window.hook_job.wait(3000);app.processEvents()
    assert Service.allowed==1 and not window.hook_button.isEnabled(), 'Already trusted hooks need no further approval'
    window.close();app.processEvents()
