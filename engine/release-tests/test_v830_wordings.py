# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: one search takes a question in up to three wordings and gives one list.

Saved text often says the same thing in other words than the question. The AI that asks can word its question again, so
memory_search_saved takes `also`: one or two more wordings. The question's own first three results keep their places; what
the other wordings find comes in below them. Without `also` a search is what it was. Disposable fixture stores and a
stand-in search model only.
"""
import copy
import random
import sys
import unittest
from unittest import mock

from test_v620_m1 import SCRIPTS
import test_saved_search as saved_search
import test_v720_checkpoint_search as checkpoints
import test_v800_chat_copy as chats
import test_v803_tidy_up_front_door as front_door

sys.path.insert(0, str(SCRIPTS))
import memory_v830_wordings as wordings  # noqa: E402

VOLATILE = ('request_id', 'snapshot_change_id', 'search_budget')


class Joining(unittest.TestCase):
    def test_the_questions_own_first_three_keep_their_places(self):
        own = ['a', 'b', 'c', 'd', 'e', 'f', 'g']
        out = wordings.order(own, [['x', 'y', 'a', 'z'], ['y', 'w']])
        self.assertEqual(out[:3], ['a', 'b', 'c'])
        self.assertEqual(out[3:5], ['y', 'x'], 'what two wordings find comes before what one finds')
        self.assertEqual(out[5:7], ['d', 'e'])
        self.assertEqual(sorted(out), sorted(set(own) | {'x', 'y', 'z', 'w'}), 'nothing is lost and nothing comes twice')

    def test_without_other_wordings_the_list_is_the_questions_own(self):
        self.assertEqual(wordings.order(['b', 'a'], []), ['b', 'a'])
        self.assertEqual(wordings.order(['b', 'a'], [[], []]), ['b', 'a'])
        self.assertEqual(wordings.order([], [['x'], ['y']]), ['x', 'y'])

    def test_any_lists_keep_everything_once(self):
        rnd = random.Random(830)
        for _ in range(300):
            own, one, two = (rnd.sample(range(40), rnd.randint(0, 30)) for _ in range(3))
            out = wordings.order(own, [one, two])
            self.assertEqual((len(out), set(out)), (len(set(out)), set(own) | set(one) | set(two)))
            self.assertEqual(out[:min(3, len(own))], own[:3])

    def test_what_counts_as_another_wording(self):
        clean = wordings.clean
        self.assertEqual(clean('What colour is it?', None), [])
        self.assertEqual(clean('What colour is it?', 'Which paint?'), ['Which paint?'])
        self.assertEqual(clean('What colour is it?', ['what COLOUR is it', '  ', 'Which paint?', 'which paint', 'Its hue', 'Shade']),
                         ['Which paint?', 'Its hue'], 'blanks, repeats and a fourth wording are left out')
        for wrong in (5, {'a': 1}, ['fine', 7], [None]):
            with self.assertRaises(wordings.Unusable):
                clean('q', wrong)


class Asked(checkpoints.Base):
    def stable(self, result):
        data = {key: value for key, value in result['data'].items() if key not in VOLATILE}
        return copy.deepcopy(data)

    def test_a_checkpoint_worded_differently_is_found_by_the_other_wording(self):
        f = self.store()
        self.add(f, [{'evidence': ['The kiosk shutters were lacquered vermilion in March'], 'objective': 'Finish the kiosk'}] + [{} for _ in range(4)])
        self.drain(f)
        texts = lambda tier: [item['text'] for item in (tier or {}).get('items', [])]                       # noqa: E731
        tier, result = self.history(f, query='Which colour did the booth get?', intent='auto')
        self.assertFalse(any('vermilion' in text for text in texts(tier)), tier)
        self.assertNotIn('wordings', result['data']['retrieval'])
        tier, result = self.history(f, query='Which colour did the booth get?', intent='auto',
                                    also=['kiosk shutters lacquered', 'what paint is on the stall'])
        found = texts(tier) + [item['note'] for item in (result['data'].get('provisional_notes') or {}).get('items', [])]
        self.assertTrue(any('vermilion' in text for text in found), result['data'])
        self.assertEqual(result['data']['retrieval']['wordings'], 3)

    def test_a_note_worded_differently_is_found_too(self):
        g = self.store()
        self.add(g, [{'evidence': ['The kiosk shutters were lacquered vermilion in March']}])
        notes = lambda **kw: (self.search(g, intent='auto', **kw)['data'].get('provisional_notes') or {})        # noqa: E731
        self.assertNotEqual(notes(query='booth paint').get('matching'), 'keywords')
        told = notes(query='booth paint', also=['kiosk shutters'])
        self.assertEqual((told['matching'], 'vermilion' in told['items'][0]['note']), ('keywords', True))

    def test_no_other_wording_changes_nothing(self):
        f = self.store(meaning=True)
        self.add(f, [{'evidence': ['The car park closes at nine', 'Ferry %d leaves the quay' % n], 'objective': 'Plan evening %d' % n} for n in range(6)])
        self.drain(f, provider=checkpoints.stand_in)
        plain = self.stable(self.search(f, query='automobile garage overnight', intent='auto'))
        for nothing in ([], '', ['Automobile garage, overnight!'], None):
            self.assertEqual(self.stable(self.search(f, query='automobile garage overnight', intent='auto', also=nothing)), plain, nothing)

    def test_all_wordings_go_to_the_search_model_in_one_call(self):
        f = self.store(meaning=True)
        self.add(f, [{'evidence': ['The car park closes at nine'], 'objective': 'Plan the evening'}])
        self.drain(f, provider=checkpoints.stand_in)
        asked = []

        def model(texts, identity, timeout):
            asked.append(len(texts)); return checkpoints.stand_in(texts, identity, timeout)
        f.core.provider = model
        tier, result = self.history(f, query='Shop shut when?', intent='auto', also=['automobile garage overnight', 'opening times'])
        self.assertEqual(asked, [3])
        found = [item for item in tier['items'] if 'car park' in item['text']]
        self.assertTrue(found, tier); self.assertIn('meaning', found[0]['matched'])

    def test_something_that_is_no_list_of_texts_is_refused_by_name(self):
        f = self.store()
        for wrong in (5, ['fine', 7]):
            result = f.core.execute('search_memory', self.search_request(f, query='kiosk', also=wrong))
            self.assertEqual((result['ok'], result['error']['code'], result['error']['details']['field']),
                             (False, 'VALIDATION_ERROR', 'also'), result['error'])


class Saved(saved_search.SavedSearchTests):
    """Saved records."""
    for _name in [n for n in dir(saved_search.SavedSearchTests) if n.startswith('test')]:
        locals()[_name] = None

    def test_a_saved_record_worded_differently_is_found_too(self):
        f = self.seeded()
        found = lambda **kw: {item['id'] for item in self.search(f, intent='auto', **kw)['data']['relevant']}    # noqa: E731
        self.assertNotIn('KNOWLEDGE-A', found(query='zebra crossing'))
        self.assertIn('KNOWLEDGE-A', found(query='zebra crossing', also=['optional exact source of this workflow']))


class Said(chats.SearchTierTests):
    """The kept chats: searched by words only, so another wording helps most there."""
    for _name in [n for n in dir(chats.SearchTierTests) if n.startswith('test')]:
        locals()[_name] = None

    def test_what_was_said_in_other_words_is_found(self):
        f = self.with_copy()
        said = lambda **kw: [item['text'] for item in self.search(f, **kw)['data']['chat_history']['items']]     # noqa: E731
        self.assertEqual(said(query='hue of the beacon entrance'), [])
        self.assertIn('teal', said(query='hue of the beacon entrance', also=['lighthouse door teal'])[0])


class FrontDoor(front_door.ThroughTheServer, Saved):
    """The field reaches the engine through the project's own memory server."""
    GRANT = False
    for _name in [n for n in (*dir(front_door.ThroughTheServer), *dir(Saved)) if n.startswith('test')]:
        locals()[_name] = None

    def test_a_search_with_other_wordings_through_the_server(self):
        f = self.seeded()
        f.identity2['host_session_key'] = 'codex:11111111-2222-4333-8444-555555555555'
        request = self.search_request(f, query='zebra crossing', intent='auto', also=['optional exact source of this workflow'])
        self.wire(f)
        result = f.core.execute('search_memory', request)
        self.assertTrue(result['ok'], result)
        self.assertIn('KNOWLEDGE-A', {item['id'] for item in result['data']['relevant']})
        self.assertEqual(result['data']['retrieval']['wordings'], 2)

    def test_the_family_tools_pass_it_on(self):
        server = self.server(); sent = []

        class Register:
            tools = {}

            def __call__(self, **metadata):
                def keep(function):
                    self.tools[metadata['name']] = function
                    return function
                return keep
        register = Register()

        async def call(project_root, request):
            sent.append(request); return {'ok': True}
        with mock.patch.object(server, 'family_call', call):
            server._register_family_tools(register)
            import asyncio
            asyncio.run(register.tools['memory_family_search']('zebra', also=['striped horse']))
            asyncio.run(register.tools['memory_project_search']('Harbour', 'zebra', also=['striped horse']))
            asyncio.run(register.tools['memory_family_search']('zebra'))
        self.assertEqual([request.get('also') for request in sent], [['striped horse'], ['striped horse'], None])


if __name__ == '__main__':
    unittest.main()
