# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Inspect, apply or recover an explicitly selected offline adapter operation."""
import argparse
import json
from pathlib import Path
from memory_v65_adapter_bundle import load
from memory_v65_adapter_files import prepare
from memory_v65_adapter_update import update,rollback,status


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('update','rollback','status'))
    parser.add_argument('--target',type=Path,required=True)
    parser.add_argument('--kind',choices=('project','application'),required=True)
    parser.add_argument('--release',type=Path)
    parser.add_argument('--manifest-sha256')
    parser.add_argument('--operation-id',required=True)
    parser.add_argument('--original-operation-id')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--quiesced',action='store_true')
    args=parser.parse_args(argv)
    try:
        if args.action=='status':
            if args.apply:raise ValueError('Status is read-only.')
            result=status(args.target,args.kind,args.operation_id)
        elif args.action=='update':
            if not args.release or not args.manifest_sha256:raise ValueError('Select a release directory and its independent SHA-256.')
            manifest,payload=load(args.release,args.manifest_sha256)
            if manifest['target']!=args.kind:raise ValueError('Release target differs from the selected installation kind.')
            if args.apply:result=update(args.target,args.release,args.manifest_sha256,args.operation_id,quiesced=args.quiesced)
            else:
                plan=prepare(args.target,manifest,payload)
                result={'state':'plan','files':sorted(plan.payloads),'hosts':manifest['hosts'],
                    'manifest_sha256':args.manifest_sha256,'code_only':True,'stores_opened':False,
                    'requires_quiesced_callers':True,'capabilities':'reverification_required',
                    'host_permissions_approved':False}
        else:
            if not args.original_operation_id:raise ValueError('Select the retained original operation ID.')
            if args.apply:result=rollback(args.target,args.kind,args.original_operation_id,args.operation_id,quiesced=args.quiesced)
            else:result={'state':'plan','retained_operation':status(args.target,args.kind,args.original_operation_id),
                'code_only':True,'requires_quiesced_callers':True,'stores_opened':False,'host_permissions_approved':False}
        print(json.dumps({'ok':True,**result}));return 0
    except (OSError,ValueError,KeyError,TypeError,RecursionError) as error:
        print(json.dumps({'ok':False,'code':'ADAPTER_REPAIR_REFUSED','message':str(error),
            'stores_opened':False,'memory_restored':False,
            'remedy':'Keep callers stopped after any incomplete apply. Inspect the original operation, preserve its audit, and retry that same operation ID.'}));return 1


if __name__=='__main__':raise SystemExit(main())
