# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Planning structure/arithmetic controls ONLY; not a qualification verifier."""
import math

def expected_cases(policy):
    out={}
    for rule in policy['metric_rules']:
        for workload in rule.get('workloads',['standard-matrix']):
            comparator=rule.get('comparison_by_workload',{}).get(workload,rule['comparison'])
            if rule['gate_id'] in {'N12','N13'}:
                correct='combined_6.2_handoff_on_vs_off' if workload=='U10-sustained' else 'combined_6.2_vs_exact_R7'
                if comparator!=correct:raise ValueError('Wrong comparator in policy')
            out[(rule['gate_id'],workload)]=(comparator,rule)
    return out

def verify_case_rows(policy,rows):
    expected=expected_cases(policy);seen=set()
    for row in rows:
        key=(row['gate_id'],row['workload'])
        if key in seen or key not in expected:raise ValueError('Duplicate/unexpected case')
        seen.add(key);comparator,rule=expected[key]
        if row.get('comparison')!=comparator:raise ValueError('Wrong comparator')
        v=row['statistic_value'];threshold=rule['threshold']
        if type(v) not in (int,float) or not math.isfinite(v):raise ValueError('Non-finite statistic')
        if rule['operator']=='<=' and not v<=threshold:raise ValueError('Threshold breached')
        if rule['operator']=='>=' and not v>=threshold:raise ValueError('Threshold breached')
    if seen!=set(expected):raise ValueError('Missing case')
    return {'policy_cases_checked':len(seen),'runtime_or_performance_qualified':False}
