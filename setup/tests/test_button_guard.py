# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from pmsetup.guard import guarded, message
from pmsetup.system import SetupError, Cancelled


def collect():
    shown = []
    return shown, (lambda title, text: shown.append((title, text)))


def test_failures_are_shown_instead_of_silently_swallowed():
    shown, alert = collect()
    def broken(): raise RuntimeError('disk full')
    assert guarded(broken, alert)(False) is None
    assert shown and shown[0][0] == 'Setup needs attention'
    assert 'RuntimeError: disk full' in shown[0][1]


def test_setup_errors_show_their_remedy_and_code_and_cancel_stays_quiet():
    shown, alert = collect()
    def refused(): raise SetupError('HOOK_PATH', 'Path not allowed.', 'Use another folder.')
    guarded(refused, alert)(False)
    assert 'Path not allowed.' in shown[0][1] and 'Use another folder.' in shown[0][1] and 'HOOK_PATH' in shown[0][1]
    def cancel(): raise Cancelled()
    guarded(cancel, alert)(False)
    assert len(shown) == 1


def test_checked_is_passed_only_to_callbacks_that_take_it():
    seen = []
    shown, alert = collect()
    guarded(lambda: seen.append('none'), alert)(True)
    guarded(lambda checked=False, m='x': seen.append((checked, m)), alert)(True)
    class Owner:
        def method(self): seen.append('method')
    guarded(Owner().method, alert)(True)
    assert seen == ['none', (True, 'x'), 'method'] and not shown


def test_message_for_plain_errors_says_selections_are_kept():
    assert 'Your selections are kept.' in message(ValueError('bad'))
