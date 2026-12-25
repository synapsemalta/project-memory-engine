# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Run the control panel against disposable projects, for tests and screenshots.

usage: devserver.py <work folder> [--projects <folder with project folders> | --seed [--older] [--tidy]] [--port N] [--static <dir>]
Writes <work>/data/installation.json listing the projects (0600, like Setup), starts the panel server on
127.0.0.1 and prints one JSON line {"url", "port", "link_api"}; then serves until killed. 7.8.0: families linked by
hand are Setup's own code and nothing else (pmsetup/families.py, family_actions.py and panel.py in the copy this runs
on): "link_api" says whether that copy has them, and the browser test stops at once when it has not.
       devserver.py <work folder> --link-unlisted <name> <parent name>
adds, to the state of a dev panel already running on that folder, a project Setup lists and the panel does not (its
only app is OpenClaw), linked under the named parent by hand through Setup's own code and lock; then exits.
       devserver.py <work folder> --save-late <words>
saves one more note in Old Project of a dev panel already running on that folder, as a chat would; then exits.
"""
import argparse
import json
import os
import re
from pathlib import Path
import sys
import threading
import uuid

APP = Path(os.environ['PM_APP'])          # Setup's application folder and an engine package (tools/test.py panel names both)
ENGINE = Path(os.environ['PM_ENGINE'])
sys.path.insert(0, str(APP))
import panel  # noqa: E402


def seed(engine, folder, name, more=0):
    memory = folder / 'project_memory'
    memory.mkdir(parents=True)
    (memory / 'config.yaml').write_text('embeddings:\n  mode: off\n')
    (memory / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': engine.version}))
    import sqlite3, contextlib
    with contextlib.closing(sqlite3.connect(memory / 'memory.sqlite')) as c:
        c.executescript(engine.L.DEFAULT_SCHEMA)
        c.execute("INSERT INTO meta(key,value) VALUES('schema_version','6')")
        c.commit()
    core = engine.V.Core(engine.L, str(memory / 'memory.sqlite'), direct_io=True)
    ident = {'host_session_key': 'codex:chat-' + name[:4].lower(), 'agent_id': 'root'}

    def req(**values):
        return {'api_version': 1, 'request_id': str(uuid.uuid4()), **ident, **values}

    def mutate(op, **values):
        out = core.execute(op, req(operation_id=str(uuid.uuid4()), **values))
        assert out['ok'], out
        return out
    migrated = mutate('migrate_project', confirmed=True, quiesced=True)
    ident.update(project_id=migrated['project_id'], store_epoch=migrated['store_epoch'])
    opened = mutate('task_open', task_id='TASK-A', worktree_id='WT-main', objective='Seed the panel',
                    scope={'project_id': ident['project_id'], 'level': 'project'})
    ident.update(task_run_id=opened['data']['task_run_id'], context_generation=opened['data']['context_generation'])
    c1 = core.execute('prepare_context', req(query='Seed', budget={'max_bytes': 65536}))
    mutate('commit_memory', context_id=c1['data']['context_id'], mutations=[
        {'action': 'create', 'kind': 'decision', 'id': 'DEC-PROPOSED-' + name[:3].upper(), 'expected_version': 0,
         'content': {'summary': 'Use pure black on OLED phones', 'body': 'Saves battery.', 'tags': ['dark-mode']}},
        {'action': 'create', 'kind': 'constraint', 'id': 'RULE-PROPOSED-' + name[:3].upper(), 'expected_version': 0,
         'content': {'summary': 'Shared links expire after 30 days', 'body': 'Unless renewed.', 'tags': ['sharing']}},
        {'action': 'create', 'kind': 'step', 'id': 'NOTE-1-' + name[:3].upper(), 'expected_version': 0,
         'content': {'summary': 'Sync runs every 30 seconds on Wi-Fi', 'details': 'And straight away when a note closes.', 'tags': ['sync']}}])
    if more:
        # 8.1: every kind of memory, and more notes than a page draws at once
        def commit(rows):
            ready = core.execute('prepare_context', req(query='Seed', budget={'max_bytes': 65536}))
            mutate('commit_memory', context_id=ready['data']['context_id'], mutations=[dict({'action': 'create', 'expected_version': 0}, **row) for row in rows])
        commit([{'kind': 'task', 'id': 'TASK-LAUNCH', 'content': {'summary': 'Pick a launch date with the client', 'tags': ['launch']}},
                {'kind': 'task', 'id': 'TASK-LOGO', 'status': 'done', 'content': {'summary': 'Ask for the logo files', 'tags': ['launch']}},
                {'kind': 'artifact', 'id': 'SOURCE-BRIEF', 'content': {'path': 'docs/brief.pdf', 'description': 'The client’s brief', 'tags': ['launch']}},
                {'kind': 'step', 'id': 'NOTE-LONG', 'content': {'summary': 'The old menu page is still the most visited one', 'tags': ['menu'],
                 'details': 'Checked in the numbers of last month: ' + 'people open it from the footer on their phone. ' * 14 + 'The last words of a long note.'}}])
        words = 'harbour lantern copper meadow thistle canvas ribbon velvet cinder marble willow compass'.split()
        for start in range(0, more, 40):
            commit([{'kind': 'step', 'id': 'NOTE-MORE-%03d' % i, 'content': {'summary': 'Checked page %d: the %s %s reads well' % (i + 1, words[i % 12], words[(i // 12) % 12]),
                                                                          'tags': [['menu', 'photos', 'launch', 'copy'][i % 4]]}} for i in range(start, min(more, start + 40))])
    core.approval_attestor = lambda mutation, actor: {'approved': True, 'actor': 'fixture', 'source_ref': 'fixture:seed'}
    c2 = core.execute('prepare_context', req(query='Seed', budget={'max_bytes': 65536}))
    # 7.7.0: Website Redesign also has a rule with an email address, a phone number and a folder path in it, for the
    # hand-over pack's privacy check (made-up details)
    handover = [{'action': 'create', 'kind': 'constraint', 'id': 'RULE-DESK-WEB', 'expected_version': 0, 'status': 'accepted',
                 'content': {'summary': 'Client calls go through the studio desk', 'tags': ['launch'],
                             'body': 'Call +44 20 7946 0958 or write to sam@example.com before moving the launch date. '
                                     'Notes are in /Users/alex/Projects/Website Redesign/launch.md.'}}] if name == 'Website Redesign' else []
    mutate('commit_memory', context_id=c2['data']['context_id'], mutations=[
        {'action': 'create', 'kind': 'decision', 'id': 'DEC-ACCEPTED-' + name[:3].upper(), 'expected_version': 0, 'status': 'accepted',
         'content': {'summary': 'Sync merges by paragraph', 'body': 'The newer paragraph wins.', 'tags': ['sync']}}] + handover)
    if name == 'Old Project':        # it stays as that older release left it; --save-late adds to it later
        (folder / 'ident.json').write_text(json.dumps(ident))
        return folder
    out = core.execute('migrate_project', {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()),
                                           'project_id': ident['project_id'], 'store_epoch': ident['store_epoch'],
                                           'host_session_key': ident['host_session_key'], 'agent_id': 'root', 'confirmed': True,
                                           'quiesced': True, 'deadline_ms': 30000})
    assert out['ok'], out
    return folder


def fingerprints(folder):
    """7.7.0: stand-in meaning fingerprints for the seeded memories (real ones need the search model), so the map's
    Nearby by meaning has something to read: each memory's words, hashed into 24 numbers, so shared words are close."""
    import contextlib
    import hashlib
    import re
    import sqlite3
    import struct
    import time
    with contextlib.closing(sqlite3.connect(str(folder / 'project_memory' / 'memory.sqlite'))) as c:
        for name, value in (('pm_writer_api_version', 2), ('pm_write_authorized', 1), ('pm_maintenance_authorized', 1)):
            c.create_function(name, 0, lambda value=value: value)    # the store's writer guard, as test fixtures register it
        rows = c.execute("SELECT r.kind,r.record_id,r.current_version,v.payload_json FROM pm_records r JOIN pm_versions v ON "
                         "v.kind=r.kind AND v.record_id=r.record_id AND v.version=r.current_version "
                         "WHERE r.kind IN ('decision','constraint','step','artifact') AND r.deleted_at_ms IS NULL").fetchall()
        for kind, rid, version, payload in rows:
            content = (json.loads(payload) or {}).get('content') or {}
            words = re.findall(r'[a-z]{3,}', ' '.join(str(content.get(k) or '') for k in ('summary', 'body', 'details')).lower())
            vector = [0.0] * 24
            for word in words:
                vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 24] += 1.0
            if not any(vector):
                continue
            c.execute('INSERT INTO pm_vectors(kind,record_id,record_version,provider_fingerprint,model_id,model_revision,input_sha256,'
                      'dimension,encoding,vector,job_id,created_at_ms) VALUES (?,?,?,?,?,NULL,?,?,?,?,?,?)',
                      (kind, rid, version, 'stand-in', 'stand-in-words', hashlib.sha256(payload.encode()).hexdigest(), 24, 'f32le',
                       struct.pack('<24f', *vector), 'job-stand-in-' + rid, int(time.time() * 1000)))
        c.commit()


