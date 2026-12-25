# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: Project Memory's control panel, a small web server for the person at this computer.

Project Memory Setup starts it with its private Python when the person clicks Control panel, and
opens the link it prints in the browser. It answers only on 127.0.0.1. The link carries a one-time
code; the page trades it for a session key that stays in that browser tab (never a cookie: a
browser sends cookies to every server on 127.0.0.1, whatever its port) and sends it with every
request. Every change also needs this panel's address as its Origin and JSON, and pages from
anywhere else can't use it (Host checked, no CORS, no framing, a strict content policy).

It reads the projects Setup set up with the packaged engine's own read connections, and changes
only two things, both the person's: the settings they own (settings.json, outside the project
folder) and reviews of decisions and rules (accept, decline, retire), each an approval in the
person's name through the engine's person-review route, which no AI tool can reach. A decision or
rule is accepted only in the version the panel showed in full, every field as chats would get it.
It stops by itself after 20 minutes without the person using it. Nothing here is a model's tool:
AIs are told never to start or call it.

8.0.1: on the person's click it can also start one catch-up chat for a project (pmsetup/catch_up.py):
an app the project already uses, through the app's own command line, with one fixed instruction, a time
limit and never a bypass option. The panel itself still saves nothing into memory: that chat does,
through the engine, as any chat of the project would, and rules and decisions it proposes wait for the
person's review. While such a chat runs the panel stays open; when the panel stops, so does the chat.

What it does not stop: a program running as the same computer account can read what this account
can (Setup's files, the project folders) and change memory files directly, panel or not. The panel
makes sure that a click in it is the way the person approves, and that a web page, another account
or an AI using its tools can't make one.

Prints one JSON line: {"ok": true, "url": ..., "port": ...}; when a panel is already running here
it asks that one for a new link instead of starting a second.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import http.server
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid

_APP_FOLDER = os.path.dirname(os.path.abspath(__file__))
if _APP_FOLDER not in sys.path:
    sys.path.insert(0, _APP_FOLDER)
from pmsetup.system import SetupError, setup_lock  # noqa: E402

APP_ID = 'project-memory-panel'
LAUNCH_SECONDS = 120
IDLE_SECONDS = 20 * 60
SESSION_MAX_SECONDS = 12 * 3600     # no session lasts longer, however busy
MAX_SESSIONS = 8                    # browser tabs open at once; the oldest goes first
MAX_SHOWN = 2000                    # decisions and rules a session has been shown in full
MAX_BODY = 64 * 1024
MAX_CHANGE_BODY = 512 * 1024       # 8.1: a longer text edited in the page, or many ticked memories
CACHE_SECONDS = 4.0
UI_FILE = 'ui.json'          # the person's view of the panel (Not now, tracked memories, layers, tour seen); no memory in it
UI_MAX_BYTES = 256 * 1024
TOKEN = re.compile(r'[A-Za-z0-9_-]{20,100}')
TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8',
         '.woff2': 'font/woff2', '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon'}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
# One request at a time touches the stores: the engine's modules were written for one caller.
ENGINE_LOCK = threading.Lock()


# ---------------------------------------------------------------- the packaged engine
class Engine:
    """The release's engine modules (one copy for every project, like the move helper)."""

    def __init__(self, package):
        self.package = Path(package)
        self.scripts = self.package / 'codex-skills-folder/project-memory/scripts'
        self.L = self.load('pm_panel_memory_db', 'memory_db.py')
        self.V = self.load('pm_panel_core', 'memory_v61.py')
        self.settings = self.load('pm_panel_settings', 'memory_v70_settings.py')
        self.review = self.load('pm_panel_review', 'memory_v70_person_review.py')
        self.data = self.load('pm_panel_data', 'memory_v70_panel_data.py')
        self.grants = self.load('pm_panel_grants', 'memory_v651_standing_grant.py')
        self.version = self.V.load_module('pm_panel_version', 'memory_v62.py').VERSION
        try:
            self.background = self.load('pm_panel_background', 'memory_v65_background.py')
        except Exception:  # noqa: BLE001 - only used to start the background chores sooner
            self.background = None
        try:
            self.facts = self.load('pm_panel_watch_facts', 'memory_v75_watch_facts.py')
        except Exception:  # noqa: BLE001 - an engine before 7.5.0: the watcher reads what hooks wrote
            self.facts = None
        try:
            # 7.7.0: the memory map's Nearby by meaning and Check for clashes (read-only)
            self.map = self.load('pm_panel_map', 'memory_v77_map_data.py')
        except Exception:  # noqa: BLE001 - an engine before 7.7.0: the map lists nothing nearby
            self.map = None
        try:
            # 7.7.0: the hand-over pack, a readable document of one project's memory (read-only)
            self.handover = self.load('pm_panel_handover', 'memory_v77_handover.py')
        except Exception:  # noqa: BLE001 - an engine before 7.7.0: no hand-over pack
            self.handover = None
        try:
            # 8.0.0: a project's own copy of its chats (numbers for its page, the person's choice, forgetting)
            self.chat = self.load('pm_panel_chat_copy', 'memory_v80_chat_copy.py')
            self.move = self.load('pm_panel_move', 'memory_v67_move.py')
        except Exception:  # noqa: BLE001 - an engine before 8.0.0: no chat copy
            self.chat = None

    def load(self, name, filename):
        if str(self.scripts) not in sys.path:
            sys.path.insert(0, str(self.scripts))
        spec = importlib.util.spec_from_file_location(name, self.scripts / filename)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def notes(self):
        """What's new, for the person (WHATS-NEW-<version>.md), else the release notes."""
        for name in ('WHATS-NEW-' + self.version + '.md', 'RELEASE-NOTES-' + self.version + '.md'):
            try:
                return (self.package / name).read_text(encoding='utf-8')[:200000]
            except (OSError, UnicodeError):
                continue
        return ''


def project_id(key):
    named = os.path.normcase(os.path.realpath(key))
    return hashlib.sha256(('pm-panel-project\0' + named).encode('utf-8', 'surrogatepass')).hexdigest()[:24]


def unreadable(error):
    """A project the panel couldn't read at all: shown with its problem, never stopping the others."""
    return {'state': 'unreadable', 'problems': [{'part': 'all', 'code': getattr(error, 'code', None) or type(error).__name__,
                                                 'message': 'Its memory files could not be read (' + type(error).__name__ + ').'}]}


