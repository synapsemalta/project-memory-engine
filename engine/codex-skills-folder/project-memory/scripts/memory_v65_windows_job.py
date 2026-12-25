# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Caller-owned Windows Job Object for an isolated status-line launcher.

The caller holds the only lasting handle. One explicit inherited duplicate lets
its child join before any target command starts; the child closes that duplicate
before publishing readiness. No host application process is attached to the job.
"""
from __future__ import annotations
import ctypes as ct
import os
import threading

KILL_ON_CLOSE=0x2000
EXTENDED_LIMITS=9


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
        'CloseHandle':([ct.c_void_p],ct.c_int32),
        'DuplicateHandle':([ct.c_void_p,ct.c_void_p,ct.c_void_p,ct.POINTER(ct.c_void_p),ct.c_uint32,ct.c_int32,ct.c_uint32],ct.c_int32)}
    for name,(args,result) in declarations.items():
        function=getattr(api,name);function.argtypes=args;function.restype=result
    return api



class ParentJob:
    def __init__(self, *, api=None):
        self.api = native_api() if api is None else api
        self._lock = threading.Lock(); self.handle = None; self._inherited = None
        handle = self.api.CreateJobObjectW(None, None)
        if not handle:
            raise JobUnavailable('job_creation_failed')
        try:
            limits = ExtendedLimits(); limits.basic.flags = KILL_ON_CLOSE
            if not self.api.SetInformationJobObject(handle, EXTENDED_LIMITS, ct.byref(limits), ct.sizeof(limits)):
                raise JobUnavailable('job_limits_failed')
        except BaseException:
            self.api.CloseHandle(handle)
            raise
        self.handle = handle

    def inheritable_copy(self):
        with self._lock:
            if self.handle is None or self._inherited is not None:
                raise JobUnavailable('job_handoff_state')
            current = self.api.GetCurrentProcess(); duplicate = ct.c_void_p()
            if not self.api.DuplicateHandle(current, self.handle, current, ct.byref(duplicate), 0, True, 2):
                raise JobUnavailable('job_duplication_failed')
            if not duplicate.value:
                raise JobUnavailable('job_duplication_failed')
            self._inherited = duplicate.value
            return self._inherited

    def close_inheritable(self):
        with self._lock:
            if self._inherited is not None:
                self.api.CloseHandle(self._inherited)
                self._inherited = None

    def close(self):
        with self._lock:
            for name in ('_inherited', 'handle'):
                handle = getattr(self, name)
                if handle is not None:
                    self.api.CloseHandle(handle)
                    setattr(self, name, None)


def join_inherited_job(handle, *, api=None):
    """Isolated launcher only. Its parent retains the original job handle."""
    api = native_api() if api is None else api
    try:
        if not api.AssignProcessToJobObject(handle, api.GetCurrentProcess()):
            raise JobUnavailable('job_assignment_failed')
    finally:
        if not api.CloseHandle(handle):
            raise JobUnavailable('job_child_handle_close_failed')
