# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the setup log's result is never better than its worst project.

A log once said "Result: Completed" above a project that needed attention.
"""
from pmsetup import setup_log
from pmsetup.setup_log import RunLog, overall


def test_the_worst_project_sets_the_result():
    done, attention = {'state': 'installed'}, {'state': 'needs_attention'}
    assert overall('Completed', [done, attention, done]) == ('Needs attention', '1 of 3 projects')
    assert overall('Completed', [done, {'state': 'paused'}]) == ('Paused', '1 of 2 projects')
    assert overall('Completed', [{'state': 'pending'}, {'state': 'paused'}, attention]) == ('Needs attention',
                                                                                           '1 of 3 projects')
    assert overall('Completed', [done, {'state': 'something new'}]) == ('Needs attention', '1 of 2 projects')
    assert overall('Completed', [done, done]) == ('Completed', None)
    assert overall('Completed', []) == ('Completed', None)
    assert overall('Needs attention', [done]) == ('Needs attention', None), 'a run that stopped says so itself'


def test_the_log_text_says_it(loc, monkeypatch):
    monkeypatch.setattr(setup_log, 'computer', lambda loc, hosts: [])
    log = RunLog(loc)
    log.finish('Completed', projects=[{'name': 'Greenery', 'state': 'installed', 'version': '7.6.0'},
                                      {'name': 'Arcadia', 'state': 'needs_attention'}])
    text = log.text()
    assert 'Result: Needs attention (1 of 2 projects)' in text
    assert '  Greenery: done (7.6.0)' in text and '  Arcadia: needs attention' in text
    stopped = RunLog(loc)
    stopped.finish('Needs attention', 'SETUP_BUSY')
    assert 'Result: Needs attention (SETUP_BUSY)' in stopped.text()
