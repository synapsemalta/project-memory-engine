# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""05D bounded historical source/queue inspection; never request authority.

R7 has no atomic active-request manifest. Even a fully consistent historical
receipt cannot establish the current request, dates, output or completion. Job
states are freshly read stored states, not verification of derived file/vector/
continuity effects. In particular R7 has no independent historical provider pin.
No source, queue, vector or continuity mutation is performed here.
"""
from __future__ import annotations
import copy
import contextlib
import re
import uuid

MAX_RECEIPTS = 8
MAX_RECORDS = 200
MAX_JOBS = MAX_RECORDS + 2
MAX_CELL_BYTES = 1024 * 1024


def validate(control):
    values = control.r.get('source_receipt_ids', [])
    control.need(type(values) is list and len(values) <= MAX_RECEIPTS,
                 'VALIDATION_ERROR', 'source_receipt_ids must be a bounded list of at most eight IDs.')
    for value in values:
        control.need(type(value) is str and value.startswith('RCPT-'), 'VALIDATION_ERROR', 'Exact receipt ID required.')
        control.v.uuid_field(value[5:], 'source receipt UUID')
        control.need(str(uuid.UUID(value[5:])) == value[5:], 'VALIDATION_ERROR', 'Canonical receipt UUID spelling required.')
    control.need(len(set(values)) == len(values), 'VALIDATION_ERROR', 'Duplicate source receipt IDs are not accepted.')


class Inspection:
    def __init__(self, control, conn, task, *, private=False):
        self.r, self.c, self.v = control, control.c, control.v
        self.conn, self.task = conn, task
        self.actor = {'host_session_key':control.r['host_session_key'], 'agent_id':control.r['agent_id'],
                      'task_run_id':task['task_run_id']}
        self.owner = self.v.digest(self.actor)
        self.proof = []
        self.inputs = self.v.phase_inputs(conn)
        self.private = private and self.inputs is not None

    def one(self,sql,args):
        return (self.inputs._one(sql,args) if self.inputs is not None else
                self.conn.execute(sql,args).fetchone())

    def version(self,key):
        return (self.inputs._version(key) if self.inputs is not None else
                self.conn.execute('SELECT * FROM pm_versions WHERE kind=? AND record_id=? AND version=?',key).fetchone())

    def digest_cell(self,raw,value,mode='value'):
        if not self.private:return self.v.digest(value)
        # Preserve the old _digest check at each reached digest expression.
        self.inputs.check()
        with self._pure_operands(raw, ('source-digest', mode)) as values:
            return values.facet((('source-digest', mode), ('digest', self.v.digest)),
                                lambda:self.v.digest(value))

    def operand(self,raw,program,produce):
        # All arguments in program are literal parameters/exact companion
        # cells. Never retain a current comparison or a successful proof.
        if not self.private:return produce()
        mode = ('source-pure', self.operand.__func__.__code__)
        with self._pure_operands(raw, mode) as values:
            return values.facet((mode, program), produce)

    def _pure_operands(self, raw, legacy_mode):
        """Borrow the historical document's existing cell, not a parallel cell.

        Only exact str cells share this representation. Facet namespaces retain
        their original independent mode/program/semantic-function identities.
        This helper never parses or canonicalizes: a producer that does not
        need the document must not acquire an earlier decoder/error cut.
        Non-string values keep the old lazy raw-cell path.
        """
        if type(raw) is str:
            return self.inputs.operands(
                ('source-strict-wrapper', self.historical_operands.__wrapped__.__code__),
                '{"value":'+raw+'}', self.v.strict_loads, share_document=True)
        return self.inputs.operands(legacy_mode, raw, self.v.strict_loads)

    @contextlib.contextmanager
    def historical_operands(self,value):
        self.need(type(value) is str and len(value.encode()) <= MAX_CELL_BYTES, 'Stored source/job JSON is unavailable or oversized.')
        self.inputs.check()
        raw='{"value":'+value+'}'
        with self.inputs.operands(('source-strict-wrapper',self.historical_operands.__wrapped__.__code__),raw,self.v.strict_loads, share_document=True) as values:
            self.need(set(values.keys()) == {'value'}, 'Stored JSON contains trailing fields outside its value.')
            # Match json()'s existing post-wrapper check before encoding.
            self.inputs.check()
            # Encoding is a required pure validation, not an output or a
            # future operand. Do not retain the discarded wrapper string as a
            # third arena entry. It runs after the same wrapper/phase checks.
            values.evaluate(lambda:self.v.canonical(values.value()))
            yield values

    def transfer(self):
        return self.r._dependency(self.conn,'pm62_sources_transfer','memory_v62_transfer.py')

    def need(self, value, message):
        self.r.need(value, 'SOURCE_INSPECTION_INCOMPLETE', message)

    def integer(self, value, minimum=0):
        self.need(type(value) is int and minimum <= value <= 2**53, 'Stored source/job integer is invalid.')

    def json(self, value):
        if self.inputs is None:
            self.need(type(value) is str and len(value.encode()) <= MAX_CELL_BYTES, 'Stored source/job JSON is unavailable or oversized.')
            wrapper=self.v.strict_loads('{"value":'+value+'}')
            self.need(set(wrapper) == {'value'}, 'Stored JSON contains trailing fields outside its value.')
            self.v.canonical(wrapper)
            return wrapper['value']
        # Same decoder and same wrapper as historical_operands; no eager
        # canonicalization before the original trailing-field refusal.
        with self.historical_operands(value) as values:
            if self.private:
                return values.item(('value',))
            return values._cell().export(('value',))

    def sha(self, value):
        self.need(type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None, 'Stored source/job digest is invalid.')

    def rows(self, sql, args, limit):
        self.c.remaining()
        inputs=self.inputs
        rows = inputs._bounded(sql,args,limit) if inputs is not None else [dict(row) for row in self.conn.execute(sql+' LIMIT ?', (*args, limit+1))]
        self.need(len(rows) <= limit, 'Historical source/job inventory exceeds the bounded reader; no truncated success.')
        self.proof.append(rows)
        return rows

    @staticmethod
    def empty_jobs():
        return {'inventory_complete':False, 'expected_count':None, 'observed_count':None, 'items':[], 'state_counts':{},
                'stored_states_only':True, 'derived_effects_verified':False, 'follow_up_complete':False,
                'provider_identity_verified':False}

    def receipt(self, receipt_id):
        out = {'receipt_id':receipt_id, 'status':'unresolved', 'historical_commit_state':'unknown',
               'historical_operation_only':True, 'applies_to_active_request':False, 'may_resend':False,
               'receipt_authenticated':False, 'source_records_complete':False, 'source_records':[],
               'jobs':self.empty_jobs(), 'reason':'receipt_unavailable_or_not_owned'}
        row = self.r._one(self.conn,'SELECT * FROM pm_commits WHERE receipt_id=?', (receipt_id,))
        # Only the requested public ID is echoed for absent or foreign history.
        if row is None:
            self.proof.append({'receipt_id':receipt_id, 'available':False})
            return out
        row = dict(row)
        if not (row['owner_key'] == self.owner and row['task_run_id'] == self.task['task_run_id']
                and row['store_epoch'] == self.r.r['store_epoch']):
            self.proof.append({'receipt_id':receipt_id, 'available':False})
            return out
        self.proof.append(row)
        try:
            self.need(row['operation_type'] == 'commit_memory', 'Only original R7 source-commit receipts are supported.')
            self.v.uuid_field(row['operation_id'], 'stored source operation UUID');self.sha(row['request_sha256'])
            self.integer(row['committed_at_ms'])
            result, validation = self.json(row['result_json']), self.json(row['validation_manifest_json'])
            self.need(type(result) is dict and type(validation) is dict, 'Receipt result/validation is not structured.')
            self.need(type(result.get('api_version')) is int and result['api_version'] == 1
                      and result.get('operation_id') == row['operation_id'] and result.get('receipt_id') == receipt_id
                      and result.get('project_id') == self.r.r['project_id'] and result.get('store_epoch') == row['store_epoch']
                      and result.get('durable_committed') is True and result.get('commit_state') == 'committed',
                      'Stored receipt envelope does not authenticate its exact historical operation.')
            scope = self.json(self.task['scope_json'])
            self.need(self.r._json_equal(validation.get('scope'), scope), 'Receipt scope differs from the inspected task scope.')
            context = self.r._one(self.conn,'SELECT * FROM pm_contexts WHERE context_id=?', (row['context_id'],))
            self.need(context is not None, 'Original source context is unavailable.')
            context = dict(context);self.proof.append(context)
            self.integer(context['context_generation']);self.integer(context['selector_version'],1)
            self.need(context['task_run_id'] == self.task['task_run_id'] and context['store_epoch'] == row['store_epoch']
                      and self.r._json_equal(self.json(context['scope_json']), scope)
                      and context['scope_sha256'] == self.v.digest(scope)
                      and type(context['required_complete']) is int and context['required_complete'] == 1,
                      'Original source context does not bind the historical task/scope.')
            self.need(self.r._json_equal(validation.get('required_manifest'), self.json(context['required_manifest_json']))
                      and self.r._json_equal(validation.get('selector_version'), context['selector_version'])
                      and validation.get('policy_config_hash') == context['policy_config_hash'],
                      'Source receipt and original context validation differ.')
            required = self.json(context['required_manifest_json'])
            dependencies = self.json(context['dependency_manifest_json'])
            receipt_dependencies = validation.get('dependencies')
            self.need(type(receipt_dependencies) is list and type(dependencies) is list
                      and self.r._json_equal(receipt_dependencies[:len(dependencies)], dependencies),
                      'Source receipt does not preserve original context dependencies.')
            self.manifest(required);self.manifest(dependencies);self.manifest(receipt_dependencies, duplicates=True)
            self.need(context['required_set_hash'] == self.v.digest({'selector_version':context['selector_version'],
                      'policy_config_hash':context['policy_config_hash'],'records':required}),
                      'Original required knowledge manifest hash differs.')
            out.update(receipt_authenticated=True, historical_commit_state='committed', operation_id=row['operation_id'],
                       task_run_id=row['task_run_id'], source_context_generation=context['context_generation'])
            payloads = self.sources(row, result, out)
            self.jobs(row, result, payloads, context, out)
            out.update(status='historical_source_inspected', reason='historical_operation_has_no_current_request_binding')
        except Exception as error:
            self.c.remaining()
            out['reason'] = getattr(error, 'code', 'SOURCE_INSPECTION_INCOMPLETE')
            out['status'] = 'historical_commit_inspection_incomplete' if out['receipt_authenticated'] else 'unresolved'
        return out

    def manifest(self, values, *, duplicates=False):
        self.need(type(values) is list and len(values) <= MAX_RECORDS, 'Historical source dependency manifest is unavailable or oversized.')
        seen = set()
        for ref in values:
            self.c.remaining()
            self.need(type(ref) is dict and set(ref) == {'kind','id','version','payload_sha256','scope_sha256','authority'},
                      'Historical source dependency reference is incomplete.')
            self.integer(ref['version'],1);self.sha(ref['payload_sha256']);self.sha(ref['scope_sha256'])
            key = (ref['kind'],ref['id'],ref['version'])
            self.need(duplicates or key not in seen, 'Historical context dependency is duplicated.');seen.add(key)
            row = self.version(key)
            self.need(row is not None, 'Historical context dependency revision is missing.')
            row = dict(row);self.proof.append(row)
            if not self.private:
                payload = self.json(row['payload_json'])
                self.need(self.digest_cell(row['payload_json'],payload) == row['payload_sha256'] == ref['payload_sha256']
                          and payload.get('kind') == ref['kind'] and payload.get('id') == ref['id']
                          and type(payload.get('version')) is int and payload['version'] == ref['version']
                          and self.digest_cell(row['payload_json'],payload.get('scope'),'scope') == ref['scope_sha256'] and payload.get('authority') == ref['authority'],
                          'Historical context dependency differs from its exact immutable revision.')
                continue
            with self.historical_operands(row['payload_json']) as values:
                def field(name):
                    return values.item(('value',)).get(name)
                def sha(mode,produce):
                    # Preserve each original digest_cell deadline check.
                    self.inputs.check()
                    return values.facet(('payload-digest',mode,self.v.digest),produce)
                self.need(sha('value',lambda:self.v.digest(values.item(('value',)))) == row['payload_sha256'] == ref['payload_sha256']
                          and field('kind') == ref['kind'] and field('id') == ref['id']
                          and type(field('version')) is int and values.item(('value','version')) == ref['version']
                          and sha('scope',lambda:self.v.digest(field('scope'))) == ref['scope_sha256'] and field('authority') == ref['authority'],
                          'Historical context dependency differs from its exact immutable revision.')

    def sources(self, receipt, result, out):
        records = result.get('data', {}).get('records')
        self.need(type(records) is list and 1 <= len(records) <= MAX_RECORDS, 'Source result inventory is unavailable or oversized.')
        versions = self.rows('SELECT * FROM pm_versions WHERE operation_id=? ORDER BY kind,record_id,version',
                             (receipt['operation_id'],), MAX_RECORDS)
        events = self.rows('SELECT * FROM pm_changes WHERE receipt_id=? ORDER BY ordinal', (receipt['receipt_id'],), MAX_RECORDS)
        self.need(len(versions) == len(records) == len(events), 'Receipt, immutable sources and source events differ in count.')
        indexed = {};payloads = []
        for version in versions:
            self.c.remaining();payload = self.json(version['payload_json']);self.sha(version['payload_sha256'])
            self.need(type(payload) is dict and payload.get('kind') == version['kind'] and payload.get('id') == version['record_id']
                      and type(payload.get('version')) is int and payload['version'] == version['version']
                      and self.v.digest(payload) == version['payload_sha256'], 'Immutable source bytes/hash/identity differ.')
            self.need(self.r._json_equal(self.json(version['author_json']), self.actor)
                      and self.r._json_equal(self.json(version['provenance_json']), payload.get('provenance'))
                      and self.r._json_equal(self.json(version['evidence_json']), payload.get('evidence_refs', []))
                      and self.r._json_equal(self.json(version['supersedes_json']), payload.get('supersedes', [])),
                      'Immutable source provenance or original author differs.')
            self.need(payload.get('scope', {}).get('project_id') == self.r.r['project_id'], 'Source project differs.')
            key = (version['kind'], version['record_id'], version['version']);indexed[key] = (version, payload)
        seen = set()
        for ordinal, (record, event) in enumerate(zip(records, events)):
            self.c.remaining()
            self.need(type(record) is dict and set(record) == {'kind','id','version','payload_sha256','authority','status'},
                      'Source receipt record fields differ.')
            self.integer(record['version'], 1);key = (record['kind'], record['id'], record['version'])
            self.need(key not in seen and key in indexed, 'Source result repeats or invents a source version.');seen.add(key)
            version, payload = indexed[key]
            self.need(record['payload_sha256'] == version['payload_sha256'] and record['authority'] == payload['authority']
                      and record['status'] == payload['status'], 'Source result hash/status/authority differs.')
            self.need(type(event['ordinal']) is int and event['ordinal'] == ordinal
                      and (event['kind'], event['record_id'], event['record_version']) == key
                      and self.r._json_equal(self.json(event['after_scope_json']), payload['scope'])
                      and event['action'] in {'created','updated','accepted','rejected','deleted','superseded','scope_changed'},
                      'Source event does not identify the exact source version.')
            previous = None
            if record['version'] > 1:
                old = self.one('SELECT * FROM pm_versions WHERE kind=? AND record_id=? AND version=?', (*key[:2], record['version']-1))
                self.need(old is not None, 'Source predecessor revision is unavailable.')
                old = dict(old);self.proof.append(old);previous = self.json(old['payload_json'])
                self.need(self.v.digest(previous) == old['payload_sha256'], 'Source predecessor bytes differ.')
            before_scope = self.json(event['before_scope_json']) if event['before_scope_json'] is not None else None
            event_data = self.json(event['event_json'])
            self.need(self.r._json_equal(before_scope, previous['scope'] if previous else None)
                      and self.r._json_equal(event_data, {'supersedes':payload.get('supersedes', []),'reason':payload.get('reason')})
                      and type(event['required_impact']) is int and event['required_impact'] in (0,1)
                      and bool(event['required_impact']) == (self.c._required_candidate(payload) or bool(previous and self.c._required_candidate(previous))),
                      'Source event does not match original scope/provenance/required impact.')
            action = event['action']
            self.need((action == 'created') == (record['version'] == 1), 'Source event creation/version relation differs.')
            if action == 'scope_changed':
                self.need(previous is not None and not self.r._json_equal(previous['scope'], payload['scope']), 'Scope-change event has no changed scope.')
            elif previous is not None:
                self.need(self.r._json_equal(previous['scope'], payload['scope']), 'Changed source scope lacks its scope-change event.')
            expected_status = {'deleted':{'deleted'}, 'superseded':{'superseded'}, 'accepted':{'accepted','approved'}, 'rejected':{'rejected','retired'}}
            if action in expected_status:self.need(payload['status'] in expected_status[action], 'Source event action/status relation differs.')
            head = self.one('SELECT * FROM pm_records WHERE kind=? AND record_id=?', key[:2])
            self.need(head is not None, 'Current source head is unavailable.');head = dict(head);self.proof.append(head)
            self.integer(head['current_version'], record['version'])
            current = head['current_version'] == record['version']
            current_row = self.one('SELECT * FROM pm_versions WHERE kind=? AND record_id=? AND version=?', (*key[:2], head['current_version']))
            self.need(current_row is not None, 'Current head revision is missing.')
            current_row = dict(current_row);self.proof.append(current_row);current_payload = self.json(current_row['payload_json'])
            current_scope = current_payload.get('scope', {})
            self.need(self.v.digest(current_payload) == current_row['payload_sha256'] == head['payload_sha256']
                      and current_payload.get('kind') == key[0] and current_payload.get('id') == key[1]
                      and type(current_payload.get('version')) is int and current_payload['version'] == head['current_version']
                      and current_payload.get('status') == head['status'] and current_payload.get('authority') == head['authority']
                      and self.v.digest(current_scope) == head['scope_sha256']
                      and self.r._json_equal(self.json(head['scope_json']), current_scope)
                      and all(head[column] == current_scope.get(field) for column,field in (
                          ('scope_level','level'),('scope_task_id','task_id'),('scope_worktree_id','worktree_id'),('scope_branch_ref','branch_ref')))
                      and type(head['required_candidate']) is int and head['required_candidate'] in (0,1)
                      and bool(head['required_candidate']) == self.c._required_candidate(current_payload)
                      and (head['deleted_at_ms'] is not None) == (current_payload['status'] == 'deleted'),
                      'Current source head and immutable current revision differ.')
            if current:self.need(head['payload_sha256'] == version['payload_sha256'], 'Current source head hash differs.')
            payloads.append(payload)
            out['source_records'].append({k:record[k] for k in ('kind','id','version','payload_sha256')} | {'current_head_match':current})
        self.need(type(result['data'].get('snapshot_change_id')) is int
                  and result['data']['snapshot_change_id'] == events[-1]['change_id'], 'Source receipt high-water event differs.')
        out['source_records_complete'] = True
        return payloads

    def jobs(self, receipt, result, payloads, context, out):
        expected = {('embedding', p['kind'], p['id'], p['version']):p for p in payloads if p['status'] not in {'deleted','superseded'}}
        expected_count = len(expected)+2
        out['jobs']['expected_count'] = expected_count
        jobs = self.rows('SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY kind,job_id', (receipt['receipt_id'],), MAX_JOBS)
        out['jobs']['observed_count'] = len(jobs)
        listed = result.get('follow_up', {}).get('job_ids')
        self.need(type(listed) is list and len(listed) == len(set(listed)) == expected_count
                  and set(listed) == {j['job_id'] for j in jobs} and len(jobs) == expected_count,
                  'The complete original follow-up inventory is missing, duplicated or enlarged.')
        keys = set();items = [];counts = {}
        for job in jobs:
            self.c.remaining();self.v.uuid_field(job['job_id'], 'stored job UUID')
            self.need(job['store_epoch'] == self.r.r['store_epoch'], 'Job belongs to a different epoch.')
            target, payload = self.json(job['target_json']), self.json(job['payload_json'])
            self.need(type(target) is dict and type(payload) is dict and self.v.digest(payload) == job['input_sha256']
                      and self.v.digest({'kind':job['kind'],'target':target,'payload':payload,'receipt':receipt['receipt_id']}) == job['dedupe_key'],
                      'Stored job target/input identity differs.')
            if job['kind'] == 'embedding':
                self.need(set(target) == {'kind','id','version','input_sha256','provider'} and type(target['version']) is int,
                          'Embedding target is incomplete.')
                key = ('embedding',target['kind'],target['id'],target['version'])
                self.need(key in expected, 'Embedding job does not target an expected original source.')
                text = self.c._embedding_input(expected[key])
                self.need(self.r._json_equal(payload, {'text':text}) and target['input_sha256'] == self.v.digest(text.encode())
                          and type(target['provider']) is dict, 'Embedding input does not match exact immutable source.')
            elif job['kind'] == 'projection_refresh':
                key = ('projection_refresh',)
                self.need(target == {'target':'INDEX.md'} and set(payload) == {'revision'}, 'Projection target differs.')
                self.integer(payload['revision'])
            elif job['kind'] == 'continuity_delivery':
                key = ('continuity_delivery',)
                self.need(target == {'task_run_id':self.task['task_run_id']}
                          and payload.get('task_run_id') == self.task['task_run_id']
                          and payload.get('host_session_key') == self.actor['host_session_key']
                          and payload.get('agent_id') == self.actor['agent_id']
                          and type(payload.get('context_generation')) is int and payload['context_generation'] == context['context_generation']
                          and payload.get('reason') == 'source_commit' and payload.get('durable_receipt_id') == receipt['receipt_id']
                          and self.r._json_equal(payload.get('scope'), self.json(context['scope_json']))
                          and type(payload.get('causal_change_id')) is int and payload['causal_change_id'] == result['data']['snapshot_change_id'],
                          'Continuity target is not the original task/source receipt.')
            else:self.need(False, 'Unexpected job kind in a source receipt.')
            self.need(key not in keys, 'Follow-up target is duplicated.');keys.add(key)
            self.need(job['state'] in {'queued','running','retry_wait','blocked','succeeded','obsolete','failed','cancelled'}, 'Unknown stored job state.')
            for field in ('attempts','claim_generation','available_at_ms'):self.integer(job[field])
            self.integer(job['max_attempts'],1)
            if job['claim_expires_at_ms'] is not None:self.integer(job['claim_expires_at_ms'])
            items.append({k:job[k] for k in ('job_id','kind','state','attempts','claim_generation','claim_expires_at_ms','available_at_ms')} | {'target':copy.deepcopy(target)})
            counts[job['state']] = counts.get(job['state'],0)+1
        self.need(keys == set(expected) | {('projection_refresh',),('continuity_delivery',)}, 'Expected follow-up target inventory is incomplete.')
        out['jobs'].update(inventory_complete=True,items=items,state_counts=counts)

    def reservations(self, selected):
        result = []
        for action in selected['actions'] if selected else []:
            reserved = action['reservation']['action']
            if reserved['action_type'] != 'source_operation':continue
            rows = self.rows('SELECT receipt_id,owner_key,operation_id,operation_type,task_run_id,store_epoch FROM pm_commits WHERE operation_id=? AND store_epoch=? ORDER BY receipt_id',
                             (reserved['original_operation_id'], self.r.r['store_epoch']), 16)
            transfer=self.transfer()
            rows=[row for row in rows if transfer.is_authorized_origin(self.r,self.conn,selected['ref']['id'],row['owner_key'],row['task_run_id'])]
            observation={'action_id':action['action_id'], 'original_operation_id':reserved['original_operation_id'],
                         'applies_to_active_request':False, 'may_resend':False,
                         'status':'receipt_not_observed','reason':'reserved_source_has_not_committed'}
            if rows:
                binding=self.one('SELECT * FROM pm_request_bindings WHERE task_run_id=? AND active_request_id=?',
                    (self.task['task_run_id'],selected['ref']['id']))
                _,payload=self.c._head_readonly(self.conn,'task',selected['ref']['id'])
                observations=[inspect_bound_source(self.r,self.conn,self.task,dict(binding),payload,action,row['receipt_id']) for row in rows]
                observation.update(observations=observations,status='source_inspected',
                    applies_to_active_request=any(x['applies_to_active_request'] for x in observations),
                    reason='exact_source_reservation_observed')
            result.append(observation)
        return result


def inspect(control, conn, task, selected):
    reader = Inspection(control, conn, task)
    observations = [reader.receipt(value) for value in control.r.get('source_receipt_ids', [])]
    reservations = reader.reservations(selected)
    return {'source_observations':observations, 'source_reservation_observations':reservations,
            'source_diagnostics_complete':bool(observations) and all(x['receipt_authenticated'] and x['source_records_complete'] and x['jobs']['inventory_complete'] for x in observations),
            'source_diagnostics_scope':'historical_and_exact_current_request_operations',
            'required_jobs_observed':all(all(y['jobs']['inventory_complete'] for y in x.get('observations',[])) for x in reservations)}, reader.v.digest(reader.proof)


def prepare_effects(control):
    """Prepare bounded projection bytes outside durable ownership."""
    path=control.c.directory/'INDEX.md'
    result={'available':False}
    configuration=control.c.directory/'config.yaml'
    before_config=configuration.stat()
    control.need(before_config.st_size<=65536,'CONTEXT_INCOMPLETE','Configuration exceeds bounded source proof.')
    config_sha=control.v.digest(configuration.read_bytes())
    interface=control.v.read_interface(configuration);embedding=control.c.L.embed_config(str(control.c.directory))
    from urllib.parse import urlsplit,urlunsplit
    parsed=urlsplit(embedding['endpoint']);extra=interface.get('embeddings') or {}
    identity={'model_id':embedding['model'],'model_revision':extra.get('model_revision'),
        'endpoint':urlunsplit((parsed.scheme,parsed.netloc.rsplit('@',1)[-1],parsed.path,'','')),
        'dimension':extra.get('dimension'),'encoding':'f32le',
        'config_generation':control.v.digest({'model':embedding['model'],'endpoint':embedding['endpoint'],'policy':extra})}
    after_config=configuration.stat();signature=lambda st:(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
    control.need(signature(before_config)==signature(after_config),'STALE_EVIDENCE','Configuration changed while inspecting provider contract.')
    configured={'identity':identity,'config_sha256':config_sha,
        'policy_config_hash':control.v.digest({k:v for k,v in interface.items() if k not in {'logging','context','jobs','runtime_attestation'}}),
        'embeddings_enabled':embedding['mode']!='off' and (interface.get('jobs') or {}).get('enabled',True) is not False,
        'signature':signature(after_config)}
    try:
        before=path.stat()
        control.need(before.st_size<=4*1024*1024,'CONTEXT_INCOMPLETE','Projection exceeds bounded proof reader.')
        raw=path.read_bytes();after=path.stat()
        signature=lambda st:(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
        control.need(signature(before)==signature(after),'STALE_EVIDENCE','Projection changed while reading.')
        config=control.c.L.index_config(str(control.c.directory))
        result={'available':True,'path':str(path),'signature':signature(after),'content_sha256':control.v.digest(raw),'config':config}
    except OSError:pass
    result['provider_contract']=configured
    result['continuity_inbox']={}
    try:
        with control.c.connection(plane='continuity',maintenance=True) as conn:
            control.c._assert_continuity(conn)
            rows=conn.execute('SELECT * FROM pm_delivery_inbox WHERE task_run_id=? AND store_epoch=? ORDER BY applied_at_ms DESC LIMIT 2048',
                (control.r['task_run_id'],control.r['store_epoch'])).fetchall()
            result['continuity_inbox']={row['delivery_id']:dict(row) for row in rows}
    except OSError:pass
    control.c.remaining()
    return result


def _content_matches(control,content,expected):
    if type(expected) is dict:
        return type(content) is dict and all(k in content and _content_matches(control,content[k],v) for k,v in expected.items())
    return control._json_equal(content,expected)


def by_the_person(control,vm,version):
    """8.1.0: True for the receipt of a click the person made in the control panel on exactly the version before."""
    approval,before=vm.get('approval'),vm.get('before')
    return bool(vm.get('person_review') is True and vm.get('project_id')==control.r['project_id']
                and type(approval) is dict and approval.get('approved') is True and approval.get('method')=='control_panel'
                and type(before) is dict and before.get('version')==version-1)


def later_versions(control,conn,reader,payload,ref,key,head):
    """Who wrote each later version of a saved record, 'request' or 'person'; None when anything else changed it.

    8.0.4: a request may save one record more than once (a status record that moves on with the work). Its earlier
    save is then no longer the record's current version, by the request's own doing: the latest save carries the proof
    and is checked like every save. Such a version must come from a source save that an authorized run made atomically
    under this request.
    8.1.0: the person may change a memory in the control panel at any time: correct it, tick it off, delete it, answer
    a proposal, put it back. That is their decision about the memory and takes nothing from the work of the request
    that saved it. The save keeps its proof, so the request completes as it is; saving the record again to complete
    would undo what the person did. Such a version must come from a click on exactly the version before it.
    Anything else that changed the record gives None, and the save is no longer proof of anything."""
    current=head['current_version']
    if type(current) is not int or current<=key[2] or current-key[2]>MAX_RECORDS:return None
    transfer=reader.transfer();later=[]
    for version in range(key[2]+1,current+1):
        control.c.remaining()
        row=reader.one('SELECT * FROM pm_versions WHERE kind=? AND record_id=? AND version=?',(key[0],key[1],version))
        if row is None:return None
        commit=reader.one('SELECT * FROM pm_commits WHERE operation_id=?',(row['operation_id'],))
        if commit is None:return None
        commit=dict(commit)
        if commit['store_epoch']!=control.r['store_epoch'] or commit['operation_type'] not in {'commit_memory','promote_task_checkpoint','person_review'}:return None
        vm=reader.json(commit['validation_manifest_json'])
        if type(vm) is not dict:return None
        events=reader.rows('SELECT * FROM pm_changes WHERE receipt_id=? AND kind=? AND record_id=? AND record_version=?',
                           (commit['receipt_id'],key[0],key[1],version),2)
        if len(events)!=1:return None
        if commit['operation_type']=='person_review':
            if not by_the_person(control,vm,version):return None
            later.append('person');continue
        if not transfer.is_authorized_origin(control,conn,payload['id'],commit['owner_key'],commit['task_run_id']):return None
        bound=vm.get('active_request_ref');manifest=vm.get('source_manifest')
        if not (vm.get('source_integration') is True and vm.get('business_write_authorized') is True
                and type(bound) is dict and bound.get('id')==ref['id'] and type(manifest) is list
                and any(type(x) is dict and (x.get('kind'),x.get('id'),x.get('version'))==(key[0],key[1],version) for x in manifest)):
            return None
        if reader.json(events[0]['event_json']).get('action_id')!=vm.get('action_id'):return None
        later.append('request')
    return later


def erased_by_the_person(control,reader,head,payload,key):
    """8.1.0: True when the words of this record were erased for good (memory_v70_person_review.erase): the mark on its
    current version, and the receipt of the erasing for exactly that version. What was saved can't be compared any
    more then, by the person's own decision; the ids, versions, statuses and dates still are."""
    review=(payload.get('provenance') or {}).get('review') or {}
    if review.get('erased') is not True or payload.get('status')!='deleted':return False
    for event in reader.rows('SELECT * FROM pm_changes WHERE kind=? AND record_id=? AND record_version=?',(key[0],key[1],head['current_version']),8):
        commit=reader.one('SELECT * FROM pm_commits WHERE receipt_id=?',(event['receipt_id'],))
        if commit is None or commit['operation_type']!='person_erase' or commit['store_epoch']!=control.r['store_epoch']:continue
        vm=reader.json(commit['validation_manifest_json'])
        if type(vm) is dict and vm.get('person_erase') is True and vm.get('project_id')==control.r['project_id']:return True
    return False


