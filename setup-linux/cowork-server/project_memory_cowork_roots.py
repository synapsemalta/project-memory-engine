# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exact activation-root admission and verified code snapshots for Cowork.

No SQLite, engine import, current-input attestation or native qualification is
performed here. A server must revalidate a snapshot before delegating a call.
"""
from __future__ import annotations
import ast
import contextlib
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

MAX_REGISTRY_BYTES=8*1024*1024
MAX_SOURCE_BYTES=8*1024*1024
MAX_BUNDLE_BYTES=32*1024*1024
MAX_FILES=256
MAX_ROOTS=4096
SUPPORTED_VERSIONS={'6.4.2','6.5.0','6.5.1','6.5.2','6.5.3','6.5.4','6.5.5','6.5.6','6.5.7','6.5.8','6.6.0','6.6.1','6.6.2','6.6.3','6.6.4','6.6.5','6.6.6','6.6.7','6.6.8','6.6.9','6.7.0','6.7.1','6.7.2','6.7.3','6.7.4','6.7.5','7.0.0','7.0.1','7.0.2','7.1.0','7.1.1','7.2.0','7.2.1','7.3.0','7.4.0','7.4.1','7.5.0','7.6.0','7.7.0','7.7.1','7.8.0','8.0.0','8.0.1','8.0.2','8.0.3','8.0.4','8.0.5','8.1.0','8.2.0','8.3.0','8.3.1'}
# Any later 6.5 or 6.6 patch keeps the same API/schema contract (checked below), so
# an older connector keeps working after Setup upgrades a project's engine. 7.0: so do 7.x
# releases (API 2, schemas 8/3 unchanged); a 6.7 connector needs the 7.0 plugin for a 7.0 project.
# 8.0: so do 8.x releases (API 2, schemas 8/3 unchanged). A 7.x connector does not know 8.x: a project updated to
# 8.0 needs this plugin imported again, which Setup's results page asks for.
SUPPORTED_PATCH=re.compile(r'(?:6\.[5-7]|[78]\.[0-9]{1,2})\.[0-9]{1,3}')
# The Setup release this connector was packaged with (data/releases/<version>).
RELEASE_VERSION='8.3.1'
UUID=re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
REQUIRED={'memory_db.py','memory_v61_adapter.py','memory_v61.py','memory_v62.py'}
POLICY_ASSETS={'handoff_qualification.json','handoff_numerical_policy.json'}


class RootDenied(ValueError):
    def __init__(self,code,message):
        super().__init__(message);self.code=code


def sha(raw):return hashlib.sha256(raw).hexdigest()


def parse(raw):
    def pairs(items):
        out={}
        for key,value in items:
            if key in out:raise RootDenied('REGISTRY_INVALID','Duplicate registry key.')
            out[key]=value
        return out
    def constant(_):raise ValueError('Nonfinite value.')
    try:result=json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,parse_constant=constant)
    except (ValueError,UnicodeError,RecursionError) as error:
        raise RootDenied('REGISTRY_INVALID','The activation registry is not unambiguous JSON.') from error
    if type(result) is not dict:raise RootDenied('REGISTRY_INVALID','The activation registry must be an object.')
    return result


def native_storage(path):
    if sys.platform=='darwin' or sys.platform.startswith('linux'):
        # 8.0.5 for Linux: a Linux computer's own disk is admitted. A folder shared into a virtual machine or over a
        # network (9p, virtiofs, fuse, nfs, smb and the others the check names) is refused, and that is how Cowork's
        # own Linux machine sees this computer's folders.
        from pm_cowork_storage import assert_local_storage
        assert_local_storage([path])
    elif sys.platform=='win32' and os.name=='nt':
        from pm_cowork_windows_fs import validate_prefix
        validate_prefix(path)
    else:
        raise RootDenied('NATIVE_HOST_REQUIRED','This dispatcher requires native macOS, Windows or Linux.')


def safe_path(value):
    if not isinstance(value,(str,Path)):
        raise RootDenied('PATH_INVALID','An explicit absolute local path is required.')
    text=os.fspath(value)
    if (not text or '\0' in text or len(text)>32768 or not Path(text).is_absolute() or
            '..' in text.replace('\\','/').split('/')):
        raise RootDenied('PATH_INVALID','An unambiguous absolute local path is required.')
    path=Path(os.path.abspath(text))
    for parent in (path,*path.parents):
        if parent.is_symlink() or (hasattr(parent,'is_junction') and parent.is_junction()):
            raise RootDenied('LINKED_LOCATION','Linked project, registry and helper locations are not admitted.')
    native_storage(path)
    return path


def read_file(path,maximum,*,private=False):
    path=safe_path(path)
    try:
        before=path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size>maximum:
            raise RootDenied('FILE_INVALID','A bounded regular file is required.')
        if private and os.name!='nt' and (before.st_uid!=os.getuid() or before.st_mode&0o022 or before.st_nlink!=1):
            raise RootDenied('REGISTRY_UNTRUSTED','The activation registry must belong to this user and exclude other writers.')
        flags=os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)
        with os.fdopen(os.open(path,flags),'rb') as stream:
            opened=os.fstat(stream.fileno());raw=stream.read(maximum+1);after=os.fstat(stream.fileno())
        current=path.lstat()
    except OSError as error:
        raise RootDenied('FILE_UNAVAILABLE','A required registry or approved helper file is unavailable.') from error
    def identity(info):return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns
    if len(raw)>maximum or any(identity(item)!=identity(before) for item in (opened,after,current)):
        raise RootDenied('FILE_CHANGED','The file changed during inspection.')
    if private and os.name!='nt' and any(info.st_uid!=os.getuid() or info.st_mode&0o022 or info.st_nlink!=1
                                        for info in (opened,after,current)):
        raise RootDenied('REGISTRY_UNTRUSTED','The activation registry permissions changed during inspection.')
    return raw


def private_cache(path):
    path=safe_path(path)
    if os.name=='nt':
        from pm_cowork_windows_fs import private_directory
        private_directory(path)
    else:
        # A writable parent could replace even a mode-0700 snapshot directory.
        # Root-owned sticky temporary directories preserve ownership of children.
        for parent in path.parents:
            info=parent.lstat()
            if (info.st_uid not in {0,os.getuid()} or
                    (info.st_mode&0o022 and not (info.st_uid==0 and info.st_mode&stat.S_ISVTX))):
                raise RootDenied('CACHE_UNTRUSTED','The snapshot parent permits an untrusted writer.')
        path.mkdir(exist_ok=True,mode=0o700)
        info=path.lstat()
        if info.st_uid!=os.getuid() or info.st_mode&0o077:
            raise RootDenied('CACHE_UNTRUSTED','The snapshot directory must be private to the current user.')
    return path


def engine_version(source):
    try:
        tree=ast.parse(source.decode('utf-8'));values={}
        for node in tree.body:
            if not isinstance(node,ast.Assign):continue
            for target in node.targets:
                names=[target.id] if isinstance(target,ast.Name) else (
                    [part.id for part in target.elts] if isinstance(target,ast.Tuple) and all(isinstance(part,ast.Name) for part in target.elts) else [])
                if not set(names)&{'VERSION','API_VERSION','DURABLE_VERSION','CONTINUITY_VERSION'}:continue
                value=ast.literal_eval(node.value)
                entries=[value] if isinstance(target,ast.Name) else value
                for name,item in zip(names,entries):
                    if name in values:raise ValueError('Ambiguous version assignment.')
                    values[name]=item
        version=values.get('VERSION')
        if (not (version in SUPPORTED_VERSIONS or (type(version) is str and SUPPORTED_PATCH.fullmatch(version))) or
                any(type(values.get(k)) is not int or values[k]!=v for k,v in
                    [('API_VERSION',2),('DURABLE_VERSION',8),('CONTINUITY_VERSION',3)])):
            raise ValueError('Unsupported engine contract.')
        return values['VERSION']
    except (SyntaxError,ValueError,TypeError,UnicodeError,RecursionError) as error:
        raise RootDenied('ENGINE_UNSUPPORTED','The approved engine version or schema contract is unsupported.') from error


def private(entry):
    """7.2.1: the person marked this project private in Setup (only its own Claude Code and Codex chats)."""
    return type(entry) is dict and entry.get('private') is True


# 7.7.0: the apps this connector serves, each with the field of its own grant in Setup's registry. The OpenClaw mode
# (`--host openclaw`) serves OpenClaw's memory connection: projects set up for OpenClaw, OpenClaw's own grant.
HOSTS={'cowork':('cowork_grant','Cowork'),'openclaw':('openclaw_grant','OpenClaw')}


def standing_grant(entry,field='cowork_grant'):
    """The person's active per-project grant for one app (Cowork's by default), recorded by Setup on the host.

    Only Project Memory Setup writes it, in this private registry outside the VM.
    Anything malformed counts as no grant: saving then stays off (fail closed).
    """
    value=entry.get(field)
    if (type(value) is not dict or value.get('state')!='active' or
            type(value.get('grant_id')) is not str or UUID.fullmatch(value['grant_id']) is None or
            type(value.get('granted_ms')) is not int or not 0<value['granted_ms']<2**53):
        return None
    return {'grant_id':value['grant_id'],'granted_ms':value['granted_ms']}


def release_inventory(release):
    """Name -> SHA-256 of this installed release's engine helpers and policy assets."""
    try:
        packages=[p for p in safe_path(Path(release)/'package').iterdir() if p.is_dir()]
        if len(packages)!=1:return {}
        found={}
        for path in sorted(safe_path(packages[0]/'codex-skills-folder/project-memory/scripts').iterdir()):
            if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*\.py',path.name) or path.name in POLICY_ASSETS:
                found[path.name]=sha(read_file(path,MAX_SOURCE_BYTES))
        return found if len(found)<=MAX_FILES else {}
    except (RootDenied,OSError):
        return {}


