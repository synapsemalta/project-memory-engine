# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Project delivered recovery content without changing internal source evidence.

Only the private recovery coordinator supplies this object. The request manifest
always remains complete. In compact recovery, every required decision and
constraint is still listed, with its summary and any distinct body inline; its
rationale and tags are delivered on demand through expand_records, which returns
the complete record. A package record reference stands for its summary, never
for the full record; expansion remains available. Required-set hashes, manifests
and stored authority contexts are computed from the complete records and are not
changed by this response projection.
"""
import copy
from memory_v65_recovery_store import references

# Fields of required decisions/constraints delivered on demand in compact recovery.
REQUIRED_DETAIL_FIELDS = ('rationale', 'tags')
REQUIRED_KINDS = ('decision', 'constraint')
REQUIRED_REPRESENTATION = 'operative_summary_v1'
# Values stated once in representation.shared when at least two records share them.
SHARED_FIELDS = ('scope', 'provenance_summary', 'authority', 'status', 'current')


def _most_common(values, canonical):
    counts = {}
    for value in values:
        key = canonical(value)
        entry = counts.setdefault(key, [0, value])
        entry[0] += 1
    if not counts:
        return None, 0
    count, value = max(counts.values(), key=lambda entry: entry[0])
    return value, count


def compact_required(items, canonical):
    """Return (items, representation) for compact recovery delivery.

    Lossless: shared scope/provenance stated once, empty lists and derivable
    expansion refs dropped, a body identical to its summary dropped. On demand:
    rationale/tags of decisions and constraints, with their byte counts listed.
    """
    if not isinstance(items, list) or not items:
        return items, None
    shared = {}
    for field in SHARED_FIELDS:
        value, count = _most_common([item.get(field) for item in items if field in item], canonical)
        if count >= 2:
            shared[field] = copy.deepcopy(value)
    compacted = []
    details_bytes = 0
    for original in items:
        item = copy.deepcopy(original)
        for field, value in shared.items():
            if field in item and canonical(item[field]) == canonical(value):
                item.pop(field)
        if item.get('evidence_refs') == []:
            item.pop('evidence_refs')
        if item.get('expansion_ref') == {'kind': item.get('kind'), 'id': item.get('id'), 'version': item.get('version')}:
            item.pop('expansion_ref')
        content = item.get('content')
        if item.get('kind') in REQUIRED_KINDS and isinstance(content, dict):
            omitted = {}
            for field in REQUIRED_DETAIL_FIELDS:
                if field in content:
                    omitted[field] = len(canonical(content.pop(field)).encode('utf-8'))
            if 'body' in content and 'summary' in content and content['body'] == content['summary']:
                content.pop('body')
            if omitted:
                item['details_bytes'] = sum(omitted.values())
                details_bytes += item['details_bytes']
        compacted.append(item)
    representation = {
        'format': REQUIRED_REPRESENTATION,
        'records': len(compacted),
        'shared': shared,
        'details_fields': list(REQUIRED_DETAIL_FIELDS),
        'details_on_demand_bytes': details_bytes,
        'notes': ('Before acting on, changing or contradicting a decision, fetch its full record; changing, replacing '
                  'or deleting one is refused until you do. '
                  'Every required record is listed. A field missing from an item takes its value from shared. '
                  'A body identical to its summary is omitted. details_bytes counts the rationale/tags held back; '
                  'fetch them (the complete record) with '
                  'memory_call operation expand_records, with refs [{kind,id,version}] from these items and this context_id.'),
    }
    return compacted, representation


class ContextProjection:
    def __init__(self,key,recovery_id,generation,*,prepared_ref=None):
        self.key=key;self.recovery_id=recovery_id;self.generation=generation
        self.inline_checkpoint_refs=[];self.expanded_refs=[];self.prepared_ref=prepared_ref

    def known(self,control,refs):
        found=[]
        with control.c.connection(plane='continuity',maintenance=True) as conn:
            control.c._assert_continuity(conn)
            for start in range(0,len(refs),64):
                found.extend(references(conn,self.key,self.recovery_id,self.generation,refs[start:start+64],prepared_ref=self.prepared_ref))
        return {control.v.digest(item['reference']):item['delivered_in'] for item in found}

    def __call__(self,control,data):
        v=control.v;cp=data.get('checkpoint') or {};self.inline_checkpoint_refs=[]
        compact=data.get('response_format')=='compact-v1'
        details=cp.get('working_details')
        if cp.get('support_eligible') and cp.get('details_returned') and isinstance(details,dict):
            refs=[{'kind':'checkpoint_field','checkpoint_id':cp['checkpoint_id'],'field':field,
                   'sha256':v.digest(value)} for field,value in details.items()]
            known=self.known(control,refs);projected=[];groups={}
            for ref in refs:
                prior=known.get(v.digest(ref))
                if prior:
                    if compact:
                        # The checkpoint ID/hash are already in this object.
                        # The ledger matched every exact field hash. Group their
                        # reference hashes under one digest and delivery ID; the
                        # complete field-name set stays explicit in the response.
                        groups.setdefault(prior,{})[ref['field']]=ref['sha256']
                        del details[ref['field']]
                    else:details[ref['field']]={'reference':ref,'delivered_in':prior}
                    projected.append(ref['field'])
                else:self.inline_checkpoint_refs.append(ref)
            if projected:
                if compact:
                    cp.update(details_format='same_recovery_references_v2',
                        delivered_fields=[{'delivered_in':prior,'fields':sorted(groups[prior]),
                            'field_refs_sha256':v.digest(groups[prior])} for prior in sorted(groups)])
                else:cp.update(details_format='same_recovery_references_v1',referenced_fields=sorted(projected))
                cp['inline_details_bytes']=len(v.canonical(details).encode('utf-8'))
        if compact:
            evidence=data.get('fresh_evidence',{});manifest=data.get('request_manifest',{})
            if 'input_confirmation' in evidence and evidence['input_confirmation']==manifest.get('input_confirmation'):
                evidence.pop('input_confirmation')
                evidence['input_confirmation_path']='request_manifest.input_confirmation'
            for parent,key in ((data.get('selected_request',{}),'ref'),
                               (manifest,'active_request_ref'),
                               (cp.get('provenance',{}),'active_request_ref')):
                if key in parent and parent[key]==data.get('active_request_ref'):
                    parent.pop(key);parent[key+'_path']='active_request_ref'
            required,representation=compact_required(data.get('required'),v.canonical)
            if representation is not None:
                data['required']=required
                data['required_representation']=representation
            data['response_format']='compact-recovery-v2'
        # Lookup exact versions through the same verified record reader. Only
        # the response copy is changed; the knowledge/dependency proof is intact.
        items=copy.deepcopy(data.get('relevant',[]));refs=[]
        with control.c.connection(maintenance=True) as conn:
            for item in items:
                _,payload=control.c._head(conn,item['kind'],item['id'],item['version'])
                control.need(payload is not None,'STALE_DEPENDENCY','Optional recovery source disappeared.')
                refs.append({'kind':'record','record_kind':item['kind'],'id':item['id'],
                             'version':item['version'],'sha256':v.digest(payload)})
        known=self.known(control,refs)
        data['relevant']=[{
            'kind':item['kind'],'id':item['id'],'version':item['version'],
            'reference':ref,'delivered_in':known[v.digest(ref)],
            'delivered_representation':'package_summary','full_record_delivered':False,
            'expansion_ref':copy.deepcopy(item['expansion_ref'])
        } if v.digest(ref) in known else item for item,ref in zip(items,refs)]

    def expansion(self,control,data,proof):
        refs=[{'kind':'record_content','record_kind':ref['kind'],'id':ref['id'],
               'version':ref['version'],'sha256':sha} for ref,sha in proof]
        known=self.known(control,refs);self.expanded_refs=[]
        lookup={(ref['record_kind'],ref['id'],ref['version']):ref for ref in refs}
        for item in data['records']:
            record=item.get('record')
            if record is None:continue
            ref=lookup[(record['kind'],record['id'],record['version'])]
            prior=known.get(control.v.digest(ref))
            if prior:
                item['record']={'reference':ref,'delivered_in':prior,'full_record_delivered':True}
            else:self.expanded_refs.append(ref)

    def delivered(self,result):
        if not result.get('ok') or not result.get('data',{}).get('context_prepared'):return []
        # The checkpoint schema is bounded. If it grows, unindexed fields stay
        # inline on a later read rather than falsely claiming they were delivered.
        return copy.deepcopy((self.inline_checkpoint_refs+self.expanded_refs)[:64])
