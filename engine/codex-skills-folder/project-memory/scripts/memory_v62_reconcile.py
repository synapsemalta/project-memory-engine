# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""05B read-only, invocation-scoped input and saved-evidence reconciliation.

Only an embedding application can register these capabilities on Core. Neither
API JSON, environment values nor a static historical witness registry registers
one. The input attestor must independently inspect actual current input or an
explicit current user confirmation of the challenge's saved objective/dates.
Merely echoing model assertions does not meet that trusted adapter contract.

Callbacks execute synchronously outside all storage/owner/coordination guards.
They must respect remaining_ms; Python cannot preempt a blocking trusted callback.
Only the initial native MCP form has a separate bounded human-response budget.
Its adapter measures the actual form wait; all other processing retains the
original deadline. This is not native host/SDK/lifecycle qualification.
"""
from __future__ import annotations
import copy
import json
import math
import re
import time
import uuid
import weakref

NATIVE_FORM_WAIT_MS = 300000


# Captured-request coverages: bound to the captured request, never a human confirmation.
CURRENT_REQUEST_COVERAGE = frozenset({'mcp_current_request','cowork_standing_grant','claude_code_standing_grant',
                                      'openclaw_standing_grant'})
# Standing per-project grants recorded by Setup (6.5.1 Cowork, 6.6.2 Claude Code).
STANDING_GRANT_COVERAGE = frozenset({'cowork_standing_grant','claude_code_standing_grant','openclaw_standing_grant'})


class Reconciliation:
    def __init__(self, recovery, snapshot, snapshot_sha256, request_module):
        # The executing recovery controller owns this helper. Borrow its parent
        # without retaining the reciprocal edge after the invocation returns.
        self.r = weakref.proxy(recovery)
        self.c, self.v, self.f = recovery.c, recovery.v, recovery.f
        self.snapshot = snapshot
        self.selected = snapshot['selected_request']
        self.nonce = str(uuid.uuid4())
        self.original_deadline = self.c.deadline
        self.snapshot_sha256 = snapshot_sha256
        self.registration = getattr(self.c, 'recovery_input_attestor', None)
        self.input_meta = self._input_registration(self.registration)
        self.input_callback = self.registration['attest']
        self.coverage_revision = None
        self.grant = None
        self.confirmed = False
        self.current_request_bound = False
        self.result = None
        self.acceptance_registration = None
        self.acceptance_callback = None
        self.acceptance_proof = None
        self.acceptance_status = 'unobserved'
        self.external_registrations = {}
        self.external_first = {}
        actions = self.v.load_module('pm62_reconcile_actions', 'memory_v62_actions.py')
        self.helper = actions.control_class(request_module)(self.f)
        self.helper.r = {**copy.deepcopy(recovery.r), 'active_request_ref': copy.deepcopy(self.selected['ref'])}
        self.helper.artifact_root = self.c.workspace_root
        self.helper.artifact_scope = copy.deepcopy(recovery.recovery_scope)
        self.prepared = []
        self.entries = []
        self._eligible = []
        self.source_actions = []
        for action in self.selected['actions']:
            a = action['reservation']['action']
            entry = {'action_id': action['action_id'], 'creating_intent_revision': action['creating_intent_revision'],
                'observation_revision': action['observation_revision'], 'stored_state': action['state'],
                'original_operation_id': a['original_operation_id'], 'external_key': a['external_key'],
                'reservation_sha256': action['payload_sha256'], 'may_resend': False,
                'status': 'unresolved', 'fresh': False, 'reason': 'recorded_evidence_required', 'verified_outputs': []}
            self.entries.append(entry)
            if not action['applies_to_current_intent']:
                entry.update(status='historical', reason='different_creating_intent')
            elif a['action_type'] == 'source_operation':
                entry['reason'] = 'reserved_source_not_yet_observed'
                self.source_actions.append((action,entry))
            elif action['state'] not in {'verified', 'committed'} or not action['current_evidence']:
                entry['reason'] = 'effect_or_artifact_not_independently_observed'
            else:
                self._eligible.append((action, entry))

    def need(self, condition, message):
        self.r.need(condition, 'REQUEST_RECOVERY_INCOMPLETE', message)

    def remaining(self):
        # A trusted callback may reuse Core for another read. It cannot thereby
        # replace or extend this invocation's original deadline.
        left = min(self.original_deadline, self.c.deadline)-time.monotonic()
        self.r.need(left > 0, 'STORAGE_BUSY', 'Original recovery deadline exhausted.')
        return min(left, 30.0)

    def _sha(self, value):
        self.need(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None,
                  'Trusted adapter source identity must be an exact SHA-256.')
        return value

    def _input_registration(self, registration):
        self.need(type(registration) is dict and set(registration) == {'adapter_id','source_sha256','coverage','attest'}
                  and callable(registration['attest']), 'Trusted input attestation capability is unavailable or malformed.')
        self.r._text(registration['adapter_id'], 'adapter_id', 120)
        self._sha(registration['source_sha256'])
        self.need(registration['coverage'] in {'portable_explicit','host_current_input','mcp_form_explicit','mcp_current_request'} | STANDING_GRANT_COVERAGE, 'A supported application-owned input provider is required.')
        return {k: registration[k] for k in ('adapter_id','source_sha256','coverage')}

    def _stable_input_registration(self):
        current = getattr(self.c, 'recovery_input_attestor', None)
        self.need(current is self.registration and self._input_registration(current) == self.input_meta
                  and current['attest'] is self.input_callback, 'Trusted input registration changed during inspection.')

    def _challenge(self, phase, purpose):
        b = self.snapshot
        return {'format': 1, 'purpose': purpose, 'invocation_nonce': self.nonce, 'phase': phase,
            'request_id': self.r.r['request_id'],
            'project_id': self.r.r['project_id'], 'store_epoch': self.r.r['store_epoch'],
            'owner_key': self.f._owner(), 'host_session_key': self.r.r['host_session_key'],
            'agent_id': self.r.r['agent_id'], 'task_run_id': b['task_run_id'],
            'context_generation': b['context_generation'], 'input_revision': b['input_revision'],
            'binding_revision': b['binding_revision'], 'worktree_id': self.selected['request']['scope']['worktree_id'],
            'selected_request_ref': copy.deepcopy(self.selected['ref']),
            'saved_request': copy.deepcopy(self.selected['request']), 'snapshot_sha256': self.snapshot_sha256,
            'remaining_ms': max(1, int(self.remaining()*1000)),
            'native_capture': copy.deepcopy(b.get('native_capture'))}

    def _finish_callback(self, callback, challenge, started, deadline, native_form_wait):
        if native_form_wait:
            receipt = getattr(callback, 'native_form_wait_receipt', None)
            if receipt is not None:
                # This receipt is an application-owned callback attribute, never
                # a tool argument or an assertion accepted from model JSON.
                self.need(type(receipt) is dict and set(receipt) ==
                          {'invocation_nonce', 'started', 'finished'}, 'Invalid native form wait receipt.')
                begin, end = receipt['started'], receipt['finished']
                self.need(all(type(x) in (int, float) and math.isfinite(x) for x in (begin, end))
                          and started <= begin <= end <= time.monotonic()
                          and receipt['invocation_nonce'] == challenge['invocation_nonce'],
                          'Native form wait belongs to a different invocation or clock interval.')
                self.need(self.c.deadline == deadline,
                          'Native input callback changed the processing deadline.')
                # Only measured time awaiting the form is excluded. Form setup,
                # validation, retrieval and storage still consume processing time.
                waited = min(end - begin, challenge['human_wait_ms'] / 1000)
                self.original_deadline += waited
                self.c.deadline = deadline + waited
                self.c.metrics['native_form_wait_ms'] = round(waited * 1000)
                self.need(end - begin <= challenge['human_wait_ms'] / 1000,
                          'Native form exceeded its separate human-response deadline.')
        self.c.deadline = min(self.original_deadline, self.c.deadline)
        self.remaining()

    def _call(self, callback, challenge, *, native_form_wait=False):
        self.remaining()
        started, deadline = time.monotonic(), self.c.deadline
        try:
            result = callback(copy.deepcopy(challenge))
        except Exception as error:
            self._finish_callback(callback, challenge, started, deadline, native_form_wait)
            if self.input_meta['coverage'] in CURRENT_REQUEST_COVERAGE:
                self.f.fail('CURRENT_REQUEST_CAPTURE_REQUIRED',str(error))
            self.f.fail('REQUEST_RECOVERY_INCOMPLETE', 'Trusted read-only adapter failed; no current-input or evidence claim granted.')
        self._finish_callback(callback, challenge, started, deadline, native_form_wait)
        self.need(type(result) is dict and len(self.v.canonical(result).encode()) <= 65536,
                  'Trusted read-only adapter returned an invalid or oversized result.')
        return copy.deepcopy(result)

    def confirm(self, phase):
        self._stable_input_registration()
        challenge = self._challenge(phase, 'confirm_latest_input')
        native_form_wait = (phase == 'initial' and self.f.operation == 'prepare_context'
                            and self.input_meta['coverage'] == 'mcp_form_explicit')
        if native_form_wait:
            challenge['human_wait_ms'] = NATIVE_FORM_WAIT_MS
        result = self._call(self.input_callback, challenge, native_form_wait=native_form_wait)
        self._stable_input_registration()
        expected={'challenge_sha256','current_input_confirmed','coverage_revision'}
        current_request = self.input_meta['coverage'] in CURRENT_REQUEST_COVERAGE
        if current_request:
            expected.add('current_request_bound')
        if self.input_meta['coverage'] in {'host_current_input','mcp_form_explicit','mcp_current_request'} | STANDING_GRANT_COVERAGE:
            expected.add('host_coverage')
            bridge=self.v.load_module('pm621_input_'+self.input_meta['coverage'],
                'memory_v651_standing_grant.py' if self.input_meta['coverage'] in STANDING_GRANT_COVERAGE else
                'memory_v641_current_input.py' if current_request else
                ('memory_v621_mcp_input.py' if self.input_meta['coverage']=='mcp_form_explicit' else 'memory_v621_host_input.py'))
            try:
                revision=bridge.validate_coverage(result.get('host_coverage'),challenge)
            except (ValueError,KeyError,TypeError):
                self.need(False,'Host input coverage is incomplete, stale or belongs to another binding.')
            self.need(result.get('coverage_revision')==revision,'Host coverage revision does not authenticate its inventory.')
            if self.input_meta['coverage'] in STANDING_GRANT_COVERAGE:
                # The observation must be for the same kind of grant the connector registered.
                self.need(result['host_coverage'].get('mode')==self.input_meta['coverage'],
                          'Host input coverage is incomplete, stale or belongs to another binding.')
                grant=result['host_coverage']['grant']
                self.need(self.grant is None or self.grant==grant,'The standing grant changed during preparation.')
                self.grant=copy.deepcopy(grant)
        self.need(set(result) == expected
                  and result['challenge_sha256'] == self.v.digest(challenge)
                  and result['current_input_confirmed'] is (not current_request)
                  and (not current_request or result['current_request_bound'] is True),
                  'Latest-input confirmation does not authenticate this exact invocation and saved request.')
        self.r._text(result['coverage_revision'], 'coverage_revision', 200, opaque_digest=True)
        if phase == 'initial':
            self.coverage_revision = result['coverage_revision']
        else:
            self.need(result['coverage_revision'] == self.coverage_revision,
                      'Current input changed or its confirmation is no longer the same.')
            self.confirmed = not current_request
            self.current_request_bound = current_request

    def _external(self, phase, action, evidence):
        registry = getattr(self.c, 'recovery_evidence_attestors', {})
        vid = evidence['verifier_id']
        reg = registry.get(vid) if type(registry) is dict else None
        self.r.need(type(reg) is dict and set(reg) == {'source_sha256','observe'} and callable(reg['observe']),
                    'EVIDENCE_ADAPTER_UNAVAILABLE', 'Fresh independent effect observer is not registered.')
        self._sha(reg['source_sha256'])
        self.r.need(reg['source_sha256'] == evidence.get('verifier_source_sha256'), 'STALE_EVIDENCE',
                    'Effect observer source differs from the original authenticated observation.')
        key = (vid, evidence['witness_id'])
        if phase == 'initial' and vid not in self.external_registrations:
            self.external_registrations[vid] = (reg, reg['observe'], reg['source_sha256'])
        old = self.external_registrations.get(vid)
        self.r.need(old is not None and reg is old[0] and reg['observe'] is old[1] and reg['source_sha256'] == old[2],
                    'STALE_EVIDENCE', 'Effect observer registration changed.')
        challenge = self._challenge(phase, 'reobserve_recorded_effect')
        challenge.update(action_id=action['action_id'], reservation_sha256=action['payload_sha256'],
            reservation=copy.deepcopy(action['reservation']), expected_evidence=copy.deepcopy(evidence))
        result = self._call(reg['observe'], challenge)
        current = getattr(self.c, 'recovery_evidence_attestors', {}).get(vid)
        self.r.need(current is old[0] and set(current) == {'source_sha256','observe'}
                    and current['observe'] is old[1] and current['source_sha256'] == old[2],
                    'STALE_EVIDENCE', 'Effect observer registration changed during its callback.')
        self.r.need(set(result) == {'challenge_sha256','witness'} and result['challenge_sha256'] == self.v.digest(challenge),
                    'STALE_EVIDENCE', 'Effect observation did not authenticate the fresh challenge.')
        witness = result['witness']
        self.r.need(type(witness) is dict and self.v.digest(witness) == evidence['witness_sha256'], 'STALE_EVIDENCE',
                    'Fresh effect observation differs from the exact recorded proof; explicit reconciliation is required.')
        if phase == 'initial': self.external_first[key] = self.v.digest(witness)
        self.r.need(self.external_first.get(key) == self.v.digest(witness), 'STALE_EVIDENCE', 'Effect outcome changed during recovery.')
        self.helper.prepared_external[key] = {'witness': copy.deepcopy(witness), 'source_sha256': reg['source_sha256']}

    def _acceptance(self, phase):
        conditions=[c for c in self.selected['request']['completion_conditions'] if c['validator']=='user_acceptance']
        if not conditions:return
        registration=getattr(self.c,'request_acceptance_attestor',None)
        if registration is None:
            self.acceptance_status='independent_user_acceptance_unavailable';return
        try:
            self.need(type(registration) is dict and set(registration)=={'adapter_id','source_sha256','attest'}
                      and callable(registration['attest']), 'Malformed independent user acceptance adapter.')
            self.r._text(registration['adapter_id'],'acceptance adapter',120);self._sha(registration['source_sha256'])
            if phase=='initial':
                self.acceptance_registration=registration;self.acceptance_callback=registration['attest']
                self.acceptance_metadata={k:registration[k] for k in ('adapter_id','source_sha256')}
            self.need(registration is self.acceptance_registration and registration['attest'] is self.acceptance_callback
                      and {k:registration[k] for k in ('adapter_id','source_sha256')}==self.acceptance_metadata,
                      'Acceptance adapter changed during observation.')
            challenge=self._challenge(phase,'confirm_request_completion_acceptance')
            challenge['conditions']=copy.deepcopy(conditions)
            result=self._call(self.acceptance_callback,challenge)
            self.need(type(result) is dict and set(result)=={'challenge_sha256','accepted_condition_ids','acceptance_id','evidence_sha256'}
                      and result['challenge_sha256']==self.v.digest(challenge), 'Acceptance does not bind the exact request and conditions.')
            self.r._text(result['acceptance_id'],'acceptance identity',160);self._sha(result['evidence_sha256'])
            accepted=result['accepted_condition_ids']
            self.need(type(accepted) is list and all(type(x) is str for x in accepted) and len(accepted)==len(set(accepted))
                      and set(accepted)=={c['condition_id'] for c in conditions}, 'All captured acceptance conditions require independent acceptance.')
            proof={k:copy.deepcopy(result[k]) for k in ('accepted_condition_ids','acceptance_id','evidence_sha256')}
            if phase=='initial':self.acceptance_proof=proof
            self.need(self.r._json_equal(self.acceptance_proof,proof),'User acceptance changed between observations.')
            self.acceptance_status='verified'
        except Exception as error:
            self.remaining();self.acceptance_status=getattr(error,'code','acceptance_unavailable')

    def prepare(self, phase):
        """Read all external bytes/capabilities outside any database ownership."""
        self.remaining()
        self._acceptance(phase)
        if phase == 'initial': self.prepared = []
        for action, entry in self._eligible:
            if phase == 'final' and entry['reason'] != 'prepared': continue
            self.remaining()
            try:
                proofs = action['current_evidence']
                self.r.need(len(proofs) <= 32 and {e['output_id'] for e in proofs} == set(action['reservation']['action']['output_refs'])
                            and len({e['output_id'] for e in proofs}) == len(proofs),
                            'COMPLETION_EVIDENCE_INCOMPLETE', 'The recorded action has an incomplete output proof set.')
                for e in proofs:
                    if e['type'] == 'artifact':
                        self.r.need(action['reservation']['action']['action_type'] == 'artifact' and action['state'] == 'verified',
                                    'UNSUPPORTED_EVIDENCE', 'Artifact cannot prove a source or external commitment.')
                        clean = {k:v for k,v in e.items() if k in {'type','output_id','path','sha256','reuse_from'}}
                        self.helper._evidence_shape(clean)
                        item = self.helper._read_artifact(self.helper.artifact_root, clean)
                        key = (e['path'], e['sha256'])
                        if phase == 'final':
                            self.r.need(self.helper.files[key]['signature'] == item['signature'], 'STALE_EVIDENCE', 'Artifact publication changed between fresh reads.')
                        self.helper.files[key] = item
                    elif e['type'] == 'external_witness':
                        self.r.need(action['reservation']['action']['action_type'] == 'external_operation', 'UNSUPPORTED_EVIDENCE', 'Effect witness requires its original external reservation.')
                        self._external(phase, action, e)
                    else:
                        self.f.fail('EVIDENCE_TYPE_UNAVAILABLE', 'This saved proof type has no fresh recovery reader.')
                entry['reason'] = 'prepared'
                if phase == 'initial': self.prepared.append((action, entry))
            except Exception as error:
                self.remaining()
                entry.update(status='unresolved', fresh=False, reason=getattr(error, 'code', 'EVIDENCE_UNAVAILABLE'), verified_outputs=[])
        self.remaining()

    def accept(self, conn):
        """Only local immutable proof and file-identity checks under final read guard."""
        self.remaining()
        self._stable_input_registration()
        for vid, (reg, callback, sha) in self.external_registrations.items():
            current = getattr(self.c, 'recovery_evidence_attestors', {}).get(vid)
            self.need(current is reg and set(current) == {'source_sha256','observe'}
                      and current['observe'] is callback and current['source_sha256'] == sha,
                      'Effect observer registration changed before the final stored check.')
        if self.acceptance_status=='verified':
            current=getattr(self.c,'request_acceptance_attestor',None)
            self.need(current is self.acceptance_registration and current['attest'] is self.acceptance_callback
                and {k:current[k] for k in ('adapter_id','source_sha256')}==self.acceptance_metadata,'Acceptance adapter changed before final observation.')
        proved = set()
        sources=self.helper._dependency(conn,'pm62_reconcile_sources','memory_v62_sources.py')
        inputs=self.v.phase_inputs(conn)
        task=self.helper._task(conn)
        sql='SELECT * FROM pm_request_bindings WHERE task_run_id=? AND active_request_id=?'
        args=(task['task_run_id'],self.selected['ref']['id'])
        binding=inputs._one(sql,args) if inputs is not None else conn.execute(sql,args).fetchone()
        _,current_payload=self.c._head_readonly(conn,'task',self.selected['ref']['id'])
        self.helper.source_effect_snapshot=getattr(self.r,'source_effect_snapshot',None)
        for action,entry in self.source_actions:
            rows=self.helper._acquired_rows(conn,'SELECT receipt_id,owner_key,task_run_id FROM pm_commits WHERE operation_id=? AND store_epoch=? LIMIT 17',
                (action['reservation']['action']['original_operation_id'],self.r.r['store_epoch']))
            self.r.need(len(rows)<=16,'CONTEXT_INCOMPLETE','Source operation ownership exceeds bounded inspection.')
            transfer=self.helper._dependency(conn,'pm62_reconcile_transfer','memory_v62_transfer.py')
            rows=[row for row in rows if transfer.is_authorized_origin(self.helper,conn,self.selected['ref']['id'],row['owner_key'],row['task_run_id'])]
            if not rows and action['state']=='planned':
                # 8.0.1: a tidy-up pass reserved a save and never made it (the save was refused and undone). Its
                # records were never a deliverable of this request: no save exists, so nothing is owed.
                from memory_v801_tidy_up import blocked_vectors_allowed
                if blocked_vectors_allowed(action['reservation']['action']):
                    entry.update(status='not_saved',fresh=True,reason='tidy_up_save_not_made',verified_outputs=[])
            if len(rows)!=1:continue
            observation=sources.inspect_bound_source(self.helper,conn,task,dict(binding),current_payload,action,rows[0]['receipt_id'])
            entry.update(source_observation=observation,status='verified' if observation['status']=='verified' else 'unresolved',
                fresh=True,reason=observation['reason'],verified_outputs=observation['verified_outputs'])
            proved.update(entry['verified_outputs'])
        for action, entry in self.prepared:
            self.remaining()
            #05C may register a context after a bounded read preflight.
            # Revalidate previously proved entries on every acceptance.
            if entry['reason'] not in {'prepared','fresh_saved_proofs_match'}: continue
            try:
                row = self.helper._action(conn, action['action_id'])
                for e in action['current_evidence']:
                    if e['type'] == 'artifact':
                        clean = {k:v for k,v in e.items() if k in {'type','output_id','path','sha256','reuse_from'}}
                        item = self.helper.files[(e['path'], e['sha256'])]
                        path = self.helper._file_path(self.helper.artifact_root, e['path'])
                        self.helper._stable_artifact(item)
                    else:
                        clean = {k:v for k,v in e.items() if k in {'type','output_id','verifier_id','witness_id','witness_sha256'}}
                    proof = self.helper._proof(conn, row, clean, action['state'])
                    self.r.need(self.r._json_equal(proof, e), 'STALE_EVIDENCE', 'Fresh proof differs from its exact immutable recorded evidence.')
                entry.update(status='verified', fresh=True, reason='fresh_saved_proofs_match',
                             verified_outputs=sorted(action['reservation']['action']['output_refs']))
                if action['state'] == 'verified': proved.update(entry['verified_outputs'])
            except Exception as error:
                self.remaining()
                entry.update(status='unresolved', fresh=False, reason=getattr(error, 'code', 'EVIDENCE_UNAVAILABLE'), verified_outputs=[])
        body = self.selected['request']
        required = set(body['required_outputs'])
        conditions = body['completion_conditions']
        supported = {'artifact_verified','action_reconciled','manifest_fields_equal','receipt_complete','record_version','user_acceptance'}
        unsupported = [c['condition_id'] for c in conditions if c['validator'] not in supported
            or (c['validator']!='user_acceptance' and c.get('output_id') not in required)
            or (c['validator'] not in {'manifest_fields_equal','receipt_complete','record_version','user_acceptance'} and 'expected' in c
                and not (type(c['expected']) is dict and len(c['expected']) == 0))
            or (c['validator']=='receipt_complete' and c.get('expected',{}) not in ({},{'embeddings':'disabled_allowed'},{'embeddings':'required'},{'embeddings':'enabled'}))]
        # Exact source-version conditions are checked against this request's
        # freshly verified source evidence, never an unrelated readable record.
        for condition in conditions:
            if condition['validator']!='record_version':continue
            expected=condition.get('expected');output=condition.get('output_id')
            if type(expected) is not dict or set(expected) not in ({'kind','id','version'},{'kind','id','version','payload_sha256'}) or type(expected.get('version')) is not int:
                unsupported.append(condition['condition_id']);continue
            matches=[]
            for entry in self.entries:
                if entry['status']!='verified' or output not in entry['verified_outputs']:continue
                for record in entry.get('source_observation',{}).get('source_records',[]):
                    if all(self.r._json_equal(record.get(k),value) for k,value in expected.items()):matches.append(record)
            if not matches:unsupported.append(condition['condition_id'])
        if self.acceptance_status!='verified':unsupported.extend(c['condition_id'] for c in conditions if c['validator']=='user_acceptance')
        missing = sorted(required-proved)
        self.remaining()
        self.result = {'current_input_confirmed': self.confirmed,
            'current_request_bound': self.current_request_bound,
            'input_basis': ('captured_current_request' if self.input_meta['coverage']=='mcp_current_request' else
                            'standing_project_grant' if self.input_meta['coverage'] in STANDING_GRANT_COVERAGE else 'explicit_confirmation'),
            'unseen_host_queue_verified': False,
            'capture_coverage': self.input_meta['coverage'], 'input_confirmation': {
                **self.input_meta, 'coverage_revision': self.coverage_revision, 'adapter_qualification': 'unqualified',
                'invocation_scoped': True, 'valid_for_future_calls': False,
                **({'native_identity':copy.deepcopy(self.snapshot['native_capture']['native_identity'])}
                   if self.input_meta['coverage']=='mcp_current_request' and self.snapshot.get('native_capture') else {}),
                **({'grant':copy.deepcopy(self.grant)} if self.input_meta['coverage'] in STANDING_GRANT_COVERAGE else {})},
            'fresh_evidence_checked': True,
            'fresh_evidence_complete': bool(conditions) and not missing and not unsupported
                and not any(x['status'] == 'unresolved' for x in self.entries),
            'evidence_reconciliation': copy.deepcopy(self.entries), 'evidence_scope': 'selected_request_only',
            'missing_verified_outputs': missing, 'unsupported_condition_ids': unsupported,
            'user_acceptance':{'status':self.acceptance_status,'proof':copy.deepcopy(self.acceptance_proof) if self.acceptance_status=='verified' else None,'external_action_authorized':False},
            'evidence_freshness': 'fresh_bounded_observation_with_per_action_results'}
