# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""W30 (6.7.1): a first install on a fresh Mac stopped at STATE_VERSION, because choosing the
search model wrote installation.json with no format before the install read it."""
import json

import pytest


def test_choosing_a_model_on_a_fresh_computer_writes_setups_own_format(loc):
    from pmsetup.engine import Engine
    from pmsetup.search_model import remember_choice
    remember_choice(loc, 'qwen3-embedding:0.6b')
    assert json.loads(loc.state_file.read_text())['format'] == 2
    Engine(loc).reload_state()          # no STATE_VERSION


def test_a_file_left_by_6_7_0_with_only_the_model_is_accepted(loc):
    from pmsetup.engine import Engine
    loc.state_file.parent.mkdir(parents=True, exist_ok=True)
    loc.state_file.write_text(json.dumps({'search_model': {'model': 'qwen3-embedding:0.6b'}}))
    engine = Engine(loc); engine.reload_state()
    assert engine.state['format'] == 2 and engine.state['search_model']['model'] == 'qwen3-embedding:0.6b'


def test_a_really_foreign_file_still_stops(loc):
    from pmsetup.engine import Engine
    from pmsetup.system import SetupError
    loc.state_file.parent.mkdir(parents=True, exist_ok=True)
    loc.state_file.write_text(json.dumps({'search_model': {}, 'integrations': {'codex': {}}}))
    with pytest.raises(SetupError) as caught:
        Engine(loc).reload_state()
    assert caught.value.code == 'STATE_VERSION'
