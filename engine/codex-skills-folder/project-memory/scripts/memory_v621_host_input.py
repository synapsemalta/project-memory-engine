# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Application-owned host input bridge; never configured by model request JSON.

The embedding host supplies an authoritative complete input reader and its own
human confirmation UI. No transcript scraping, hook-heartbeat attestation, stored
approval token, terminal prompt, or synthetic production provider is installed.
"""
import copy
import hashlib
import json
import re
import time

BINDING_KEYS = ('project_id','store_epoch','host_session_key','agent_id',
                'task_run_id','worktree_id','context_generation')
COVERAGE_FIELDS = {'format','binding','host_instance_id','host_build','revision',
                   'event_ids','complete','pending_delivery_count','coverage_start_event_id'}


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def require(test,message):
    if not test:raise ValueError(message)


def validate_coverage(coverage,challenge):
    require(type(coverage) is dict and set(coverage)==COVERAGE_FIELDS,'Incomplete host coverage record.')
    require(type(coverage['format']) is int and coverage['format']==1,'Unknown host coverage format.')
    require(canonical(coverage['binding'])==canonical({k:challenge[k] for k in BINDING_KEYS}),'Host coverage belongs to a different scope or generation.')
    require(coverage['complete'] is True and type(coverage['pending_delivery_count']) is int and
            coverage['pending_delivery_count']==0,'Host input is incomplete or still queued.')
    for key in ('host_instance_id','host_build','revision'):
        require(isinstance(coverage[key],str) and 0<len(coverage[key])<=200,'Host coverage identity is missing.')
    ids=coverage['event_ids']
    require(type(ids) is list and 0<len(ids)<=64 and len(set(ids))==len(ids) and
            all(isinstance(x,str) and re.fullmatch(r'EVT-[0-9a-f-]{36}',x) for x in ids),'Invalid or oversized host event inventory.')
    origin=challenge['saved_request']['origin'];captured=origin['capture_event_ids']
    order=origin.get('confirmed_order') or origin.get('message_order') or captured
    require(ids==order and coverage['coverage_start_event_id']==order[0],
            'Host inventory must exactly cover captured inputs through current input, with no gaps or newer message.')
    require(len(canonical(coverage).encode())<=16000,'Host coverage exceeded bound.')
    return digest(coverage)


def registration(*, adapter_id, source_sha256, read_current_input, confirm_current_input):
    """Register from trusted host startup, before exposing any model tools.

    read_current_input(binding, remaining_ms) must read the host's current complete
    ordered inventory in PM event identity space; it must not read desired IDs from
    a model request or a memory hook journal. confirm_current_input(view, remaining_ms)
    uses a host-owned UI and returns approved, view_sha256, user_action_id. Host
    callbacks must enforce the supplied deadline themselves.
    """
    require(callable(read_current_input) and callable(confirm_current_input),'Host reader and UI are required.')
    require(isinstance(adapter_id,str) and 0<len(adapter_id)<=120,'Invalid adapter ID.')
    require(isinstance(source_sha256,str) and re.fullmatch('[0-9a-f]{64}',source_sha256),'Exact adapter source hash required.')
    states={}
    def attest(challenge):
        # Each invocation has a fresh nonce. No reusable approval across API calls.
        now=time.monotonic()
        for key in list(states):
            if states[key]['expires']<=now:del states[key]
        require(len(states)<64 or challenge['invocation_nonce'] in states,'Too many outstanding host confirmations.')
        limit=challenge['remaining_ms'];deadline=now+min(limit,30000)/1000
        def remaining():
            ms=int((deadline-time.monotonic())*1000)
            require(ms>0,'Host confirmation deadline expired.')
            return ms
        binding={k:challenge[k] for k in BINDING_KEYS}
        coverage=copy.deepcopy(read_current_input(copy.deepcopy(binding),remaining()))
        remaining();revision=validate_coverage(coverage,challenge)
        basis={k:v for k,v in challenge.items() if k not in ('phase','remaining_ms')}
        nonce=challenge['invocation_nonce'];state=states.get(nonce)
        if challenge['phase']=='initial':
            require(state is None,'Initial host confirmation cannot be replayed.')
            view={'binding':binding,'saved_request':copy.deepcopy(challenge['saved_request']),
                  'selected_request_ref':copy.deepcopy(challenge['selected_request_ref']),
                  'coverage':coverage,'snapshot_sha256':challenge['snapshot_sha256'],
                  'invocation_nonce':nonce,'external_action_authorized':False}
            response=confirm_current_input(copy.deepcopy(view),remaining());remaining()
            require(type(response) is dict and set(response)=={'approved','view_sha256','user_action_id'} and
                    response['approved'] is True and response['view_sha256']==digest(view) and
                    isinstance(response['user_action_id'],str) and 0<len(response['user_action_id'])<=200,
                    'Host user did not approve this exact current-input view.')
            after=copy.deepcopy(read_current_input(copy.deepcopy(binding),remaining()));remaining()
            require(validate_coverage(after,challenge)==revision,'Host input changed while the user confirmed.')
            states[nonce]={'basis':basis,'revision':revision,'expires':deadline}
        else:
            require(state is not None and state['basis']==basis and state['revision']==revision,
                    'Host input, lifecycle, scope or request changed after confirmation.')
        return {'challenge_sha256':digest(challenge),'current_input_confirmed':True,
                'coverage_revision':revision,'host_coverage':coverage}
    return {'adapter_id':adapter_id,'source_sha256':source_sha256,'coverage':'host_current_input','attest':attest}
