# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only inventories for already coordinated schema-8/3 upgrade connections.

This module opens no files or connections, creates no backup, executes no writes
and grants no upgrade/rollback authority. The caller owns paired coordination and
quiescence. Inventories contain hashes and counts, never row values or SQL text.
Compare live-before with live-after; an online backup's journal mode may differ.
"""
from __future__ import annotations
import hashlib
import json
import math
import os
import sqlite3

FORMAT='pm650-pair-preservation-v1'
PLANES={'durable':('meta','8'),'continuity':('continuity_meta','3')}


def canonical(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':')).encode('utf-8')


def digest(value):return hashlib.sha256(canonical(value)).hexdigest()


def quoted(name):
    if type(name) is not str or not name or '\0' in name:raise ValueError('Invalid SQLite identifier.')
    return '"'+name.replace('"','""')+'"'


def cell(value):
    if value is None:return ['null']
    if type(value) is int:return ['integer',str(value)]
    if type(value) is float:
        if not math.isfinite(value):raise ValueError('Nonfinite stored number cannot be inventoried.')
        return ['real',value.hex()]
    if type(value) is str:return ['text',value]
    if type(value) is bytes:return ['blob',value.hex()]
    raise ValueError('Unsupported SQLite value type.')


def inventory(conn,metadata_table,expected_schema):
    """Hash every table, including vector bytes, history and SQLite sequences."""
    if not conn.in_transaction:raise ValueError('An explicit coordinated transaction is required.')
    identity=dict(conn.execute('SELECT key,value FROM main.'+quoted(metadata_table)))
    if identity.get('schema_version')!=expected_schema:raise ValueError('Unsupported store schema.')
    selected={key:identity.get(key) for key in ('pm_project_id','pm_store_epoch')}
    if not all(type(v) is str and v for v in selected.values()):raise ValueError('Missing store identity.')
    schema={};tables={}
    for kind,name,owner,sql in conn.execute(
            "SELECT type,name,tbl_name,sql FROM main.sqlite_master ORDER BY type,name"):
        schema[kind+':'+name]={'type':kind,'table':owner,'sql_sha256':digest(sql)}
        if kind!='table':continue
        columns=[tuple(row) for row in conn.execute('PRAGMA main.table_xinfo('+quoted(name)+')')]
        if not columns:raise ValueError('Table column inventory unavailable.')
        # Virtual-table hidden control columns are not stored rows. Generated
        # visible columns remain included, as they are in SELECT *.
        names=[quoted(row[1]) for row in columns if row[6]!=1]
        if not names:raise ValueError('Table has no inspectable columns.')
        # Some working-store queries use implicit rowid as ordering evidence.
        # Preserve that identity too; equal visible values alone are not enough.
        alias=next((n for n in ('rowid','_rowid_','oid') if n not in {str(r[1]).lower() for r in columns}),None)
        if alias is None:raise ValueError('All implicit row-identity names are shadowed.')
        try:conn.execute('SELECT '+alias+' FROM main.'+quoted(name)+' LIMIT 0')
        except sqlite3.OperationalError as error:
            if 'no such column' not in str(error).lower():raise
            alias=None  # WITHOUT ROWID tables have only their explicit keys.
        if alias is not None:names.insert(0,alias)
        order=','.join('typeof('+n+'),'+n+' COLLATE BINARY' for n in names)
        query='SELECT '+','.join(names)+' FROM main.'+quoted(name)+' ORDER BY '+order
        h=hashlib.sha256();count=0
        for row in conn.execute(query):
            raw=canonical([cell(value) for value in row])
            h.update(len(raw).to_bytes(8,'big'));h.update(raw);count+=1
        tables[name]={'row_count':count,'rows_sha256':h.hexdigest(),'columns_sha256':digest(columns),
                      'implicit_row_identity':alias}
    return {'schema_version':expected_schema,**selected,
        'journal_mode':conn.execute('PRAGMA main.journal_mode').fetchone()[0],
        'user_version':conn.execute('PRAGMA main.user_version').fetchone()[0],
        'application_id':conn.execute('PRAGMA main.application_id').fetchone()[0],
        'encoding':conn.execute('PRAGMA main.encoding').fetchone()[0],
        'schema':schema,'tables':tables}


def capture_pair(connections):
    if os.environ.get('MEMORY_DIRECT_IO')!='1':raise ValueError('MEMORY_DIRECT_IO=1 is required.')
    if set(connections)!=set(PLANES):raise ValueError('Both exact store connections are required.')
    if not all(conn.in_transaction for conn in connections.values()):
        raise ValueError('Coordinate both stores before either inventory is read.')
    stores={plane:inventory(connections[plane],*spec) for plane,spec in PLANES.items()}
    if any(stores['durable'][key]!=stores['continuity'][key] for key in ('pm_project_id','pm_store_epoch')):
        raise ValueError('Conflicting store-pair identity.')
    body={'format':FORMAT,'stores':stores}
    return {**body,'sha256':digest(body)}


def checked(value):
    if type(value) is not dict or set(value)!={'format','stores','sha256'} or value['format']!=FORMAT:
        raise ValueError('Unsupported preservation inventory.')
    if value['sha256']!=digest({k:v for k,v in value.items() if k!='sha256'}):
        raise ValueError('Preservation inventory changed.')
    if type(value['stores']) is not dict or set(value['stores'])!=set(PLANES):
        raise ValueError('Incomplete preservation pair.')
    for plane,(meta,version) in PLANES.items():
        store=value['stores'][plane]
        fields={'schema_version','pm_project_id','pm_store_epoch','journal_mode',
                'user_version','application_id','encoding','schema','tables'}
        if (type(store) is not dict or set(store)!=fields or store.get('schema_version')!=version or
                type(store.get('tables')) is not dict or meta not in store['tables'] or
                type(store.get('schema')) is not dict or 'table:'+meta not in store['schema']):
            raise ValueError('Incomplete store inventory.')
        for key in ('pm_project_id','pm_store_epoch','journal_mode','encoding'):
            if type(store[key]) is not str or not store[key]:raise ValueError('Invalid store metadata.')
        for key in ('user_version','application_id'):
            if type(store[key]) is not int:raise ValueError('Invalid store metadata.')
        for table in store['tables'].values():
            if (type(table) is not dict or set(table)!={'row_count','rows_sha256','columns_sha256','implicit_row_identity'} or
                    type(table['row_count']) is not int or table['row_count']<0):
                raise ValueError('Invalid table inventory.')
            if table['implicit_row_identity'] not in (None,'rowid','_rowid_','oid'):
                raise ValueError('Invalid row-identity inventory.')
            for key in ('rows_sha256','columns_sha256'):
                if type(table[key]) is not str or len(table[key])!=64 or any(c not in '0123456789abcdef' for c in table[key]):
                    raise ValueError('Invalid table digest.')
    if any(value['stores']['durable'][k]!=value['stores']['continuity'][k] for k in ('pm_project_id','pm_store_epoch')):
        raise ValueError('Conflicting preservation pair identity.')
    return value['stores']


def compare_pairs(before,after,*,allowed_new_tables=None):
    """Preserve all old data; permit only explicitly named additive tables.

    With no allowlist this also checks code-only rollback after newer writes.
    It never decides that old backup content may replace current memory.
    """
    old,new=checked(before),checked(after);allowed=allowed_new_tables or {}
    if type(allowed) is not dict or set(allowed)-set(PLANES):raise ValueError('Invalid additive-table scope.')
    for names in allowed.values():
        if type(names) not in (list,tuple,set) or not all(type(n) is str and n for n in names):
            raise ValueError('Explicit additive table names required.')
    differences=[];additions={}
    for plane in PLANES:
        a,b=old[plane],new[plane];accepted=set(allowed.get(plane,[]))-set(a['tables'])
        for key in set(a)|set(b):
            if key not in ('tables','schema') and a.get(key)!=b.get(key):
                differences.append({'plane':plane,'kind':'metadata_changed','name':key})
        for name,previous in a['tables'].items():
            if b['tables'].get(name)!=previous:
                differences.append({'plane':plane,'kind':'existing_table_changed','name':name})
        additions[plane]=sorted(set(b['tables'])-set(a['tables']))
        for name in additions[plane]:
            if name not in accepted:differences.append({'plane':plane,'kind':'unexpected_table','name':name})
        for name,previous in a['schema'].items():
            if b['schema'].get(name)!=previous:
                differences.append({'plane':plane,'kind':'existing_schema_changed','name':name})
        for name,entry in b['schema'].items():
            if name not in a['schema'] and entry['table'] not in accepted:
                differences.append({'plane':plane,'kind':'unexpected_schema','name':name})
    return {'preserved':not differences,'differences':differences,'added_tables':additions,
        'before_sha256':before['sha256'],'after_sha256':after['sha256'],
        'scope':'provided coordinated inventories only','upgrade_authorized':False,
        'rollback_authorized':False,'native_qualification':False}
