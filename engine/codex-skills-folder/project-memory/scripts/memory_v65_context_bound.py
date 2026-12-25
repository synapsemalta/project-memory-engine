# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bound the normal compact recovery context before registering its authority.

The caller already built the full request, required knowledge and fresh evidence.
Count the success decoration, worst acknowledgement warning and budget metadata
explicitly instead of adding the historical 2,400-byte blanket reserve. This is
only for the private recovery coordinator's native current-request path. Errors
and native transport are still independently bounded by their existing guards.
"""
import copy


def usage(bound,byte_ceiling,token_limit):
    return {'response_bytes_upper_bound':bound,'max_bytes':byte_ceiling,
        'max_tokens':token_limit,'token_upper_bound':bound,
        'token_accounting':'conservative_utf8_byte_upper_bound',
        'remaining_model_context_known':False,'required_records_omitted':0}


def upper_bound(response,data,byte_ceiling,token_limit,serialize):
    trial=copy.deepcopy(response);body=copy.deepcopy(data);trial['data'].update(body)
    # Before the one-use native observer runs, its coverage revision is unknown.
    # The native-current-request coverage validator computes SHA256 itself and
    # requires the provider's revision to equal it. Other provider types do not
    # use this bound; the broader portable 200-character limit is not applicable.
    for parent in ('request_manifest','fresh_evidence'):
        confirmation=trial['data'].get(parent,{}).get('input_confirmation')
        if isinstance(confirmation,dict) and confirmation.get('coverage_revision') is None:
            confirmation['coverage_revision']='0'*64
    trial.update(status='context_prepared',commit_state='committed',
        durable_committed=True,continuity_committed=False,retry_safe=False,
        same_request_retry_safe=False,notice_persisted=False,notice_imported=False)
    trial['data'].update(notice_archive_state='not_attempted',
        notice_file_publication='not_persisted',effect_executed=False,
        external_action_authorized=False,milestone_boundary='durable_inspection_context_only',
        continuity_acknowledged=False,continuity_acknowledgement_outcome='not_committed')
    trial['warnings'].append({'code':'CONTINUITY_UNAVAILABLE',
        'message':'Durable context committed; continuity baseline acknowledgement remains pending.'})
    # A successful response must fit a byte ceiling <=1MiB. Seven digits bound
    # its self-referential accounting integers without an iterative estimate.
    trial['data']['budget_usage']=usage(1048576,byte_ceiling,token_limit)
    return len(serialize(trial).encode('utf-8'))
