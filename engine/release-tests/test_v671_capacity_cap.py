# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.1: checkpoint_capacity_tokens only sets how often checkpoints are asked for.

Live model tests: a QA setting of 50,000 in a chat holding 58,000-258,000 tokens
also shrank the recovery allowance and optional context sizing to nothing
(RECOVERY_BUDGET_EXCEEDED, CONTEXT_INCOMPLETE). Pure functions, synthetic numbers only.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'))

from memory_v65_capacity import resolve_capacity, resolve_codex_capacity  # noqa: E402
from memory_v65_context_sizing import capacity_observation  # noqa: E402


class CheckpointCapTests(unittest.TestCase):
    def test_the_cap_sets_the_interval_but_not_the_chats_room(self):
        out = resolve_capacity(272000, user_cap=50000, divisor=5, minimum_interval=8000)
        self.assertEqual((out['effective_capacity_tokens'], out['interval_tokens']), (50000, 10000))
        self.assertEqual(out['context_capacity_tokens'], 272000)

    def test_a_real_compaction_limit_still_counts_as_room(self):
        observations = [{'available': True, 'limits': {'model_auto_compact_token_limit': 200000}}]
        out = resolve_codex_capacity(272000, observations, user_cap=50000)
        self.assertEqual(out['effective_capacity_tokens'], 50000)
        self.assertEqual(out['context_capacity_tokens'], 200000)
        plain = resolve_codex_capacity(272000, observations)
        self.assertEqual((plain['effective_capacity_tokens'], plain['context_capacity_tokens']), (200000, 200000))

    def test_sizing_reads_the_real_room_and_old_state_keeps_working(self):
        sample = {'window_tokens': 272000, 'used_tokens': 120000, 'timestamp_ms': 1000}
        state = {'context_generation': 3, 'meter_available': True, 'meter_fresh': True, 'last_sample': sample,
                 'effective_capacity_tokens': 50000, 'context_capacity_tokens': 272000}
        self.assertEqual(capacity_observation(state, 3, 2000)['capacity_tokens'], 272000)
        older = dict(state); older.pop('context_capacity_tokens')
        self.assertEqual(capacity_observation(older, 3, 2000)['capacity_tokens'], 50000)


if __name__ == '__main__':
    unittest.main()