def kept_chats(engine, folder):
    """8.1: two kept chats, written by the engine's own keeper, for the Chats page."""
    import contextlib
    import sqlite3
    import time
    memory, now, hour = folder / 'project_memory', int(time.time() * 1000), 3600000
    with contextlib.closing(sqlite3.connect(str(memory / 'memory.sqlite'))) as c:
        project = c.execute("SELECT value FROM meta WHERE key='pm_project_id'").fetchone()[0]
    first, second = 'claude-code:11111111-2222-4333-8444-555555555555', 'codex:66666666-7777-4888-8999-000000000000'
    for ago, key, who, text in ((50, first, 'person', 'Why does a note sometimes come back after I deleted it?'), (50, first, 'ai', 'Because the phone had an older copy. The newer paragraph wins now.'),
                                (49, first, 'person', 'Good. Keep it that way on the tablet too.'), (49, first, 'ai', 'Done. The tablet follows the same rule.'),
                                (3, second, 'person', '<system-reminder> a notice of the app </system-reminder>'), (3, second, 'person', 'Make the search box find words inside pictures'),
                                (2, second, 'ai', 'It reads the text in each picture once, on the phone itself, and keeps the words beside the note.')):
        engine.chat.add(memory, project_id=project, chat_key=key, who=who, text=text, redact=engine.L.redact_text, at_ms=now - ago * hour)


