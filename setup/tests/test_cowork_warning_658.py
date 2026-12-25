# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Cowork's "no hooks" warning is shown once per project, not on every call (6.5.8)."""
from pathlib import Path
import sys

PLUGIN = Path(__file__).resolve().parents[1]/'cowork-server'
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))

from project_memory_cowork_health import CoworkHealth, MAX_ROOTS, SESSION, WARNING_REPEAT_SECONDS
from memory_v65_mcp_health import attach_report

SCOPE = 'Cowork activity for this project; exact chat identity is unavailable'


def unavailable():
    return {'state': 'unavailable', 'reason': 'hooks_not_observed_unconfirmed', 'observation_scope': SCOPE}


def warnings(report):
    return attach_report({'ok': True, 'data': {}, 'warnings': []}, report, 'request_status', {})['warnings']


def test_the_warning_is_shown_once_then_again_after_half_an_hour():
    health = CoworkHealth(); key = ('/project', SESSION)
    first = health.once(key, unavailable(), now=100.0)
    assert len(warnings(first)) == 1 and 'no hooks' in warnings(first)[0]
    for later in (101.0, 100.0 + WARNING_REPEAT_SECONDS - 1):
        again = health.once(key, unavailable(), now=later)
        assert again['warning_already_shown'] is True and warnings(again) == []
    assert len(warnings(health.once(key, unavailable(), now=100.0 + WARNING_REPEAT_SECONDS))) == 1


def test_each_project_gets_its_own_warning_and_recovery_resets_it():
    health = CoworkHealth(); one, two = ('/one', SESSION), ('/two', SESSION)
    health.once(one, unavailable(), now=10.0)
    assert len(warnings(health.once(two, unavailable(), now=11.0))) == 1
    health.once(one, {'state': 'unverified'}, now=12.0)
    assert len(warnings(health.once(one, unavailable(), now=13.0))) == 1, 'A new outage is reported again'


def test_tracking_is_bounded():
    health = CoworkHealth()
    for index in range(MAX_ROOTS + 5):
        health.once(('/p%d' % index, SESSION), unavailable(), now=1.0)
    assert len(health.warned) == MAX_ROOTS
