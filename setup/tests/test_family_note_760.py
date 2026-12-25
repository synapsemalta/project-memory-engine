# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: a chat is told when a folder above its project holds a memory Setup has not set up.

A family is made of set-up projects only, so before this a chat searched its family, found nothing and was not told
why. Fake disposable projects (test_family_search_730's tree)."""
from test_family_search_730 import ask, family, tree  # noqa: F401 - pytest fixture


def test_a_memory_above_that_is_not_set_up_is_named(loc, tree):
    above = tree['projects'].parent                      # Codex/Packages: not a project in Setup's list
    out = ask(loc, tree['projects'], 'family')
    assert out['not_set_up'] == [] and family.UNSET_NOTE not in out['note']
    (above / 'project_memory').mkdir()
    out = ask(loc, tree['projects'], 'family')
    assert out['not_set_up'] == [{'name': above.name, 'folder': str(above)}]
    assert out['note'].endswith(family.UNSET_NOTE)
    assert [r['name'] for r in out['family']] == ['Codex'], 'the family itself is unchanged'
    alone = ask(loc, tree['greenery'], 'family_search', query='anything')
    assert alone['not_set_up'] == [] and 'no family to read' in alone['note']
