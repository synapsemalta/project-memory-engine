# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Policy arithmetic tests use synthetic fixtures, never native certificates."""
import copy
import itertools
import json
from pathlib import Path
import unittest
from unittest import mock

import check_v610_gates as gates


class GatePolicyRegressionTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads((Path(__file__).with_name('v610-gates.json')).read_text())
        self.contract = {'scenarios': {'synthetic-control': {'tests': ['synthetic.test'], 'variants': []}}}
        self.acceptance = {
            'successful': True, 'skipped': [], 'failures': [], 'errors': [], 'tests_run': 1, 'passed': 1,
            'passed_tests': ['synthetic.test'], 'discovered_tests': ['synthetic.test'], 'core_sha256': 'a' * 64,
            'audits': [{'passed': True}], 'matrix': {name: {'status': 'passed'} for name in gates.CASES},
            'required_scenarios': ['synthetic-control'], 'scenario_contract_sha256': 'b' * 64,
            'scenario_coverage': {'synthetic-control': {'status': 'passed', 'tests': ['synthetic.test'], 'required_variants': [], 'passed_variants': []}},
            'native': {name: {'passed': True, 'core_sha256': 'a' * 64, 'report_sha256': 'c' * 64,
                             'environment': {'fixture': 'SYNTHETIC ONLY'}, 'executed_tests': ['synthetic.test']}
                       for name in ('windows', 'linux', 'macos_gui', 'loaded_sqlite_certified')},
        }
        self.benchmark = {'report_version': 2, 'metric_schema': 'completed-workflow-v2', 'successful': True,
                          'core_sha256': 'a' * 64, 'workflow_definition_sha256': 'd' * 64,
                          'corpora': self.policy['corpora'], 'summary': [],
                          'actual_host_tokens': {version: {'input_tokens': 100, 'cached_input_tokens': 20, 'output_tokens': 50, 'usage_report_sha256': 'e' * 64}
                                                 for version in ('baseline', 'candidate')}}
        axes = (sorted(self.policy['corpora']), self.policy['required_clients'], self.policy['required_conditions'],
                self.policy['required_profiles'], ('disabled', 'enabled'), ('basic', 'scoped'))
        for values in itertools.product(*axes):
            row = dict(zip(gates.DIMENSIONS, values))
            clients = row['clients'] * self.policy['required_repetitions']
            outcome = {'expected': clients, 'complete': clients, 'failed': 0,
                       'required_content': {'kind': 'full_operative_content', 'expected': clients * 2, 'matched': clients * 2},
                       'source_effects': {'expected': clients * 10, 'observed': clients * 10, 'exact_matches': clients * 10},
                       'stale_commits': 0, 'duplicate_source_effects': 0, 'cross_owner_checkpoint_links': 0,
                       'semantic_recovery': {'expected': clients, 'exact_matches': clients}}
            row.update(wall_samples={'baseline': [100.] * 30, 'candidate': [80.] * 30}, median_wall_ratio=.8, p95_wall_ratio=.8,
                       returned_token_samples={'baseline': [100] * 30, 'candidate': [80] * 30, 'tokenizer_id': 'synthetic'}, median_returned_token_ratio=.8,
                       outcomes={version: copy.deepcopy(outcome) for version in ('baseline', 'candidate')})
            self.benchmark['summary'].append(row)

    def evaluate(self):
        # The real checker loads its contract from the package. This unit control
        # substitutes a synthetic contract so each numeric violation is isolated.
        with mock.patch.object(gates, 'scenario_contract', return_value=(self.contract, 'b' * 64)):
            return gates.evaluate(self.acceptance, self.benchmark, self.policy)

    def assert_rejected(self, expected, section='failed'):
        result = self.evaluate()
        self.assertFalse(result['certified'], result)
        self.assertIn(expected, result[section], result)

    def test_r2_gate_complete_synthetic_control_exercises_all_prerequisites(self):
        self.assertTrue(self.evaluate()['certified'])

    def test_r2_gate_rejects_token_ceiling_independently(self):
        row = self.benchmark['summary'][0]
        row['returned_token_samples']['candidate'] = [10000] * 30
        row['median_returned_token_ratio'] = 100
        self.assert_rejected('returned_token_target')

    def test_r2_gate_rejects_p95_ceiling_with_passing_median(self):
        row = self.benchmark['summary'][0]
        row['wall_samples']['candidate'][-3:] = [10000.] * 3
        row['p95_wall_ratio'] = 100
        self.assert_rejected('p95_completed_task_time_target')

    def test_r2_gate_rejects_unmet_median_from_raw_samples(self):
        row = self.benchmark['summary'][0]
        row['wall_samples']['candidate'] = [110.] * 30
        row.update(median_wall_ratio=1.1, p95_wall_ratio=1.1)
        self.assert_rejected('proposed_completed_task_time_target')

    def test_r2_gate_rejects_inconsistent_declared_ratios(self):
        self.benchmark['summary'][0]['median_wall_ratio'] = .01
        self.assert_rejected('inconsistent_median_wall_ratio')
        self.benchmark['summary'][0]['median_returned_token_ratio'] = .01
        self.assert_rejected('inconsistent_returned_token_ratio')

    def test_r2_gate_rejects_full_content_loss_even_when_ids_retained(self):
        self.benchmark['summary'][0]['outcomes']['candidate']['required_content']['matched'] = 0
        self.assert_rejected('required_full_content_retention')

    def test_r2_gate_rejects_stale_duplicate_and_cross_owner_effects(self):
        for field in ('stale_commits', 'duplicate_source_effects', 'cross_owner_checkpoint_links'):
            with self.subTest(metric=field):
                outcome = self.benchmark['summary'][0]['outcomes']['candidate']
                outcome[field] = 1
                self.assert_rejected(field)
                outcome[field] = 0

    def test_r2_gate_rejects_partial_missing_and_duplicate_matrix_cases(self):
        self.benchmark['summary'].pop()
        self.assert_rejected('performance_matrix', 'pending')
        self.benchmark['summary'].append(copy.deepcopy(self.benchmark['summary'][0]))
        self.assert_rejected('duplicate_performance_case')

    def test_r2_gate_rejects_incomplete_and_wrong_source_recovery_outcomes(self):
        outcome = self.benchmark['summary'][0]['outcomes']['baseline']
        outcome['complete'] -= 1
        outcome['failed'] += 1
        self.assert_rejected('benchmark_completed_outcomes')
        outcome['source_effects']['exact_matches'] -= 1
        self.assert_rejected('exact_source_outcomes')
        outcome['semantic_recovery']['exact_matches'] -= 1
        self.assert_rejected('semantic_recovery_outcomes')

    def test_r2_gate_rejects_missing_named_scenarios_and_variant_evidence(self):
        self.acceptance['required_scenarios'] = []
        self.assert_rejected('named_scenario_coverage', 'pending')
        self.acceptance['required_scenarios'] = ['synthetic-control']
        variants = ['synthetic.test::{"profile":"offline-copy"}']
        self.contract['scenarios']['synthetic-control']['variants'] = variants
        self.acceptance['scenario_coverage']['synthetic-control']['required_variants'] = variants
        self.assert_rejected('scenario_variants:synthetic-control')
        self.acceptance['scenario_coverage']['synthetic-control']['passed_variants'] = variants
        self.assert_rejected('scenario_unobserved_variants:synthetic-control')
        self.contract['requirements'] = {'T01': {'coverage': 'bounded'}}
        self.assert_rejected('unsubstantiated_requirement_claim:T01')

    def test_r2_gate_rejects_nonfinite_bool_and_missing_samples(self):
        for value in (float('nan'), float('inf'), True, None, 10 ** 400):
            with self.subTest(value=repr(value)):
                self.benchmark['summary'][0]['wall_samples']['candidate'][0] = value
                self.assert_rejected('wall_sample_schema')
        self.benchmark['summary'][0]['wall_samples']['candidate'] = [80.] * 29
        self.assert_rejected('wall_sample_schema')
        self.benchmark['summary'][0]['wall_samples']['baseline'] = [100.] * 29
        self.assert_rejected('performance_repetitions', 'pending')

    def test_r2_gate_requires_real_usage_shape_and_native_source_binding(self):
        self.benchmark['actual_host_tokens']['candidate']['cached_input_tokens'] = 1000
        self.assert_rejected('actual_host_token_schema')
        self.acceptance['native']['windows'] = True
        self.assert_rejected('native_windows', 'pending')


if __name__ == '__main__':
    unittest.main(verbosity=2)
