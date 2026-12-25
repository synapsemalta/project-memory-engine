# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, asdict

from . import VERSION


class SetupError(Exception):
    def __init__(self, code: str, message: str, remedy: str = "", *, action: str = "retry"):
        super().__init__(message)
        self.code, self.remedy, self.action = code, remedy, action


class Cancelled(SetupError):
    # The person stopped the run (the Stop button, or closing a window while it ran). Said plainly: a bare "Setup
    # paused." next to an empty bar read like damage. Setup's window adds the step it stopped at (stopped_text).
    def __init__(self):
        super().__init__("CANCELLED", "You stopped Setup.",
                         "Nothing was changed after the step it was on, and what was done is kept. "
                         "Run Setup again when you are ready.")


def _names(items):
    items = [str(item) for item in items if item]
    return items[0] if len(items) == 1 else ', '.join(items[:-1]) + ' and ' + items[-1] if items else ''


# Progress stages after which apps or projects may already have changed (the order of an Install / update run:
# files, engine check, local search, then apps, then projects).
APP_STAGES = frozenset({'integrations'})
PROJECT_STAGES = frozenset({'projects', 'waiting', 'vectors'})
# Where a stop took effect once the apps were connected, as Setup's own record of the stop names it (the step in hand,
# or the one that had just finished): written by project_setup.record_stop, read by stop_details.
STOP_STEPS = ('apps', 'projects', 'notes', 'last_steps', 'end')
STOP_LISTS = ('updated', 'unchanged', 'attention', 'not_started', 'notes_later', 'notes_failed')
RETRY_HINT = 'Retry runs Setup again and keeps what is done.'


def _row_name(row):
    return str(row.get('name') or Path(str(row.get('project') or '')).name or 'A project')


def stop_groups(results):
    """What a run's project rows say when it is stopped, as lists of names in run order: 'updated' (set up or
    updated, and checked), 'unchanged' (checked, no change needed), 'attention' (could not be set up), 'not_started'
    (the stop came before them), and for the notes step 'notes_later' (notes left to prepare) and 'notes_failed'."""
    groups = {key: [] for key in STOP_LISTS}
    for row in results or []:
        if not isinstance(row, dict):
            continue
        name, state = _row_name(row), row.get('state')
        if state == 'installed':
            groups['updated' if row.get('changed', True) else 'unchanged'].append(name)
            vectors = row.get('search_vectors') if isinstance(row.get('search_vectors'), dict) else {}
            if vectors.get('state') in ('later', 'partly_ready', 'switch_pending'):
                groups['notes_later'].append(name)
            elif vectors.get('state') == 'needs_attention':
                groups['notes_failed'].append(name)
        elif state == 'needs_attention':
            groups['attention'].append(name)
        else:
            groups['not_started'].append(name)
    return groups


def _project_words(updated, unchanged, part_way, attention, not_started):
    words = []
    if updated:
        words.append(f'Set up or updated before you stopped: {_names(updated)} (anything already there was backed up '
                     'first).')
    if unchanged:
        words.append(f'Already up to date, checked: {_names(unchanged)}.')
    if part_way:
        words.append(f'Left part-way by that stop: {_names(part_way)}.')
    if attention:
        words.append(f'Could not be set up: {_names(attention)}.')
    if not_started:
        words.append(f'Not started: {_names(not_started)}.')
    return words