def earlier_logs(home, folder):
    """8.1: what Claude Code and Codex would have written down about two older chats in this project, and one elsewhere."""
    import time
    day = 86400
    stamp = lambda ago, n: time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - ago * day + n * 60))  # noqa: E731
    for chat, place, ago, talk in (('aaaaaaaa-1111-4222-8333-444444444444', folder, 90, (('user', 'Which day does the ferry change its timetable?'), ('assistant', 'On the first Monday of March.'))),
                                   ('bbbbbbbb-1111-4222-8333-444444444444', home / 'Elsewhere', 80, (('user', 'A chat of another folder'), ('assistant', 'Not for this project.')))):
        logs = home / '.claude' / 'projects' / re.sub('[^A-Za-z0-9]', '-', str(place))
        logs.mkdir(parents=True, exist_ok=True)
        (logs / (chat + '.jsonl')).write_text('\n'.join(json.dumps({'type': who, 'cwd': str(place), 'sessionId': chat, 'timestamp': stamp(ago, n), 'message': {
            'id': f'm{n}', 'role': who, 'content': [{'type': 'text', 'text': text}]}}) for n, (who, text) in enumerate(talk)) + '\n')
    logs = home / '.codex' / 'sessions' / '2026' / '09' / '01'
    logs.mkdir(parents=True, exist_ok=True)
    entries = [('session_meta', {'id': 'cccccccc-1111-4222-8333-444444444444', 'cwd': str(folder), 'source': 'vscode', 'thread_source': 'user'}),
               ('event_msg', {'type': 'item_completed', 'item': {'type': 'UserMessage', 'content': [{'type': 'text', 'text': 'Write the jetty checklist'}]}}),
               ('event_msg', {'type': 'task_complete', 'last_agent_message': 'The checklist has nine points; the ropes come first.'})]
    (logs / 'rollout-2026-09-01T10-00-00-cccccccc-1111-4222-8333-444444444444.jsonl').write_text(
        '\n'.join(json.dumps({'timestamp': stamp(60, n), 'type': kind, 'payload': payload}) for n, (kind, payload) in enumerate(entries)) + '\n')


