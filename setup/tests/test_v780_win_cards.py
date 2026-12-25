# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: the graphics card list is asked of the real Windows here (the other tests of it use fakes).

On Windows the question Setup asks (PowerShell's Get-CimInstance Win32_VideoController, as an ordinary user, with no
input and no window) must run, end with success and answer with JSON that Setup reads without losing a card. A
computer with no card listed is fine: the list is then empty. On other systems nothing is asked at all.
"""
import json
import os
import subprocess

import pytest

from pmsetup import search_model as sm


@pytest.mark.skipif(os.name != 'nt', reason='asks the real Windows for its graphics cards')
def test_the_real_windows_answers_the_card_question():
    answers = []

    def runner(command, **kwargs):
        done = subprocess.run(command, **kwargs)
        answers.append(done)
        return done
    cards = sm.graphics_cards(runner=runner)
    assert len(answers) == 1, 'PowerShell is asked once'
    done = answers[0]
    assert done.returncode == 0, (done.stderr or '')[:400]
    value = json.loads((done.stdout or '').lstrip('﻿').strip() or 'null')
    rows = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
    named = [row for row in rows if isinstance(row, dict) and isinstance(row.get('Name'), str)]
    assert [card['name'] for card in cards] == [row['Name'][:120] for row in named], 'no card is lost on the way'
    for card in cards:
        assert set(card) == {'name', 'maker', 'driver_version', 'nvidia_driver', 'memory_bytes', 'nvidia'}
        assert card['nvidia'] is ('nvidia' in (card['name'] + ' ' + card['maker']).lower())
        assert card['memory_bytes'] is None or card['memory_bytes'] > 0


@pytest.mark.skipif(os.name == 'nt', reason='Windows is asked for real in the test above')
def test_other_systems_are_not_asked():
    def runner(command, **kwargs):
        raise AssertionError('no program is started on this system')
    assert sm.graphics_cards(runner=runner) == []