def inspect_bound_source(control,conn,task,binding,payload,action,receipt_id,require_complete=False):
    """Fresh bounded source/effect predicate shared by recovery and completion.

    Receipts without an atomic M2 manifest remain historical diagnostics. A known
    commit can be returned with incomplete follow-up, never with resend authority.
    """
    # The existing phase owns cells and interpretation, not successful proofs.
    # Every invocation below reevaluates the entire independent predicate.
    reader=Inspection(control,conn,task,private=True);v,c=control.v,control.c
    out={'receipt_id':receipt_id,'receipt_authenticated':False,'source_records_complete':False,
         'source_records':[],'applies_to_active_request':False,'historical_operation_only':True,
         'historical_commit_state':'unknown','may_resend':False,'status':'unresolved',
         'verified_outputs':[],'jobs':reader.empty_jobs(),'reason':'receipt_unavailable_or_not_owned'}
    if 'reservation' not in action:
        action=dict(action);stored=v.strict_loads(action['evidence_json'])
        reservation=stored['reservation']
    else:reservation=action['reservation']
    original=reservation['action']
    row=reader.one('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt_id,))
    if row is None:return out
    row=dict(row)
    transfer=reader.transfer()
    if not (transfer.is_authorized_origin(control,conn,payload['id'],row['owner_key'],row['task_run_id']) and row['store_epoch']==control.r['store_epoch']):return out
    accepted_task=reader.inputs._task(row['task_run_id']) if reader.inputs is not None else control._one(conn,'SELECT * FROM pm_task_runs WHERE task_run_id=?', (row['task_run_id'],))
    if accepted_task is None:return out
    reader.actor={k:accepted_task[k] for k in ('host_session_key','agent_id','task_run_id')}
    try:
        reader.need(row['operation_type'] in {'commit_memory','promote_task_checkpoint'} and row['operation_id']==original['original_operation_id'],
                    'Receipt does not identify the original reserved source operation.')
        vm=reader.json(row['validation_manifest_json']);result=reader.json(row['result_json'])
        reader.need(vm.get('project_id')==control.r['project_id'] and vm.get('owner')==row['owner_key']
                    and vm.get('source_integration') is True and vm.get('business_write_authorized') is True
                    and vm.get('action_id')==original['action_id'],'Missing exact atomic request/action source manifest.')
        ref=vm.get('active_request_ref');current=control._ref(binding,payload,task['input_revision'])
        reader.need(type(ref) is dict and set(ref)==set(current),'Source intent binding is malformed.')
        for key in ('intent_revision','record_version','binding_revision','input_revision'):reader.integer(ref[key],0 if key=='input_revision' else 1)
        _,accepted=control.c._head_readonly(conn,'task',ref['id'],ref['record_version'])
        reader.need(accepted is not None and accepted['content']['request']['intent_revision']==ref['intent_revision'],
                    'Original source acceptance request revision is missing.')
        rb=vm.get('request_binding',{});body=accepted['content']['request']
        reader.need(ref['id']==reservation['active_request_id'] and ref['intent_revision']==reservation['creating_intent_revision']
                    and rb.get('reservation_sha256')==action['payload_sha256']
                    and all(control._json_equal(rb.get(k),original[k]) for k in ('output_refs','condition_refs'))
                    and all(control._json_equal(rb.get(k),body[k]) for k in ('workflow_id','date_scope','scope')),
                    'Source receipt weakened the original request reservation.')
        out.update(receipt_authenticated=True,historical_commit_state='committed',operation_id=row['operation_id'])
        # Selection and an explicitly classified no-change message do not alter
        # immutable output meaning. Current dispatch still requires a fresh
        # binding/context; this reader authorizes no write or resend.
        applies=all(control._json_equal(ref[k],current[k]) for k in ('id','intent_revision'))
        if row['task_run_id']!=task['task_run_id']:
            links=transfer.chain(control,conn,task['task_run_id'],payload['id'])
            handed=next((x['source_ref'] for x in links if x['source_run']==row['task_run_id']),None)
            applies=bool(handed and all(control._json_equal(ref[k],handed[k]) for k in ('id','intent_revision'))
                and handed['record_version']>=ref['record_version']+1 and ref['id']==current['id'] and ref['intent_revision']==current['intent_revision'])
        out.update(applies_to_active_request=applies,historical_operation_only=not applies)
        manifest=vm.get('source_manifest');records=result.get('records')
        reader.need(type(manifest) is list and 1<=len(manifest)<=MAX_RECORDS and control._json_equal(manifest,records),
                    'Exact business source manifest missing or inconsistent.')
        context=reader.one('SELECT * FROM pm_contexts WHERE context_id=?',(row['context_id'],))
        reader.need(context is not None and context['task_run_id']==row['task_run_id'] and context['store_epoch']==row['store_epoch']
                    and context['context_generation']==vm['context_generation'] and context['active_request_id']==ref['id']
                    and context['intent_revision']==ref['intent_revision'] and context['input_revision']==ref['input_revision']
                    and context['request_binding_revision']==ref['binding_revision'], 'Source context does not bind accepted current intent.')
        reader.need(control._json_equal(reader.json(context['required_manifest_json']),vm.get('required_manifest')),
                    'Required context manifest differs from accepted source receipt.')
        reader.manifest(vm['required_manifest']);reader.manifest(vm.get('dependencies'),duplicates=True)
        versions=reader.rows('SELECT * FROM pm_versions WHERE operation_id=? ORDER BY kind,record_id,version',(row['operation_id'],),MAX_RECORDS+1)
        events=reader.rows('SELECT * FROM pm_changes WHERE receipt_id=? ORDER BY ordinal',(receipt_id,),MAX_RECORDS+1)
        version_rows={(x['kind'],x['record_id'],x['version']):x for x in versions}
        inputs=reader.inputs
        if inputs is not None:
            inputs.add_versions(versions)
            inputs.prefetch_heads([(r['kind'],r['id']) for r in records if type(r) is dict and 'kind' in r and 'id' in r])
        by_key={};source_keys=set();replaced={};persons={};wiped=set()
        for record in records:
            c.remaining();reader.need(type(record) is dict and set(record)=={'kind','id','version','payload_sha256','authority','status'},'Source reference fields differ.')
            reader.integer(record['version'],1);key=(record['kind'],record['id'],record['version']);reader.need(key not in source_keys,'Duplicate source revision.');source_keys.add(key)
            version=version_rows.get(key)
            reader.need(version is not None and version['operation_id']==row['operation_id'],'Source revision is not from the exact operation.')
            source=reader.json(version['payload_json'])
            head,current_payload=c._head_readonly(conn,*key[:2])
            reader.need(head is not None and current_payload is not None,'Required saved source is no longer the current exact version.')
            if erased_by_the_person(control,reader,head,current_payload,key):wiped.add(key[:2])
            reader.need(reader.digest_cell(version['payload_json'],source)==version['payload_sha256']
                        and (version['payload_sha256']==record['payload_sha256'] or key[:2] in wiped)
                        and all(control._json_equal(source.get(k),record[k]) for k in ('kind','id','version','authority','status'))
                        and control._json_equal(reader.json(version['author_json']),reader.actor), 'Source bytes, version or actor differ.')
            changed={'kind':key[0],'id':key[1],'version':key[2],'current_version':head['current_version']}
            if head['current_version']!=key[2]:
                # 8.0.4: the request saved this record again later. The latest save carries the proof and is checked
                # on its own. 8.1.0: when only the person changed it since, this save is the latest and keeps its proof.
                # Anything else that changed the record still fails here, as before.
                later=later_versions(control,conn,reader,payload,ref,key,head)
                reader.need(later is not None,'Required saved source is no longer the current exact version.')
                if 'request' in later:replaced[key[:2]]=changed
                else:persons[key[:2]]={**changed,'status':head['status'],**({'erased':True} if key[:2] in wiped else {})}
            elif key[:2] in wiped:
                persons[key[:2]]={**changed,'status':head['status'],'erased':True}
            else:
                reader.need(head['payload_sha256']==record['payload_sha256'] and (head['deleted_at_ms'] is not None)==(source['status']=='deleted'),
                            'Required saved source is no longer the current exact version.')
            matching=(inputs._multiplicities(events,('kind','record_id','record_version')).get(key,[])
                      if inputs is not None else [e for e in events if (e['kind'],e['record_id'],e['record_version'])==key])
            reader.need(len(matching)==1,'Source event is missing or duplicated.')
            event=matching[0];event_body=reader.json(event['event_json'])
            reader.need(event_body.get('action_id')==original['action_id'] and control._json_equal(event_body.get('active_request_ref'),ref)
                        and control._json_equal(reader.json(event['after_scope_json']),source['scope']), 'Source event lacks atomic request/action binding.')
            by_key[key[:2]]=source;out['source_records'].append(copy.deepcopy(record))
        changed=result.get('changed_requests');reader.need(type(changed) is list and len(changed)==1
            and changed[0]['id']==ref['id'] and changed[0]['intent_revision']==ref['intent_revision']
            and type(changed[0]['record_version']) is int and changed[0]['record_version']==ref['record_version']+1,
            'Atomic source progress revision is missing or changed.')
        request_key=('task',ref['id'],changed[0]['record_version'])
        reader.need({(x['kind'],x['record_id'],x['version']) for x in versions}==source_keys|{request_key}
                    and len(versions)==len(source_keys)+1,'Business sources and exact atomic request progress do not form the complete source set.')
        reader.need({(x['kind'],x['record_id'],x['record_version']) for x in events}==source_keys|{request_key}
                    and len(events)==len(source_keys)+1 and [x['ordinal'] for x in events]==list(range(len(events)))
                    and result.get('snapshot_change_id')==events[-1]['change_id'],
                    'Receipt source event inventory is incomplete or differs from its high-water mark.')
        mapping=vm.get('output_records');reader.need(type(mapping) is dict and set(mapping)==set(original['output_refs']), 'Output mapping is incomplete.')
        for output,refs in mapping.items():
            reader.need(type(refs) is list and 1<=len(refs)<=64,'Output source mapping is missing or oversized.')
            seen=set()
            for mapped in refs:
                reader.need(type(mapped) is dict and set(mapped)=={'kind','id'},'Mapped output identity differs.')
                key=(mapped['kind'],mapped['id']);reader.need(key not in seen and key in by_key,'Mapped source missing or duplicated.');seen.add(key)
                reader.need(key in wiped or _content_matches(control,by_key[key]['content'],original['expected']['outputs'][output]),
                            'Exact saved output does not satisfy captured content predicates.')
        out['source_records_complete']=True
        expected=vm.get('expected_jobs');jobs=reader.rows('SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY kind,job_id',(receipt_id,),MAX_JOBS)
        provider=vm.get('provider_contract');reader.need(type(provider) is dict and set(provider)=={'identity','embeddings_enabled','blocked_allowed','config_sha256','policy_config_hash'},'Pinned provider contract is missing.')
        reader.need(type(provider['embeddings_enabled']) is bool and type(provider['blocked_allowed']) is bool,'Provider completion policy must be exact booleans.')
        reader.sha(provider['config_sha256']);reader.sha(provider['policy_config_hash'])
        current_config=getattr(control,'source_effect_snapshot',{}).get('provider_contract',{})
        reader.need(all(control._json_equal(current_config.get(k),provider[k]) for k in ('identity','config_sha256','policy_config_hash','embeddings_enabled')),
                    'Pinned provider identity/configuration differs from independently read current configuration.')
        receipt_conditions=[x for x in reservation['captured_conditions'] if x['validator']=='receipt_complete']
        disabled_allowed=bool(receipt_conditions) and all(x.get('expected',{}).get('embeddings')=='disabled_allowed' for x in receipt_conditions)
        if not receipt_conditions:               # 8.0.1: a tidy-up pass's record, as at its save (memory_v62_commit)
            from memory_v801_tidy_up import blocked_vectors_allowed
            disabled_allowed=blocked_vectors_allowed(original)
        reader.need(provider['blocked_allowed'] is disabled_allowed,'Disabled embedding acceptance differs from original captured conditions.')
        st=(c.directory/'config.yaml').stat()
        reader.need(tuple(current_config['signature'])==(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns),
                    'Provider configuration changed before final stored proof.')
        expected_sources={k for k,p in by_key.items() if p['status'] not in {'deleted','superseded'}}
        count=len(expected_sources)+2;listed=result.get('follow_up',{}).get('job_ids')
        reader.need(type(expected) is list and len(expected)==count and type(listed) is list and len(listed)==len(set(listed))==count
                    and len(jobs)==count and set(listed)=={j['job_id'] for j in jobs}=={e['job_id'] for e in expected},
                    'Complete independently expected follow-up job inventory is missing or enlarged.')
        pins={e['job_id']:e for e in expected};seen=set();items=[];counts={};all_complete=True
        for job in jobs:
            c.remaining();target=reader.json(job['target_json']);data=reader.json(job['payload_json']);pin=pins[job['job_id']]
            actual={'job_id':job['job_id'],'kind':job['kind'],'target':target,'payload':data,'input_sha256':job['input_sha256'],'dedupe_key':job['dedupe_key']}
            # 8.1.0: the text of an erased record is gone from its vector job and from the receipt; all that names them is compared.
            textless=job['kind']=='embedding' and type(target) is dict and (target.get('kind'),target.get('id')) in wiped
            reader.need((control._json_equal({**pin,'payload':None},{**actual,'payload':None}) if textless else control._json_equal(pin,actual)
                        and reader.operand(job['payload_json'],('job-payload-sha',v.digest),lambda:v.digest(data))==job['input_sha256']
                        and reader.operand(job['payload_json'],('job-dedupe-sha',v.digest,job['kind'],job['target_json'],receipt_id),
                            lambda:v.digest({'kind':job['kind'],'target':target,'payload':data,'receipt':receipt_id}))==job['dedupe_key'])
                        and job['store_epoch']==row['store_epoch'],
                        'Follow-up job differs from immutable receipt contract.')
            done=False;effect='unverified'
            if job['kind']=='embedding':
                key=('embedding',target.get('kind'),target.get('id'));reader.need(key[1:] in expected_sources,'Embedding job targets an unexpected source.')
                source=by_key[key[1:]]
                source_raw=version_rows[(source['kind'],source['id'],source['version'])]['payload_json']
                text=reader.operand(source_raw,('embedding-input',type(c)._embedding_input),lambda:c._embedding_input(source))
                reader.need(set(target)=={'kind','id','version','input_sha256','provider'} and type(target['version']) is int
                            and target['version']==source['version'] and control._json_equal(target['provider'],provider['identity'])
                            and (textless or target['input_sha256']==reader.operand(source_raw,('embedding-text-sha',v.digest,type(c)._embedding_input),lambda:v.digest(text.encode())) and control._json_equal(data,{'text':text})),
                            'Embedding source/input/provider identity differs from pinned source contract.')
                if key[1:] in replaced or key[1:] in persons:
                    # 8.0.4: the later save deleted this version's vector (every save does), or the job ran after it and
                    # ended as obsolete. The record's current vector is checked with the save that wrote it. 8.1.0: a
                    # click of the person does the same, and no vector is owed for a version that is not current.
                    done=job['state'] in {'succeeded','obsolete','blocked'} or c._vector_owed(job,provider)
                    effect=('replaced_by_a_later_save' if key[1:] in replaced else 'replaced_by_a_later_change') if done else 'unverified'
                elif job['state']=='blocked' and provider['embeddings_enabled'] is False and provider['blocked_allowed'] is True:
                    done=True;effect='explicit_disabled_contract'
                elif job['state']=='succeeded':
                    vector=c._existing_vector(conn,target,provider['identity'])
                    done=vector is not None;effect='verified_current_vector' if done else 'vector_missing'
                elif c._vector_owed(job,provider):
                    # 8.1.0: no search model on this computer. The save counts; its vector is made once the model is there.
                    done=True;effect='owed_until_this_computer_has_a_search_model';out['vectors_owed']=out.get('vectors_owed',0)+1
            elif job['kind']=='projection_refresh':
                key=('projection_refresh',);reader.need(target=={'target':'INDEX.md'} and set(data)=={'revision'},'Unexpected projection target.')
                proof=getattr(control,'source_effect_snapshot',None)
                if job['state']=='succeeded' and proof and proof['available']:
                    from pathlib import Path
                    st=Path(proof['path']).stat();sig=(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
                    done=tuple(proof['signature'])==sig and c._projection_covers(c.L._index_projection_state(conn),job,proof['config'],proof['content_sha256'])
                    effect='verified_current_projection' if done else 'projection_changed'
            elif job['kind']=='continuity_delivery':
                key=('continuity_delivery',);reader.need(target=={'task_run_id':row['task_run_id']}
                    and data.get('durable_receipt_id')==receipt_id and data.get('action_id')==original['action_id']
                    and control._json_equal(data.get('source_acceptance_ref'),ref)
                    and control._json_equal(data.get('active_request_ref'),result.get('active_request_ref')),
                    'Continuity job does not carry exact accepted request/action identity.')
                ack=reader.json(job['result_json']) if job['result_json'] else {}
                done=job['state'] in {'succeeded','obsolete'} and ack.get('task_run_id')==row['task_run_id'] and ack.get('context_generation')==vm['context_generation'] and ack.get('state') in {'applied','obsolete'}
                effect='durable_inbox_acknowledgement' if done else 'continuity_not_acknowledged'
            else:reader.need(False,'Unexpected follow-up kind.')
            reader.need(key not in seen,'Duplicate expected follow-up target.');seen.add(key)
            all_complete=all_complete and done;counts[job['state']]=counts.get(job['state'],0)+1
            items.append({'job_id':job['job_id'],'kind':job['kind'],'state':job['state'],'effect_verified':bool(done),'effect':effect})
        reader.need(seen=={('embedding',*k) for k in expected_sources}|{('projection_refresh',),('continuity_delivery',)},'Independent complete target set differs.')
        out['jobs'].update(inventory_complete=True,expected_count=count,observed_count=count,items=items,state_counts=counts,
                          stored_states_only=False,provider_identity_verified=True,derived_effects_verified=bool(all_complete),follow_up_complete=bool(all_complete))
        # 8.0.4: a save whose record a later save of this request replaced is accounted for and proves nothing
        # any more; an output is proven only by a save whose records for it are all still current. 8.1.0: or that only
        # the person changed since: they are named, so that nobody saves them again over what the person did.
        if replaced:out['replaced_records']=[replaced[k] for k in sorted(replaced)]
        if persons:out['changed_by_the_person']=[persons[k] for k in sorted(persons)]
        proven=sorted(output for output,refs in mapping.items() if not any((x['kind'],x['id']) in replaced for x in refs))
        out.update(status='verified' if all_complete and applies else 'source_committed_follow_up_pending' if applies else 'historical_bound_operation',
                   reason=('saved_source_replaced_by_a_later_save_of_this_request' if replaced else
                           'saved_source_changed_by_the_person_afterwards' if persons else 'exact_request_source_and_follow_up_verified')
                          if all_complete and applies else 'follow_up_or_current_binding_incomplete',
                   verified_outputs=proven if all_complete and applies else [])
    except Exception as error:
        c.remaining();out['reason']=getattr(error,'code','SOURCE_INSPECTION_INCOMPLETE')
        out['status']='known_commit_evidence_incomplete' if out['receipt_authenticated'] else 'unresolved'
    if require_complete:
        control.need(out['receipt_authenticated'] and out['source_records_complete'] and out['applies_to_active_request'] and out['jobs']['follow_up_complete'],
                     'COMPLETION_EVIDENCE_INCOMPLETE','Exact source, provider, vector and full follow-up inventory are not verified.')
    return out


def verify_completion_effects(control,conn,task,binding,payload,receipt,expected_jobs,*,current_jobs=None):
    """Exact final completion publication proof, with no cross-plane transaction."""
    c,v=control.c,control.v;proof=getattr(control,'source_effect_snapshot',None)
    control.need(type(proof) is dict,'COMPLETION_EVIDENCE_INCOMPLETE','Fresh final publication snapshot is unavailable.')
    reader=Inspection(control,conn,task,private=True)
    ref=control._ref(binding,payload,task['input_revision'])
    jobs=current_jobs if current_jobs is not None else [dict(row) for row in conn.execute('SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY job_id',(receipt['receipt_id'],))]
    control.need(len(jobs)==2 and {j['kind'] for j in jobs}=={'projection_refresh','continuity_delivery'},
                 'COMPLETION_EVIDENCE_INCOMPLETE','Exact final publication job inventory is incomplete.')
    for job in jobs:
        target=control._json_owned(conn,job['target_json']);data=control._json_owned(conn,job['payload_json'])
        control.need(job['state']=='succeeded' and job['store_epoch']==control.r['store_epoch']
            and reader.operand(job['payload_json'],('final-job-payload-sha',v.digest),lambda:v.digest(data))==job['input_sha256']
            and reader.operand(job['payload_json'],('final-job-dedupe-sha',v.digest,job['kind'],job['target_json'],receipt['receipt_id']),
                lambda:v.digest({'kind':job['kind'],'target':target,'payload':data,'receipt':receipt['receipt_id']}))==job['dedupe_key'],
            'COMPLETION_EVIDENCE_INCOMPLETE','Final publication job identity or state differs.')
        if job['kind']=='projection_refresh':
            control.need(proof.get('available') is True and target=={'target':'INDEX.md'},'COMPLETION_EVIDENCE_INCOMPLETE','Final INDEX is unavailable.')
            from pathlib import Path
            st=Path(proof['path']).stat();sig=(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
            control.need(tuple(proof['signature'])==sig and c._projection_covers(c.L._index_projection_state(conn),job,proof['config'],proof['content_sha256']),
                         'COMPLETION_EVIDENCE_INCOMPLETE','Final INDEX/configuration/source revision is no longer verified.')
        else:
            ack=v.strict_loads(job['result_json']) if job['result_json'] else {}
            inbox=proof.get('continuity_inbox',{}).get(job['job_id'])
            control.need(target=={'task_run_id':task['task_run_id']} and data.get('reason')=='request_complete'
                and data.get('durable_receipt_id')==receipt['receipt_id']
                # 6.6.7 (F16): later no-change input keeps a finished request finished.
                and v.load_module('pm62_completion_ref','memory_v62_completion.py').completion_ref_holds(data.get('active_request_ref'),ref)
                and inbox is not None and inbox['payload_sha256']==job['input_sha256'] and inbox['task_run_id']==task['task_run_id']
                and inbox['applied_generation']==task['context_generation'] and ack.get('state')=='applied'
                and all(control._json_equal(ack.get(k),value) for k,value in v.strict_loads(inbox['result_json']).items()),
                'COMPLETION_EVIDENCE_INCOMPLETE','Final continuity acknowledgement is missing or for different request work.')
    return True
