# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2 (M2, M3): Cowork speaks plainly and saves as it goes.

A first 6.7.1 Cowork chat recited project and epoch IDs, schema versions, the
capability tier and the guard rules to a non-technical person, and offered to save "if you ask"
although the project had Cowork saving on. The connector's instructions and the plugin skill now
say: one plain sentence naming the project's memory, no technical details unless asked, the rules
are for the model, and with the standing grant saving is part of the work.
"""
from pathlib import Path
from types import SimpleNamespace

import test_cowork_dispatch_650  # noqa: F401 (puts the connector on sys.path)
import project_memory_cowork_server as server
from pmsetup import cowork_plugin


class Registry:
    def roots(self):
        return ['/Users/someone/Greenery Operations']


def test_the_instructions_ask_for_one_plain_sentence_and_no_recited_rules():
    text = server.instructions(Registry())
    assert 'one plain sentence' in text and 'no IDs, versions or technical details unless asked' in text
    assert 'save as you go, without being asked' in text
    assert text.endswith(server.GUARDS) and server.GUARDS.endswith('do not recite them.')


def test_the_skill_puts_the_person_first_and_saves_without_being_asked(tmp_path):
    loc = SimpleNamespace(release=tmp_path, home=tmp_path, interpreter=Path('/usr/bin/python3'))
    text = cowork_plugin.instructions(loc)
    assert 'Talking to the person (6.7.2)' in text
    assert 'Do not show project, epoch, worktree or request IDs' in text
    assert 'the connector replaces it, which is expected' in text
    assert 'without offering to save "if you ask"' in text
    assert 'Without that grant, Cowork stays read-only.' in text
    assert 'For authorized saving' not in text


def test_the_skill_explains_search_reasons_in_plain_words(tmp_path):
    # 6.7.2 (M1): the engine says why search by meaning was unavailable and when nothing is saved.
    loc = SimpleNamespace(release=tmp_path, home=tmp_path, interpreter=Path('/usr/bin/python3'))
    text = cowork_plugin.instructions(loc)
    for reason in ('no_saved_records', 'search_model_slow', 'search_model_unreachable', 'search_model_mismatch'):
        assert reason in text
    assert 'nothing has been saved in this project yet' in text