def save_late(work, words):
    """8.1: one more note in Old Project while a panel shows it, saved the way a chat of that release saves."""
    engine = panel.Engine(ENGINE)
    folder = Path(work).resolve() / 'home' / 'Projects' / 'Old Project'
    ident = json.loads((folder / 'ident.json').read_text())
    core = engine.V.Core(engine.L, str(folder / 'project_memory' / 'memory.sqlite'), direct_io=True)
    call = lambda op, **values: core.execute(op, {'api_version': 1, 'request_id': str(uuid.uuid4()), **ident, **values})  # noqa: E731
    ready = call('prepare_context', query='Seed', budget={'max_bytes': 65536})
    out = call('commit_memory', operation_id=str(uuid.uuid4()), context_id=ready['data']['context_id'], mutations=[
        {'action': 'create', 'kind': 'step', 'id': 'NOTE-LATE-' + uuid.uuid4().hex[:6], 'expected_version': 0, 'content': {'summary': words, 'tags': ['sync']}}])
    print(json.dumps({'ok': out['ok']}), flush=True)


class TidyStandIn:
    """8.0.1: stand-in tidy-up numbers for the seeded projects, and a stand-in catch-up chat. Real numbers need
    tidy-up passes and the background chores' list of earlier notes; a real catch-up needs a signed-in AI app. So the
    numbers are laid over what the engine's panel data returns (same keys, numbers and dates only), and the "chat"
    Setup's runner starts is an object that saves a little every few tenths of a second while it runs, so the page's
    numbers move, until Stop ends it. Everything else is Setup's own code: the plan, the refusals, the runner."""
    STEP_SECONDS = 0.4
    ROUNDS = 5

    def __init__(self, engine):
        import time
        self.rounds, self.chats = 0, []
        now = int(time.time() * 1000)
        hour = 3600000

        def a_pass(ago_hours, state, notes, promoted, proposed, kept, dropped, left):
            return {'state': state, 'started_ms': now - ago_hours * hour - 240000, 'ended_ms': now - ago_hours * hour,
                    'notes': notes, 'promoted': promoted, 'proposed': proposed, 'kept': kept, 'dropped': dropped, 'left': left,
                    'records': promoted + proposed}

        def waiting(notes):
            return {'ready': True, 'notes_waiting': notes, 'groups': notes + 20, 'dealt_with': 20,
                    'waiting_by_field': {'user_constraints': notes // 2, 'evidence': notes - notes // 2, 'open_questions': 0}}
        self.base = {
            'Tide Notes': {'learned': {'promoted': 5, 'proposed': 2, 'records': 7}, 'passes_in_days': 3, 'notes_decided_in_days': 24,
                           'passes': [a_pass(2, 'open', 6, 0, 0, 0, 0, 6), a_pass(26, 'done', 10, 3, 1, 4, 2, 0),
                                      a_pass(70, 'done', 8, 2, 1, 3, 2, 0)],
                           'waiting': waiting(48), 'nothing_learned': False},
            'Website Redesign': {'learned': {'promoted': 0, 'proposed': 0, 'records': 0}, 'passes_in_days': 4,
                                 'notes_decided_in_days': 42, 'passes': [a_pass(5, 'done', 10, 0, 0, 7, 3, 0),
                                                                        a_pass(30, 'deferred', 10, 0, 0, 6, 2, 2)],
                                 'waiting': waiting(12), 'nothing_learned': True},
            'Old Project': {'waiting': waiting(9)}}
        for name in ('summary', 'detail'):
            real = getattr(engine.data, name)

            def laid_over(V, L, root, *args, _real=real, **kw):
                out = _real(V, L, root, *args, **kw)
                extra = self.numbers(os.path.basename(str(root).rstrip('/\\')))
                if extra and isinstance(out.get('tidy_up'), dict):
                    out['tidy_up'] = dict(out['tidy_up'], **extra)
                return out
            setattr(engine.data, name, laid_over)

    def numbers(self, name):
        extra = self.base.get(name)
        if extra is None or name != 'Tide Notes':
            return extra
        # what the stand-in chat "saved" so far: fewer notes wait, more is learned
        done = self.rounds
        return dict(extra, learned={'promoted': 5 + 4 * done, 'proposed': 2 + done, 'records': 7 + 5 * done},
                    waiting=dict(extra['waiting'], notes_waiting=max(0, 48 - 6 * done)))

    def work(self, chat):
        import time
        if chat.code is None:
            chat.done = min(self.ROUNDS, int((time.monotonic() - chat.started) / self.STEP_SECONDS))
            self.rounds = chat.before + chat.done

    def popen(self, command, cwd=None, env=None):
        chat = StandInChat(self, command)
        self.chats.append(chat)
        return chat

    @staticmethod
    def find(host, loc=None, app=None):
        return os.path.join(os.path.abspath(os.sep), 'stand-in', 'claude') if host == 'claude-code' else None


class StandInChat:
    """The catch-up chat's program, standing in: it runs until it is told to end."""

    def __init__(self, owner, command):
        import time
        self.owner, self.command, self.code = owner, command, None
        self.started, self.before, self.done = time.monotonic(), owner.rounds, 0

    def poll(self):
        self.owner.work(self)
        return self.code

    def wait(self, timeout=None):
        if self.code is None:
            import subprocess
            raise subprocess.TimeoutExpired('stand-in chat', timeout)
        return self.code

    def terminate(self):
        self.owner.work(self)
        self.code = -15

    def kill(self):
        self.code = -9


def link_api():
    """7.8.0: True when the copy of Setup this runs on links families by hand itself (the family rules, the choices
    under Setup's lock and the panel's own /api/family). There is no stand-in here: the browser test runs Setup's
    real code or does not run."""
    from pmsetup import families, family_actions
    return (all(callable(getattr(families, name, None)) for name in ('link', 'unlink', 'link_token', 'link_by_token'))
            and all(callable(getattr(family_actions, name, None)) for name in ('link', 'unlink'))
            and callable(getattr(panel, '_family_choice', None)))


def link_unlisted(work, name, parent_name):
    """7.8.0: into the Setup state of a dev panel already running on `work`: a project Setup lists and the panel
    does not (its only app is OpenClaw), linked under the project named `parent_name` by hand, through Setup's own
    code and under its lock. Prints one JSON line."""
    from pmsetup import family_actions
    from pmsetup.system import Locations, read_json, setup_lock, write_json
    data = Path(work).resolve() / 'data'
    loc = Locations.current(data=data)
    folder = Path(work).resolve() / 'home' / 'Projects' / name
    folder.mkdir(parents=True, exist_ok=True)
    with setup_lock(data):
        state = read_json(loc.state_file)
        parent = next(key for key, entry in state['projects'].items() if entry.get('name') == parent_name)
        state['projects'][str(folder)] = {'hosts': ['openclaw'], 'name': name}
        write_json(loc.state_file, state)
    out = family_actions.link(loc, str(folder), parent)
    print(json.dumps({'ok': True, 'changed': out['changed']}), flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('work')
    p.add_argument('--projects')
    p.add_argument('--seed', action='store_true')
    p.add_argument('--older', action='store_true', help='also a project on engine 6.7.5 (read-only in the panel)')
    p.add_argument('--missing', action='store_true', help='also a project whose folder is gone')
    p.add_argument('--grants', action='store_true', help='Tide Notes also set up for Cowork, both apps allowed to save without asking')
    p.add_argument('--family', action='store_true', help='7.3.0: Meeting Notes inside Tide Notes (its child), a memory not set up and a backup copy there')
    p.add_argument('--vectors', action='store_true', help='7.7.0: stand-in meaning fingerprints in the seeded projects (the map\'s Nearby)')
    p.add_argument('--tidy', action='store_true', help='8.0.1: stand-in tidy-up numbers in the seeded projects and a stand-in catch-up chat')
    p.add_argument('--port', type=int, default=0)
    p.add_argument('--static', default=str(APP / 'panel'))
    p.add_argument('--link-unlisted', nargs=2, metavar=('NAME', 'PARENT'),
                   help='7.8.0: add project NAME (not on the panel) to a running dev panel, linked under PARENT by hand; then exit')
    p.add_argument('--more', type=int, default=0, help='8.1: every kind of memory in Website Redesign, and this many more notes')
    p.add_argument('--chats', action='store_true', help='8.1: two kept chats in Tide Notes')
    p.add_argument('--save-late', metavar='WORDS', help='8.1: one more note in Old Project of a running dev panel; then exit')
    args = p.parse_args()
    os.environ.setdefault('MEMORY_DIRECT_IO', '1')
    if args.link_unlisted:
        return link_unlisted(args.work, *args.link_unlisted)
    if args.save_late:
        return save_late(args.work, args.save_late)
    work = Path(args.work).resolve()
    data = work / 'data'
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    engine = panel.Engine(ENGINE)
    projects = {}

    def helpers(folder):
        # 7.6.0: the project's own copy of the engine and its fingerprints, as Setup's activation records them, so
        # the panel's search by meaning (each project's own engine, in its own process) can run on these projects
        import hashlib
        import shutil
        source = ENGINE / 'codex-skills-folder' / 'project-memory' / 'scripts'
        target = folder / 'project_memory' / 'scripts'
        target.mkdir(parents=True, exist_ok=True)
        scripts, assets = {}, {}
        for item in sorted(source.iterdir()):
            if item.suffix == '.py' or item.name in ('handoff_qualification.json', 'handoff_numerical_policy.json'):
                shutil.copyfile(item, target / item.name)
                (scripts if item.suffix == '.py' else assets)[item.name] = hashlib.sha256(item.read_bytes()).hexdigest()
        return {'engine_scripts': scripts, 'engine_assets': assets}

    if args.seed:
        for name in ('Tide Notes', 'Website Redesign'):
            folder = work / 'home' / 'Projects' / name
            if not folder.exists():
                seed(engine, folder, name, args.more if name == 'Website Redesign' else 0)
                if args.vectors:
                    fingerprints(folder)
                if args.chats and name == 'Tide Notes':
                    kept_chats(engine, folder)
                    earlier_logs(work / 'home', folder)
            projects[str(folder)] = {'hosts': ['codex', 'claude-code'], 'name': name, **helpers(folder)}
            if args.grants and name == 'Tide Notes':
                projects[str(folder)].update(hosts=['codex', 'claude-code', 'cowork'], cowork_grant={'state': 'active'}, claude_code_grant={'state': 'active'})
    if args.family and args.seed:
        tide = work / 'home' / 'Projects' / 'Tide Notes'
        child = tide / 'Meeting Notes'
        if not child.exists():
            seed(engine, child, 'Meeting Notes')
            if args.vectors:
                fingerprints(child)
        projects[str(child)] = {'hosts': ['codex', 'claude-code'], 'name': 'Meeting Notes', **helpers(child)}
        for extra in (tide / 'Old Notes' / 'project_memory', tide / 'Backups' / 'Tide Notes' / 'project_memory'):
            extra.mkdir(parents=True, exist_ok=True)
            (extra / 'memory.sqlite').write_bytes(b'')
    if args.older:
        # a project still on the previous engine: the panel shows it, read-only
        folder = work / 'home' / 'Projects' / 'Old Project'
        if not folder.exists():
            seed(engine, folder, 'Old Project')
            (folder / 'project_memory' / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': '6.7.5'}))
        projects[str(folder)] = {'hosts': ['claude-code'], 'name': 'Old Project'}
    if args.missing:
        # a project Setup set up whose folder is gone (moved or renamed outside Setup)
        projects[str(work / 'home' / 'Projects' / 'Gone Project')] = {'hosts': ['codex'], 'name': 'Gone Project'}
    if args.projects:
        for folder in sorted(Path(args.projects).resolve().iterdir()):
            if (folder / 'project_memory' / 'memory.sqlite').is_file():
                projects[str(folder)] = {'hosts': ['codex', 'claude-code', 'cowork'], 'name': folder.name}
    state = data / 'installation.json'
    if state.exists():
        os.unlink(state)
    state.write_text(json.dumps({'format': 2, 'product_version': engine.version, 'projects': projects}))
    os.chmod(state, 0o600)
    server = panel.Panel(data, engine, Path(args.static), port=args.port, idle_seconds=24 * 3600)
    server.earlier.home, server.earlier.env = work / 'home', {}       # 8.1: never the logs of whoever runs this
    if args.tidy:
        # 8.0.1: the numbers a tidy-up would leave, and a catch-up chat that is no AI app (TidyStandIn)
        from pmsetup import catch_up
        stand_in = TidyStandIn(engine)
        server.catch_up = catch_up.Runs(popen=stand_in.popen, poll=0.1, grace=0.2)
        server.catch_up_find = stand_in.find
        panel.CATCH_UP_NUMBERS_SECONDS = 0.5
    panel.write_state(data, server)
    # 7.8.0: "link_api": this copy of Setup links families by hand itself (the browser test needs it and says so)
    print(json.dumps({'url': server.launch_url(), 'port': server.port, 'link_api': link_api()}), flush=True)
    server.serve_forever(poll_interval=0.2)


if __name__ == '__main__':
    main()