def stopped_text(step, stage=None, *, apps=(), updated=(), unchanged=(), not_started=(), part_way=(), attention=(),
                 notes_later=(), notes_failed=(), retry=False):
    """What a stopped Install / update run did, in plain words, true for where it stopped. `stage` is the progress
    stage the window or the setup log saw, or the step Setup's own record of the stop names (stop_details gives it).
    Before the apps step nothing outside Setup's own folder has changed. Stopped while connecting apps: `apps` are
    the ones set up before the stop. From the projects step on the apps are connected and every selected project is
    in one list: `updated` (set up or updated), `unchanged` (checked, no change needed), `attention` (could not be
    set up) or `not_started`; a stop never lands inside a project (`part_way` only reads a record an earlier Setup
    left). In the notes step `notes_later` are the projects with notes still to prepare. `retry` adds what the
    Retry button does, for the page that has it."""
    step = str(step or 'the first step').rstrip('.')
    projects = _project_words(list(updated), list(unchanged), list(part_way), list(attention), list(not_started))
    notes = []
    if notes_later:
        notes.append('The notes prepared for search by meaning so far are kept. The rest get ready a little at a time '
                     'while each project is used, or all at once with Finish now.')
    if notes_failed:
        notes.append(f'Notes could not be prepared in {_names(list(notes_failed))}; search by keywords works there.')
    if stage == 'end':
        words = ['You stopped Setup as its last step finished, so everything in this run was done. Your apps are '
                 'connected.'] + projects + notes
    elif stage == 'last_steps':
        words = ['You stopped Setup during its last small steps. Your apps are connected.'] + projects + notes
        words.append('Its last steps (your saving choices and search in your other AI apps) were not all done.')
    elif stage in PROJECT_STAGES or stage in ('projects', 'notes'):
        words = [f'You stopped Setup. Nothing was changed after: {step}.', 'Your apps are connected.'] + projects
        if stage in ('vectors', 'notes'):
            words += notes
        words.append('Your other projects are as they were.' if projects else 'Your projects are as they were.')
    elif (stage in APP_STAGES or stage == 'apps') and apps:
        words = [f'You stopped Setup. Nothing was changed after: {step}.',
                 f'Connected before you stopped: {_names(list(apps))}. Your other apps and your projects are as they were.']
    else:
        words = [f'You stopped Setup. Nothing was changed after: {step}.', 'Your apps and projects are as they were.']
    if retry:
        words.append(RETRY_HINT)
    return ' '.join(words)


def stop_details(state, stage, started=None):
    """What a stopped Install / update run had done, from Setup's state, as the keyword arguments of stopped_text:
    'stage' (where the stop took effect), 'apps' (keys of the apps set up before a stop in the apps step) and the
    lists of project names. A stop after the apps were connected leaves its own record (operation.stopped: the step
    and the lists, written when the stop took effect), which is used as it is. Without one (a stop inside the apps
    step, or a record an earlier Setup left) only the records of the stage it stopped at are read: those of later
    stages are still an earlier run's, and a project counts as done only when its check is from this run (`started`)."""
    state = state if isinstance(state, dict) else {}
    details = {'stage': stage, 'apps': [], 'part_way': [], **{key: [] for key in STOP_LISTS}}
    summary = state.get('changes_summary') if isinstance(state.get('changes_summary'), dict) else {}
    connected = [key for key in summary.get('integrations_updated') or [] if isinstance(key, str)]
    operation = state.get('operation') if isinstance(state.get('operation'), dict) else {}
    record = operation.get('stopped') if operation.get('state') == 'paused' else None
    if (isinstance(record, dict) and record.get('step') in STOP_STEPS
            and (stage in APP_STAGES or stage in PROJECT_STAGES or stage in STOP_STEPS)):
        details['stage'] = record['step']
        for key in STOP_LISTS:
            details[key] = [name for name in record.get(key) or [] if isinstance(name, str)]
        if record['step'] == 'apps':
            details['apps'] = connected
        return details
    if stage in APP_STAGES:
        details['apps'] = connected
    elif stage in PROJECT_STAGES:
        since = (started if isinstance(started, (int, float)) else 0) - 1
        for row in state.get('project_results') or []:
            if not isinstance(row, dict):
                continue
            hosts = row.get('hosts') if isinstance(row.get('hosts'), dict) else {}
            checked = row.get('checked_at')
            if row.get('state') == 'installed' and isinstance(checked, (int, float)) and checked >= since:
                details['updated' if row.get('changed', True) else 'unchanged'].append(_row_name(row))
            elif row.get('state') == 'paused' and any(isinstance(h, dict) and h.get('state') != 'already_current'
                                                      for h in hosts.values()):
                details['part_way'].append(_row_name(row))
            elif row.get('state') == 'needs_attention':
                details['attention'].append(_row_name(row))
    return details


def path_key(path, *, flavour=None):
    """One spelling of a folder for comparing: separators and letter case as this system treats them, no trailing
    separator. A folder dialog on Windows gives forward slashes where Setup's rows have backslashes; both give the
    same key. `flavour` is the path module to use (this system's by default)."""
    flavour = flavour or os.path
    return flavour.normcase(flavour.normpath(str(path)))


