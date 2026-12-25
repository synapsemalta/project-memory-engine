#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Evaluate measured values, complete outcome ledgers and named scenario evidence.

A review package may carry pending evidence. Certification cannot waive it.
"""
from pathlib import Path
import argparse
import hashlib
import itertools
import json
import math
import statistics

ROOT = Path(__file__).resolve().parents[1]
CASES = [f'X{i:02}' for i in range(1, 7)] + [f'T{i:02}' for i in range(1, 57)]
DIMENSIONS = ('corpus', 'clients', 'condition', 'profile', 'provider_mode', 'history_mode')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def number(value, minimum=0):
    return type(value) in (int, float) and minimum <= value <= 1.7976931348623157e308


def count(value):
    return type(value) is int and value >= 0


def is_hash(value):
    return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)


def quantile(values, q):
    return sorted(values)[int((len(values) - 1) * q)]


def scenario_contract():
    path = ROOT / 'release-tests/r2-scenarios.json'
    return (json.loads(path.read_text()), sha(path)) if path.exists() else ({'scenarios': {}}, None)


def mapping(value):
    return value if isinstance(value, dict) else {}


def evaluate(acceptance, benchmark, policy):
    acceptance, benchmark = mapping(acceptance), mapping(benchmark)
    failed, pending = set(), set()
    matrix = mapping(acceptance.get('matrix'))
    for case in CASES:
        status = mapping(matrix.get(case)).get('status')
        if status in ('pending', 'bounded_pass'):
            pending.add(case)
        elif status != 'passed':
            failed.add(case)
    passed = acceptance.get('passed_tests', [])
    discovered = acceptance.get('discovered_tests', [])
    inventory_valid = all(isinstance(value,list) and all(isinstance(x,str) for x in value) for value in (passed,discovered))
    if not inventory_valid:passed,discovered=[],[]
    functional = (acceptance.get('successful') is True and not acceptance.get('skipped')
                  and not acceptance.get('failures') and not acceptance.get('errors')
                  and bool(discovered) and len(discovered) == len(set(discovered))
                  and len(passed) == len(set(passed)) and set(passed) == set(discovered)
                  and acceptance.get('tests_run') == len(discovered)
                  and acceptance.get('passed') == len(passed))
    if not functional:
        failed.add('executed_acceptance')
    contract, contract_hash = scenario_contract()
    # A report cannot promote a source-declared coverage gap by relabelling it.
    for case, boundary in mapping(contract.get('requirements')).items():
        if mapping(boundary).get('coverage') != 'complete_portable_contract':
            pending.add(case)
            if mapping(matrix.get(case)).get('status') == 'passed':
                failed.add('unsubstantiated_requirement_claim:' + case)
    if not set(contract.get('retained_r1_tests',[])).issubset(set(passed)):
        functional=False;failed.add('retained_r1_tests')
    if not set(contract.get('retained_r2_tests',[])).issubset(set(passed)):
        functional=False;failed.add('retained_r2_tests')
    if not set(contract.get('retained_r3_tests',[])).issubset(set(passed)):
        functional=False;failed.add('retained_r3_tests')
    if not set(contract.get('retained_r4_tests',[])).issubset(set(passed)):
        functional=False;failed.add('retained_r4_tests')
    if not set(contract.get('retained_r5_tests',[])).issubset(set(passed)):
        functional=False;failed.add('retained_r5_tests')
    if not set(contract.get('retained_r6_tests',[])).issubset(set(passed)):
        functional=False;failed.add('retained_r6_tests')
    expected_scenarios = mapping(contract.get('scenarios'))
    coverage = mapping(acceptance.get('scenario_coverage'))
    required = acceptance.get('required_scenarios', [])
    raw_variants=set()
    for event in acceptance.get('subtests',[]):
        event=mapping(event)
        if not isinstance(event.get('test'),str) or not isinstance(event.get('parameters'),dict):
            failed.add('subtest_evidence_schema');continue
        key=event['test']+'::'+json.dumps(event['parameters'],sort_keys=True,separators=(',',':'))
        if event.get('key')!=key:failed.add('subtest_evidence_binding')
        elif event.get('passed') is True and event['test'] in passed:raw_variants.add(key)
    if not isinstance(required, list) or not all(isinstance(name, str) for name in required):
        required = []
    if acceptance.get('scenario_contract_sha256') != contract_hash or not contract_hash:
        failed.add('scenario_contract_binding')
    if not required or set(required) != set(expected_scenarios) or len(required) != len(set(required)) or set(required) != set(coverage):
        pending.add('named_scenario_coverage')
    for name in required:
        evidence = mapping(coverage.get(name))
        expected_scenario = mapping(expected_scenarios.get(name))
        if sorted(evidence.get('tests', [])) != sorted(expected_scenario.get('tests', [])):
            failed.add('scenario_test_binding:' + name)
        if evidence.get('required_variants', []) != expected_scenario.get('variants', []):
            failed.add('scenario_variant_binding:' + name)
        if evidence.get('status') != 'passed':
            (failed if evidence.get('status') == 'failed' else pending).add('scenario:' + name)
        elif not evidence.get('tests') or not set(evidence['tests']).issubset(set(passed)):
            failed.add('scenario_evidence:' + name)
        elif evidence.get('required_variants', []) != evidence.get('passed_variants', []):
            failed.add('scenario_variants:' + name)
        elif not set(evidence.get('passed_variants',[])).issubset(raw_variants):
            failed.add('scenario_unobserved_variants:' + name)
    core = acceptance.get('core_sha256')
    if not is_hash(core) or core != benchmark.get('core_sha256'):
        failed.add('benchmark_source_binding')
    if not acceptance.get('audits') or not all(x.get('passed') is True for x in acceptance['audits']):
        pending.add('actual_archive_preservation')
    for name in ('windows', 'linux', 'macos_gui', 'loaded_sqlite_certified'):
        evidence = acceptance.get('native', {}).get(name)
        if not (isinstance(evidence, dict) and evidence.get('passed') is True
                and evidence.get('core_sha256') == core and is_hash(evidence.get('report_sha256'))
                and evidence.get('environment') and evidence.get('executed_tests')):
            pending.add('native_' + name)
    if benchmark.get('report_version') != 2 or benchmark.get('metric_schema') != 'completed-workflow-v2':
        pending.add('completed_workflow_metric_schema')
    if benchmark.get('successful') is not True:
        failed.add('benchmark_completed_outcomes')
    if benchmark.get('corpora') != policy.get('corpora'):
        failed.add('benchmark_corpus_binding')
    if not is_hash(benchmark.get('workflow_definition_sha256')):
        pending.add('workflow_definition_binding')
    repetitions = policy['required_repetitions']
    expected = set(itertools.product(sorted(policy['corpora']), policy['required_clients'],
                                     policy['required_conditions'], policy['required_profiles'],
                                     ('disabled', 'enabled'), ('basic', 'scoped')))
    rows = benchmark.get('summary', [])
    if not isinstance(rows, list):
        failed.add('performance_summary_schema'); rows = []
    observed = []
    if not rows:
        pending.add('performance_ratios')
    for row in rows:
        row = mapping(row)
        key = tuple(row.get(field) for field in DIMENSIONS)
        if not all(type(value) is (int if name == 'clients' else str) for name, value in zip(DIMENSIONS, key)):
            failed.add('performance_dimension_schema'); continue
        observed.append(key)
        samples = mapping(row.get('wall_samples'))
        baseline, candidate = samples.get('baseline'), samples.get('candidate')
        valid_samples = (isinstance(baseline, list) and isinstance(candidate, list)
                         and len(baseline) == len(candidate) and len(baseline) >= 1
                         and all(number(value, 1e-12) for value in baseline + candidate))
        if not valid_samples:
            failed.add('wall_sample_schema')
        else:
            if len(baseline)<repetitions:pending.add('performance_repetitions')
            median = statistics.median(c / b for b, c in zip(baseline, candidate))
            p95 = quantile(candidate, .95) / quantile(baseline, .95)
            for field, computed in [('median_wall_ratio', median), ('p95_wall_ratio', p95)]:
                value = row.get(field)
                if not number(value) or not math.isclose(value, computed, rel_tol=1e-8, abs_tol=1e-10):
                    failed.add('inconsistent_' + field)
            if len(baseline)>=repetitions and median > policy['primary_median_completed_task_time_ratio_max']:
                failed.add('proposed_completed_task_time_target')
            if len(baseline)>=repetitions and p95 > policy['other_p95_time_ratio_max']:
                failed.add('p95_completed_task_time_target')
        n = len(baseline) if isinstance(baseline, list) else 0
        clients = row.get('clients')
        expected_clients = n * clients if type(clients) is int and clients in policy['required_clients'] else -1
        for version in ('baseline', 'candidate'):
            outcome = mapping(mapping(row.get('outcomes')).get(version))
            if not (count(outcome.get('expected')) and outcome['expected'] == expected_clients
                    and count(outcome.get('complete')) and count(outcome.get('failed'))
                    and outcome['complete'] + outcome['failed'] == outcome['expected']):
                failed.add('outcome_ledger_schema')
            elif outcome['complete'] != outcome['expected']:
                failed.add('benchmark_completed_outcomes')
            retention = mapping(outcome.get('required_content'))
            if not (retention.get('kind') == 'full_operative_content' and count(retention.get('expected'))
                    and retention['expected'] >= expected_clients > 0 and count(retention.get('matched'))
                    and 0 <= retention['matched'] <= retention['expected']):
                pending.add('required_full_content_retention_evidence')
            elif retention['matched'] / retention['expected'] < policy['required_constraint_retention']:
                failed.add('required_full_content_retention')
            effects = mapping(outcome.get('source_effects'))
            if not (count(effects.get('expected')) and effects['expected'] > 0
                    and count(effects.get('observed')) and count(effects.get('exact_matches'))):
                pending.add('exact_source_outcome_evidence')
            elif effects['observed'] != effects['expected'] or effects['exact_matches'] != effects['expected']:
                failed.add('exact_source_outcomes')
            for field, policy_field in [('stale_commits', 'allowed_stale_commits'),
                                        ('duplicate_source_effects', 'allowed_duplicate_source_effects'),
                                        ('cross_owner_checkpoint_links', 'allowed_cross_owner_checkpoint_links')]:
                value = outcome.get(field)
                if not count(value):
                    pending.add(field + '_evidence')
                elif value > policy[policy_field]:
                    failed.add(field)
            recovery = mapping(outcome.get('semantic_recovery'))
            if not (count(recovery.get('expected')) and recovery['expected'] == expected_clients
                    and count(recovery.get('exact_matches'))):
                pending.add('semantic_recovery_evidence')
            elif recovery['exact_matches'] != recovery['expected']:
                failed.add('semantic_recovery_outcomes')
        tokens = row.get('returned_token_samples')
        if not isinstance(tokens, dict):
            pending.add('exact_returned_tokens')
        else:
            a, b = tokens.get('baseline'), tokens.get('candidate')
            if not (tokens.get('tokenizer_id') and isinstance(a, list) and isinstance(b, list)
                    and len(a) == len(b) == n and n >= repetitions
                    and all(type(v) is int and v > 0 for v in a + b)):
                failed.add('returned_token_sample_schema')
            else:
                ratio = statistics.median(y / x for x, y in zip(a, b))
                value = row.get('median_returned_token_ratio')
                if not number(value) or not math.isclose(value, ratio, rel_tol=1e-8):
                    failed.add('inconsistent_returned_token_ratio')
                if ratio > policy['primary_median_returned_token_ratio_max']:
                    failed.add('returned_token_target')
    if len(observed) != len(set(observed)):
        failed.add('duplicate_performance_case')
    if set(observed) != expected:
        pending.add('performance_matrix')
    if any(key not in expected for key in observed):
        failed.add('unexpected_performance_case')
    host = benchmark.get('actual_host_tokens')
    if not isinstance(host, dict):
        pending.add('actual_host_tokens')
    else:
        for version in ('baseline', 'candidate'):
            values = host.get(version, {})
            if not (all(count(values.get(field)) for field in ('input_tokens', 'cached_input_tokens', 'output_tokens'))
                    and values['cached_input_tokens'] <= values['input_tokens'] and values['input_tokens'] + values['output_tokens'] > 0
                    and is_hash(values.get('usage_report_sha256'))):
                failed.add('actual_host_token_schema')
    return {'gate_version': 2, 'release_version': '6.1.0', 'candidate_revision': 7,
            'certified': not failed and not pending, 'candidate_only': True,
            'functional_tests_pass': functional, 'pending': sorted(pending), 'failed': sorted(failed),
            'core_sha256': core, 'performance_claim': 'Evaluate measured completed outcomes; unavailable host usage remains unproven.'}


def main():
    parser = argparse.ArgumentParser()
    for option in ('acceptance', 'benchmark', 'policy', 'report'):
        parser.add_argument('--' + option, type=Path, required=True)
    parser.add_argument('--candidate-only', action='store_true')
    parser.add_argument('--embedding-benchmark', type=Path)
    args = parser.parse_args()
    acceptance = json.loads(args.acceptance.read_text())
    benchmark = json.loads(args.benchmark.read_text())
    policy = json.loads(args.policy.read_text())
    result = evaluate(acceptance, benchmark, policy)
    if benchmark.get('policy_sha256') != sha(args.policy):
        result['failed'].append('benchmark_policy_binding')
        result['certified'] = False
    result.update(acceptance_sha256=sha(args.acceptance), benchmark_sha256=sha(args.benchmark),
                  policy_sha256=sha(args.policy), embedding_benchmark_sha256=sha(args.embedding_benchmark) if args.embedding_benchmark else None)
    args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + '\n')
    print(json.dumps(result, indent=2))
    return 0 if result['certified'] or args.candidate_only and result['functional_tests_pass'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
