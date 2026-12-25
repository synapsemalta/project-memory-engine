# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Review and save trust for exactly the hooks installed by this setup version.

The GUI calls allow() only from its explicit user approval button. Tests use
disposable configuration homes; no bypass flags or chat/turn operations exist here.
"""
from __future__ import annotations
import copy
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import uuid

from .codex_cli import CodexClient, cli_candidates, codex_home, inspect_cli, install_private_cli
from .integrations import integration_plan
from .legacy import memory_command, migrate_project_memory_hooks, old_project_hooks
from . import APPLICATION_FILES
from .system import SetupError, Cancelled, atomic_write, digest, plain, read_json, setup_lock, write_json

EVENT_LABELS = {
    'sessionStart':'When a chat starts',
    'userPromptSubmit':'When you send a message',
    'postToolUse':'After a tool finishes',
    'stop':'When Codex finishes a reply',   # 6.6.8: it showed as the raw name "stop"
    'preCompact':'Before a long chat is condensed',
    'postCompact':'After a long chat is condensed',
}


def _same_path(a, b):
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


def _signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',',':')).encode()).hexdigest()


def _old_hook_count(root):
    try:
        return sum(item['handlers'] or 0 for item in old_project_hooks(Path(root),'codex') if item['state']=='found')
    except (OSError, SetupError):
        return 0


def review_roots(loc, selected=()):
    """The selected projects plus every project Setup set up for Codex earlier (6.6.7, F40),
    so Allow Project Memory also replaces older project hooks in projects not selected now."""
    roots=[str(plain(Path(p))) for p in selected]
    try:projects=read_json(loc.state_file).get('projects') or {}
    except SetupError:projects={}
    for key,entry in projects.items():
        if isinstance(entry,dict) and 'codex' in (entry.get('hosts') or []) and Path(key).is_dir():
            roots.append(str(plain(Path(key))))
    seen=set();unique=[]
    for root in roots:
        token=os.path.normcase(root)
        if token not in seen:seen.add(token);unique.append(root)
    return unique


class HookReview:
    def __init__(self, loc, host=None, *, emit=None, cancel=None, client_factory=CodexClient, project_roots=()):
        self.loc, self.host = loc, host
        self.emit = emit or (lambda *args: None)
        self.cancel = cancel or threading.Event()
        self.client_factory = client_factory
        self.home = codex_home(loc)
        self.project_roots = list(dict.fromkeys(str(plain(Path(root))) for root in project_roots))

    def _owned(self):
        state = read_json(self.loc.state_file)
        saved = state.get('hooks',{}).get('codex',{})
        wanted = integration_plan(self.loc, 'codex')['hooks']
        if (saved.get('pending') or saved.get('path') != str(wanted['path'])
                or saved.get('entries') != wanted['entries']
                or state.get('integrations',{}).get('codex',{}).get('status') != 'installed'):
            raise SetupError('CODEX_SETUP_REQUIRED', 'Finish Install / update for Codex with this setup version first.',
                             'Return to Install / update. Existing project memories are preserved.')
        target = plain(wanted['path'])
        actual = read_json(target).get('hooks',{})
        pairs = []
        for event, entries in wanted['entries'].items():
            for entry in entries:
                if actual.get(event,[]).count(entry) != 1:
                    raise SetupError('CODEX_HOOK_CHANGED', 'A Project Memory hook is missing, changed or duplicated.',
                                     'Run setup diagnostics and repair the integration before allowing it.')
                for handler in entry['hooks']:
                    pairs.append((event[0].lower()+event[1:], handler['command']))
        expected = {p.relative_to(self.loc.bundle).as_posix():digest(p)
                    for p in (self.loc.bundle/'pmsetup').glob('*.py')}
        expected.update({name:digest(self.loc.bundle/name) for name in APPLICATION_FILES})
        from .adapter_inventory import verify_application
        try:expected=verify_application(self.loc,expected)
        except (OSError,ValueError) as error:
            raise SetupError('CODEX_SETUP_CHANGED', 'The installed Project Memory components need verification.',
                             'Review the base release and any incomplete adapter repair. No hook permissions have been changed.') from error
        return {'source':str(target), 'pairs':pairs, 'file_sha256':digest(target),
                'state_hooks_sha256':_signature(saved), 'application_sha256':_signature(expected)}

    def _snapshot(self, cli):
        owned = self._owned()
        if digest(Path(cli['path'])) != cli['sha256']:
            raise SetupError('CODEX_HELPER_CHANGED', 'The Codex helper changed. Check again before allowing hooks.')
        with self.client_factory(cli['path'], self.home, cwd=self.loc.home, cancel=self.cancel) as client:
            result = client.call('hooks/list', {'cwds':[str(self.loc.home), *self.project_roots]})
            config = client.call('config/read', {'includeLayers':True, 'cwd':str(self.loc.home)})
            requirements = client.call('configRequirements/read', {}).get('requirements') or {}
        entries = result.get('data',[])
        home_entries=[entry for entry in entries if _same_path(entry.get('cwd',''),self.loc.home)]
        if len(home_entries) != 1:
            raise SetupError('CODEX_RESPONSE', 'Codex did not return settings for this user.')
        entry = home_entries[0]
        if entry.get('errors'):
            raise SetupError('CODEX_HOOK_CONFIG', 'Codex found an error in its hook configuration.',
                             'Review the configuration error before allowing hooks. Existing settings are preserved.')
        features = config.get('config',{}).get('features') or {}
        restrictions = requirements.get('featureRequirements') or {}
        if (requirements.get('allowManagedHooksOnly') is True
                or restrictions.get('hooks') is False or restrictions.get('codex_hooks') is False):
            raise SetupError('CODEX_ORGANISATION_POLICY', 'Your organisation does not allow these local hooks.',
                             'Ask your administrator to permit Project Memory. Setup will not change managed policy.')
        if features.get('hooks') is False or features.get('codex_hooks') is False:
            raise SetupError('CODEX_HOOKS_OFF', 'Hook support is switched off in Codex.',
                             'Your existing choice is preserved. Turn hook support on in Codex before reviewing these permissions.')
        hooks = []
        for event, command in owned['pairs']:
            matches = [h for h in entry.get('hooks',[]) if h.get('eventName') == event
                       and h.get('handlerType') == 'command' and h.get('command') == command
                       and _same_path(h.get('sourcePath',''), owned['source'])]
            if len(matches) != 1:
                raise SetupError('CODEX_HOOK_NOT_FOUND', 'Codex has not loaded the expected Project Memory hooks.',
                                 'Choose Check again. If this continues, reopen Codex and run setup diagnostics.')
            h = matches[0]
            if h.get('isManaged') or h.get('source') != 'user' or not h.get('key') or not h.get('currentHash'):
                raise SetupError('CODEX_HOOK_SCOPE', 'This hook is outside the user settings setup can approve.')
            hooks.append({key:h[key] for key in ('key','eventName','command','sourcePath','currentHash','enabled','trustStatus')})
        layers = [layer for layer in config.get('layers') or []
                  if layer.get('name',{}).get('type') == 'user'
                  and layer['name'].get('profile') is None
                  and _same_path(layer['name'].get('file',''), self.home/'config.toml')]
        if len(layers) != 1 or not layers[0].get('version'):
            raise SetupError('CODEX_CONFIG_VERSION', 'Codex did not provide a settings revision to protect this change.')
        if self._owned() != owned:
            raise SetupError('CODEX_HOOK_CHANGED', 'The hook definitions changed while they were being checked.')
        project_reviews=self._project_reviews(entries,owned)
        return {'project_reviews':project_reviews,'cli':copy.deepcopy(cli), 'hooks':hooks, 'config_version':layers[0]['version'],
                'old_project_hooks':sum(p['old_hook_count'] for p in project_reviews),
                'owned':owned, 'status':'trusted' if all(h['enabled'] and h['trustStatus']=='trusted' for h in hooks) else 'review_required',
                'review_id':str(uuid.uuid4()), 'checked_at':time.time(),
                'execution_verified':False, 'full_native_lifecycle_qualified':False}

    def _project_reviews(self, entries, owned):
        reviews=[]
        for root in self.project_roots:
            # 6.6.7 (F40): older Project Memory hooks inside a project make the global hooks
            # stand down there. They are replaced (backed up) once Codex trusts the new ones.
            old=_old_hook_count(root)
            found=[item for item in entries if _same_path(item.get('cwd',''),root)]
            if len(found)!=1 or found[0].get('errors'):
                reviews.append({'project':root,'status':'old_hooks_found' if old else 'unverified','review_count':None,
                                'old_hook_count':old});continue
            # Other hooks that mention Project Memory but are not recognisably its own stay the
            # person's to review in Codex; Setup never trusts or removes them.
            pending=[h for h in found[0].get('hooks',[]) if h.get('enabled') and not h.get('isManaged')
                     and h.get('trustStatus')!='trusted' and 'project_memory' in str(h.get('command',''))
                     and not _same_path(h.get('sourcePath',''),owned['source']) and not memory_command(h.get('command',''))]
            status='old_hooks_found' if old else 'review_required' if pending else 'no_additional_review_reported'
            reviews.append({'project':root,'status':status,'review_count':len(pending),'old_hook_count':old})
        return reviews

    def _replace_old_hooks(self, review):
        """After Codex trusts the new global hooks: back up and remove the older Project Memory
        hooks inside each reviewed project (6.6.7, F40), so the new ones take their place when the
        person clicks Allow. Other hooks are kept. Never raises: a project that
        cannot be changed keeps its file and is reported."""
        replaced=[]
        for root in self.project_roots:
            if not _old_hook_count(root):continue
            try:
                for item in migrate_project_memory_hooks(self.loc, Path(root), 'codex'):
                    replaced.append({**item,'project':root})
            except (OSError, SetupError) as error:
                replaced.append({'project':root,'state':'not_changed','handlers_removed':0,
                                 'error':getattr(error,'code',type(error).__name__)})
        reviews=[]
        for item in review.get('project_reviews',[]):
            old=_old_hook_count(item['project'])
            status=item['status']
            if old:status='old_hooks_found'
            elif status=='old_hooks_found':
                status='review_required' if item.get('review_count') else 'no_additional_review_reported' if item.get('review_count')==0 else 'unverified'
            reviews.append({**item,'status':status,'old_hook_count':old})
        return dict(review, project_reviews=reviews, old_project_hooks=sum(p['old_hook_count'] for p in reviews),
                    old_hooks_replaced=replaced)

    def inspect(self, *, allow_download=True, cli=None):
        with setup_lock(self.loc.data):
            if self.cancel.is_set():
                raise Cancelled()
            self._owned()
            self.emit('codex', 'Looking for the Codex component used to review permissions', None)
            if cli is not None:
                return self._snapshot(cli)
            failures = []
            for path, source in cli_candidates(self.loc, self.host):
                if self.cancel.is_set():
                    raise Cancelled()
                try:
                    found = inspect_cli(path, source)
                    result = self._snapshot(found)
                    self.emit('codex', 'Codex settings checked', 100)
                    return result
                except SetupError as error:
                    # Settings, ownership and policy failures cannot be repaired
                    # by switching to another CLI. Preserve those exact refusals.
                    if error.code not in ('CODEX_HELPER_OLD','CODEX_CONNECTION','CODEX_TIMEOUT','PROCESS_START_FAILED','PROCESS_TIMEOUT'):
                        raise
                    failures.append(error.code)
            if not allow_download:
                raise SetupError('CODEX_HELPER_MISSING', 'A compatible Codex helper was not found.',
                                 'Setup can download a verified private copy. No terminal or Node.js installation is needed.')
            found = install_private_cli(self.loc, self.emit, self.cancel)
            result = self._snapshot(found)
            self.emit('codex', 'Codex helper ready', 100)
            return result

    @staticmethod
    def _approval_identity(review):
        return {'cli':review['cli'], 'owned':review['owned'],
                'hooks':[{k:h[k] for k in ('key','eventName','command','sourcePath','currentHash','enabled')}
                         for h in review['hooks']]}

    @staticmethod
    def _definitions(review):
        value = HookReview._approval_identity(review)
        for hook in value['hooks']:
            hook.pop('enabled')
        return value

    def allow(self, reviewed):
        """Called by the GUI's explicit Allow button; never during inspection."""
        with setup_lock(self.loc.data):
            self.emit('codex', 'Rechecking the exact permissions you reviewed', None)
            fresh = self._snapshot(reviewed['cli'])
            # An earlier uncertain save may already have completed. Trust is
            # idempotent, but only the same reviewed definitions can use this path.
            if fresh['status'] == 'trusted' and self._definitions(fresh) == self._definitions(reviewed):
                return self._record(fresh)
            same_definitions = self._approval_identity(fresh) == self._approval_identity(reviewed)
            if not same_definitions:
                raise SetupError('CODEX_REVIEW_CHANGED', 'The hooks changed after your review.',
                                 'Choose Check again and review the new definitions before allowing them.')
            if fresh['config_version'] != reviewed['config_version']:
                raise SetupError('CODEX_SETTINGS_CHANGED', 'Codex settings changed after your review.',
                                 'Choose Check again. No existing settings were overwritten.')
            target = plain(self.home/'config.toml')
            backup = self.loc.data/'backups/codex-hook-review'/reviewed['review_id']/'config.toml'
            if target.is_file():
                atomic_write(backup, target.read_bytes())
            values = {h['key']:{'trusted_hash':h['currentHash'], 'enabled':True} for h in fresh['hooks']}
            self.emit('codex', 'Saving your Project Memory hook permissions in Codex', None)
            try:
                with self.client_factory(fresh['cli']['path'], self.home, cwd=self.loc.home, cancel=self.cancel) as client:
                    client.call('config/batchWrite', {'edits':[{'keyPath':'hooks.state','mergeStrategy':'upsert','value':values}],
                        'filePath':str(target), 'expectedVersion':fresh['config_version'], 'reloadUserConfig':True})
            except SetupError:
                # A lost response is not proof that the atomic write failed.
                current = self._snapshot(fresh['cli'])
                if current['status'] != 'trusted' or self._definition_hashes(current) != self._definition_hashes(fresh):
                    raise
                return self._record(current)
            current = self._snapshot(fresh['cli'])
            if current['status'] != 'trusted' or self._definition_hashes(current) != self._definition_hashes(fresh):
                raise SetupError('CODEX_PERMISSION_UNVERIFIED', 'Codex has not confirmed these permissions.',
                                 'Choose Check again. Keep the saved report; setup will not assume the hooks are active.')
            return self._record(current)

    @staticmethod
    def _definition_hashes(review):
        return {h['key']:h['currentHash'] for h in review['hooks']}

    def _record(self, review):
        # 6.6.7 (F40): only now that Codex trusts the new global hooks are the older hooks
        # inside projects replaced, so one working set of hooks is always in place.
        if any(_old_hook_count(root) for root in self.project_roots):
            self.emit('codex', 'Replacing older Project Memory hooks in your projects (backed up first)', None)
        review = self._replace_old_hooks(review)
        state = read_json(self.loc.state_file)
        codex = state.setdefault('integrations',{}).setdefault('codex',{})
        codex['hook_trust'] = {
            'status':'trusted', 'verified_at':review['checked_at'],
            'definition_hashes':self._definition_hashes(review),
            'source':'native_codex_hooks_list', 'execution_verified':False}
        if review['old_hooks_replaced']:
            codex['old_hooks_replaced'] = {'at':time.time(), 'items':review['old_hooks_replaced']}
        state['codex_helper'] = review['cli']
        write_json(self.loc.state_file, state)
        self.emit('codex', 'Codex confirms: Project Memory hooks are allowed', 100)
        return review
