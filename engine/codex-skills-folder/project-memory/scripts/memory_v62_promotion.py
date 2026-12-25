# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicit checkpoint promotion through the atomic request-bound source path."""
from __future__ import annotations

from memory_v65_features import feature_enabled
import copy
import importlib.util
import json
from pathlib import Path

FIELDS={'promote_task_checkpoint':{'task_run_id','context_generation','task_fence','active_request_ref',
    'action_id','expected_observation_revision','context_id','items','output_records','dependencies',
    'checkpoint_id','wait_for','budget','consolidation_batch_id'}}


def control_class(request_module):
    spec=importlib.util.spec_from_file_location('pm62_promotion_commit',Path(__file__).with_name('memory_v62_commit.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    Commit=module.control_class(request_module)
    class Promotion(Commit):
        def __init__(self,foundation):
            super().__init__(foundation)
            self.original_request=copy.deepcopy(self.r)
            self.r=copy.deepcopy(self.r)
            self.r['mutations']=self.r.pop('items',None)
            self.promotion=None
            self.consolidation_batch_id=None;self.batch_outcome=None
            self.prior_key_proof_enabled=False

        def _receipt_hash(self):
            return self.v.digest({'operation':self.f.operation,'request':{k:v for k,v in self.original_request.items()
                if k not in {'request_id','deadline_ms','budget','wait_for'}}})

        def invoke(self,response):
            self.validate();self.v.identifier(self.r.get('checkpoint_id'),'checkpoint_id')
            with self.f._owner_guard():
                with self.c.connection(maintenance=True) as conn:
                    self._task(conn)
                    replay=bool(self._replay(conn))
            if replay:
                if self.original_request.get('consolidation_batch_id'):
                    self.batch_outcome=self.v.load_module('pm650_promotion_batch','memory_v65_consolidation_promotion.py').after_commit(self)
                return response
            checkpoints=self.v.load_module('pm62_promotion_checkpoints','memory_v62_checkpoint.py')
            item=checkpoints.read_exact(self,self.r['checkpoint_id']);p=item['payload']
            self.need(p['payload_version']==3,'UNSUPPORTED_VERSION','Legacy checkpoint intent must be explicitly captured before promotion.')
            self.need(p['context_generation']==self.r['context_generation'] and self._json_equal(p['active_request_ref'],self.r['active_request_ref']),
                      'STALE_REQUEST','Checkpoint does not bind this exact current request revision.')
            refs=self.c._refs(p.get('source_refs',[]),field='source_refs')
            self.promotion={'checkpoint_id':item['checkpoint']['checkpoint_id'],'payload_sha256':item['checkpoint']['payload_sha256'],
                            'active_request_ref':copy.deepcopy(p['active_request_ref']),'source_refs':copy.deepcopy(refs)}
            self.r['dependencies']=copy.deepcopy(self.r.get('dependencies',[]))+refs
            self.r['continuity_update']={'checkpoint_id':self.r['checkpoint_id']}
            batch=None;options=self.c.L.read_config_block(str(self.c.directory),'continuity')
            self.prior_key_proof_enabled=feature_enabled(self.c, 'v65_consolidation_enabled', options)
            if self.original_request.get('consolidation_batch_id') is not None or self.prior_key_proof_enabled:
                batch=self.v.load_module('pm650_promotion_batch','memory_v65_consolidation_promotion.py')
                batch.configure(self)
            result=super().invoke(response)
            if self.consolidation_batch_id:self.batch_outcome=batch.after_commit(self)
            return result

        def _before_source_transaction(self):
            if self.consolidation_batch_id:
                self.v.load_module('pm650_promotion_batch','memory_v65_consolidation_promotion.py').reserve(self)

        def _prepare_transaction(self,view,task,binding,payload):
            result=super()._prepare_transaction(view,task,binding,payload)
            if self.consolidation_batch_id:
                self.v.load_module('pm650_promotion_batch','memory_v65_consolidation_promotion.py').guard_size(self,result)
            return result

        def _before_source_commit(self):
            if self.consolidation_batch_id:
                self.v.load_module('pm650_promotion_batch','memory_v65_consolidation_promotion.py').guard_policy(self)

        def decorate(self,response,error=None):
            response=super().decorate(response,error)
            if self.batch_outcome is not None:response['data']['consolidation']=copy.deepcopy(self.batch_outcome)
            return response

        def _transaction(self,conn,task,binding,payload,preparation=None):
            if self.prior_key_proof_enabled and not self.consolidation_batch_id:
                keys=[{'item_key':self.v.digest(value),'kind':value['kind'],'id':value['id']} for value,_ in self.mutations]
                self.promotion['item_keys_sha256']=self.v.digest(sorted(keys,key=lambda x:x['item_key']))
            for item,_ in self.mutations:
                self.need(not conn.execute('SELECT 1 FROM checkpoint_promotions WHERE checkpoint_id=? AND item_key=?',
                    (self.promotion['checkpoint_id'],self.v.digest(item))).fetchone(),'ALREADY_PROMOTED','This exact checkpoint item has already been promoted.')
            super()._transaction(conn,task,binding,payload,preparation)
            for (item,_),record in zip(self.mutations,self.result['records']):
                self.c._insert(conn,'checkpoint_promotions',{'checkpoint_id':self.promotion['checkpoint_id'],'item_key':self.v.digest(item),
                    'kind':record['kind'],'ref_id':record['id'],'promoted_ts':self.c._timestamp()})
            receipt=self.tentative_receipt['receipt_id']
            vm=json.loads(self.tentative_receipt['validation_manifest_json']);vm['promotion']=copy.deepcopy(self.promotion)
            self.result['promotion']=copy.deepcopy(self.promotion)
            conn.execute('UPDATE pm_commits SET validation_manifest_json=?,result_json=? WHERE receipt_id=?',
                (self.v.canonical(vm),self.v.canonical(self.result),receipt))
            self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(receipt,)).fetchone())
            self._check_response_budget(self.tentative_receipt,None)
    return Promotion