@dataclass(frozen=True)
class Snapshot:
    root: Path
    scripts: Path
    version: str
    registry_sha256: str
    files_sha256: str
    registry: object

    def revalidate(self):
        current=self.registry.approved_bundle(self.root)
        if (current['registry_sha256']!=self.registry_sha256 or current['files_sha256']!=self.files_sha256):
            raise RootDenied('ROUTE_CHANGED','Activation or approved helper bytes changed. Reconcile the original operation before retrying.')
        if {p.name for p in safe_path(self.scripts).iterdir()}!=set(current['files']):
            raise RootDenied('SNAPSHOT_CHANGED','The private engine snapshot inventory changed.')
        for name,body in current['files'].items():
            if read_file(self.scripts/name,MAX_SOURCE_BYTES,private=True)!=body:
                raise RootDenied('SNAPSHOT_CHANGED','The private engine snapshot no longer matches approved bytes.')
        return current


class RootRegistry:
    host='cowork'

    def __init__(self,path,release=None,*,host='cowork'):
        self.path=Path(path)
        if host not in HOSTS:raise ValueError('Unknown connector app.')
        self.host=host
        # Helpers that exactly equal this installed release (a verified upgrade made
        # after activation) are admitted too; anything else stays refused.
        self.release=Path(release) if release is not None else self.path.parent/'releases'/RELEASE_VERSION

    def read_all(self):
        raw=read_file(self.path,MAX_REGISTRY_BYTES,private=True);state=parse(raw)
        projects=state.get('projects')
        if type(projects) is not dict or len(projects)>MAX_ROOTS:
            raise RootDenied('REGISTRY_INVALID','The activation root inventory is missing or exceeds its bound.')
        return state,sha(raw)

    def admit(self,state):
        """The registry as this connection sees it. 7.2.1: a private project is left out of the
        connections that reach many projects; Cowork cannot tell which project a chat belongs to, so a private
        project is never Cowork's."""
        return dict(state,projects={name:entry for name,entry in state['projects'].items() if not private(entry)})

    def read(self):
        state,digest=self.read_all()
        return self.admit(state),digest

    def not_admitted(self,state,named):
        """Why an exact root is refused, from the same read of the registry (`state` before admit())."""
        if any(os.path.normcase(name)==named and private(entry) for name,entry in state['projects'].items()):
            return RootDenied('ROOT_PRIVATE','This project is private in Project Memory Setup: only its own Claude Code '
                              'and Codex chats use its memory.')
        return RootDenied('ROOT_NOT_ACTIVATED','This exact project has not been activated for '+HOSTS[self.host][1]+'.')

    def roots(self):
        state,_=self.read();out=[]
        for name,entry in state['projects'].items():
            if type(entry) is dict and type(entry.get('hosts')) is list and self.host in entry['hosts']:
                out.append(str(safe_path(name)))
        if len(set(os.path.normcase(p) for p in out))!=len(out):
            raise RootDenied('ROOT_AMBIGUOUS','More than one activation entry names the same root.')
        return sorted(out)

    def approved_bundle(self,root):
        # Read approval before touching a model-selected project's helpers (one read: the refusal says why).
        everything,registry_sha=self.read_all();state=self.admit(everything)
        if not isinstance(root,(str,Path)) or not Path(root).is_absolute():
            raise RootDenied('ROOT_REQUIRED','Select one explicit activated project root.')
        if '..' in str(root).replace('\\','/').split('/'):
            raise RootDenied('PATH_INVALID','Parent traversal is not an exact activated root.')
        named=os.path.normcase(os.path.abspath(root))
        matches=[(name,entry) for name,entry in state['projects'].items() if os.path.normcase(name)==named]
        if (len(matches)!=1 or type(matches[0][1]) is not dict or
                type(matches[0][1].get('hosts')) is not list or self.host not in matches[0][1]['hosts']):
            raise self.not_admitted(everything,named)
        root=safe_path(matches[0][0]);entry=matches[0][1]
        if not root.is_dir():raise RootDenied('ROOT_UNAVAILABLE','The activated project is unavailable.')
        inventory=entry.get('engine_scripts');assets=entry.get('engine_assets',{})
        try:bodies=self._bodies(root,inventory,assets)
        except RootDenied as error:
            if error.code!='ENGINE_CHANGED':raise
            shipped=release_inventory(self.release)
            try:bodies=self._bodies(root,{k:v for k,v in shipped.items() if k.endswith('.py')},
                                    {k:v for k,v in shipped.items() if k.endswith('.json')})
            except RootDenied:raise error from None
        version=engine_version(bodies['memory_v62.py'])
        digest=sha(json.dumps({name:sha(body) for name,body in bodies.items()},sort_keys=True,separators=(',',':')).encode())
        return {'root':root,'files':bodies,'version':version,'registry_sha256':registry_sha,'files_sha256':digest,
                'grant':standing_grant(entry,HOSTS[self.host][0])}

    @staticmethod
    def _bodies(root,inventory,assets):
        if (type(inventory) is not dict or type(assets) is not dict or not set(assets)<=POLICY_ASSETS or not REQUIRED<=inventory.keys() or
                not 1<=len(inventory)+len(assets)<=MAX_FILES):
            raise RootDenied('ENGINE_INVENTORY_INVALID','Activation has no complete bounded helper inventory.')
        bodies={};size=0
        for entries,suffix in ((inventory,'py'),(assets,'json')):
            for name,expected in entries.items():
                if (not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*\.'+suffix,name) or
                        type(expected) is not str or not re.fullmatch('[0-9a-f]{64}',expected)):
                    raise RootDenied('ENGINE_INVENTORY_INVALID','An approved helper name or digest is invalid.')
                body=read_file(root/'project_memory/scripts'/name,MAX_SOURCE_BYTES);size+=len(body)
                if size>MAX_BUNDLE_BYTES:raise RootDenied('ENGINE_TOO_LARGE','The approved helper bundle exceeds its bound.')
                if sha(body)!=expected:raise RootDenied('ENGINE_CHANGED','A project helper changed after activation. Re-verify it through setup.')
                bodies[name]=body
        return bodies

    @contextlib.contextmanager
    def snapshot(self,root):
        bundle=self.approved_bundle(root)
        cache=private_cache(self.path.parent/'cowork-runtime')
        with tempfile.TemporaryDirectory(prefix='engine-',dir=cache) as name:
            scripts=Path(name)
            for filename,body in bundle['files'].items():
                fd=os.open(scripts/filename,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                with os.fdopen(fd,'wb') as stream:stream.write(body)
            yield Snapshot(bundle['root'],scripts,bundle['version'],bundle['registry_sha256'],bundle['files_sha256'],self)