class Workspace:
    """The projects Setup set up on this computer, from its private state file (installation.json)."""

    def __init__(self, data, engine):
        self.data, self.engine = Path(data), engine
        self.cache = {}
        self.evenings = {}           # 8.3.0: what an evening's chat did, counted once when it has ended
        self.lock = threading.Lock()

    def sorted_between(self, project, start_ms, end_ms):
        """8.3.0: what became of a project's notes between two moments ({'sorted', 'saved', 'proposed'}), or None."""
        key = (project['id'], int(start_ms), int(end_ms))
        if key not in self.evenings:
            read = getattr(self.engine.data, 'sorted_between', None)
            found = read(self.engine.V, self.engine.L, project['path'], key[1], key[2]) if read and os.path.isdir(project['path']) else None
            if found is None:
                return None
            if len(self.evenings) >= 64:
                self.evenings.clear()
            self.evenings[key] = found
        return self.evenings[key]

    def projects(self):
        path = self.data / 'installation.json'
        try:
            state = self.engine.grants._strict_json(self.engine.grants._read_private(path))
        except FileNotFoundError:
            return []
        projects = state.get('projects') if isinstance(state, dict) else None
        out = []
        for key, entry in (projects or {}).items():
            if not isinstance(key, str) or not os.path.isabs(key) or not isinstance(entry, dict):
                continue
            hosts = [h for h in entry.get('hosts') or [] if h in ('codex', 'claude-code', 'cowork')]
            if not hosts:
                continue
            name = entry.get('name') if isinstance(entry.get('name'), str) and entry.get('name').strip() else os.path.basename(key.rstrip('/\\'))
            out.append({'id': project_id(key), 'path': key, 'name': name[:120], 'hosts': hosts,
                        'grants': {'cowork': (entry.get('cowork_grant') or {}).get('state') == 'active',
                                   'claude-code': (entry.get('claude_code_grant') or {}).get('state') == 'active'}})
        return sorted(out, key=lambda p: p['name'].lower())

    def access(self, project):
        """7.2.1: who can read this project through Project Memory's own connections, and who
        did in the last 90 days (Cowork, other apps' search). From Setup's state and read log; nothing else."""
        from pmsetup import project_access
        try:
            state = self.engine.grants._strict_json(self.engine.grants._read_private(self.data / 'installation.json'))
            seen = project_access.who_can_read(state, project['path'])
            return {'line': seen['line'], 'private': seen['private'],
                    'reads': project_access.read_log_summary(self.data, project['path'])}
        except Exception:  # noqa: BLE001 - an optional section: left out when it cannot be read
            return None

    def state(self):
        return self.engine.grants._strict_json(self.engine.grants._read_private(self.data / 'installation.json'))

    def families(self):
        """7.3.0: families, the other memories in the projects' folders, open asks, allowances and the
        family reads in the read logs (who read whom, for the map's tethers). Folder names and small files only."""
        def build():
            from pmsetup import families, project_access
            from pmsetup.memory_v67_location import file_location
            state = self.state()
            view = families.overview(state, self.data, locate=lambda memory: file_location(memory)[0])
            ids = {key: project_id(key) for key in view['projects']}
            reads = []
            for key in view['projects']:
                for row in project_access.read_log_summary(self.data, key).get('family', []):
                    if row.get('from') in ids:
                        reads.append({'from': ids[row['from']], 'to': ids[key], 'calls': row['calls'], 'last_ms': row['last_ms']})
            # 7.8.0: the projects this panel lists, the only ones a Family card may offer to link
            listed = {project['path'] for project in self.projects()}
            return {'view': view, 'ids': ids, 'reads': reads, 'listed': listed}
        return self._cached(('families', 'all'), build)

    def family_of(self, project):
        """This project's place in its family, by panel ids (for its card, its page and the map).
        7.8.0, links made by hand: linked_by_hand (its parent was linked by hand), link_state ('folder', 'hand',
        'hand_on_hold' or 'none'), hand_parent (the parent its own link names, counting or on hold), link_hold (why
        that link is on hold: 'inside' the folder of `holder`, or its parent sits 'below' it), parent_edge and
        child_edges (each tether, with linked_by_hand), held_child_edges (links on hold that name this project as the
        parent), linked_by_hand on each family row, and the projects the Family card may offer: parent_choices and
        child_choices. Every link made by hand carries its link_token, which Unlink sends back; a project this panel
        does not list comes by name with id None, so its link shows and can be undone from this end."""
        try:
            got = self.families()
        except Exception:  # noqa: BLE001 - an optional section
            return None
        view, ids = got['view'], got['ids']
        node = view['projects'].get(project['path'])
        if node is None:
            return None
        mine = project['path']
        name = lambda key: view['projects'].get(key, {}).get('name') or os.path.basename(key.rstrip('/\\'))  # noqa: E731
        listed = got.get('listed') or set()
        # only projects this panel lists can be chosen (the card sends their ids back) or have a page of their own
        choice = lambda keys: [{'id': ids[k], 'name': name(k)} for k in keys if k in ids and k in listed]  # noqa: E731
        page = lambda key: ids[key] if key in ids and key in listed else None  # noqa: E731
        token = lambda child: view['projects'][child]['link_token']  # noqa: E731 - of that child's own link
        holder = lambda child: (view['projects'][child]['parent_name']  # noqa: E731
                                if view['projects'][child]['link_hold'] == 'inside' else None)
        by_hand = node['linked_by_hand']

        def edge(key, child, hand):
            """One tether: the project at its other end and, when made by hand, the token of the child's link."""
            row = {'id': page(key), 'name': name(key), 'linked_by_hand': hand}
            return dict(row, link_token=token(child)) if hand else row
        return {'parent': ids.get(node['parent']), 'parent_name': node['parent_name'],
                'children': [ids[c] for c in node['children'] if c in ids], 'sharing': node['sharing'],
                'linked_by_hand': by_hand, 'link_state': node['link_state'],
                'hand_parent': ({'id': page(node['hand_parent']), 'name': node['hand_parent_name'],
                                 'link_token': token(mine)} if node['hand_parent'] else None),
                'link_hold': ({'why': node['link_hold'], 'holder': holder(mine)} if node['link_hold'] else None),
                'parent_edge': edge(node['parent'], mine, by_hand) if node['parent'] else None,
                'child_edges': [edge(c, c, c in node['children_linked_by_hand']) for c in node['children']],
                'held_child_edges': [{'id': page(c), 'name': name(c), 'link_token': token(c),
                                      'why': view['projects'][c]['link_hold'], 'holder': holder(c)}
                                     for c in node['children_on_hold']],
                'parent_choices': choice(node.get('parent_choices') or []),
                'child_choices': choice(node.get('child_choices') or []),
                'family': [{'id': ids.get(r['project']), 'name': r['name'], 'relation': r['relation'],
                            'linked_by_hand': r.get('linked_by_hand') is True} for r in node['family']],
                'copies': [{'folder': display_path(o['path']), 'last_used_ms': o['last_used_ms']} for o in node['copies']],
                'not_set_up': [{'folder': display_path(o['path']), 'name': os.path.basename(o['path']),
                                'last_used_ms': o['last_used_ms']} for o in node['not_set_up']],
                'asks': [{'from': ids.get(a['from']), 'from_name': a['from_name'], 'to': ids.get(a['to']), 'to_name': a['to_name'],
                          'at_ms': a['at_ms']} for a in view['asks'] if mine in (a['from'], a['to'])],
                'allowed': [{'reader': ids.get(a['reader']), 'reader_name': a['reader_name'], 'target': ids.get(a['target']),
                             'target_name': a['target_name'], 'mode': a['mode'], 'expires_ms': a.get('expires_ms')}
                            for a in view['allowances'] if mine in (a['reader'], a['target'])],
                'reads': [r for r in got['reads'] if ids.get(mine) in (r['from'], r['to'])],
                'names': {ids[k]: name(k) for k in ids}}

    def find(self, pid):
        if not isinstance(pid, str) or not re.fullmatch(r'[0-9a-f]{24}', pid):
            raise PanelError(404, 'NOT_FOUND', 'That project is not in this panel.')
        for project in self.projects():
            if project['id'] == pid:
                return project
        raise PanelError(404, 'NOT_FOUND', 'That project is not in this panel.')

    def writable(self, project, card=None):
        card = card or self.summary(project)
        return card.get('state') == 'here' and card.get('version') == self.engine.version

    def _cached(self, key, fn):
        with self.lock:
            hit = self.cache.get(key)
            if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
                return hit[1]
        value = fn()
        with self.lock:
            self.cache[key] = (time.monotonic(), value)
        return value

    def forget(self, pid):
        with self.lock:
            for key in [k for k in self.cache if k[1] == pid]:
                self.cache.pop(key, None)

    def summary(self, project):
        def build():
            if not os.path.isdir(project['path']):
                return {'state': 'missing'}
            return self.engine.data.summary(self.engine.V, self.engine.L, project['path'])
        return self._cached(('summary', project['id']), build)

    def detail(self, project):
        return self._cached(('detail', project['id']),
                            lambda: self.engine.data.detail(self.engine.V, self.engine.L, project['path'])
                            if os.path.isdir(project['path']) else {'state': 'missing'})

    def similar(self, project):
        """7.6.0: look-alike and possibly clashing decisions and rules (candidates only)."""
        if not os.path.isdir(project['path']) or not hasattr(self.engine.data, 'similar'):
            return {'pairs': [], 'checked': 0, 'missing': 0, 'records': 0, 'unavailable': True}
        return self._cached(('similar', project['id']),
                            lambda: self.engine.data.similar(self.engine.V, self.engine.L, project['path']))

    def nearby(self, project, kind, record_id):
        """7.7.0: the memories closest in meaning to one memory, and the decisions and rules that may repeat or
        contradict it, from the fingerprints the project's search keeps (read-only; candidates only)."""
        if not os.path.isdir(project['path']) or getattr(self.engine, 'map', None) is None:
            return {'found': False, 'fingerprint': False, 'nearby': [], 'clashes': [], 'unavailable': True}
        return self.engine.map.nearby(self.engine.V, self.engine.L, project['path'], kind, record_id)

    def settings(self, project):
        view = self.engine.settings.view(project['path'], self.engine.L.read_config_file_block,
                                         path=self.data / self.engine.settings.FILE_NAME)
        return view


# ---------------------------------------------------------------- the person's view of the panel
def clean_ui(value):
    """Only the view settings the page keeps, each checked; anything else is dropped. Nothing here changes memory."""
    if not isinstance(value, dict):
        return {}
    out = {}

    def words(items, longest, most):
        if not isinstance(items, list):
            return None
        kept = [x for x in items if isinstance(x, str) and 0 < len(x) <= longest and x.isprintable()]
        return list(dict.fromkeys(kept))[-most:]
    # 7.6.0: look-alike pairs the person chose to keep both of; 8.1: the projects whose earlier chats were brought in
    for key in ('later', 'pins', 'pairsKept', 'broughtIn'):
        if key in value:
            items = words(value[key], 300, 2000)
            if items is not None:
                out[key] = items
    if 'tried' in value:
        items = words(value['tried'], 40, 64)
        if items is not None:
            out['tried'] = items
    if isinstance(value.get('tourSeen'), bool):
        out['tourSeen'] = value['tourSeen']
    if 'mini' in value and (value['mini'] is None or isinstance(value['mini'], bool)):
        out['mini'] = value['mini']
    layers = value.get('layers')
    if isinstance(layers, dict):
        out['layers'] = {k: v for k, v in list(layers.items())[:32]
                         if isinstance(k, str) and re.fullmatch(r'[A-Za-z]{1,32}', k) and isinstance(v, bool)}
    # 8.1: dark pages, the lines on a globe, and the copy-of-chats question put off
    if value.get('paper') in ('day', 'night'):
        out['paper'] = value['paper']
    if value.get('web') in ('web', 'trails', 'none'):
        out['web'] = value['web']
    # 7.6.0: the map's spacing the person made their default (the dial), and 3D or 2D (meant to be remembered since
    # 7.3.0, but this list never kept it)
    spacing = value.get('mapSpacingDefault')
    if isinstance(spacing, (int, float)) and not isinstance(spacing, bool) and 0.5 <= spacing <= 2.5:
        out['mapSpacingDefault'] = round(float(spacing), 3)
    if value.get('mapDim') in ('2d', '3d'):
        out['mapDim'] = value['mapDim']
    # 7.7.0: the map's music, on or off (off until the person switches it on), and its volume
    if isinstance(value.get('mapSound'), bool):
        out['mapSound'] = value['mapSound']
    volume = value.get('mapVolume')
    if isinstance(volume, (int, float)) and not isinstance(volume, bool) and 0 <= volume <= 100:
        out['mapVolume'] = int(round(volume))
    return out


def read_ui(data):
    try:
        with open(Path(data) / 'panel' / UI_FILE, 'rb') as stream:
            raw = stream.read(UI_MAX_BYTES + 1)
        if len(raw) > UI_MAX_BYTES:
            return {}
        return clean_ui(json.loads(raw.decode('utf-8')))
    except (OSError, UnicodeError, ValueError, RecursionError):
        return {}


def write_ui(data, value):
    folder = Path(data) / 'panel'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    raw = json.dumps(clean_ui(value), ensure_ascii=True, separators=(',', ':')).encode('ascii')
    if len(raw) > UI_MAX_BYTES:
        raise PanelError(413, 'BAD_REQUEST', 'Too much to keep.')
    temp = folder / ('.ui-' + secrets.token_hex(4) + '.json')
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, folder / UI_FILE)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- sessions
class PanelError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def same_secret(given, kept):
    """A constant-time comparison that never raises (header values can be any text)."""
    return isinstance(given, str) and given.isascii() and hmac.compare_digest(given.encode('ascii'), kept.encode('ascii'))


class Sessions:
    """One-time launch codes and the sessions they open. A session is a key the page keeps in its
    own tab; it ends after IDLE_SECONDS without use, or SESSION_MAX_SECONDS at most."""

    def __init__(self, clock=time.monotonic):
        self.launches = {}
        self.sessions = {}
        self.lock = threading.Lock()
        self.clock = clock

    def new_launch(self):
        token = secrets.token_urlsafe(32)
        with self.lock:
            now = self.clock()
            self.launches = {k: v for k, v in self.launches.items() if v > now}
            self.launches[token] = now + LAUNCH_SECONDS
        return token

    def _expire(self, now):
        for key in [k for k, s in self.sessions.items()
                    if now - s['used'] > IDLE_SECONDS or now - s['opened'] > SESSION_MAX_SECONDS]:
            self.sessions.pop(key, None)

    def open(self, token):
        """The key of a new session for an unused, unexpired launch code, or None."""
        with self.lock:
            now = self.clock()
            match = next((k for k in self.launches if same_secret(token, k)), None)
            if match is None or self.launches.pop(match) < now:
                return None
            self._expire(now)
            while len(self.sessions) >= MAX_SESSIONS:
                self.sessions.pop(min(self.sessions, key=lambda k: self.sessions[k]['used']))
            key = secrets.token_urlsafe(32)
            self.sessions[key] = {'id': str(uuid.uuid4()), 'opened': now, 'used': now, 'shown': {}}
            return key

    def get(self, key):
        """The live session for a key (its use noted), or None."""
        if not isinstance(key, str) or not TOKEN.fullmatch(key):
            return None
        with self.lock:
            now = self.clock()
            self._expire(now)
            match = next((k for k in self.sessions if same_secret(key, k)), None)
            if match is None:
                return None
            session = self.sessions[match]
            session['used'] = now
            return session


def proof(secret, *parts):
    return hmac.new(secret.encode('ascii'), '\0'.join(parts).encode('utf-8'), hashlib.sha256).hexdigest()


