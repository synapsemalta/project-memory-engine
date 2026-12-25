# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Internal coordinator for a verified 6.5 package's complete file plan.

Package verification, user authorization and actual caller quiescence belong to
the installer front door. These functions do not stop applications, grant trust,
download packages or authorize a live upgrade. A digest binds a retry to the
already-verified package; it is not a substitute for verifying that package.
"""
from __future__ import annotations
import json
import os
import stat
from pathlib import Path
import time
import uuid

from memory_v65_upgrade_files import FileBundle, atomic_write
from memory_v65_upgrade_pair import UpgradePair, plain, additive_tables
from memory_v65_preservation import compare_pairs

VERSION = '8.3.1'


def read_record(path):
    path = plain(path)
    if not path.exists(): return None
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('An upgrade record must be one regular file, without aliases.')
    if info.st_size > 16 * 1024 * 1024:
        raise ValueError('Upgrade record exceeds the supported bound; preserve it for review.')
    value = json.loads(path.read_bytes())
    if type(value) is not dict or value.get('state') not in {'backing_up', 'installing', 'complete'}:
        raise ValueError('Unrecognized upgrade/rollback record; preserve it for review.')
    return value


def private_directory(path):
    path = plain(path)
    if os.name == 'nt':
        import memory_v62_fs as fs
        fs.private_directory(path)
    else:
        path.mkdir(parents=True, exist_ok=False, mode=0o700)
    return path


def retained_report(memory, journal):
    audit = plain(journal['audit'])
    if audit.parent != memory / 'upgrade-audits':
        raise ValueError('Invalid retained audit location.')
    return audit, read_record(audit / 'OPERATION-REPORT.json')


def publication_complete(memory, journal):
    """An already-current shortcut must not hide an unfinished publication."""
    return bool(journal and journal['state'] == 'complete'
                and retained_report(memory, journal)[1] == journal)


def completion_candidate(memory, previous):
    if previous is None:
        return None
    _, report = retained_report(memory, previous)
    if previous == report:
        return None
    if previous['state'] != 'complete' and (report is None or report['state'] != 'complete'):
        return None
    complete, partial = (previous, report) if previous['state'] == 'complete' else (report, previous)
    if partial is None or partial['state'] != 'installing':
        raise ValueError('Completion publication differs beyond its final boundary; preserve and review.')
    # Rollback computes its preservation proof immediately before completion.
    # Upgrade already persisted the same proof with its schema commit.
    normalized = dict(partial)
    if complete.get('kind') == 'rollback' and 'preservation_proof' not in normalized:
        normalized['preservation_proof'] = complete.get('preservation_proof')
    normalized['state'] = 'complete'
    if normalized != complete:
        raise ValueError('Completion publication records disagree; preserve and review.')
    return complete


def repair_completion(pair, project, payloads, identity, journal, pending, rollback):
    """Reconcile publication only, after proving all original effects survived."""
    if any(journal.get(k) != v for k, v in identity.items()):
        raise ValueError('Resume requires the original exact package and project/epoch.')
    audit, _ = retained_report(project / 'project_memory', journal)
    observed = pair.before
    pair.resume(audit, journal)
    record = journal['pair_preservation']
    expected = record['before'] if rollback else record.get('after')
    if observed != expected:
        raise ValueError('Memory changed after interruption; preserve newer writes and review recovery.')
    if (journal.get('memory_restored') is not False or journal.get('native_host_qualified') is not False
            or (rollback and (record.get('after') is not None or record.get('schema_committed') is not False))
            or (not rollback and record.get('schema_committed') is not True)):
        raise ValueError('The completed operation record is inconsistent.')
    proof = compare_pairs(record['before'], observed,
        allowed_new_tables=None if rollback else {'continuity': additive_tables()})
    if not proof['preserved'] or proof != journal.get('preservation_proof'):
        raise ValueError('The completion preservation proof changed.')
    bundle = (FileBundle.from_record(project, audit, journal['file_plan']) if rollback
              else FileBundle(project, payloads))
    if bundle.rollback is not rollback:
        raise ValueError('The completion file plan belongs to a different operation.')
    bundle.verify_installed(audit, journal['file_plan'])
    raw = (json.dumps(journal, sort_keys=True, indent=2) + '\n').encode()
    atomic_write(audit / 'OPERATION-REPORT.json', raw)
    atomic_write(pending, raw)
    return {**identity, 'state': 'complete', 'audit': str(audit), 'memory_restored': False,
            'prior_memory_preserved': True, 'code_only_rollback': rollback,
            'added_tables': proof['added_tables'], 'native_host_qualified': False,
            'completion_publication_repaired': True}


def apply_verified_plan(project, payloads, package_sha256, *, quiesced=False, resume=False):
    return _apply(project, payloads, package_sha256, quiesced=quiesced, resume=resume, rollback=False)


def rollback_verified_install(project, package_sha256, *, quiesced=False, resume=False):
    """Restore the whole retained file plan, preserving all current memory rows."""
    return _apply(project, None, package_sha256, quiesced=quiesced, resume=resume, rollback=True)


def _apply(project, payloads, package_sha256, *, quiesced, resume, rollback):
    if type(package_sha256) is not str or len(package_sha256) != 64 or any(c not in '0123456789abcdef' for c in package_sha256):
        raise ValueError('An exact verified package digest is required.')
    project = plain(project); memory = project / 'project_memory'
    kind = 'rollback' if rollback else 'upgrade'
    pending = memory / 'runtime' / (kind + '-' + VERSION + '.json')
    other = memory / 'runtime' / (('upgrade' if rollback else 'rollback') + '-' + VERSION + '.json')
    with UpgradePair(memory, quiesced=quiesced) as pair:
        # Inspect after obtaining both reservations; a concurrent installer must
        # finish or fail before this process chooses a journal/audit.
        previous = read_record(pending); opposite = read_record(other)
        if opposite and not publication_complete(memory, opposite):
            raise ValueError('The opposite operation is incomplete; resume its exact plan first.')
        identity = {'project': str(project), 'project_id': pair.before['stores']['durable']['pm_project_id'],
                    'store_epoch': pair.before['stores']['durable']['pm_store_epoch'],
                    'version': VERSION, 'package_manifest_sha256': package_sha256, 'kind': kind}
        completed = completion_candidate(memory, previous)
        if completed is not None:
            if not resume:
                raise ValueError('Incomplete final publication; resume the exact package first.')
            return repair_completion(pair, project, payloads, identity, completed, pending, rollback)
        interrupted = previous is not None and previous['state'] != 'complete'
        if interrupted:
            if not resume: raise ValueError('Interrupted operation; retain the audit and resume its exact package.')
            if any(previous.get(k) != v for k,v in identity.items()):
                raise ValueError('Resume requires the original exact package and project/epoch.')
            journal = previous; audit = plain(journal['audit'])
            if audit.parent != memory / 'upgrade-audits':
                raise ValueError('Invalid retained audit location.')
            if journal.get('pair_preservation') is None:
                if journal.get('file_plan') is not None or journal['state'] != 'backing_up':
                    raise ValueError('File installation cannot precede complete paired backups.')
                # No source file or schema effect is allowed in this phase.
                # Keep any incomplete copies intact and take a fresh complete
                # pair in a new audit; never overwrite the partial evidence.
                retained = str(audit)
                audit = private_directory(memory / 'upgrade-audits' / (VERSION + '-' + kind + '-retry-' + uuid.uuid4().hex))
                journal = {**journal, 'audit': str(audit),
                           'retained_incomplete_audits': journal.get('retained_incomplete_audits', []) + [retained]}
        else:
            if resume: raise ValueError('No interrupted operation is available to resume.')
            audit = private_directory(memory / 'upgrade-audits' / (VERSION + '-' + kind + '-' + time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8]))
            journal = {**identity, 'state': 'backing_up', 'audit': str(audit), 'pair_preservation': None, 'file_plan': None,
                       'memory_restored': False, 'native_host_qualified': False,
                       'recovery': 'Retain current stores and this audit. Resume the exact package while callers are quiesced. Never restore one database.'}

        def write_journal(value):
            raw = (json.dumps(value, sort_keys=True, indent=2) + '\n').encode()
            atomic_write(audit / 'OPERATION-REPORT.json', raw)
            atomic_write(pending, raw)

        if rollback:
            if interrupted and journal.get('file_plan'):
                bundle = FileBundle.from_record(project, audit, journal['file_plan'])
            else:
                source = opposite
                if not source or source['state'] != 'complete' or any(source.get(k) != identity[k] for k in ('project', 'project_id', 'store_epoch', 'package_manifest_sha256')):
                    raise ValueError('A complete upgrade for this exact package and project is required for code-only rollback.')
                original_audit = plain(source['audit'])
                if original_audit.parent != memory / 'upgrade-audits': raise ValueError('Invalid original audit location.')
                original = FileBundle.from_record(project, original_audit, source['file_plan'])
                reverse = original.rollback_payloads(original_audit, source['file_plan'])
                bundle = FileBundle(project, reverse, rollback=True)
                journal['original_upgrade_audit'] = str(original_audit)
        else:
            bundle = FileBundle(project, payloads)
        if not interrupted or journal.get('pair_preservation') is None: write_journal(journal)
        if journal.get('pair_preservation'):
            pair.resume(audit, journal)
        else:
            pair.backup(audit, journal, write_journal)
        if journal.get('file_plan'):
            bundle.verify_record(audit, journal['file_plan'])
        else:
            journal['file_plan'] = bundle.backup(audit, resume=interrupted)
            write_journal(journal)
        if not rollback:
            journal['preservation_proof'] = pair.stage_schema(journal, write_journal)
        journal['state'] = 'installing'; write_journal(journal)
        bundle.install(audit, journal['file_plan'])
        if rollback:
            journal['preservation_proof'] = pair.unchanged()
            if not journal['preservation_proof']['preserved']:
                raise ValueError('Memory changed during code-only rollback; preserve and review.')
        else:
            pair.commit_schema(journal, write_journal)
        bundle.verify_installed(audit, journal['file_plan'])
        journal['state'] = 'complete'; write_journal(journal)
        return {**identity, 'state': 'complete', 'audit': str(audit), 'memory_restored': False,
                'prior_memory_preserved': True, 'code_only_rollback': rollback,
                'added_tables': journal['preservation_proof']['added_tables'], 'native_host_qualified': False}
