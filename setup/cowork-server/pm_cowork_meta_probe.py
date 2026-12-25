# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded SDK metadata key inspection; no stores, values or authority effects."""
import json
import re

MAX_REPLY_BYTES=4096
MAX_KEY_PATHS=32
MAX_SCANNED_KEYS=128
MAX_DEPTH=3
MAX_ENCODED_OBJECT_BYTES=8192
KEY=re.compile(r'[A-Za-z_][A-Za-z0-9_.:/-]{0,79}\Z')


def serialize(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=True,separators=(',',':'),allow_nan=False)


def _result(status,*,ok=False,complete=False):
    return {'probe_format':1,'source':'sdk_request_context.meta','ok':ok,'status':status,
        'key_scope':'object_keys; lists_and_unknown_string_wrappers_opaque',
        'metadata_key_paths':[],'complete':complete,'omitted_key_paths':False,
        'values_returned':False,'memory_content_returned':False,'mutation_ready':False,
        'host_identity_verified':False,'current_input_confirmed':False,
        'recovery_budget_accounted':False,'native_host_qualified':False,
        'payload_limit_bytes':MAX_REPLY_BYTES}


def _encoded_object(value):
    if (len(value)>MAX_ENCODED_OBJECT_BYTES or
            len(value.encode('utf-8'))>MAX_ENCODED_OBJECT_BYTES):raise ValueError('Bound exceeded.')
    def pairs(items):
        out={}
        for key,value in items:
            if key in out:raise ValueError('Duplicate key.')
            out[key]=value
        return out
    def constant(_):raise ValueError('Non-JSON constant.')
    result=json.loads(value,object_pairs_hook=pairs,parse_constant=constant)
    if type(result) is not dict:raise ValueError('Object required.')
    return result


def describe(meta):
    """Inspect dictionary keys only; lists and unknown scalar wrappers are opaque.

    Only the already-supported Codex JSON-string envelope is decoded. Unfamiliar
    strings are never parsed as prompts or guessed to be another host's protocol.
    This pure helper is not a public route accepting model-supplied metadata.
    """
    if meta is None:return _result('metadata_absent',ok=True,complete=True)
    if type(meta) is not dict:return _result('metadata_shape_unavailable')
    # Reserve the longer final status/boolean representation while accumulating.
    out=_result('bounded_incomplete',ok=True);scanned=0;incomplete=False
    def omit():
        nonlocal incomplete
        incomplete=True;out['omitted_key_paths']=True
    def walk(obj,path,ancestors):
        nonlocal scanned
        if id(obj) in ancestors or len(path)>=MAX_DEPTH:
            if obj:omit()
            return
        for key,value in obj.items():
            if scanned>=MAX_SCANNED_KEYS:omit();return
            scanned+=1
            if (type(key) is not str or KEY.fullmatch(key) is None or
                    re.match(r'[A-Za-z]:/',key)):omit();continue
            current=path+[key]
            if len(out['metadata_key_paths'])>=MAX_KEY_PATHS:omit();return
            out['metadata_key_paths'].append(current)
            if len(serialize(out).encode('utf-8'))>MAX_REPLY_BYTES:
                out['metadata_key_paths'].pop();omit();return
            child=value if type(value) is dict else None
            if key=='x-codex-turn-metadata' and type(value) is str:
                try:child=_encoded_object(value)
                except (ValueError,UnicodeError,RecursionError,OverflowError):omit()
            if child is not None:walk(child,current,ancestors|{id(obj)})
    walk(meta,[],set())
    out['metadata_key_paths'].sort()
    out['complete']=not incomplete
    out['status']='bounded_incomplete' if incomplete else 'observed'
    return out


def current_request():
    """The SDK supplies this object; no host identity is accepted as arguments."""
    try:
        from mcp.server.lowlevel.server import request_ctx
        context=request_ctx.get()
    except (ImportError,LookupError):return _result('sdk_context_unavailable')
    try:
        meta=context.meta
        if meta is not None and type(meta) is not dict:
            dump=getattr(meta,'model_dump',None)
            if not callable(dump):return _result('metadata_shape_unavailable')
            # Default schema fields are not observations of fields the host sent.
            meta=dump(by_alias=True,exclude_unset=True)
        return describe(meta)
    except Exception:
        # SDK/schema errors may contain values. Return only a fixed diagnostic.
        return _result('metadata_inspection_unavailable')


def register_probe(register):
    """Register before the memory-engine wrapper; emit one compact text block."""
    from mcp.types import CallToolResult,TextContent,ToolAnnotations
    @register(name='memory_probe_request_meta',
              description='Inspect a bounded tree of SDK metadata key names for this call. No arguments, values, stores, input capture or confirmation. Key presence does not verify identity or qualify unattended saves.',
              annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,
                                          idempotentHint=True,openWorldHint=False),
              structured_output=False)
    async def memory_probe_request_meta():
        return CallToolResult(content=[TextContent(type='text',text=serialize(current_request()))])
    return memory_probe_request_meta