def stopped_step(log_text):
    """The step a stopped run was on, from the setup log Setup kept for it ("Result: Paused", then its steps, the last
    one being where it stopped), or None for any other log."""
    lines = str(log_text or '').splitlines()
    if not any(line.startswith('Result: Paused') for line in lines) or 'Steps' not in lines:
        return None
    steps = []
    for line in lines[lines.index('Steps') + 1:]:
        if not line.startswith('  '):
            break
        steps.append(re.split(r'\s{2,}', line.strip())[0])
    return steps[-1] if steps and steps[-1] else None


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def plain(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for parent in (path, *path.parents):
        if parent.is_symlink() or (hasattr(parent, "is_junction") and parent.is_junction()):
            raise SetupError("LINKED_LOCATION", f"This location uses a link: {parent}", "Choose the actual local folder, not a symbolic link or Windows junction.")
    return path


def atomic_write(path: Path, data: bytes) -> None:
    path = plain(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix=".pm-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


# A just-written or just-run file can stay busy for a moment on Windows while
# antivirus scans it or the ARM x64 translator caches it. A move then fails with
# "access denied" (5) or a sharing violation (32): the first live Windows install
# (6.6.5) stopped on exactly that, and the same move worked by
# hand minutes later (6.6.5 Windows build 2). Only those two errors are waited out, only on
# Windows, within a time limit, and never when the target folder already exists.
BUSY_WINERRORS = frozenset({5, 32})


def replace_with_retry(source, target, *, seconds=120.0, windows=None, on_wait=None,
                       sleep=None, clock=None) -> None:
    windows = os.name == "nt" if windows is None else windows
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    deadline = clock() + seconds
    delay = 0.25
    waited = False
    while True:
        try:
            os.replace(source, target)
            return
        except OSError as error:
            busy = windows and getattr(error, "winerror", None) in BUSY_WINERRORS
            existing_folder = os.path.isdir(source) and os.path.lexists(target)
            if not busy or existing_folder or clock() + delay > deadline:
                raise
        if not waited and on_wait:
            on_wait()
        waited = True
        sleep(delay)
        delay = min(delay * 2, 2.0)


def write_json(path: Path, value) -> None:
    data = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()
    atomic_write(path, data)
    if Path(path).name == "installation.json":
        seal_state(Path(path), data)


def seal_state(path: Path, data: bytes) -> None:
    """7.6.0: what Setup itself last wrote to its state file, so the watcher can tell when something
    else changed it (a Codex chat once edited it with a script). A fingerprint and a time only."""
    import hashlib
    try:
        seal = Path(path).parent / "watch" / "state-seal.json"
        atomic_write(seal, json.dumps({"format": 1, "sha256": hashlib.sha256(data).hexdigest(),
                                       "at_ms": int(time.time() * 1000)}).encode())
    except OSError:
        pass


def read_json(path: Path, default=None):
    if not path.exists():
        return {} if default is None else default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SetupError("CONFIG_UNREADABLE", f"Cannot read {path.name}: {error}", "Restore valid JSON or use the diagnostic report. Your existing file has not been replaced.") from error


# The size the person last left Setup's window at, in Setup's data folder (never in a project). Its own file:
# setup-window.json is the open window's lock record, rewritten each time a window opens (setup_copy.INFO_NAME).
WINDOW_SIZE_FILE = 'setup-window-size.json'


def read_window_size(data):
    """{'width', 'height', 'maximized'} as last kept, or None. Never raises: no size means the default."""
    try:
        value = json.loads((Path(data) / WINDOW_SIZE_FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    width, height = value.get('width'), value.get('height')
    if type(width) is not int or type(height) is not int or not (200 <= width <= 20000 and 200 <= height <= 20000):
        return None
    return {'width': width, 'height': height, 'maximized': value.get('maximized') is True}


def keep_window_size(data, width, height, maximized=False):
    """Keep the window's size for next time. Never raises: a size that cannot be kept means the default next time."""
    try:
        atomic_write(Path(data) / WINDOW_SIZE_FILE, json.dumps(
            {'format': 1, 'width': int(width), 'height': int(height), 'maximized': bool(maximized)}).encode())
        return True
    except (OSError, SetupError, ValueError, TypeError):
        return False


def window_size(free, wanted, minimum, remembered=None, *, margin=40):
    """Where a window opens on a screen with `free` (width, height) available: ((width, height), (min width,
    min height)). It opens at `wanted`, or at the size the person kept (`remembered`), never larger than the
    screen less `margin`, and its minimum never exceeds the screen either, so a small screen still shows it all."""
    room = (max(320, int(free[0]) - margin), max(240, int(free[1]) - margin))
    low = (min(int(minimum[0]), room[0]), min(int(minimum[1]), room[1]))
    pick = (remembered['width'], remembered['height']) if remembered else wanted
    size = tuple(max(low[i], min(int(pick[i]), room[i])) for i in range(2))
    return size, low


@dataclass
class Locations:
    system: str
    home: Path
    data: Path
    bundle: Path

    @classmethod
    def current(cls, *, data: Path | None = None):
        system, home = platform.system(), Path.home()
        if system not in {"Darwin", "Windows", "Linux"}:
            raise SetupError("UNSUPPORTED_OS", "This installer supports macOS, Windows and Linux.")
        if system == "Darwin":
            normal = home / "Library/Application Support/Project Memory"
        elif system == "Windows":
            normal = Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local")) / "Project Memory"
        else:
            # Linux: the account's own ~/.local/share, never where XDG_DATA_HOME points. The memory engine finds
            # Setup's settings in this exact folder (memory_v651_standing_grant.setup_state_file), whatever
            # environment an AI app gives it, so Setup and every engine process agree on one place.
            normal = home / ".local/share/Project Memory"
        bundle = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
        if system == "Darwin" and getattr(sys, "frozen", False):
            # PyInstaller's Frameworks data entries link to Resources. Read
            # bundled assets from their real location; keep plain() strict for
            # user-selected projects, installed code and every writable path.
            bundle = Path(sys.executable).resolve().parent.parent / "Resources"
        return cls(system, home, data or normal, bundle)

    @property
    def platform_key(self):
        return "mac" if self.system == "Darwin" else "windows" if self.system == "Windows" else "linux"

    @property
    def release(self):
        return self.data / "releases" / VERSION

    @property
    def state_file(self):
        return self.data / "installation.json"

    @property
    def interpreter(self):
        return self.release / "python" / ("python.exe" if self.system == "Windows" else "bin/python3")


@dataclass
class Host:
    key: str
    name: str
    detected: bool
    location: str = ""
    detail: str = ""
    version: str = ""
    app_id: str = ""

    def json(self):
        return asdict(self)


def run(args, *, timeout=30, env=None, cwd=None, input=None):
    try:
        return subprocess.run([str(x) for x in args], capture_output=True, text=True,
                              timeout=timeout, env=env, cwd=cwd, input=input,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
    except subprocess.TimeoutExpired as error:
        raise SetupError("PROCESS_TIMEOUT", f"{Path(str(args[0])).name} did not respond in time.", "Close any waiting permission dialog, then check again.") from error
    except OSError as error:
        raise SetupError("PROCESS_START_FAILED", f"Could not start {Path(str(args[0])).name}: {error}", "Check the application location and permissions.") from error


def detect_hosts(loc: Locations, *, which=shutil.which, probe_versions=True) -> list[Host]:
    result = []
    codex = [loc.home / "Applications/Codex.app", Path("/Applications/Codex.app")]
    claude = [loc.home / "Applications/Claude.app", Path("/Applications/Claude.app")]
    if loc.system == "Linux":
        codex, claude = [], []   # no desktop apps on Linux: the command lines only
    if loc.system == "Darwin":
        # The Codex bundle can be distributed as ChatGPT.app. Its bundle identity
        # is more reliable than a marketing name or a stale settings directory.
        for base in (loc.home / "Applications", Path("/Applications")):
            for candidate in base.glob("*.app"):
                try:
                    info = plistlib.loads((candidate / "Contents/Info.plist").read_bytes())
                    if info.get("CFBundleIdentifier") == "com.openai.codex":
                        codex.insert(0, candidate)
                    if info.get("CFBundleIdentifier") == "com.anthropic.claudefordesktop":
                        claude.insert(0, candidate)
                except (OSError, ValueError, plistlib.InvalidFileException):
                    continue
    if loc.system == "Windows":
        local = loc.home / "AppData/Local"
        codex = [local / "Programs/Codex/Codex.exe", local / "Microsoft/WindowsApps/Codex.exe"]
        claude = [local / "Programs/Claude/Claude.exe", local / "AnthropicClaude/Claude.exe"]
    apps = [("codex", "Codex", codex, "codex"), ("claude-code", "Claude Code", [], "claude"),
            ("cowork", "Claude Cowork", claude, None)]
    if loc.system == "Linux":
        # Linux: the Codex and Claude Code command lines. The Claude desktop app (and with it Cowork) has no
        # Linux version, so Cowork is not offered there at all.
        apps = apps[:2]
    for key, name, candidates, cli in apps:
        executable = which(cli) if cli else None
        if cli == "claude" and not executable:
            extra = loc.home / ".local/bin" / ("claude.exe" if loc.system == "Windows" else "claude")
            executable = str(extra) if extra.is_file() else None
        if cli and not executable and loc.system == "Linux":
            executable = linux_command(loc.home, cli)
        found = next((p for p in candidates if p.exists()), None)
        path = str(found) if found else (executable or "")
        version = ""
        if found and found.suffix == '.app':
            try:
                version = str(plistlib.loads((found/'Contents/Info.plist').read_bytes()).get('CFBundleShortVersionString',''))
            except (OSError, ValueError, plistlib.InvalidFileException): pass
        if executable and probe_versions and not found:
            try:
                p = run([executable, "--version"], timeout=8)
                version = (p.stdout or p.stderr).strip().splitlines()[0][:150] if p.returncode == 0 else ""
            except (SetupError, IndexError):
                pass
        detail = "Detected on this computer" if path else "Not found. You can locate the application."
        if key == "cowork" and path:
            detail = "Claude Desktop found. Cowork access and plugin approval are checked in Claude."
        result.append(Host(key, name, bool(path), path, detail, version))
    # Microsoft Store installations need their registered application identity.
    if loc.system == "Windows" and sys.platform == "win32" and probe_versions:
        try:
            apps = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                        "Get-StartApps | Where-Object {$_.Name -in @('Codex','Claude') -or $_.AppID -match 'Codex'} | ConvertTo-Json -Compress"], timeout=15)
            data = json.loads(apps.stdout) if apps.returncode == 0 and apps.stdout.strip() else []
            for app in ([data] if isinstance(data, dict) else data):
                for host in result:
                    if app.get("Name") == ("Codex" if host.key == "codex" else "Claude" if host.key == "cowork" else "") or (host.key == "codex" and "codex" in app.get("AppID", "").lower()):
                        host.detected, host.app_id = True, app["AppID"]
                        host.detail = "Installed Windows application" if host.key == "codex" else "Claude found; Cowork access needs checking in Claude."
        except (SetupError, ValueError, TypeError):
            pass
    return result


def linux_command(home, name):
    """Linux: a command line installed for this account but not on the PATH Setup was started with (a desktop
    icon or a file manager often starts programs without the folders a terminal adds). The usual per-account
    places only, newest Node first; None when it is in none of them."""
    home = Path(home)
    places = [home / ".local/bin", home / ".npm-global/bin", home / ".volta/bin", home / "bin",
              home / ".claude/local", Path("/usr/local/bin"), Path("/usr/bin")]
    try:
        nodes = sorted((home / ".nvm/versions/node").glob("*/bin"),
                       key=lambda p: [int(n) if n.isdigit() else 0 for n in p.parent.name.lstrip("v").split(".")],
                       reverse=True)
    except OSError:
        nodes = []
    for folder in places[:2] + nodes + places[2:]:
        candidate = folder / name
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return None


@contextlib.contextmanager
def setup_lock(data: Path):
    data = plain(data)
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (data / "setup.lock").open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                if stream.tell() == 0:
                    stream.write(b"0"); stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise SetupError("SETUP_BUSY", "Another Project Memory setup is running.", "Finish or close that setup window, then try again.") from error
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def safe_report(value, home: Path):
    """Diagnostics deliberately omit memory contents; scrub common secret forms."""
    def scrub(item):
        if isinstance(item,dict):
            return {key:('[REDACTED]' if re.search(r'(?i)(password|secret|token|api.?key|authorization)',key) else scrub(val)) for key,val in item.items()}
        if isinstance(item,list):return [scrub(val) for val in item]
        return item
    text = json.dumps(scrub(value), ensure_ascii=False, indent=2)
    for form in {str(home), str(home).replace("\\", "\\\\"), str(home).replace("\\", "/")}:
        text = text.replace(form, "<HOME>")
    text = re.sub(r"(?i)(bearer\s+)[^\s\"\\]+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)((?:api[_-]?key|password|token|secret)\s*[=:]\s*)[^\s\"\\]+", r"\1[REDACTED]", text)
    text = re.sub(r"\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_-]+", "[REDACTED]", text)
    return text
