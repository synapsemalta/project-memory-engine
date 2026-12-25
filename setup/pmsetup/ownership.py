# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Only remove owned, unchanged files and exact owned hook entries."""
from __future__ import annotations
import copy
import hashlib
from pathlib import Path
import time
from .system import SetupError, atomic_write, plain, read_json, write_json, digest


class Ownership:
    def __init__(self, data: Path, state: dict):
        self.data, self.state = data, state
        self.state.setdefault("files", {})
        self.state.setdefault("hooks", {})
        self.state.setdefault("integrations", {})

    def put(self, path: Path, content: bytes, owner: str, *, executable=False, restore_original=True):
        path = plain(path)
        key = str(path)
        saved = self.state["files"].get(key)
        sha = hashlib.sha256(content).hexdigest()
        actual = digest(path) if path.is_file() else None
        accepted = {saved["sha256"], sha} if saved else set()
        if saved and saved.get("pending"):
            accepted.add(saved.get("preimage_sha256"))
        if saved and path.exists() and actual not in accepted:
            raise SetupError("LOCAL_CHANGES", f"{path.name} was changed after installation.", "Review your changes before replacing it. Setup has preserved the file.")
        if saved and saved["owner"] != owner:
            raise SetupError("OWNERSHIP_CONFLICT", "This file belongs to a different integration.")
        previous = saved.get("backup") if saved else None
        if not saved and path.exists():
            backup = self.data / "backups" / time.strftime("%Y%m%d-%H%M%S") / (hashlib.sha256(key.encode()).hexdigest() + ".bak")
            atomic_write(backup, path.read_bytes())
            previous = str(backup)
        # Journal ownership before effect; a retry accepts both its planned bytes
        # and the backed-up preimage. The manifest itself is saved by the caller.
        record = {"owner": owner, "sha256": sha, "backup": previous,
                  "backup_sha256": digest(Path(previous)) if previous else None,
                  "preimage_sha256": actual, "pending": True, "restore_original": restore_original}
        self.state["files"][key] = record
        write_json(self.data / "installation.json", self.state)
        atomic_write(path, content)
        if executable:
            path.chmod(path.stat().st_mode | 0o100)
        record["pending"] = False
        write_json(self.data / "installation.json", self.state)

    def hooks(self, path: Path, additions: dict, owner: str, *, dry_run=False):
        path = plain(path)
        doc = read_json(path)
        if not isinstance(doc, dict) or not isinstance(doc.get("hooks", {}), dict):
            raise SetupError("HOOK_FORMAT", "The existing hooks configuration has an unsupported format.")
        doc.setdefault("hooks", {})
        prior = self.state["hooks"].get(owner)
        old_doc = copy.deepcopy(doc)
        if prior and prior["path"] != str(path):
            raise SetupError("HOOK_LOCATION_CHANGED", "The previous hooks file is in a different location.", "Remove the previous integration first.")
        old_entries=prior.get('previous_entries',prior['entries']) if prior else {}
        def present(entries):
            return all(entry in doc['hooks'].get(event,[]) for event,items in entries.items() for entry in items)
        if prior and path.exists() and not (present(old_entries) or (prior.get('pending') and present(prior['entries']))):
            raise SetupError('LOCAL_HOOK_CHANGES','Previously installed hook entries were changed or removed.',
                             'Review the edited hooks before updating. Setup will not add a second command beside an edited hook.')
        if prior:
            combined=copy.deepcopy(old_entries)
            for event,items in prior['entries'].items():
                combined.setdefault(event,[]).extend(x for x in items if x not in combined.get(event,[]))
            for event, entries in combined.items():
                doc["hooks"][event] = [entry for entry in doc["hooks"].get(event, []) if entry not in entries]
        for event, entries in additions.items():
            current = doc["hooks"].setdefault(event, [])
            if not isinstance(current, list):
                raise SetupError("HOOK_FORMAT", f"The {event} hooks are not a list.")
            for entry in entries:
                if entry not in current:
                    current.append(entry)
        if dry_run:return
        if old_doc != doc:
            backup = self.data / "backups" / (owner + "-hooks-before.json")
            if path.exists() and not backup.exists():
                atomic_write(backup, path.read_bytes())
        self.state["hooks"][owner] = {"path": str(path), "entries": additions,
            'pending':True,'previous_entries':old_entries}
        write_json(self.data / "installation.json", self.state)
        write_json(path, doc)
        self.state['hooks'][owner]={'path':str(path),'entries':additions}
        write_json(self.data/'installation.json',self.state)

    def settings_fragment(self, fragment_id, path, keys, value, owner, *, dry_run=False, original=None):
        from .settings_fragments import install
        return install(self,fragment_id,path,keys,value,owner,dry_run=dry_run,original=original)

    def remove(self, owner: str) -> list[str]:
        preserved = []
        from .settings_fragments import validate_journal
        validate_journal(self)
        hooks = self.state["hooks"].get(owner)
        if hooks:
            path = plain(Path(hooks["path"]))
            entries_by_event=copy.deepcopy(hooks['entries'])
            if hooks.get('pending'):
                for event,items in hooks.get('previous_entries',{}).items():
                    entries_by_event.setdefault(event,[]).extend(x for x in items if x not in entries_by_event.get(event,[]))
            if path.exists():
                doc = read_json(path)
                for event, entries in entries_by_event.items():
                    current = doc.get("hooks", {}).get(event, [])
                    # An edited command is not ours to remove; leave it visible.
                    for entry in entries:
                        if entry not in current and not hooks.get('pending'):
                            preserved.append(f"Hook {event} is absent or changed; review {path.name}.")
                    remaining = [entry for entry in current if entry not in entries]
                    if remaining:
                        doc["hooks"][event] = remaining
                    elif "hooks" in doc:
                        doc["hooks"].pop(event, None)
                write_json(path, doc)
            self.state["hooks"].pop(owner, None)
        from .settings_fragments import remove as remove_fragments
        fragment_warnings=remove_fragments(self,owner)
        preserved.extend(fragment_warnings)
        # A changed setting can still refer to our wrapper or its saved command.
        # Keep those owned files and the integration visible for explicit review.
        if fragment_warnings:
            self.state['integrations'][owner]={'status':'changes_preserved','hooks':'review_required',
                'next':'Review preserved settings before removing their supporting files.'}
            write_json(self.data/'installation.json',self.state)
            return preserved
        self.state.get('status_lines',{}).pop(owner,None)
        for key, record in list(self.state["files"].items()):
            if record["owner"] != owner:
                continue
            path = plain(Path(key))
            actual = digest(path) if path.is_file() else None
            if record.get("removing") and actual == record.get("backup_sha256"):
                del self.state["files"][key]
                continue
            if path.exists() and actual != record["sha256"]:
                preserved.append(f"Kept changed file: {path.name}")
                continue
            if path.exists():
                record["removing"] = True
                write_json(self.data / "installation.json", self.state)
                if record.get("backup") and record.get('restore_original', True):
                    backup = plain(Path(record["backup"]))
                    if not backup.is_file() or digest(backup) != record.get("backup_sha256"):
                        raise SetupError("BACKUP_MISSING", f"The original backup for {path.name} is missing.")
                    atomic_write(path, backup.read_bytes())
                else:
                    path.unlink()
            del self.state["files"][key]
        if preserved:
            self.state["integrations"][owner] = {"status": "changes_preserved", "hooks": "review_required",
                                               "next": "Review preserved modified files and hook entries in diagnostics."}
        else:
            self.state["integrations"].pop(owner, None)
        write_json(self.data / "installation.json", self.state)
        return preserved
