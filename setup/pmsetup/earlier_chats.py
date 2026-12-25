# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.1: earlier chats of a project, brought into the project's own copy of its chats when the person asks for it.

A project that keeps a copy of its chats (the engine's memory_v80_chat_copy) keeps what is said from the day it was
switched on. What was said before is still in the chat apps' own logs on this computer. The control panel has a button
that brings it in; nothing here ever runs by itself.

What it reads: the logs Claude Code and Codex write for themselves, in the person's own folder. To find the chats of this
project it looks at the first lines of each log, which name the folder the chat was opened in; it reads on only in the
chats of this project (a chat opened in a project inside this one belongs to that one, as in everything else here).
What it takes from them: what the person wrote, and the last answer of each turn, with their dates. Never what an app put
around a message, never tool calls and their results, never a helper's own chat. The engine blanks secrets, cuts long
texts and leaves out what the copy has already, exactly as for a new message; the logs are only read, never changed.
Nothing leaves this computer and nothing of a text is logged or shown on the way: the page shows numbers.

Codex packs its older logs (.zst). They are read with this Python's own unpacker when it has one, or with the zstd
program when it is on this computer; otherwise they are counted and the page says so.
"""
import json
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

APPS = ('claude-code', 'codex')
FIRST_LINES = 60                    # how far into a log its folder and its chat are looked for
LINE_MAX = 64 * 1024 * 1024         # a longer line (a pasted picture) is passed over
RUNNING, STOPPING = 'running', 'stopping'
ENDED = ('done', 'stopped', 'failed')
CATCH_UP = '[Project Memory catch-up]'      # the chat the Catch up button starts: its one message is Setup's, not the person's
ZSTD_PLACES = ('/opt/homebrew/bin/zstd', '/usr/local/bin/zstd', '/usr/bin/zstd')


class Busy(Exception):
    """Earlier chats are being brought in already (for `project`)."""

    def __init__(self, project):
        super().__init__(project)
        self.project = project


# ---------------------------------------------------------------------------------------------- opening a log

def unpacker():
    """How a packed log can be read here: a function that opens one as a binary stream, or None."""
    try:
        from compression import zstd            # Python 3.14 and newer
        return lambda path: zstd.open(path, 'rb')
    except ImportError:
        pass
    program = next((p for p in (shutil.which('zstd'), *ZSTD_PLACES) if p and os.path.isfile(p) and os.access(p, os.X_OK)), None)
    if program is None:
        return None
    return lambda path: _Unpacked(program, path)


class _Unpacked:
    """The zstd program's output as a stream; the program ends with it."""

    def __init__(self, program, path):
        self.process = subprocess.Popen([program, '-dcq', '--', str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL)

    def __enter__(self):
        return self.process.stdout

    def __exit__(self, *failure):
        self.process.stdout.close()
        self.process.kill()
        self.process.wait()


def open_log(path, unpack):
    return unpack(path) if str(path).endswith('.zst') else open(path, 'rb')


def lines(stream):
    """The lines of a log, one at a time, without the ones that are too long to hold a message."""
    while True:
        line = stream.readline(LINE_MAX)
        if not line:
            return
        if len(line) == LINE_MAX and not line.endswith(b'\n'):
            while line and not line.endswith(b'\n'):
                line = stream.readline(LINE_MAX)
            continue
        yield line


def _read(line):
    try:
        value = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _ms(text):
    try:
        return int(datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp() * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


def _text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ''
    return '\n'.join(part['text'] for part in content if isinstance(part, dict) and isinstance(part.get('text'), str) and
                     part.get('type') in (None, 'text', 'input_text', 'output_text'))


# ---------------------------------------------------------------------------------------------- whose chat it is

def log_files(home, env=None):
    """Every log the two apps keep for their chats: [(app, path)]. The apps' own folders, or where their own settings moved them."""
    env = os.environ if env is None else env
    claude = Path(env.get('CLAUDE_CONFIG_DIR') or Path(home) / '.claude') / 'projects'
    codex = Path(env.get('CODEX_HOME') or Path(home) / '.codex')
    out = []
    if claude.is_dir():
        out += [('claude-code', path) for path in sorted(claude.glob('*/*.jsonl')) if path.is_file()]
    for folder in ('sessions', 'archived_sessions'):
        if (codex / folder).is_dir():
            out += [('codex', path) for path in sorted((codex / folder).rglob('rollout-*.jsonl*'))
                    if path.is_file() and path.name.endswith(('.jsonl', '.jsonl.zst'))]
    return out


def about(app, stream):
    """(the folder the chat was opened in, the chat's own ID) from a log's first lines; (None, None) for a helper's chat
    and for a log that does not say."""
    for number, line in enumerate(lines(stream)):
        if number >= FIRST_LINES:
            break
        entry = _read(line)
        if app == 'codex':
            meta = entry.get('payload') if entry.get('type') == 'session_meta' and isinstance(entry.get('payload'), dict) else None
            if meta is None:
                continue
            if meta.get('parent_thread_id') or not isinstance(meta.get('source', ''), str) or meta.get('thread_source') not in (None, 'user'):
                return None, None
            return meta.get('cwd'), meta.get('id') or meta.get('session_id')
        if isinstance(entry.get('cwd'), str) and isinstance(entry.get('sessionId'), str):
            return (None, None) if entry.get('isSidechain') else (entry['cwd'], entry['sessionId'])
    return None, None


def _place(folder):
    folder = str(folder)
    if folder.startswith('\\\\?\\'):
        folder = folder[4:]
    return os.path.normcase(os.path.realpath(folder))


def owner(folder, roots):
    """The set-up project a chat belongs to: the innermost one that holds the folder it was opened in, or None."""
    if not isinstance(folder, str) or not os.path.isabs(folder if not folder.startswith('\\\\?\\') else folder[4:]):
        return None
    place, best = _place(folder), None
    for root in roots:
        inside = _place(root)
        if (place == inside or place.startswith(inside.rstrip(os.sep) + os.sep)) and (best is None or len(inside) > len(best[0])):
            best = (inside, root)
    return best[1] if best else None


# ---------------------------------------------------------------------------------------------- what was said in it

def _claude_code(stream):
    answer = None
    for line in lines(stream):
        if b'"assistant"' not in line and b'"user"' not in line and b'"queued_command"' not in line:
            continue
        entry = _read(line)
        kind, message = entry.get('type'), entry.get('message') if isinstance(entry.get('message'), dict) else {}
        if entry.get('isSidechain'):
            continue
        at_ms = _ms(entry.get('timestamp'))
        if kind == 'assistant':
            text = _text(message.get('content')).strip()
            if text and not entry.get('isApiErrorMessage') and at_ms is not None:
                same = answer is not None and answer[2] == message.get('id') and answer[2]
                answer = (at_ms, answer[1] + '\n' + text if same else text, message.get('id'))
            continue
        if kind == 'attachment':              # sent while the AI was working
            note = entry.get('attachment') if isinstance(entry.get('attachment'), dict) else {}
            source = note.get('origin') if isinstance(note.get('origin'), dict) else {}
            if note.get('type') != 'queued_command' or note.get('commandMode') != 'prompt' or note.get('isMeta') or source.get('kind') not in (None, 'human'):
                continue
            text, at_ms = _text(note.get('prompt')), at_ms or _ms(note.get('timestamp'))
        elif kind == 'user':
            source = entry.get('origin') if isinstance(entry.get('origin'), dict) else {}
            if entry.get('isMeta') or entry.get('isCompactSummary') or entry.get('toolUseResult') or source.get('kind') not in (None, 'human'):
                continue
            text = _text(message.get('content'))
        else:
            continue
        if not text.strip() or at_ms is None:
            continue
        if answer is not None:
            yield answer[0], 'ai', answer[1]
            answer = None
        yield at_ms, 'person', text
    if answer is not None:
        yield answer[0], 'ai', answer[1]


def _codex(stream):
    said = None
    for line in lines(stream):
        if b'UserMessage' not in line and b'user_message' not in line and b'"task_complete"' not in line:
            continue
        entry = _read(line)
        payload = entry.get('payload') if isinstance(entry.get('payload'), dict) else {}
        at_ms = _ms(entry.get('timestamp'))
        if at_ms is None:
            continue
        item = payload.get('item') if payload.get('type') == 'item_completed' and isinstance(payload.get('item'), dict) else {}
        if payload.get('type') == 'user_message' or item.get('type') in ('UserMessage', 'user_message'):
            text = payload['message'] if isinstance(payload.get('message'), str) else _text(item.get('content'))
            if text.strip() and not (said and said[1] == text and at_ms - said[0] < 5000):      # some versions write it down twice
                yield at_ms, 'person', text
                said = (at_ms, text)
        elif payload.get('type') == 'task_complete' and isinstance(payload.get('last_agent_message'), str) and payload['last_agent_message'].strip():
            yield at_ms, 'ai', payload['last_agent_message']


def messages(app, stream):
    """What was said in one chat: [(when, 'person' or 'ai', text)], in order. [] for the chat Setup's own button started."""
    out = list(_codex(stream) if app == 'codex' else _claude_code(stream))
    first = next((text for _, who, text in out if who == 'person'), '')
    return [] if first.lstrip().startswith(CATCH_UP) else out


# ---------------------------------------------------------------------------------------------- the work

class Run:
    def __init__(self, project):
        self.project, self.state, self.halt = project, RUNNING, threading.Event()
        self.started, self.ended, self.thread, self.error = time.time(), None, None, None
        self.counts = {'logs': 0, 'looked_at': 0, 'chats': 0, 'read': 0, 'kept': 0, 'already': 0, 'left': 0, 'forgotten': 0,
                       'packed': 0, 'unreadable': 0}
        self.span = [None, None]


class Runs:
    """The one project whose earlier chats are brought in at a time, and how the last time ended for each project.
    `home` is the person's own folder; `unpack` opens a packed log (a stand-in in tests)."""

    def __init__(self, *, home=None, unpack=unpacker, env=None):
        self.home, self.unpack, self.env = home, unpack, env
        self.lock = threading.Lock()
        self.current, self.last = None, {}
        self.seen = {}                  # whose chat each log is, as long as the log stays as it is: the next project starts at once

    def running(self):
        with self.lock:
            return self.current.project if self.current is not None and self.current.state in (RUNNING, STOPPING) else None

    def start(self, project, root, roots, keep, known=frozenset()):
        """`roots`: every set-up project's folder. keep(chat_key, items) adds one chat's messages to the project's copy
        and says {'kept', 'already', 'left'}, or None once the work was told to stop (halted). `known`: chats that saved in
        this project's memory, so they are its own even when the folder they were opened in was moved or renamed since and
        belongs to no project now."""
        with self.lock:
            if self.current is not None and self.current.state in (RUNNING, STOPPING):
                raise Busy(self.current.project)
            run = Run(project)
            self.current = run
            self.last.pop(project, None)
            run.thread = threading.Thread(target=self._work, args=(run, str(root), [str(r) for r in roots], keep, known), daemon=True, name='pm-earlier-chats')
            run.thread.start()
        return self.view(project)

    def _work(self, run, root, roots, keep, known):
        state = 'failed'
        try:
            state = self._bring_in(run, root, roots, keep, known)
        except Exception as error:  # noqa: BLE001 - what was kept stays; the page says that it stopped
            run.error = type(error).__name__
        with self.lock:
            run.state, run.ended = state, time.time()
            self.last[run.project] = run

    def _bring_in(self, run, root, roots, keep, known):
        unpack, counts = self.unpack(), run.counts
        files = log_files(self.home or Path.home(), self.env)
        counts['logs'] = len(files)
        mine = []
        for app, path in files:
            if run.halt.is_set():
                return 'stopped'
            if path.name.endswith('.zst') and unpack is None:
                counts['packed'] += 1
            else:
                try:
                    now = path.stat()
                    mark = (str(path), now.st_size, now.st_mtime_ns)
                    if mark not in self.seen:
                        with open_log(path, unpack) as stream:
                            self.seen[mark] = about(app, stream)
                    folder, chat = self.seen[mark]
                    whose = owner(folder, roots) if chat else None
                    if chat and (whose == root or whose is None and app + ':' + chat in known):
                        mine.append((app, path, chat))
                except OSError:
                    counts['unreadable'] += 1
            counts['looked_at'] += 1
        counts['chats'] = len(mine)
        for app, path, chat in mine:
            if run.halt.is_set():
                return 'stopped'
            try:
                with open_log(path, unpack) as stream:
                    said = messages(app, stream)
            except OSError:
                counts['unreadable'] += 1
                said = []
            if said:
                out = keep(app + ':' + chat, said)
                if out is None:
                    return 'stopped'
                for name in ('kept', 'already', 'left', 'forgotten'):
                    counts[name] += out.get(name, 0)
                if out['kept']:
                    times = [at_ms for at_ms, _, _ in said]
                    run.span = [min(filter(None, (run.span[0], min(times)))), max(filter(None, (run.span[1], max(times))))]
            counts['read'] += 1
        return 'done'

    def view(self, project):
        """The numbers for the page, or None when nothing ran for this project since the panel started."""
        with self.lock:
            run = self.current if self.current is not None and self.current.project == project else self.last.get(project)
            if run is None:
                return None
            return {'state': run.state, 'started_ms': int(run.started * 1000), 'ended_ms': int(run.ended * 1000) if run.ended else None,
                    'from_ms': run.span[0], 'to_ms': run.span[1], **run.counts}

    def stop(self, project, wait=0.0):
        """Ends with the chat it is reading, which is not added any more; what was brought in before stays."""
        with self.lock:
            run = self.current if self.current is not None and self.current.project == project else None
            if run is None or run.state not in (RUNNING, STOPPING):
                return
            run.state = STOPPING
        run.halt.set()
        if wait:
            run.thread.join(wait)

    def halted(self, project):
        """True from the moment this project's work was told to stop."""
        with self.lock:
            return self.current is not None and self.current.project == project and self.current.halt.is_set()

    def close(self):
        project = self.running()
        if project is not None:
            self.stop(project, wait=5.0)
