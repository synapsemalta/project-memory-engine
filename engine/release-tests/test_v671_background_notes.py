# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.1 (W33): background notes preparation on a slow computer. Disposable stores only.

A Windows 6.7.0 PC with no usable graphics card (the search model on its processor, about
2.5 s per note) left 2,166 of 2,518 notes unprepared: 88 background steps, none progressed.
Each 20-second step sent 8 notes at once; they needed about 20 s, the request ran out of
time, the step called that "model unavailable" and the next one sent the same 8 again. And
the 3-second housekeeping before it ran out of time on the slow PC ("busy"), which skipped
the notes step altogether.

From 6.7.1 a request that runs out of time while the model works is "too slow"; the plan
keeps the time one note takes and later requests are sized to fit; a note too long for a
step on its own is set aside (Finish now in Setup prepares it); and the notes step runs
after a busy housekeeping run too. A fast computer sends the same batches as before.
"""
import json
import os
import sys
import time
import types
from pathlib import Path
from unittest import mock

import test_v667_vector_fill as fill_cases
from test_v667_vector_fill import MODEL_A, meaning

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'))
import memory_v65_search_plan as plan_module  # noqa: E402


class SlowModel:
    """A model that needs `per_note` seconds a note (`slow` for a note whose text has `slow_word`),
    on a simulated clock: a request that would take longer than its timeout uses the whole
    timeout and gets no answer, as embed_texts reports a timeout."""

    def __init__(self, per_note=2.6, slow_word=None, slow=60.0):
        self.per_note, self.slow_word, self.slow = per_note, slow_word, slow
        self.now = time.monotonic()
        self.calls = []

    def monotonic(self):
        return self.now

    def __call__(self, texts, identity, timeout):
        need = sum(self.slow if self.slow_word and self.slow_word in t else self.per_note for t in texts)
        self.calls.append((len(texts), round(timeout, 2), any(self.slow_word and self.slow_word in t for t in texts)))
        if need > timeout:
            self.now += timeout
            return None
        self.now += need
        return meaning(texts, identity, timeout)


class BackgroundNotesTests(fill_cases.VectorFillTests):
    for _name in [n for n in vars(fill_cases.VectorFillTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def slow_step(self, f, model, **kw):
        """One background step (memory_v65_search_plan.step, 20 s) on the simulated clock."""
        clock = types.SimpleNamespace(monotonic=model.monotonic, time=time.time, sleep=lambda s: None)
        with mock.patch.object(f.fill_module, 'time', clock):
            return plan_module.step(self.setup_core(f, model), f.memory, f.fill_module, version='6.7.1', **kw)

    def test_a_slow_model_no_longer_stalls_the_background(self):
        f = self.imported()
        plan_module.leave(f.memory, action='prepare', model=MODEL_A)
        model = SlowModel(per_note=2.6)             # 8 notes need 20.8 s, more than a 20 s step
        states, published = [], 0
        for _ in range(12):
            out = self.slow_step(f, model)
            states.append(out['state'])
            published += out.get('published', 0)
            if out['state'] == 'done':
                break
        self.assertEqual(states[0], 'too_slow', states)            # it learns; not "model unavailable"
        self.assertNotIn('model_unavailable', states)
        self.assertEqual(states[-1], 'done', states)
        self.assertEqual(published, f.expected)
        self.assertIsNone(plan_module.read(f.memory))
        self.assertEqual(f.fill_module.coverage(self.setup_core(f))['missing'], 0)
        sized = [n for n, _, _ in model.calls[1:]]
        self.assertTrue(all(n * 2.6 <= 20 for n in sized), model.calls)

    def test_the_plan_remembers_the_time_a_note_takes(self):
        f = self.imported()
        plan_module.leave(f.memory, action='prepare', model=MODEL_A)
        model = SlowModel(per_note=2.6)
        self.slow_step(f, model)
        plan = plan_module.read(f.memory)
        self.assertEqual(plan['last_state'], 'too_slow')
        self.assertGreater(plan['seconds_per_note'], 1.5)
        second = self.slow_step(f, model)
        self.assertGreater(second['published'], 0, second)
        self.assertNotIn('brass', json.dumps(plan_module.read(f.memory)))   # counts and times only

    def test_one_long_note_cannot_hold_up_the_others(self):
        f = self.imported()
        plan_module.leave(f.memory, action='prepare', model=MODEL_A)
        model = SlowModel(per_note=0.5, slow_word='Step 5 ', slow=60.0)
        states = []
        for _ in range(20):
            states.append(self.slow_step(f, model)['state'])
            if states[-1] == 'needs_setup':
                break
        self.assertEqual(states[-1], 'needs_setup', states)
        self.assertNotIn('model_unavailable', states)
        plan = plan_module.read(f.memory)
        self.assertEqual((plan['too_long_count'], plan['last_state']), (1, 'needs_setup'), plan)
        coverage = f.fill_module.coverage(self.setup_core(f))
        self.assertEqual(coverage['missing'], 1)                   # every other note is ready
        calls = len(model.calls)
        self.assertEqual(self.slow_step(f, model)['state'], 'needs_setup')
        self.assertEqual(len(model.calls), calls, 'it rests: nothing is sent to the model')
        later = self.slow_step(f, model, now=time.time() + plan_module.NEEDS_SETUP_RECHECK_SECONDS + 5)
        self.assertEqual(later['state'], 'needs_setup', later)
        self.assertFalse(any(has_slow for _, _, has_slow in model.calls[calls:]), 'the long note is not sent again')
        # Setup's own fill (Finish now: no plan, long timeouts) still prepares it.
        model.slow = 30.0
        clock = types.SimpleNamespace(monotonic=model.monotonic, time=time.time, sleep=lambda s: None)
        with mock.patch.object(f.fill_module, 'time', clock):
            result = f.fill_module.fill(self.setup_core(f, model), seconds=600)
        self.assertEqual((result['state'], result['published']), ('complete', 1), result)

    def test_a_model_that_is_not_running_is_still_reported_as_such(self):
        f = self.imported()
        plan_module.leave(f.memory, action='prepare', model=MODEL_A)

        def refused(texts, identity, timeout):
            return None                     # connection refused: no time passes
        out = plan_module.step(self.setup_core(f, refused), f.memory, f.fill_module, version='6.7.1')
        self.assertEqual(out['state'], 'model_unavailable', out)
        self.assertEqual(plan_module.read(f.memory)['last_state'], 'model_unavailable')

    def test_a_fast_model_sends_the_same_batches_as_before(self):
        f = self.imported()
        model = SlowModel(per_note=0.01)
        clock = types.SimpleNamespace(monotonic=model.monotonic, time=time.time, sleep=lambda s: None)
        with mock.patch.object(f.fill_module, 'time', clock):
            result = f.fill_module.fill(self.setup_core(f, model), seconds=20, batch=8)
        self.assertEqual((result['state'], result['published']), ('complete', f.expected), result)
        self.assertEqual([n for n, _, _ in model.calls], [8, 8, 8, 6])


class BusyChoresTests(fill_cases.VectorFillTests):
    for _name in [n for n in vars(fill_cases.VectorFillTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def test_the_notes_step_runs_after_busy_housekeeping(self):
        import memory_v65_background as background
        f = self.imported()
        plan_module.leave(f.memory, action='prepare', model=MODEL_A)
        with mock.patch.dict(os.environ), mock.patch.object(background, '_chores', return_value=('busy', None)):
            os.environ.pop('PROJECT_MEMORY_BACKGROUND', None)
            result = background.drain(f.memory, seconds=4.0, reason='test', provider=meaning)
        status = json.loads((f.memory / 'runtime/background/status.json').read_text())
        self.assertEqual(result, 'busy', status)
        self.assertEqual(status['search_vectors']['state'], 'done', status)
        self.assertIsNone(plan_module.read(f.memory))

    def test_windows_gives_the_housekeeping_more_time(self):
        import memory_v65_background as background
        self.assertEqual(background.DRAIN_SECONDS, 6.0 if os.name == 'nt' else 3.0)


if __name__ == '__main__':
    import unittest; unittest.main()
