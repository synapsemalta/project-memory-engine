# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Cowork transport: bootstrap reads need no caller request ID; refusals say why."""
from pathlib import Path
import sys
import uuid
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'cowork-server'))
from project_memory_cowork_protocol import failure,validate_call,with_transport_id


@pytest.mark.parametrize('operation',['discover','status','health_status','search_memory'])
def test_reads_get_a_transport_request_id(operation):
    request=with_transport_id(operation,{'api_version':2})
    validate_call(operation,request)
    assert str(uuid.UUID(request['request_id']))==request['request_id']


@pytest.mark.parametrize('operation',['discover','status','health_status','search_memory'])
def test_reads_get_api_version_2_when_it_is_left_out(operation):
    # 6.6.4: a Cowork chat's first discover was refused for leaving it out.
    original={}
    request=with_transport_id(operation,original)
    validate_call(operation,request)
    assert request['api_version']==2 and original=={}


def test_given_values_are_kept_and_saving_operations_are_not_filled_in():
    given=str(uuid.uuid4())
    assert with_transport_id('discover',{'api_version':2,'request_id':given})['request_id']==given
    assert with_transport_id('search_memory',{'api_version':2,'request_id':given})['request_id']==given
    with pytest.raises(ValueError):validate_call('discover',with_transport_id('discover',{'api_version':1}))
    for operation in ('commit_memory','request_capture','checkpoint_task','request_complete'):
        assert with_transport_id(operation,{'api_version':2})=={'api_version':2}
        assert with_transport_id(operation,{})=={}
        with pytest.raises(ValueError):validate_call(operation,with_transport_id(operation,{'api_version':2}))


def test_refusal_names_the_fixed_transport_reason_only():
    try:validate_call('search_memory',{'api_version':2})
    except ValueError as error:reason=str(error)
    out=failure('REQUEST_INVALID',{'api_version':2},reason=reason)
    assert out['error']['message'].endswith('The original API2 request UUID is required.')
    private=failure('REQUEST_INVALID',{'api_version':2},reason='secret caller text')
    assert 'secret' not in private['error']['message']