def valid_link(url, port):
    """True for exactly http://127.0.0.1:<port>/open?t=<code>: what Setup opens in the browser."""
    if not isinstance(url, str) or not isinstance(port, int) or len(url) > 200:
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        return (parts.scheme == 'http' and parts.netloc == '127.0.0.1:' + str(port) and parts.port == port
                and parts.path == '/open' and not parts.fragment and parts.query.startswith('t=')
                and TOKEN.fullmatch(parts.query[2:]) is not None)
    except ValueError:
        return False


# ---------------------------------------------------------------- the server
class Panel(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, data, engine, static, *, port=0, idle_seconds=IDLE_SECONDS, log=None):
        super().__init__(('127.0.0.1', port), Handler)
        self.data, self.engine, self.static = Path(data), engine, Path(static)
        self.port = self.server_address[1]
        self.workspace = Workspace(data, engine)
        self.sessions = Sessions()
        self.control = secrets.token_urlsafe(32)
        self.idle_seconds = idle_seconds
        self.last_use = time.monotonic()
        self.log_path = log
        self.hosts = {'127.0.0.1:' + str(self.port), 'localhost:' + str(self.port)}
        self.origins = {'http://' + h for h in self.hosts}
        # 8.0.1: the one catch-up chat this panel may run at a time (pmsetup/catch_up.py). It ends when Setup starts
        # changing things; catch_up_find replaces how an app's command line program is looked for (tests).
        from pmsetup import catch_up
        # 8.3.0: and one on the whole computer: evening sorting (pmsetup/evening.py) runs the same chat from the watcher
        self.catch_up = catch_up.Runs(busy=lambda: catch_up.setup_running(catch_up.read_state(self.data)),
                                      hold=lambda: catch_up.only_one(self.data))
        self.catch_up_find = None
        # 8.1: a project's earlier chats, brought in from the apps' own logs on the person's click (pmsetup/earlier_chats.py)
        from pmsetup import earlier_chats
        self.earlier = earlier_chats.Runs()
        self.step_back_at, self.stepped_back = 0.0, False     # 8.0.2 (Mac): see stepping_back

    def log(self, text):
        if self.log_path is None:
            return
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            with open(self.log_path, 'a', encoding='utf-8') as stream:
                stream.write(time.strftime('%Y-%m-%d %H:%M:%S') + ' ' + text[:300] + '\n')
        except OSError:
            pass

    def launch_url(self):
        return 'http://127.0.0.1:' + str(self.port) + '/open?t=' + self.sessions.new_launch()

    def stepping_back(self):
        """8.0.2 (Mac): True once a copy of Setup from another place than the one that started this panel is open.
        macOS counts this panel as the copy that started it, and two copies looking into the person's folders in
        turn make it ask for them again and again; so the panel stops and that copy of Setup has the folders to
        itself (pmsetup/helper_guard.py). Looked at no more than every two seconds; a panel started from the
        desktop icon never steps back."""
        now = time.monotonic()
        if self.stepped_back or now - self.step_back_at < 2:
            return self.stepped_back
        self.step_back_at = now
        from pmsetup import helper_guard
        try:
            other = helper_guard.foreign_window(self.data)
        except Exception:  # noqa: BLE001 - a check that fails never stops the panel
            other = None
        if other is not None:
            self.stepped_back = True
            self.log('stopping: another copy of Setup is open')
            threading.Thread(target=self.shutdown, daemon=True).start()
        return self.stepped_back

    def watch_idle(self):
        while True:
            time.sleep(min(30, max(1, self.idle_seconds / 4)))
            if self.catch_up.running() is not None or self.earlier.running() is not None:
                # 8.0.1: a catch-up chat counts as use, so the panel stays until it ended (its own time limit holds);
                # 8.1: and so does bringing in earlier chats
                self.last_use = time.monotonic()
                continue
            if time.monotonic() - self.last_use > self.idle_seconds:
                self.log('stopping after ' + str(int(self.idle_seconds)) + ' s without use')
                threading.Thread(target=self.shutdown, daemon=True).start()
                return


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = 'ProjectMemoryPanel'
    sys_version = ''
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):   # nothing about requests goes to stdout or stderr
        pass

    # ------------------------------------------------------------ plumbing
    def send(self, status, body, ctype='application/json; charset=utf-8', headers=None):
        data = body if isinstance(body, bytes) else (json.dumps(body, ensure_ascii=True, separators=(',', ':')).encode('ascii')
                                                     if not isinstance(body, str) else body.encode('utf-8'))
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Opener-Policy', 'same-origin')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', CSP)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if status >= 400:
            # A refused request may have left a body unread: never read the next request out of it.
            self.send_header('Connection', 'close')
            self.close_connection = True
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def fail(self, error):
        self.send(error.status, {'ok': False, 'code': error.code, 'message': error.message})

    def host_ok(self):
        return self.headers.get('Host') in self.server.hosts

    def same_site(self):
        site = self.headers.get('Sec-Fetch-Site')
        return site in (None, 'same-origin', 'none')

    def body(self, limit=MAX_BODY):
        try:
            length = int(self.headers.get('Content-Length') or '0')
        except ValueError:
            raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
        if length <= 0 or length > limit:
            raise PanelError(413, 'BAD_REQUEST', 'Bad request.')
        if (self.headers.get('Content-Type') or '').split(';')[0].strip() != 'application/json':
            raise PanelError(415, 'BAD_REQUEST', 'Bad request.')
        try:
            value = json.loads(self.rfile.read(length).decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
        if not isinstance(value, dict):
            raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
        return value

    # ------------------------------------------------------------ requests
    def do_GET(self):
        self.handle_request('GET')

    def do_HEAD(self):
        self.handle_request('GET')

    def do_POST(self):
        self.handle_request('POST')

    def do_PUT(self):
        self.send(405, {'ok': False, 'code': 'METHOD', 'message': 'Not allowed.'})

    do_DELETE = do_PATCH = do_OPTIONS = do_PUT

    def handle_request(self, method):
        try:
            if not self.host_ok():
                return self.send(421, {'ok': False, 'code': 'HOST', 'message': 'Wrong address.'})
            url = urllib.parse.urlsplit(self.path)
            path, query = url.path, urllib.parse.parse_qs(url.query)
            if method == 'GET' and path == '/api/ping':
                return self.send(200, {'app': APP_ID})
            if method == 'POST' and path == '/control/launch':
                return self.control_launch()
            if not path.startswith('/api/'):
                if method != 'GET':
                    raise PanelError(405, 'METHOD', 'Not allowed.')
                if not self.same_site():
                    raise PanelError(403, 'CROSS_SITE', 'Not allowed.')
                if path == '/open':
                    return self.open_link(query)
                return self.static(path)
            if method == 'POST':
                if self.headers.get('Origin') not in self.server.origins or not self.same_site():
                    raise PanelError(403, 'CROSS_SITE', 'Not allowed.')
                if path == '/api/session':
                    return self.start_session()
            elif not self.same_site():
                raise PanelError(403, 'CROSS_SITE', 'Not allowed.')
            session = self.server.sessions.get(self.headers.get('X-PM-Session'))
            if session is None:
                raise PanelError(401, 'NO_SESSION', 'This panel was closed. Open it again from Project Memory Setup.')
            if self.server.stepping_back():                # 8.0.2 (Mac): before anything looks into a project
                raise PanelError(503, 'OTHER_SETUP_OPEN', 'Another copy of Project Memory Setup is open, so this panel '
                                 'has stopped. Close that copy, or use its Control panel button.')
            self.server.last_use = time.monotonic()        # only the person's own requests keep it running
            if method == 'GET':
                return self.api_get(path, query, session)
            return self.api_post(path, self.body(MAX_CHANGE_BODY if path == '/api/change' else MAX_BODY), session)
        except PanelError as error:
            return self.fail(error)
        except SetupError as error:
            busy = error.code == 'SETUP_BUSY'
            return self.send(423 if busy else 500, {'ok': False, 'code': error.code, 'message':
                             'Project Memory Setup is changing things right now. Try again when it has finished.'
                             if busy else str(error)})
        except BrokenPipeError:
            return None
        except Exception as error:  # noqa: BLE001 - logged by type, never the content
            self.server.log('error ' + type(error).__name__ + ' on ' + method + ' ' + self.path.split('?')[0][:80])
            return self.send(500, {'ok': False, 'code': 'PANEL_ERROR',
                                   'message': 'Something went wrong in the panel (' + type(error).__name__ + '). Nothing was changed.'})

    def open_link(self, query):
        """Setup's link: the page, with the one-time code moved to the address's #part, which the
        browser never sends anywhere; the page trades it for its session key."""
        token = (query.get('t') or [''])[0]
        if not TOKEN.fullmatch(token):
            raise PanelError(400, 'BAD_LINK', 'This link is not complete. In Project Memory Setup, click Control panel again.')
        return self.send(303, b'', 'text/plain', {'Location': '/#launch=' + token})

    def start_session(self):
        self.body()
        key = self.server.sessions.open(self.headers.get('X-PM-Launch'))
        if key is None:
            raise PanelError(401, 'LINK_USED', 'This link was already used or has expired. In Project Memory Setup, '
                             'click Control panel again for a new one.')
        self.server.last_use = time.monotonic()
        self.server.log('panel opened')
        return self.send(200, {'ok': True, 'session': key, 'idle_seconds': self.server.idle_seconds})

    def control_launch(self):
        """A new link for Setup's second click. Setup proves it knows this panel's control secret
        without sending it, and the panel proves it back, so a proxy or a stale address learns nothing."""
        try:
            request = self.body()
        except PanelError:
            request = {}
        nonce = request.get('nonce')
        if not (isinstance(nonce, str) and TOKEN.fullmatch(nonce)
                and same_secret(request.get('proof'), proof(self.server.control, 'setup', nonce))):
            return self.send(403, {'ok': False, 'code': 'CONTROL', 'message': 'Not allowed.'})
        self.server.last_use = time.monotonic()
        url = self.server.launch_url()
        return self.send(200, {'ok': True, 'url': url, 'port': self.server.port,
                               'proof': proof(self.server.control, 'panel', nonce, url)})

    def static(self, path):
        name = 'index.html' if path in ('/', '/index.html') else path.lstrip('/')
        if not re.fullmatch(r'[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)?', name) or '..' in name:
            return self.send(404, {'ok': False, 'code': 'NOT_FOUND', 'message': 'Not found.'})
        file = self.server.static / name
        suffix = file.suffix.lower()
        if suffix not in TYPES or not file.is_file():
            return self.send(404, {'ok': False, 'code': 'NOT_FOUND', 'message': 'Not found.'})
        return self.send(200, file.read_bytes(), TYPES[suffix])

    # ------------------------------------------------------------ the API
    def api_get(self, path, query, session):
        with ENGINE_LOCK:
            return self._api_get(path, query, session)

    def api_post(self, path, body, session):
        with ENGINE_LOCK:
            return self._api_post(path, body, session)

    def _api_get(self, path, query, session):
        ws, engine = self.server.workspace, self.server.engine
        if path == '/api/updates':
            return self.send(200, {'ok': True, 'installed': engine.version, 'notes': engine.notes()})
        if path == '/api/ui':
            return self.send(200, {'ok': True, 'ui': read_ui(self.server.data)})
        if path == '/api/workspace':
            projects = []
            for project in ws.projects():
                item = {k: project[k] for k in ('id', 'name', 'hosts', 'grants')}
                item['folder'] = display_path(project['path'])
                try:
                    card = ws.summary(project)
                    item['writable'] = ws.writable(project, card)
                except Exception as error:  # noqa: BLE001 - one project never stops the others
                    self.server.log('card ' + type(error).__name__)
                    card, item['writable'] = unreadable(error), False
                item['card'] = card
                item['family'] = ws.family_of(project)
                item['chat_copy'] = chat_copy_choice(self, project) if item['writable'] else None
                projects.append(item)
            return self.send(200, {'ok': True, 'version': engine.version, 'now_ms': int(time.time() * 1000),
                                   'user': safe_user(), 'projects': projects})
        if path == '/api/watcher':
            return self.send(200, watcher_view(self.server.data, ws))
        if path == '/api/watcher-board':
            return self.send(200, watcher_view(self.server.data, ws, check=False))
        if path == '/api/watcher-export':
            from pmsetup import watcher
            return self.send(200, {'ok': True, 'export': watcher.export(self.server.data)})
        project = ws.find((query.get('project') or [None])[0])
        if path == '/api/project':
            try:
                page, writable = ws.detail(project), ws.writable(project)
            except Exception as error:  # noqa: BLE001
                self.server.log('detail ' + type(error).__name__)
                page, writable = unreadable(error), False
            return self.send(200, {'ok': True, 'id': project['id'], 'name': project['name'], 'folder': display_path(project['path']),
                                   'hosts': project['hosts'], 'writable': writable, 'page': page,
                                   'access': ws.access(project), 'family': ws.family_of(project),
                                   'chat_copy': chat_copy_view(self, project, writable),
                                   'catch_up': catch_up_view(self, project),
                                   'now_ms': int(time.time() * 1000)})
        if path == '/api/catch-up-status':
            # 8.0.1: the Catch up button's state for one project; with plan=1 also what a start would do
            return self.send(200, {'ok': True, 'project': project['id'],
                                   'catch_up': catch_up_view(self, project, plan=(query.get('plan') or [''])[0] == '1')})
        if path == '/api/similar':
            try:
                found = ws.similar(project)
            except Exception as error:  # noqa: BLE001 - a store that can't be read says so
                self.server.log('similar ' + type(error).__name__)
                found = {'pairs': [], 'error': str(error)[:200]}
            return self.send(200, dict({'ok': True, 'project': project['id']}, **found))
        if path == '/api/nearby':
            # 7.7.0: the memory map's Nearby by meaning and Check for clashes for one memory (read-only)
            kind, record_id = (query.get('kind') or [None])[0], (query.get('id') or [None])[0]
            if kind not in ('decision', 'constraint', 'step', 'task', 'artifact') or not isinstance(record_id, str) \
                    or not 0 < len(record_id) <= 128:
                raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
            try:
                found = ws.nearby(project, kind, record_id)
            except Exception as error:  # noqa: BLE001 - a store that can't be read says so
                self.server.log('nearby ' + type(error).__name__)
                found = {'found': False, 'fingerprint': False, 'nearby': [], 'clashes': [],
                         'error': 'Its memory could not be read (' + type(error).__name__ + ').'}
            return self.send(200, dict({'ok': True, 'project': project['id'], 'kind': kind, 'id': record_id}, **found))
        if path == '/api/record':
            kind, record_id = (query.get('kind') or [None])[0], (query.get('id') or [None])[0]
            if kind not in MEMORY_KINDS or not isinstance(record_id, str) or not 0 < len(record_id) <= 128:
                raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
            try:
                full = engine.data.record(engine.V, engine.L, project['path'], kind, record_id)
            except engine.V.PMError as error:
                raise PanelError(409, error.code, str(error)[:300])
            if full.get('found'):
                shown = session['shown']
                shown[(project['id'], kind, record_id)] = (full['version'], full['payload_sha256'])
                while len(shown) > MAX_SHOWN:
                    shown.pop(next(iter(shown)))
            return self.send(200, {'ok': True, 'id': project['id'], 'record': full})
        if path == '/api/chats':
            # 8.1: the person's own page of kept chats: the list, or the chats that say `words`
            return self.send(200, kept_chats(self, project, (query.get('words') or [''])[0]))
        if path == '/api/chat':
            return self.send(200, kept_chat(self, project, (query.get('chat') or [''])[0], (query.get('before') or [''])[0]))
        if path == '/api/earlier-chats':
            return self.send(200, {'ok': True, 'project': project['id'], 'earlier': self.server.earlier.view(project['id'])})
        if path == '/api/settings':
            return self.send(200, {'ok': True, 'id': project['id'], 'writable': ws.writable(project), 'settings': ws.settings(project)})
        raise PanelError(404, 'NOT_FOUND', 'Not found.')

    def family_choice(self, project, body):
        return _family_choice(self, project, body)

    def _api_post(self, path, body, session):
        ws, engine = self.server.workspace, self.server.engine
        if path == '/api/heartbeat':
            return self.send(200, {'ok': True, 'idle_seconds': self.server.idle_seconds})
        if path == '/api/ui':
            write_ui(self.server.data, body.get('ui'))
            return self.send(200, {'ok': True})
        if path == '/api/settings-reset':
            # the person's way out of a settings file that can't be read: it is kept beside itself, renamed, and
            # every project Setup set up starts again with the default values (never config.yaml's)
            if body.get('confirm') is not True:
                raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
            try:
                with setup_lock(self.server.data):
                    kept = engine.settings.set_aside_unreadable(path=self.server.data / engine.settings.FILE_NAME,
                                                                projects=[p['path'] for p in ws.projects()])
            except engine.settings.SettingsError as error:
                raise PanelError(409, error.code, str(error))
            with ws.lock:
                ws.cache.clear()
            self.server.log('settings file set aside')
            return self.send(200, {'ok': True, 'kept_as': kept})
        if path.startswith('/api/watcher-'):
            return watcher_post(self, path, body)
        if path == '/api/search-project':
            return self.send(200, search_project(self, body))
        if path == '/api/handover':
            return self.send(200, handover(self, body))
        if path == '/api/chat-copy-answer':
            return self.send(200, chat_copy_answer(self, body))
        if path == '/api/open-setup':
            # 8.1: a setting that only Setup changes has a button that opens Setup on its page
            open_setup(self.server.data, ws, body.get('page'))
            self.server.log('open setup')
            return self.send(200, {'ok': True})
        project = ws.find(body.get('project'))
        if path == '/api/family':
            return self.family_choice(project, body)
        if path == '/api/chat-copy-forget':
            # Also for a project that can't change here (moved out, a copy, on an older version): the chats kept on
            # this computer are the person's to forget, wherever the memory saves now. Only the chat copy is touched.
            return self.send(200, chat_copy_forget(self, project, body))
        if path == '/api/catch-up-start':
            return self.send(200, catch_up_start(self, project, body))
        if path == '/api/catch-up-stop':
            # Also when the project turned read-only meanwhile: a chat that runs can always be stopped.
            return self.send(200, catch_up_stop(self, project))
        if path == '/api/earlier-chats-stop':
            self.server.earlier.stop(project['id'], wait=1.0)
            self.server.log('earlier chats: stop')
            return self.send(200, {'ok': True, 'project': project['id'], 'earlier': self.server.earlier.view(project['id'])})
        if not ws.writable(project):
            raise PanelError(409, 'READ_ONLY', 'Update this project to ' + engine.version + ' in Project Memory Setup to change it here.')
        if path == '/api/settings':
            changes, revision, seen = body.get('changes'), body.get('revision'), body.get('seen')
            if not isinstance(changes, dict) or type(revision) is not int or not isinstance(seen, dict):
                raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
            try:
                with setup_lock(self.server.data):
                    engine.settings.save(project['path'], changes, revision, by='control_panel',
                                         path=self.server.data / engine.settings.FILE_NAME,
                                         read_block=engine.L.read_config_file_block, seen=seen)
            except engine.settings.SettingsError as error:
                raise PanelError(409 if error.code == 'SETTINGS_CHANGED' else 400, error.code, str(error))
            ws.forget(project['id'])
            self.server.log('settings saved')
            return self.send(200, {'ok': True, 'settings': ws.settings(project)})
        if path == '/api/change':
            return self.send(200, change_memories(self, project, body, session))
        if path == '/api/earlier-chats-start':
            return self.send(200, earlier_chats_start(self, project, body))
        if path == '/api/review':
            fields = ('kind', 'record_id', 'expected_version', 'expected_sha256', 'action', 'operation_id', 'project_id', 'store_epoch')
            if any(k not in body for k in fields) or not isinstance(body['kind'], str) or not isinstance(body['record_id'], str):
                raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
            if body['action'] == 'accept' and session['shown'].get((project['id'], body['kind'], body['record_id'])) != (
                    body['expected_version'], body['expected_sha256']):
                # an accept is made only from the version the panel showed in full, every field as chats get it
                raise PanelError(409, 'NOT_SHOWN', 'Open it and read all of it first: then accept it there.')
            review = engine.review
            try:
                with setup_lock(self.server.data):
                    core = review.prepare_core(engine.V, engine.L, Path(project['path']) / 'project_memory' / 'memory.sqlite')
                    result = review.review(core, engine.V, kind=body['kind'], record_id=body['record_id'],
                                           expected_version=body['expected_version'], expected_sha256=body['expected_sha256'],
                                           action=body['action'], operation_id=body['operation_id'],
                                           project_id=body['project_id'], store_epoch=body['store_epoch'],
                                           session=session['id'], actor=safe_user(), reason=body.get('reason'))
            except review.ReviewError as error:
                raise PanelError(409, error.code, error.message)
            except engine.V.PMError as error:
                raise PanelError(409, error.code, str(error)[:300])
            ws.forget(project['id'])
            self.server.log('review ' + str(body['action'])[:16])
            if engine.background is not None:
                try:
                    engine.background.kick(str(Path(project['path']) / 'project_memory'), 'control_panel')
                except Exception:  # noqa: BLE001 - the next chat runs the same jobs
                    pass
            return self.send(200, {'ok': True, 'result': result})
        raise PanelError(404, 'NOT_FOUND', 'Not found.')


MEMORY_KINDS = ('decision', 'constraint', 'step', 'task', 'artifact')
CHANGE_MAX = 500                   # memories changed by one click (a page's tick boxes)
CHANGES = ('accept', 'decline', 'delete', 'restore', 'edit', 'done', 'reopen', 'undo', 'erase')


def change_memories(handler, project, body, session):
    """8.1: the person's click on one memory or on every ticked one: accept, decline, delete, restore, edit (one memory,
    with its new words), done, reopen, undo (the last click on it), erase. `items` name the version and content hash the page showed, so a memory that
    changed since is left as it is and named in `refused`; the others are changed. Each has its own receipt; a click sent
    again (the same operation_id for each) changes nothing twice. An accept is made only from the words the page showed:
    the page asks for a memory in full (/api/record) before it offers Accept on it."""
    ws, engine = handler.server.workspace, handler.server.engine
    items, action = body.get('items'), body.get('action')
    if action not in CHANGES or not isinstance(items, list) or not 0 < len(items) <= CHANGE_MAX or (action == 'edit' and len(items) != 1) \
            or not all(isinstance(item, dict) and isinstance(item.get('kind'), str) and isinstance(item.get('id'), str) for item in items) \
            or not all(isinstance(body.get(k), str) for k in ('project_id', 'store_epoch')):
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    review, changed, refused = engine.review, [], []
    store = Path(project['path']) / 'project_memory' / 'memory.sqlite'
    with setup_lock(handler.server.data):
        for item in items:
            named = {'kind': item['kind'], 'id': item['id']}
            try:
                if action == 'accept' and session['shown'].get((project['id'], item['kind'], item['id'])) != (item.get('version'), item.get('sha')):
                    raise PanelError(409, 'NOT_SHOWN', 'Read all of it first, then accept it.')
                core = review.prepare_core(engine.V, engine.L, store)
                if action == 'erase':
                    out = review.erase(core, engine.V, kind=item['kind'], record_id=item['id'], project_id=body['project_id'],
                                       store_epoch=body['store_epoch'], session=session['id'], actor=safe_user())
                    changed.append(dict(named, erased=out['erased'] or out['already']))
                    continue
                out = review.review(core, engine.V, kind=item['kind'], record_id=item['id'], expected_version=item.get('version'),
                                    expected_sha256=item.get('sha'), action=action, operation_id=item.get('operation_id'),
                                    project_id=body['project_id'], store_epoch=body['store_epoch'], session=session['id'],
                                    actor=safe_user(), content=body.get('content') if action == 'edit' else None)
                changed.append(dict(named, version=out['record']['version'], sha=out['record']['payload_sha256'], status=out['record']['status']))
            except (review.ReviewError, PanelError) as error:
                refused.append(dict(named, code=error.code, message=getattr(error, 'message', str(error))))
            except engine.V.PMError as error:
                refused.append(dict(named, code=error.code, message=str(error)[:300]))
        if action == 'erase' and any(row.get('erased') for row in changed):
            review.sweep(review.prepare_core(engine.V, engine.L, store), engine.V)      # nothing of the words on free pages
    ws.forget(project['id'])
    handler.server.log('change ' + action + ' ' + str(len(changed)) + (' refused ' + str(len(refused)) if refused else ''))
    if changed and engine.background is not None:
        try:
            engine.background.kick(str(Path(project['path']) / 'project_memory'), 'control_panel')
        except Exception:  # noqa: BLE001 - the next chat runs the same jobs
            pass
    if not changed and len(refused) == 1:
        raise PanelError(409, refused[0]['code'], refused[0]['message'])
    return {'ok': True, 'changed': changed, 'refused': refused}


def kept_chats(handler, project, words):
    """8.1: the kept chats of a project for the person's own page (memory_v80_chat_copy.shelf). Read from this computer's
    copy only, shown to the person only; nothing of it is logged."""
    engine = handler.server.engine
    if not isinstance(words, str) or len(words) > 400:
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    memory, store_project = _chat_place(engine, project)
    if getattr(engine, 'chat', None) is None or memory is None or not store_project or not hasattr(engine.chat, 'shelf'):
        return {'ok': True, 'chats': [], 'total': 0, 'present': False}
    try:
        found = engine.chat.shelf(memory, project_id=store_project, words=re.findall(r'\w+', words.lower()))
    except Exception as error:  # noqa: BLE001 - a copy that can't be read now: the page says so
        handler.server.log('kept chats ' + type(error).__name__)
        raise PanelError(409, 'CHAT_COPY_BUSY', 'The kept chats can’t be read just now. Try again in a moment.')
    return dict({'ok': True, 'present': True}, **found)


def kept_chat(handler, project, chat_key, before):
    """8.1: what was said in one kept chat, for the person's own page."""
    engine = handler.server.engine
    if not isinstance(chat_key, str) or not 1 <= len(chat_key) <= 300 or not re.fullmatch(r'[0-9]{0,15}', before or ''):
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    memory, store_project = _chat_place(engine, project)
    if getattr(engine, 'chat', None) is None or memory is None or not store_project or not hasattr(engine.chat, 'transcript'):
        raise PanelError(404, 'NOT_FOUND', 'That chat is not kept here.')
    try:
        chat = engine.chat.transcript(memory, project_id=store_project, chat_key=chat_key, before=int(before) if before else None)
    except Exception as error:  # noqa: BLE001
        handler.server.log('kept chat ' + type(error).__name__)
        raise PanelError(409, 'CHAT_COPY_BUSY', 'The kept chats can’t be read just now. Try again in a moment.')
    if chat is None:
        raise PanelError(404, 'NOT_FOUND', 'That chat is not kept here any more.')
    return {'ok': True, 'chat': chat}


LIMIT_NAMES = {'catch_up_max_bytes': 'what a chat gets when it starts',       # 8.2.0: the words of its settings
               'must_have_floor_bytes': 'what a chat reads back after a clear-up'}


def watcher_view(data, ws, *, check=True):
    """7.5.0: the Watcher tab. Checks every project first (the moment the panel opens), then
    the current flags with their projects named, the raised limits, the switches, the rules and the log.
    7.6.0: with the live board and the background watcher's state; check=False only reads (the board's
    refresh every minute while the tab is open: the background watcher does the checking)."""
    from pmsetup import watcher, hook_outcomes, background_watch
    projects = ws.projects()
    if check:
        refresh_facts(ws.engine, projects)
        try:
            watcher.check_all(data, ws.state())
        except Exception:  # noqa: BLE001 - the tab still shows what is there
            pass
    by_digest = {watcher.project_digest(hook_outcomes.project_key(p['path'])): p for p in projects}
    flags = []
    for p in projects:
        key = hook_outcomes.project_key(p['path'])
        for host in p['hosts']:
            for f in watcher.current_flags(data, host, key):
                title, fix = watcher.RULES[f['rule']]
                flags.append({'project': p['id'], 'name': p['name'], 'app': host, 'rule': f['rule'], 'title': title, 'fix': fix,
                              'why': watcher.words(f['rule'], f.get('evidence')),        # 8.2.0: what exactly was seen
                              'level': f['level'], 'chat': f.get('chat'), 'first_ms': f.get('first_ms'), 'last_ms': f.get('last_ms'),
                              'count': f.get('count'), 'evidence': f.get('evidence') or {}, 'false_alarm': bool(f.get('false_alarm'))})
    limits = []
    for p in projects:
        for name, item in watcher.raised_limits(data, p['path']).items():
            default, maximum, _ = watcher.LIMITS[name]
            limits.append({'project': p['id'], 'name': p['name'], 'limit': name, 'label': LIMIT_NAMES[name], 'value': item['value'],
                           'default': default, 'maximum': maximum, 'steps': [s for s in item.get('steps') or [] if isinstance(s, dict)][-4:]})
    log = []
    for item in watcher.read_log(data, limit=150):
        p = by_digest.get(item.get('project'))
        log.append({'at_ms': item.get('at_ms'), 'change': item.get('change'), 'rule': item.get('rule'), 'level': item.get('level'),
                    'app': item.get('app'), 'project': p['id'] if p else None, 'name': p['name'] if p else None,
                    'limit': item.get('limit'), 'to_bytes': item.get('to_bytes'),
                    'kind': item.get('kind') if item.get('change') == 'evening' else None})
    merged = {}
    for f in flags:
        # a flag with no chat is about the whole project: one line, naming every app it was seen in
        key = (f['project'], f['rule'], f['chat'], f['app'] if f['chat'] else None)
        kept = merged.get(key)
        if kept is None:
            merged[key] = dict(f, apps=[f['app']])
            continue
        kept['apps'].append(f['app'])
        if f['level'] == 'red':
            kept['level'] = 'red'
        kept['last_ms'] = max(kept['last_ms'] or 0, f['last_ms'] or 0)
    flags = list(merged.values())
    config = watcher.settings(data)
    order = {'red': 0, 'amber': 1}
    flags.sort(key=lambda f: (f['false_alarm'], order.get(f['level'], 2), -(f['last_ms'] or 0)))
    try:
        board = watcher.board(data, projects)
    except Exception:  # noqa: BLE001 - the board is a convenience
        board = []
    try:
        week = watcher.weekly(data, projects)       # 7.6.0
    except Exception:  # noqa: BLE001
        week = None
    cost = []
    for p in projects:                              # 7.6.0: what each project's memory adds to a chat
        try:
            fact = watcher.facts(p['path']) or {}
        except Exception:  # noqa: BLE001
            fact = {}
        sizes = fact.get('sizes') if isinstance(fact.get('sizes'), dict) else {}
        tasks = fact.get('events') if isinstance(fact.get('events'), dict) else {}
        notes = sum(1 for t in tasks.values() if isinstance(t, dict) and ((t.get('budget_notes') or {}).get('run') or 0) > 0)
        near = sum(1 for t in tasks.values() if isinstance(t, dict) for s in t.get('size') or []
                   if isinstance(s, dict) and s.get('kind') in ('catch_up_near_ceiling', 'catch_up_exceeded'))
        cost.append({'id': p['id'], 'sizes': {k: v for k, v in sizes.items() if isinstance(v, dict)},
                     'notes': notes, 'near': near})
    return {'ok': True, 'now_ms': int(time.time() * 1000), 'board': board, 'week': week, 'cost': cost,
            'service': background_watch.status(data), 'evening': evening_view(data, ws, projects),
            'outside_change': watcher.outside_change(data),
            'settings': {'enabled': config['enabled'], 'notifications': config['notifications'],
            'share': config['share'], 'background': config['background'],
            'rules': {r: config['rules'].get(r, True) for r in watcher.RULES},
            'projects': {p['id']: config['projects'].get(watcher.project_digest(hook_outcomes.project_key(p['path'])), True) for p in projects}},
            'rules': [{'id': r, 'title': t, 'fix': f} for r, (t, f) in watcher.RULES.items()],
            'flags': flags, 'limits': limits, 'log': log[::-1],
            'projects': [{'id': p['id'], 'name': p['name'], 'hosts': p['hosts']} for p in projects]}


def evening_view(data, ws, projects):
    """8.3.0: evening sorting for its settings and for the line on the Projects page: what the person set, what it does
    right now or why it waits, and what the last evening did, counted by the engine from each project's own memory."""
    from pmsetup import evening
    try:
        seen = evening.view(data)
    except Exception:  # noqa: BLE001 - a line the page can do without
        return None
    by_name = {evening.name_of(p['path']): p for p in projects}
    runs, now = [], seen['running']
    for run in seen['last']:
        p = by_name.get(run.get('project'))
        if p is None:
            continue
        try:
            counts = ws.sorted_between(p, run['started_ms'], run['ended_ms'] + 2000)
        except Exception:  # noqa: BLE001 - a memory that cannot be read now: the run without its numbers
            counts = None
        runs.append(dict({'sorted': None, 'saved': None, 'proposed': None}, **(counts or {}), project=p['id'], name=p['name'],
                         app=run.get('app'), state=run.get('state'), started_ms=run['started_ms'], ended_ms=run['ended_ms']))
    if now is not None:
        p = by_name.get(now.get('project'))
        now = {'project': p['id'] if p else None, 'name': p['name'] if p else None, 'app': now.get('app'),
               'started_ms': now['started_ms'], 'minutes': now.get('minutes')}
    return {'settings': seen['settings'], 'running': now, 'waits': seen['waits'], 'failed': seen['failed'], 'runs': runs,
            'apps': [app for app in evening.catch_up.APPS if any(app in p['hosts'] for p in projects)]}


FACTS_FRESH_S = 600


def refresh_facts(engine, projects, *, limit=12):
    """7.5.0: a project whose watcher facts are missing or older than 10 minutes (a Cowork project has no hooks to
    write them) gets them from this release's engine module, read-only, before the rules run. Never raises."""
    if engine.facts is None:
        return 0
    done = 0
    for project in projects:
        if done >= limit:
            break
        memory = Path(project['path']) / 'project_memory'
        path = memory / 'runtime' / 'watch-facts.json'
        try:
            if not (memory / 'memory.sqlite').is_file() or (path.is_file() and time.time() - path.stat().st_mtime < FACTS_FRESH_S):
                continue
            core = engine.review.prepare_core(engine.V, engine.L, memory / 'memory.sqlite', seconds=5.0)
            engine.facts.write_after_hook(core, 'panel', None, force=True)
            done += 1
        except Exception:  # noqa: BLE001 - one project's files never stop the panel
            continue
    return done


def search_project(handler, body):
    """7.6.0: one project's answer to the person's question, by meaning, from that project's own engine in
    a short-lived read-only process (search-server/project_memory_panel_search.py), outside this panel's engine lock.
    The page asks each project in turn and shows the answers as they come. Never a private project."""
    ws = handler.server.workspace
    project = ws.find(body.get('project'))
    query = body.get('query')
    if not isinstance(query, str) or not query.strip() or len(query) > 2000:
        raise PanelError(400, 'BAD_REQUEST', 'Type what to look for (up to 2,000 characters).')
    folder = str(Path(__file__).resolve().parent / 'search-server')
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import project_memory_panel_search as panel_search
    budget = body.get('max_bytes') if type(body.get('max_bytes')) is int else 12000
    reply = panel_search.search_project(handler.server.data / 'installation.json', project['path'], query.strip(),
                                        max_bytes=max(4096, min(budget, 32768)))
    handler.server.log('search one project')
    return {'ok': True, 'project': project['id'], 'result': reply}


# ---------------------------------------------------------------- 8.0.0: a project's own copy of its chats
# The person decides, once per project: the page puts the question for every project that was never asked, with
# yes pre-ticked, and nothing is kept before they answered. The answer is saved with the other settings only the
# person changes (Setup's settings file, outside the project folder), together with a mark that it was given. The
# project's page shows numbers (how many exchanges, how far back, the size) and can forget one exchange, one chat or
# everything. 8.1: the page also lists the kept chats and shows what was said in the one the person opens
# (/api/chats, /api/chat): read from this computer's own file for this page only, and never written to a log.
CHAT_KEEP, CHAT_ASKED = 'continuity.chat_copy_enabled', 'continuity.chat_copy_asked'
CHAT_CHOICES_MAX = 200


def chat_copy_choice(handler, project):
    """Whether this project keeps a copy of its chats and whether the person was ever asked. None for an engine
    without the copy."""
    ws, engine = handler.server.workspace, handler.server.engine
    if getattr(engine, 'chat', None) is None:
        return None
    try:
        settings = ws.settings(project).get('settings') or {}
    except Exception as error:  # noqa: BLE001 - a settings file that can't be read: the question waits
        handler.server.log('chat copy choice ' + type(error).__name__)
        return None
    return {'keeps': (settings.get(CHAT_KEEP) or {}).get('value') is True,
            'asked': (settings.get(CHAT_ASKED) or {}).get('value') is True}


def _chat_place(engine, project):
    """(the project's memory folder, the store's own project id) or (None, None) when it can't be read here."""
    memory = Path(project['path']) / 'project_memory'
    store = memory / 'memory.sqlite'
    if not store.is_file():
        return None, None
    try:
        return memory, engine.move.read_meta(store, 'durable').get('pm_project_id')
    except Exception:  # noqa: BLE001
        return None, None


def chat_copy_view(handler, project, writable=True):
    """The Chat copy card of a project's page: the choice, and numbers only. A project that can't change here (moved
    out, a copy, on an older version) gets the card only when a copy is on this computer, marked read_only: nothing
    is added to it and no chat reads it, but the person can still see how much is here and forget it."""
    engine = handler.server.engine
    if writable:
        out = chat_copy_choice(handler, project)
    else:
        out = None if getattr(engine, 'chat', None) is None else {'keeps': False, 'asked': True, 'read_only': True}
    if out is None:
        return None
    out.update(present=False, chats=0, exchanges=0, since=None, until=None, bytes=0, cap_bytes=None, near_cap=False, chat_list=[])
    memory, store_project = _chat_place(engine, project)
    if memory is None or not store_project:
        return out if writable else None
    try:
        # every request already runs under the panel's engine lock (api_get, api_post)
        status = engine.chat.status(memory, project_id=store_project)
        listed = engine.chat.chats(memory, project_id=store_project, limit=50) if status.get('present') else []
    except Exception as error:  # noqa: BLE001 - a copy that can't be read now: the page says so, nothing else changes
        handler.server.log('chat copy ' + type(error).__name__)
        out['problem'] = True
        return out if writable else None
    out.update(present=bool(status.get('present')), chats=status.get('chats', 0), exchanges=status.get('exchanges', 0),
               since=status.get('from_ms'), until=status.get('to_ms'), bytes=status.get('bytes', 0),
               cap_bytes=status.get('cap_bytes'), near_cap=bool(status.get('near_cap')),
               problem=bool(status.get('state')),
               chat_list=[{k: item[k] for k in ('chat_key', 'app', 'from_ms', 'to_ms', 'exchanges')} for item in listed])
    return out if writable or out['present'] else None


def chat_copy_answer(handler, body):
    """The person's choice for one or more projects ({project id: keep a copy or not}): saved for each project
    that can be changed here, with the mark that the question was answered."""
    ws, engine = handler.server.workspace, handler.server.engine
    choices = body.get('choices')
    if getattr(engine, 'chat', None) is None or not isinstance(choices, dict) or not choices or len(choices) > CHAT_CHOICES_MAX \
            or not all(isinstance(pid, str) and type(keep) is bool for pid, keep in choices.items()):
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    saved, skipped = [], []
    for pid, keep in choices.items():
        project = ws.find(pid)
        if not ws.writable(project):
            skipped.append(pid)
            continue
        view = ws.settings(project)
        seen = {name: item.get('value') for name, item in (view.get('settings') or {}).items()}
        try:
            with setup_lock(handler.server.data):
                engine.settings.save(project['path'], {CHAT_KEEP: keep, CHAT_ASKED: True}, view.get('revision'), by='control_panel',
                                     path=handler.server.data / engine.settings.FILE_NAME,
                                     read_block=engine.L.read_config_file_block, seen=seen)
        except engine.settings.SettingsError as error:
            raise PanelError(409 if error.code == 'SETTINGS_CHANGED' else 400, error.code, str(error))
        ws.forget(project['id'])
        saved.append(pid)
    handler.server.log('chat copy choice saved')
    return {'ok': True, 'saved': saved, 'skipped': skipped}


def chat_copy_forget(handler, project, body):
    """Forget one exchange, one chat or everything of this project's chat copy. Asked for explicitly
    (`confirm` true); what is forgotten is gone from the file."""
    engine = handler.server.engine
    scope = body.get('scope')
    if getattr(engine, 'chat', None) is None or body.get('confirm') is not True or scope not in ('exchange', 'chat', 'everything'):
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    memory, store_project = _chat_place(engine, project)
    if memory is None or not store_project:
        raise PanelError(409, 'NOT_HERE', 'This project’s memory can’t be read here.')
    wanted = {}
    if scope == 'exchange':
        number = body.get('exchange')
        if type(number) is not int or not 1 <= number <= 2 ** 53:
            raise PanelError(400, 'BAD_REQUEST', 'Give the exchange’s number.')
        wanted['exchanges'] = [number]
    elif scope == 'chat':
        key = body.get('chat_key')
        if not isinstance(key, str) or not 1 <= len(key) <= 300:
            raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
        wanted['chat_key'] = key
    else:
        wanted['everything'] = True
        handler.server.earlier.stop(project['id'])      # 8.1: earlier chats that are being brought in would fill it again
    try:
        gone = engine.chat.forget(memory, project_id=store_project, **wanted)
    except Exception as error:  # noqa: BLE001
        handler.server.log('chat copy forget ' + type(error).__name__)
        raise PanelError(409, 'CHAT_COPY_BUSY', 'The chat copy is in use just now. Try again in a moment.')
    handler.server.workspace.forget(project['id'])
    handler.server.log('chat copy forgotten: ' + scope)
    try:
        writable = handler.server.workspace.writable(project)
    except Exception:  # noqa: BLE001 - a project whose card can't be read is not one to change here
        writable = False
    return {'ok': True, 'forgotten': gone, 'chat_copy': chat_copy_view(handler, project, writable)}


def earlier_chats_start(handler, project, body):
    """8.1: bring this project's earlier chats into its copy, after the person read what it does and said yes (`confirm`
    true). Only where a copy is kept. The work runs beside the page; each chat is added in one short step, under the same
    lock as every request here."""
    from pmsetup import earlier_chats
    ws, engine = handler.server.workspace, handler.server.engine
    if body.get('confirm') is not True or getattr(engine, 'chat', None) is None or not hasattr(engine.chat, 'bring_in'):
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    if not (chat_copy_choice(handler, project) or {}).get('keeps'):
        raise PanelError(409, 'COPY_OFF', 'This project keeps no copy of its chats. Turn that on first.')
    memory, store_project = _chat_place(engine, project)
    if memory is None or not store_project:
        raise PanelError(409, 'NOT_HERE', 'This project’s memory can’t be read here.')
    cap = ((ws.settings(project).get('settings') or {}).get('continuity.chat_copy_max_mb') or {}).get('value')

    def keep(chat_key, items):
        with ENGINE_LOCK:
            if handler.server.earlier.halted(project['id']):
                return None
            out = engine.chat.bring_in(memory, project_id=store_project, chat_key=chat_key, items=items, redact=engine.L.redact_text,
                                       **({'cap_mb': cap} if type(cap) is int else {}))
            ws.forget(project['id'])
        return out
    try:
        view = handler.server.earlier.start(project['id'], project['path'], [p['path'] for p in ws.projects()], keep,
                                            engine.chat.chats_that_saved_here(memory))
    except earlier_chats.Busy as busy:
        name = next((p['name'] for p in ws.projects() if p['id'] == busy.project), 'another project')
        raise PanelError(409, 'EARLIER_CHATS_RUNNING', 'Earlier chats of ' + name + ' are being brought in. One project at a time.')
    handler.server.log('earlier chats: start')
    return {'ok': True, 'project': project['id'], 'earlier': view}


# ---------------------------------------------------------------- 8.0.1: the Catch up button
# Notes of earlier chats that never became lasting memory wait in a list the engine keeps for the project. Chats
# clear it a few notes at a time; Catch up on a project's page runs one chat that does nothing else (pmsetup/
# catch_up.py: an app the project already uses, through its own command line, without a window, with one fixed
# instruction, never a bypass option, one project at a time, at most 30 minutes). The page says what it will do and
# with which app before it starts, shows numbers while it runs (notes waiting, saved, proposed: the engine's own
# counts, read here before and while the chat runs) and can stop it. No note text and nothing the chat said passes
# through the panel. The chat itself is watched by a thread of its own, which never touches the stores: every
# number is read in a request, which already holds the engine lock.
CATCH_UP_NUMBERS_SECONDS = 15.0     # while a chat runs, its numbers are read again at most this often
SETUP_BUSY_TEXT = 'Project Memory Setup is changing things right now. Try again when it has finished.'


def _catch_up_numbers(handler, project):
    """(the project's card, its catch-up numbers): the card as the Home page reads it, and from its tidy-up part the
    numbers progress is counted from. (None, None) when the card cannot be read now."""
    from pmsetup import catch_up
    try:
        card = handler.server.workspace.summary(project)
    except Exception as error:  # noqa: BLE001 - a store that cannot be read now: no numbers, nothing else changes
        handler.server.log('catch-up numbers ' + type(error).__name__)
        return None, None
    return card, catch_up.numbers(card.get('tidy_up'))


def _catch_up_locations(handler):
    from pmsetup.system import Locations
    try:
        return Locations.current(data=handler.server.data)
    except Exception:  # noqa: BLE001 - the usual places are still looked in
        return None


def _catch_up_plan(handler, project):
    """(the plan for the page, the apps with their programs, the numbers before): what pressing Start would do, or
    the plain reason why nothing can be started for this project here. Its `code` names the reason."""
    from pmsetup import catch_up
    ws, engine, runs = handler.server.workspace, handler.server.engine, handler.server.catch_up
    plan = {'can': False, 'app': None, 'apps': [], 'reason': None, 'minutes': catch_up.RUN_SECONDS // 60, 'code': None}
    card, before = _catch_up_numbers(handler, project)
    card = card or {}
    try:
        writable = bool(card) and ws.writable(project, card)
    except Exception:  # noqa: BLE001 - a project whose card can't be read is not one to save in from here
        writable = False
    reason = catch_up.read_only_reason(card.get('state'), writable, project['name'], engine.version)
    if reason:
        return dict(plan, reason=reason, code='READ_ONLY'), [], before
    state = ws.state()
    if catch_up.setup_running(state) or catch_up.setup_holds_lock(handler.server.data):
        return dict(plan, reason=SETUP_BUSY_TEXT, code='SETUP_BUSY'), [], before
    other = runs.running()
    if other is None and catch_up.runs_elsewhere(handler.server.data):
        return dict(plan, code='CATCH_UP_RUNNING', reason='Evening sorting is working right now. Try again when it has '
                    'finished, or turn it off in Settings.'), [], before
    if other is not None and other != project['id']:
        name = next((p['name'] for p in ws.projects() if p['id'] == other), 'another project')
        return dict(plan, code='CATCH_UP_RUNNING', reason='A catch-up is running for ' + name + '. One project at a time: '
                    'wait for it to end, or stop it on that project’s page.'), [], before
    if before is None or before.get('notes_waiting') is None:
        return dict(plan, code='NOT_READY', reason='The list of earlier notes is still being prepared in the background. '
                    'It fills while chats save in this project.'), [], before
    if before['notes_waiting'] == 0:
        return dict(plan, code='NOTHING_WAITING', reason='No notes are waiting in this project.'), [], before
    loc = _catch_up_locations(handler)

    def detect():
        from pmsetup.system import detect_hosts
        return {host.key: host for host in detect_hosts(loc, probe_versions=False)} if loc is not None else {}
    found = catch_up.plan(state, project['hosts'], project['grants'], find=handler.server.catch_up_find, loc=loc, detect=detect)
    return dict(catch_up.public_plan(found), code=None if found['can'] else 'NO_APP'), found['apps'], before


def catch_up_view(handler, project, *, plan=False):
    """The Catch up part of a project's page: {'run': this project's chat (running, or the last one that ended while
    this panel was open) with its numbers, 'other': the project another chat runs for (its name), 'plan': what a
    start would do (only when asked: it looks for the apps' programs)}."""
    from pmsetup import catch_up
    runs, ws = handler.server.catch_up, handler.server.workspace
    pid = project['id']
    if runs.wants_numbers(pid, CATCH_UP_NUMBERS_SECONDS):
        ended = (runs.view(pid) or {}).get('state') in catch_up.ENDED
        ws.forget(pid)           # the store is read again, so the numbers, the card and the page show what the chat saved
        _, now = _catch_up_numbers(handler, project)
        runs.note(pid, now, final=ended)
    out = {'run': runs.view(pid), 'other': None, 'plan': None}
    other = runs.running()
    if other is not None and other != pid:
        out['other'] = {'name': next((p['name'] for p in ws.projects() if p['id'] == other), None)}
    if plan:
        out['plan'] = _catch_up_plan(handler, project)[0]
    return out


def catch_up_start(handler, project, body):
    """Start the one catch-up chat for this project, after the person read what it does and said yes (`confirm`
    true). `app` picks one of the project's own apps when more than one can run it. Refused, with the plain reason:
    a project that is read-only here, while Setup changes things, while another chat runs, when nothing waits, and
    when no app of the project can be run from here."""
    from pmsetup import catch_up
    runs = handler.server.catch_up
    asked = body.get('app')
    if body.get('confirm') is not True or not (asked is None or asked in catch_up.APPS):
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    if runs.running() == project['id']:
        raise PanelError(409, 'CATCH_UP_RUNNING', 'A catch-up is running for this project already.')
    plan, apps, before = _catch_up_plan(handler, project)
    if not plan['can']:
        raise PanelError(423 if plan['code'] == 'SETUP_BUSY' else 409, plan['code'] or 'NO_APP', plan['reason'])
    row = next((r for r in apps if r['app'] == (asked or plan['app'])), None)
    if row is None or not row['ready']:
        # never an app the project is not set up for, and never one that could not save here
        raise PanelError(409, 'NOT_ITS_APP', (row or {}).get('reason') or 'This project is not set up for that app.')
    try:
        runs.start(project['id'], project['path'], row['app'], row['cli'], before=before)
    except catch_up.Busy:
        raise PanelError(409, 'CATCH_UP_RUNNING', 'A catch-up is running already. One project at a time.')
    except OSError as error:
        raise PanelError(409, 'CHAT_NOT_STARTED', row['name'] + ' could not be started (' + type(error).__name__ + '). '
                         + catch_up.GRADUALLY)
    handler.server.log('catch-up started, ' + row['app'])
    return {'ok': True, 'project': project['id'], 'catch_up': catch_up_view(handler, project)}


def catch_up_stop(handler, project):
    """Stop: this project's chat is ended (asked first, then for good). A tidy-up pass it left open belongs to that
    chat only and blocks nothing else."""
    handler.server.catch_up.stop(project['id'], wait=1.0)
    handler.server.log('catch-up stop')
    return {'ok': True, 'project': project['id'], 'catch_up': catch_up_view(handler, project)}


HANDOVER_KEEP_MAX = 1000


def handover(handler, body):
    """7.7.0: a project's hand-over pack (memory_v77_handover), read-only, for the person to save as a file: the
    sections they picked, and the privacy check's findings taken out unless they chose to keep them (by id). Read
    with this release's engine like the project pages, under the same lock; it works for a project that can't change
    here (moved, on an older engine). Nothing is written and nothing leaves this computer: the page saves the file."""
    ws, engine = handler.server.workspace, handler.server.engine
    project = ws.find(body.get('project'))
    if engine.handover is None:
        raise PanelError(409, 'NOT_AVAILABLE', 'This version of Project Memory can’t make a hand-over pack.')
    sections, keep = body.get('sections'), body.get('keep', [])
    if sections is not None and not (isinstance(sections, list) and len(sections) <= len(engine.handover.SECTION_IDS)
                                     and all(s in engine.handover.SECTION_IDS for s in sections)):
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    if not (isinstance(keep, list) and len(keep) <= HANDOVER_KEEP_MAX
            and all(isinstance(k, str) and re.fullmatch(r'[0-9a-f]{12}', k) for k in keep)):
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    if not os.path.isdir(project['path']):
        pack = {'state': 'missing', 'name': project['name']}
    else:
        try:
            pack = engine.handover.build(engine.V, engine.L, project['path'], name=project['name'], sections=sections, keep=keep)
        except engine.V.PMError as error:
            raise PanelError(409, error.code, str(error)[:300])
    handler.server.log('hand-over pack')
    return {'ok': True, 'project': project['id'], 'pack': pack}


FIXES = ('run_jobs', 'retire_jobs')
SETUP_PAGES = ('setup', 'whats-left', 'move', 'families', 'uninstall', 'diagnostics')


def watcher_fix(handler, body):
    """7.6.0: a flag's fix button. 'run_jobs' starts the project's background chores now (every rule
    still applies: a delivery waiting for its chat's message keeps waiting); 'retire_jobs' runs them with the store's
    tidy-up, which retires deliveries that waited a week for a chat idle a week, each with a receipt. Only for a
    project on this release (as for reviews). Returns {'started': bool, 'reason'}; logged."""
    from pmsetup import watcher, hook_outcomes
    data, ws, engine = handler.server.data, handler.server.workspace, handler.server.engine
    project = ws.find(body.get('project'))
    fix = body.get('fix')
    if fix not in FIXES:
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    if not ws.writable(project):
        raise PanelError(409, 'READ_ONLY', f"Update {project['name']} to {engine.version} in Project Memory Setup first.")
    started = False
    if engine.background is not None and hasattr(engine.background, 'run_now'):
        started = bool(engine.background.run_now(str(Path(project['path']) / 'project_memory'),
                                                 'watcher_' + fix, tidy_up=fix == 'retire_jobs'))
    watcher.log(data, {'change': 'fix', 'kind': fix, 'started': started,
                       'project': watcher.project_digest(hook_outcomes.project_key(project['path']))})
    return {'fix': fix, 'started': started, 'project': project['id']}


def open_setup(data, ws, page):
    """7.6.0: open the copy of Setup that installed this release, on a page. Only that recorded copy,
    only a known page. Returns True when it was started."""
    import subprocess
    if page not in SETUP_PAGES:
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    copy = (ws.state() or {}).get('setup_copy')
    path = Path(copy['path']) if isinstance(copy, dict) and isinstance(copy.get('path'), str) else None
    if path is None or not path.exists():
        raise PanelError(409, 'SETUP_NOT_FOUND', 'Open Project Memory Setup yourself: the copy that installed this '
                                                 'version is not where it was.')
    if sys.platform == 'darwin':
        command = ['open', '-n', str(path), '--args', '--page', page] if path.suffix == '.app' else [str(path), '--page', page]
    else:
        command = [str(path), '--page', page]
    try:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)
    except OSError:
        raise PanelError(409, 'SETUP_NOT_STARTED', 'Project Memory Setup could not be started from here. Open it '
                                                   'yourself.')
    return True


def watcher_post(handler, path, body):
    """The Watcher tab's actions: switches, a false alarm, Undo of a raised limit, check now."""
    from pmsetup import watcher, hook_outcomes
    data, ws = handler.server.data, handler.server.workspace
    try:
        if path == '/api/watcher-settings':
            changes = body.get('changes')
            if not isinstance(changes, dict):
                raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
            if isinstance(changes.get('projects'), dict):
                changes = dict(changes, projects={watcher.project_digest(hook_outcomes.project_key(ws.find(pid)['path'])): bool(v)
                                                  for pid, v in changes['projects'].items() if isinstance(v, bool)})
            with setup_lock(data):
                watcher.save_settings(data, changes)
            sorts = changes.get('evening') if isinstance(changes.get('evening'), dict) else {}
            if changes.get('background') is True or changes.get('enabled') is True or sorts.get('on') is True:
                # 7.6.0: switched on again: the background watcher starts now, not at the next login.
                from pmsetup import background_watch
                from pmsetup.system import Locations
                try:
                    background_watch.start(Locations.current(data=Path(data)))
                except Exception:  # noqa: BLE001 - it starts at the next login anyway
                    pass
        elif path == '/api/watcher-false-alarm':
            project = ws.find(body.get('project'))
            if body.get('rule') not in watcher.RULES or body.get('app') not in project['hosts']:
                raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
            watcher.mark_false_alarm(data, body['app'], hook_outcomes.project_key(project['path']), body['rule'], body.get('chat'))
        elif path == '/api/watcher-undo':
            project = ws.find(body.get('project'))
            if body.get('limit') not in watcher.LIMITS:
                raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
            watcher.undo_limit(data, project['path'], body['limit'])
        elif path == '/api/watcher-check':
            watcher.check_all(data, ws.state())
        elif path == '/api/watcher-fix':
            fixed = watcher_fix(handler, body)
            handler.server.log('watcher fix ' + str(body.get('fix'))[:16])
            return handler.send(200, dict(watcher_view(data, ws, check=False), fixed=fixed))
        elif path == '/api/watcher-reseal':
            with setup_lock(data):
                watcher.reseal(data)
        elif path == '/api/watcher-open-setup':
            opened = open_setup(data, ws, body.get('page'))
            handler.server.log('watcher open setup')
            return handler.send(200, dict(watcher_view(data, ws, check=False), opened=opened))
        else:
            raise PanelError(404, 'NOT_FOUND', 'Not found.')
    except ValueError as error:
        raise PanelError(400, 'BAD_REQUEST', str(error)[:200])
    handler.server.log('watcher ' + path.rsplit('-', 1)[-1][:16])
    return handler.send(200, watcher_view(data, ws))


def _family_choice(handler, project, body):
    """7.3.0: share or separate (a child), allow once or always, undo, or No to an ask. 7.8.0: link by hand
    ("as": "parent" makes the other project this one's parent, "child" makes it this one's child) and unlink: every
    link made by hand stored between this project and another, either way round, counting or on hold. The other end
    is named by "link" (the link's own token from this project's family data: the way that also works when this panel
    does not list the other project) or by "other" (a project this panel lists). Written to Setup's state under its
    lock; chats follow it from their next memory call."""
    from pmsetup import family_actions
    from pmsetup.system import Locations, SetupError
    ws = handler.server.workspace
    action = body.get('action')
    other = ws.find(body.get('other')) if body.get('other') is not None else None
    token = body.get('link')
    if token is not None and (action != 'unlink' or not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{32}', token)):
        raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    loc = Locations.current(data=handler.server.data)

    def shown(rows):
        """Removed links for the page: each end by name, with its id when this panel lists it (never a folder)."""
        try:
            got = ws.families()
            ids, listed, names = got['ids'], got.get('listed') or set(), got['view']['projects']
        except Exception:  # noqa: BLE001 - the change is saved already; the names are an extra
            ids, listed, names = {}, set(), {}
        end = lambda key: {'id': ids[key] if key in ids and key in listed else None,  # noqa: E731
                           'name': names[key]['name'] if key in names else os.path.basename(key.rstrip('/\\'))}
        return [{'child': end(row['child']), 'parent': end(row['parent']), 'state': row['state']} for row in rows]
    try:
        if action in ('share', 'separate'):
            result = family_actions.set_separate(loc, project['path'], action == 'separate')
        elif action == 'allow' and other is not None and body.get('mode') in ('once', 'always'):
            result = family_actions.allow(loc, project['path'], other['path'], body['mode'])
        elif action == 'revoke' and other is not None:
            result = family_actions.revoke(loc, project['path'], other['path'])
        elif action == 'dismiss' and other is not None:
            result = family_actions.dismiss(loc, project['path'], other['path'])
        elif action == 'link' and other is not None and body.get('as') in ('parent', 'child'):
            child, parent = (project, other) if body['as'] == 'parent' else (other, project)
            result = family_actions.link(loc, child['path'], parent['path'])
            result.update(child=child['id'], parent=parent['id'])
        elif action == 'unlink' and (token is not None or other is not None):
            result = (family_actions.unlink(loc, project['path'], token=token) if token is not None else
                      family_actions.unlink(loc, project['path'], other['path']))
            # the other end, when this panel lists it (a token may name a project it does not)
            folder = result.pop('other')
            other = next((p for p in ws.projects() if p['path'] == folder), None)
        else:
            raise PanelError(400, 'BAD_REQUEST', 'Bad request.')
    except SetupError as error:
        raise PanelError(409, error.code, str(error))
    with ws.lock:
        ws.cache.pop(('families', 'all'), None)
    handler.server.log('family ' + str(action)[:16])
    if action in ('link', 'unlink'):
        result['removed'] = shown(result['removed'])
    answer = {'ok': True, 'result': result, 'family': ws.family_of(project)}
    if action in ('link', 'unlink'):
        # the other end of the tether changed too (None when this panel does not list it)
        answer['other_family'] = ws.family_of(other) if other is not None else None
    return handler.send(200, answer)


def display_path(path):
    home = os.path.expanduser('~')
    return '~' + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def safe_user():
    try:
        return getpass.getuser()[:64] or 'person'
    except Exception:  # noqa: BLE001
        return 'person'


# ---------------------------------------------------------------- start
def running_panel(data):
    """(url, port) from a panel already running for this account, or None. Straight to 127.0.0.1,
    never through a proxy; the secret itself is never sent, and an answer counts only with the
    panel's own proof and a link to that same panel."""
    state = Path(data) / 'panel' / 'panel.json'
    try:
        info = json.loads(state.read_text(encoding='utf-8'))
        port, control = int(info['port']), info['control']
        if not (0 < port < 65536 and isinstance(control, str) and TOKEN.fullmatch(control)):
            return None
        nonce = secrets.token_urlsafe(24)
        request = urllib.request.Request('http://127.0.0.1:' + str(port) + '/control/launch', method='POST',
                                         data=json.dumps({'nonce': nonce, 'proof': proof(control, 'setup', nonce)}).encode('ascii'),
                                         headers={'Content-Type': 'application/json', 'Host': '127.0.0.1:' + str(port)})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=3) as response:
            answer = json.loads(response.read(16384).decode('utf-8'))
        url = answer.get('url')
        if answer.get('ok') is True and valid_link(url, port) and same_secret(answer.get('proof'), proof(control, 'panel', nonce, url)):
            return url, port
        return None
    except Exception:  # noqa: BLE001 - no panel, or one that no longer answers
        return None


def write_state(data, server):
    folder = Path(data) / 'panel'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = folder / 'panel.json'
    temp = folder / ('.panel-' + secrets.token_hex(4) + '.json')
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        # 8.0.2: which copy of Setup started this panel (None each when the desktop icon did), for helper_guard.py
        from pmsetup import helper_guard
        json.dump({'pid': os.getpid(), 'port': server.port, 'control': server.control, 'started_ms': int(time.time() * 1000),
                   **helper_guard.started()}, stream)
    os.replace(temp, target)


def leave_on_stop_request():
    """8.0.1: when the panel is asked to stop (a plain stop request from the system, not a forced one), it leaves the
    way it does when idle, so what main() cleans up afterwards runs: above all, a catch-up chat is stopped. Only
    in the main thread of the panel's own process; anywhere else nothing changes."""
    import signal

    def leave(signum, frame):
        raise SystemExit(0)
    try:
        signal.signal(signal.SIGTERM, leave)
    except (ValueError, OSError, AttributeError):
        pass


def main(argv=None):
    p = argparse.ArgumentParser(description='Project Memory control panel')
    p.add_argument('--data', help="Setup's data folder (default: the one this release is in)")
    p.add_argument('--port', type=int, default=0)
    p.add_argument('--idle-seconds', type=int, default=IDLE_SECONDS)
    args = p.parse_args(argv)
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    release = Path(__file__).resolve().parent.parent
    data = Path(args.data).resolve() if args.data else release.parent.parent
    try:
        existing = running_panel(data)
        if existing is not None:
            print(json.dumps({'ok': True, 'url': existing[0], 'port': existing[1], 'reused': True}), flush=True)
            return 0
        packages = [p for p in (release / 'package').glob('*') if p.is_dir()]
        if len(packages) != 1:
            raise SetupError('PACKAGE_MISSING', 'The verified Project Memory package was not found.',
                             'Reopen Project Memory Setup and run Diagnostics.')
        engine = Engine(packages[0])
        server = Panel(data, engine, Path(_APP_FOLDER) / 'panel', port=args.port, idle_seconds=args.idle_seconds,
                       log=str(data / 'logs' / 'panel.log'))
        write_state(data, server)
        server.log('started, version ' + engine.version + ', port ' + str(server.port))
        print(json.dumps({'ok': True, 'url': server.launch_url(), 'port': server.port}), flush=True)
        try:
            sys.stdout.close()
        except OSError:
            pass
        threading.Thread(target=server.watch_idle, daemon=True).start()
        leave_on_stop_request()
        try:
            server.serve_forever(poll_interval=0.5)
        finally:
            server.catch_up.close()     # 8.0.1: no catch-up chat is left running behind a panel that stopped
            server.earlier.close()
            server.server_close()
            try:
                info = json.loads((data / 'panel' / 'panel.json').read_text(encoding='utf-8'))
                if info.get('pid') == os.getpid():
                    (data / 'panel' / 'panel.json').unlink()
            except (OSError, ValueError):
                pass
        return 0
    except Exception as error:  # noqa: BLE001
        code = getattr(error, 'code', 'PANEL_FAILED')
        try:
            print(json.dumps({'ok': False, 'code': code, 'message': str(error)[:300],
                              'remedy': getattr(error, 'remedy', None) or 'Try again; if it happens again, run Diagnostics in Setup.'}),
                  flush=True)
        except (OSError, ValueError):
            pass
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
