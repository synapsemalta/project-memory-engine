# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: the copy-ready search request in the shipped instructions, and notes the history tier also matched.

- A chat's first searches were refused twice: once for a missing request_id, then for task_run_id and
  context_generation, which a search does not take. The AGENTS block, the skill, AGENTS-DETAILS and the API manual now
  carry one complete search request and say a search takes neither. These tests read that request from the shipped
  documents, fill its placeholders from a disposable store and run it.
- History leaves out the texts a reply already gives as matching unsorted notes, so such a text read as missing from
  the checkpoint history. The note is now marked "also_in_history": true and history's about says why.
Disposable stores only; no real store and no network.
"""
import json
import re
import sys
import unittest
import uuid

from test_v620_m1 import M1Fixture, ROOT, SCRIPTS
import test_saved_search as saved_cases
import test_v720_checkpoint_search as history_cases

sys.path.insert(0, str(SCRIPTS))
import memory_v62_search as search_module  # noqa: E402

SKILL_FOLDERS = ('codex-skills-folder/project-memory',
                 'codex-plugin-folder/project-memory/skills/project-memory',
                 'claude-plugin-folder/project-memory/skills/project-memory')
EXAMPLE = re.compile(r'`(\{"api_version": 2, "request_id".*?\})`', re.S)
NO_TASK_LINE = 'A search takes no task_run_id or context_generation'
QUERY = 'Optional exact source used by this workflow'


def flat(text):
    return ' '.join(text.split())


def snippet():
    """The AGENTS block of this tree (the Windows tree ships it as AGENTS-SNIPPET-windows.md)."""
    return next(path for path in (ROOT / 'AGENTS-SNIPPET-mac-linux.md', ROOT / 'AGENTS-SNIPPET-windows.md')
                if path.is_file())


def documents():
    """Every shipped document that carries the search request, by its path in the tree."""
    snippet_path = snippet()
    manual = re.search(r'references/(API-\d+\.\d+\.\d+\.md)', snippet_path.read_text(encoding='utf-8')).group(1)
    paths = [snippet_path]
    for folder in SKILL_FOLDERS:
        paths += [ROOT / folder / 'SKILL.md', ROOT / folder / 'references' / 'AGENTS-DETAILS.md',
                  ROOT / folder / 'references' / manual]
    return paths


def example(path):
    """The search request a document gives, parsed (its line breaks are spaces)."""
    found = EXAMPLE.findall(path.read_text(encoding='utf-8'))
    if len(found) != 1:
        raise AssertionError(f'{path.name}: expected one copy-ready search request, found {len(found)}')
    return json.loads(flat(found[0]))


class SearchExampleTests(M1Fixture):
    locals().update({name: fn for name, fn in vars(saved_cases.SavedSearchTests).items()
                     if callable(fn) and not name.startswith('test_')})

    def test_every_document_gives_the_same_complete_request(self):
        first = None
        for path in documents():
            with self.subTest(document=str(path.relative_to(ROOT))):
                request = example(path)
                self.assertIn(NO_TASK_LINE, flat(path.read_text(encoding='utf-8')))
                self.assertEqual(request['api_version'], 2)
                for key in ('request_id', 'project_id', 'store_epoch', 'host_session_key', 'agent_id', 'worktree_id',
                            'expected_worktree_sha256', 'query'):
                    self.assertIn(key, request)
                self.assertFalse({'task_run_id', 'context_generation', 'operation_id'} & set(request))
                first = request if first is None else first
                self.assertEqual(request, first, 'the same request in every document')

    def filled(self, f, request):
        """The documented request with its placeholders filled from this store (an unknown one fails)."""
        discovered = f.core.execute('discover', {'api_version': 2, 'request_id': str(uuid.uuid4())})
        tree = next(t for t in discovered['data']['registered_worktrees'] if t['worktree_id'] == request['worktree_id'])
        values = {'<new uuid>': str(uuid.uuid4()), '<project_id>': f.identity2['project_id'],
                  '<store_epoch>': f.identity2['store_epoch'], '<host_session_key>': f.identity2['host_session_key'],
                  "<observation_sha256 of WT-main in discover's registered_worktrees>": tree['observation_sha256'],
                  '<your question>': QUERY}
        out = {}
        for key, value in request.items():
            if isinstance(value, str) and value.startswith('<'):
                self.assertIn(value, values, 'a placeholder the documents name but this test cannot fill')
                value = values[value]
            out[key] = value
        return out

    def test_the_documented_request_runs_as_written(self):
        f = self.seeded()
        request = self.filled(f, example(snippet()))
        result = f.core.execute('search_memory', request)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['status'], 'saved_knowledge_search')
        self.assertIn('KNOWLEDGE-A', {item['id'] for item in result['data']['relevant']})
        self.assertFalse(result['data']['mutation_ready'])
        again = f.core.execute('search_memory', {**request, 'request_id': str(uuid.uuid4()), 'intent': 'conceptual'})
        self.assertTrue(again['ok'], again)

    def test_a_search_takes_no_task_run_id_or_context_generation(self):
        f = self.seeded()
        request = self.filled(f, example(snippet()))
        refused = f.core.execute('search_memory', {**request, 'task_run_id': f.identity['task_run_id'],
                                                   'context_generation': 0})
        self.assertFalse(refused['ok'], refused)
        self.assertEqual(refused['error']['code'], 'VALIDATION_ERROR')
        self.assertEqual(sorted(refused['error']['details'].get('fields') or []), ['context_generation', 'task_run_id'])


class PureMarkTests(unittest.TestCase):
    def tiers(self):
        history = {'authority': 'history', 'about': 'History only.', 'items': [
            {'text': 'Alpha  ONE', 'checkpoint_id': 'CP-1'}, {'text': 'beta two', 'checkpoint_id': 'CP-2'}]}
        notes = {'matching': 'keywords', 'items': [{'note': 'alpha one'}, {'note': 'gamma three'}]}
        return history, notes

    def test_a_matching_note_history_also_found_is_marked(self):
        history, notes = self.tiers()
        marked = search_module.also_in_history(notes, history)
        self.assertEqual([item.get('also_in_history') for item in marked['items']], [True, None])
        self.assertNotIn('also_in_history', notes['items'][0], 'the tier given is unchanged')
        recent = {'matching': 'recent_unmatched', 'items': [{'note': 'alpha one'}]}
        self.assertIs(search_module.also_in_history(recent, history), recent, 'a recent note is never left out of history')
        self.assertIsNone(search_module.also_in_history(None, history))
        self.assertIs(search_module.also_in_history(notes, None), notes)

    def test_history_says_why_a_shown_text_is_not_repeated(self):
        history, notes = self.tiers()
        marked = search_module.also_in_history(notes, history)
        left = search_module.leave_out_shown(history, marked, 6)
        self.assertEqual([item['text'] for item in left['items']], ['beta two'])
        self.assertEqual(left['about'], 'History only.' + search_module.HISTORY_SHOWN_ABOUT)
        self.assertIn('"also_in_history": true', left['about'])
        self.assertNotIn('—', left['about'])
        self.assertEqual(history['about'], 'History only.')
        self.assertEqual(search_module.leave_out_shown(left, marked, 6)['about'], left['about'], 'said once')
        unrelated = search_module.leave_out_shown(history, {'matching': 'keywords', 'items': [{'note': 'gamma three'}]}, 6)
        self.assertEqual(unrelated['about'], 'History only.', 'nothing left out, nothing said')


class AlsoInHistoryTests(history_cases.Base):
    QUERY = 'walnut ledger reconciliation'

    def walnut(self, *, indexed=True):
        f = self.store()
        self.add(f, [{'last_completed': 'Walnut ledger reconciliation finished for the spring audit'},
                     {'evidence': ['Walnut ledger totals match the signed copy']}])
        if indexed:
            self.drain(f)
        tier, result = self.history(f, query=self.QUERY, intent='auto', budget={'max_bytes': 65536})
        return tier, result['data'].get('provisional_notes'), result

    def test_a_shown_note_history_also_matched_is_marked_and_history_says_why(self):
        tier, notes, result = self.walnut()
        self.assertEqual(notes['matching'], 'keywords')
        walnut = [item for item in notes['items'] if 'Walnut' in item['note']]
        self.assertTrue(walnut)
        self.assertTrue(all(item.get('also_in_history') is True for item in walnut), walnut)
        self.assertFalse([item for item in tier['items'] if 'Walnut' in item['text']], 'not shown twice')
        self.assertTrue(tier['about'].endswith(search_module.HISTORY_SHOWN_ABOUT), tier['about'])
        canonical = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        self.assertLessEqual(len(canonical.encode()), 65536)

    def test_a_note_history_has_not_reached_is_not_marked(self):
        tier, notes, _ = self.walnut(indexed=False)
        self.assertTrue(notes['items'])
        self.assertFalse([item for item in notes['items'] if 'also_in_history' in item], notes)
        self.assertNotIn(search_module.HISTORY_SHOWN_ABOUT, (tier or {}).get('about') or '')


if __name__ == '__main__':
    unittest.main()
