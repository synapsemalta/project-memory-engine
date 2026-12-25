# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Contain one isolated Windows worker and its future children.

An unnamed, non-inheritable job handle belongs only to this worker. The handle
is deliberately kept until OS process teardown: closing it while this process
is still serving a call would kill the process before its reply is flushed.
No application/server process is attached and breakaway is never enabled.

Win32 contracts: https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects
https://learn.microsoft.com/en-us/windows/win32/api/jobapi2/nf-jobapi2-createjobobjectw
"""
from __future__ import annotations
import ctypes as ct
import os

KILL_ON_CLOSE=0x2000
EXTENDED_LIMITS=9
_owned_job=None


class JobUnavailable(RuntimeError):pass


class BasicLimits(ct.Structure):
    _fields_=[('process_time',ct.c_int64),('job_time',ct.c_int64),('flags',ct.c_uint32),
        ('min_working_set',ct.c_size_t),('max_working_set',ct.c_size_t),('active_limit',ct.c_uint32),
        ('affinity',ct.c_size_t),('priority',ct.c_uint32),('scheduling',ct.c_uint32)]


class IoCounters(ct.Structure):
    _fields_=[(name,ct.c_uint64) for name in ('read_ops','write_ops','other_ops','read_bytes','write_bytes','other_bytes')]


class ExtendedLimits(ct.Structure):
    _fields_=[('basic',BasicLimits),('io',IoCounters),('process_memory',ct.c_size_t),
        ('job_memory',ct.c_size_t),('peak_process_memory',ct.c_size_t),('peak_job_memory',ct.c_size_t)]


def native_api():
    if os.name!='nt':raise JobUnavailable('native_windows_required')
    api=ct.WinDLL('kernel32',use_last_error=True)
    declarations={
        'CreateJobObjectW':([ct.c_void_p,ct.c_wchar_p],ct.c_void_p),
        'SetInformationJobObject':([ct.c_void_p,ct.c_int32,ct.c_void_p,ct.c_uint32],ct.c_int32),
        'GetCurrentProcess':([],ct.c_void_p),
        'AssignProcessToJobObject':([ct.c_void_p,ct.c_void_p],ct.c_int32),
        'CloseHandle':([ct.c_void_p],ct.c_int32)}
    for name,(args,result) in declarations.items():
        function=getattr(api,name);function.argtypes=args;function.restype=result
    return api


def contain_current_process(*,api=None):
    """Called only by the isolated worker, before importing an approved engine.

The optional API is a unit-test seam, never a tool argument or environment flag.
Successful handles are not closed by a Python finalizer or atexit callback.
"""
    global _owned_job
    if _owned_job is not None:return
    api=native_api() if api is None else api
    job=api.CreateJobObjectW(None,None)
    if not job:raise JobUnavailable('job_creation_failed')
    joined=False
    try:
        limits=ExtendedLimits();limits.basic.flags=KILL_ON_CLOSE
        if not api.SetInformationJobObject(job,EXTENDED_LIMITS,ct.byref(limits),ct.sizeof(limits)):
            raise JobUnavailable('job_limits_failed')
        if not api.AssignProcessToJobObject(job,api.GetCurrentProcess()):
            raise JobUnavailable('job_assignment_failed')
        joined=True
        _owned_job=(api,job)
    finally:
        if not joined:api.CloseHandle(job)
