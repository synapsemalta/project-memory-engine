#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Deliberately exit benchmark clients after a trial; preserve failure and finish later trials."""
import hashlib
import json
import os
from pathlib import Path
import sys
import benchmark_memory as benchmark

ORIGINAL_CLIENT=benchmark.client
class FailedClientPipe:
 def __init__(self,pipe):self.pipe=pipe
 def recv(self):return self.pipe.recv()
 def close(self):return self.pipe.close()
 def send(self,value):
  if isinstance(value,dict) and 'completed' in value:
   self.pipe.send({'error':'Deliberate benchmark-client exit for recovery audit'})
   self.pipe.close();os._exit(0)
  self.pipe.send(value)

def failing_client(pipe,*args):return ORIGINAL_CLIENT(FailedClientPipe(pipe),*args)

if __name__=='__main__':
 benchmark.client=failing_client
 result=benchmark.main()
 path=Path(sys.argv[sys.argv.index('--report')+1]);report=json.loads(path.read_text())
 # Two warm repetitions, two versions: replacement processes must complete all four groups.
 assert result==1 and len(report['raw'])==4
 assert all(len(row['results'])==1 and row['results'][0].get('error')=='Deliberate benchmark-client exit for recovery audit' for row in report['raw'])
 report.update(purpose='Deliberate child exits test benchmark recovery and retention of failed trials; not performance evidence',recovery_audit_passed=True,audit_source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
 path.write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
 print('Recovery audit passed: all four failed groups retained; warm clients restarted.')
