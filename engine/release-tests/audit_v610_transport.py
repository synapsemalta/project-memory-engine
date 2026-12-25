#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Real stdio MCP audit; isolated SDK, disposable project, no GUI certification claim."""
from __future__ import annotations
import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import time
import uuid
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
ROOT=Path(__file__).resolve().parents[1]

def request(**values):return {'api_version':1,'request_id':str(uuid.uuid4()),**values}

async def run(report_path):
 with tempfile.TemporaryDirectory(prefix='pm610-mcp-') as temporary:
  project=Path(temporary);memory=project/'project_memory';memory.mkdir();(memory/'config.yaml').write_text('embeddings:\n  mode: off\n')
  server=ROOT/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'
  parameters=StdioServerParameters(command=sys.executable,args=['-B',str(server),'--root',str(project)],env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1',PROJECT_MEMORY_BACKGROUND='0'))  # 6.6.8 (F61): no chores in a deleted temp project
  calls=[]
  async with stdio_client(parameters) as (read,write):
   async with ClientSession(read,write) as session:
    initialize=await session.initialize();tools=await session.list_tools()
    async def call(name,args,allow_error=False):
     start=time.perf_counter();wire=await session.call_tool(name,args);encoded=wire.model_dump_json(by_alias=True,exclude_none=True)
     if getattr(wire,'is_error',getattr(wire,'isError',False)):raise AssertionError(encoded)
     content=getattr(wire,'structured_content',getattr(wire,'structuredContent',None))
     if content is None:
      texts=[x.text for x in wire.content if x.type=='text'];content=json.loads(texts[0])
     if 'api_version' not in content and 'result' in content:content=content['result']
     if not content.get('ok') and not allow_error:raise AssertionError(content)
     text_bytes=sum(len(x.text.encode()) for x in wire.content if x.type=='text')
     if args.get('request',{}).get('budget',{}).get('max_bytes') and text_bytes>args['request']['budget']['max_bytes']:raise AssertionError('MCP tool text exceeds the complete response budget')
     calls.append({'tool':name,'request_bytes':len(json.dumps(args).encode()),'core_bytes':len(json.dumps(content,separators=(',',':'),ensure_ascii=False).encode()),'model_visible_text_bytes':text_bytes,'mcp_result_bytes':len(encoded.encode()),'elapsed_ms':(time.perf_counter()-start)*1000,'has_structured_content':getattr(wire,'structured_content',getattr(wire,'structuredContent',None)) is not None,'text_blocks':sum(x.type=='text' for x in wire.content)})
     return content
    discovered=await call('memory_discover',{'request':request()})
    if discovered['status']!='not_initialized' or (memory/'memory.sqlite').exists():raise AssertionError('Discovery created a database')
    migrated=await call('memory_call',{'operation':'migrate_project','request':request(operation_id=str(uuid.uuid4()),confirmed=True,quiesced=True,host_session_key='transport:chat',agent_id='root')})
    identity={'project_id':migrated['project_id'],'store_epoch':migrated['store_epoch'],'host_session_key':'transport:chat','agent_id':'root'}
    opened=await call('memory_task_open',{'request':request(**identity,operation_id=str(uuid.uuid4()),task_id='TASK-transport',objective='Transport contract',worktree_id='WT-main')})
    identity.update(task_run_id=opened['data']['task_run_id'],context_generation=opened['data']['context_generation'])
    prepared=await call('memory_prepare_context',{'request':request(**identity,query='Transport contract',budget={'max_bytes':16000})})
    saved_request=request(**identity,operation_id=str(uuid.uuid4()),context_id=prepared['data']['context_id'],mutations=[{'action':'create','kind':'task','id':'TRANSPORT-record','expected_version':0,'content':{'summary':'Real MCP saved this fixture'}}])
    saved=await call('memory_commit',{'request':saved_request});retried=await call('memory_commit',{'request':dict(saved_request,request_id=str(uuid.uuid4()))})
    if saved['receipt_id']!=retried['receipt_id'] or not retried['replayed'] or not saved['durable_committed']:raise AssertionError('Wire transport lost receipt/commit state')
    await call('memory_call',{'operation':'jobs_run','request':request(**identity,max_jobs=50)})
    small=await call('memory_prepare_context',{'request':request(**identity,query='Ω long escaped \"text\" '*100,budget={'max_bytes':512})},allow_error=True)
    if small.get('ok') or small.get('data',{}).get('context_id'):raise AssertionError('Small incomplete response granted a context ticket')
    tool_json=tools.model_dump_json(by_alias=True,exclude_none=True)
    result={'report_version':1,'release_version':'6.1.0','successful':True,'sdk_version':importlib.metadata.version('mcp'),'platform':platform.platform(),'native_gui_certified':False,
            'server_sha256':hashlib.sha256(server.read_bytes()).hexdigest(),'core_sha256':hashlib.sha256((ROOT/'codex-plugin-folder/project-memory/mcp-server/memory_v61.py').read_bytes()).hexdigest(),
            'tool_count':len(tools.tools),'tool_catalog_bytes':len(tool_json.encode()),'actual_host_tokens':'unavailable','calls':calls,'protocol_version':getattr(initialize,'protocol_version',getattr(initialize,'protocolVersion',None))}
    Path(report_path).write_text(json.dumps(result,indent=2,sort_keys=True)+'\n');print(json.dumps(result,indent=2))

if __name__=='__main__':
 parser=argparse.ArgumentParser();parser.add_argument('--report',required=True);args=parser.parse_args();asyncio.run(run(args.report))
