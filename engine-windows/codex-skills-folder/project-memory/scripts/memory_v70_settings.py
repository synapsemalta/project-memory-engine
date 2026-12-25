# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: the settings the person owns, kept outside the project folder.

Project Memory Setup keeps them in settings.json, next to its private state file
(installation.json, in the person's home folder). Only the control panel writes them, and
Setup's update copies a project's earlier values across once. An AI working in the project
folder therefore can't change them by editing project_memory/config.yaml: once a project has an
entry here, config.yaml is not read for the keys in OWNED (values it still names there are
reported as outside edits). Without a file or an entry, config.yaml works as before. A file that
can't be read safely gives the defaults for every owned key, never config.yaml's values.

Every value is checked against the same ranges the engine uses when it reads it. Reads never
raise; writes raise SettingsError with a plain message.
"""
from __future__ import annotations

import contextlib
import copy
import json
import os
from pathlib import Path

FORMAT = 1
FILE_NAME = 'settings.json'
LOCK_NAME = 'settings.lock'
MAX_BYTES = 1024 * 1024
MAX_PROJECTS = 1000

# name -> (default, kind, low, high). kind: int, bool or choice (low = the choices).
# The continuity ranges are the engine's own (memory_v65_config.SPECS, the consolidation limits,
# memory_v65_features); test_v700_settings checks they stay equal.
OWNED = {
    'continuity.enabled': (True, 'bool', None, None),
    'continuity.checkpoint_interval_divisor': (5, 'int', 3, 10),
    'continuity.checkpoint_target_bytes': (6144, 'int', 1024, 65536),
    'continuity.checkpoint_request_max_attempts': (3, 'int', 1, 3),
    'continuity.priority_checkpoint_enabled': (True, 'bool', None, None),
    'continuity.priority_checkpoint_max_per_hour': (6, 'int', 0, 60),
    'continuity.v65_consolidation_enabled': (True, 'bool', None, None),
    'continuity.consolidation_min_checkpoints': (3, 'int', 1, 32),
    'continuity.consolidation_park_after_days': (7, 'int', 0, 365),
    'continuity.recovery_allowance_max_bytes': (49152, 'int', 0, 49152),
    'continuity.catch_up_max_bytes': (262144, 'int', 65536, 262144),
    'continuity.recall_on_message_enabled': (True, 'bool', None, None),
    'continuity.chat_copy_enabled': (False, 'bool', None, None),
    'continuity.chat_copy_asked': (False, 'bool', None, None),
    'embeddings.mode': ('auto', 'choice', ('auto', 'off', 'required'), None),
}
# 8.0.0: settings that only ever come from the person's own entry in Setup's settings file. A project's config.yaml
# cannot set them, also for a project that has no entry yet: keeping a copy of what is said in a project's chats is
# the person's choice, and a chat working in the project folder can edit config.yaml.
PERSON_ONLY = frozenset({'continuity.chat_copy_enabled', 'continuity.chat_copy_asked'})
BLOCKS = {}
for _name in OWNED:
    _block, _key = _name.split('.', 1)
    BLOCKS.setdefault(_block, []).append(_key)
BLOCKS = {k: tuple(v) for k, v in BLOCKS.items()}

FAILED = object()          # the file is there but can't be used: defaults for every owned key
_CACHE = {}                # path -> (file identity, parsed state)


class SettingsError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


_GRANTS = []                # the standing grant's private-file readers, loaded once per process


def _grants():
    if not _GRANTS:
        import importlib.util
        path = Path(__file__).with_name('memory_v651_standing_grant.py')
        spec = importlib.util.spec_from_file_location('pm700_settings_grants', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _GRANTS.append(module)
    return _GRANTS[0]


def settings_file():
    """Setup's settings.json for this account, or None where Setup does not run (Linux)."""
    state = _grants().setup_state_file()
    return None if state is None else Path(state).with_name(FILE_NAME)


def project_key(project_root):
    """How a project is named in settings.json: its real absolute folder path."""
    return os.path.realpath(os.fspath(project_root))


def _same(left, right):
    return os.path.normcase(left) == os.path.normcase(right)


# ---------------------------------------------------------------- values
def check(name, value):
    """The value in its canonical form, or SettingsError."""
    if name not in OWNED:
        raise SettingsError('UNKNOWN_SETTING', 'Unknown setting: ' + str(name)[:80] + '.')
    default, kind, low, high = OWNED[name]
    if kind == 'bool':
        if type(value) is bool:
            return value
        raise SettingsError('INVALID_SETTING', name + ' must be on or off.')
    if kind == 'int':
        if type(value) is int and low <= value <= high:
            return value
        raise SettingsError('INVALID_SETTING', '{} must be a whole number from {:,} to {:,}.'.format(name, low, high))
    if type(value) is str and value in low:
        return value
    raise SettingsError('INVALID_SETTING', name + ' must be one of: ' + ', '.join(low) + '.')


def text(value):
    """A value as config.yaml would carry it, for the engine's own parsers."""
    if type(value) is bool:
        return 'true' if value else 'false'
    return str(value)


def defaults():
    return {name: spec[0] for name, spec in OWNED.items()}


# ---------------------------------------------------------------- reading
def _load(path):
    """The parsed state, None when there is no file, FAILED when it can't be used safely."""
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return FAILED
    identity = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    cached = _CACHE.get(os.fspath(path))
    if cached is not None and cached[0] == identity:
        return cached[1]
    grants = _grants()
    try:
        raw = grants._read_private(path)
        state = grants._strict_json(raw)
        state = _validate_state(state)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError, RecursionError, TypeError, KeyError):
        state = FAILED
    _CACHE.clear()
    _CACHE[os.fspath(path)] = (identity, state)
    return state


def _validate_state(state):
    if type(state) is not dict or state.get('format') != FORMAT or type(state.get('projects')) is not dict:
        raise ValueError('Not a settings file.')
    if len(state['projects']) > MAX_PROJECTS:
        raise ValueError('Too many projects.')
    out = {'format': FORMAT, 'projects': {}}
    for key, entry in state['projects'].items():
        if type(key) is not str or not os.path.isabs(key) or type(entry) is not dict:
            raise ValueError('Invalid project entry.')
        values = entry.get('values')
        revision = entry.get('revision')
        if type(values) is not dict or type(revision) is not int or revision < 0:
            raise ValueError('Invalid project entry.')
        clean, invalid = {}, []
        for name, value in values.items():
            try:
                clean[name] = check(name, value)
            except SettingsError:
                # A value our own writer never writes: that key falls back to its default.
                invalid.append(str(name)[:80])
        out['projects'][key] = {'values': clean, 'revision': revision,
                                'updated_ms': entry.get('updated_ms') if type(entry.get('updated_ms')) is int else None,
                                'updated_by': entry.get('updated_by') if type(entry.get('updated_by')) is str else None,
                                'invalid': invalid}
    return out


def entry_for(project_root, path=None):
    """None (no lock), FAILED (defaults) or the project's entry {'values', 'revision', ...}."""
    path = settings_file() if path is None else Path(path)
    if path is None:
        return None
    state = _load(path)
    if state is None or state is FAILED:
        return state
    named = project_key(project_root)
    matches = [entry for key, entry in state['projects'].items() if _same(key, named)]
    if len(matches) > 1:
        return FAILED
    return matches[0] if matches else None


def overlay(db_dir, block, raw, path=None):
    """config.yaml's `block` as read by memory_db.read_config_block, with the person's values for
    the owned keys. Never raises: on any surprise the owned keys take their defaults."""
    keys = BLOCKS.get(block)
    if not keys:
        return raw
    try:
        entry = entry_for(os.path.dirname(os.path.abspath(os.fspath(db_dir))), path)
    except Exception:
        entry = FAILED
    if entry is None:
        return {k: v for k, v in raw.items() if block + '.' + k not in PERSON_ONLY}
    out = {k: v for k, v in raw.items() if k not in keys}
    if entry is FAILED:
        return out
    for key in keys:
        name = block + '.' + key
        if name in entry['values']:
            out[key] = text(entry['values'][name])
    return out


def _config_values(db_dir, read_block):
    """The owned keys config.yaml names, as text (for the outside-edits report and the update)."""
    found = {}
    for block, keys in BLOCKS.items():
        raw = read_block(db_dir, block)
        for key in keys:
            if key in raw:
                found[block + '.' + key] = raw[key]
    return found


def _parse_text(name, raw):
    """A config.yaml text value as the engine's readers take it, or None when they would not."""
    default, kind, low, high = OWNED[name]
    raw = str(raw).strip()
    if kind == 'bool':
        lowered = raw.lower()
        if lowered in ('true', 'yes', 'on', '1'):
            return True
        if lowered in ('false', 'no', 'off', '0'):
            return False
        return None
    if kind == 'int':
        if raw.isascii() and raw.isdecimal() and len(raw) <= 12:
            value = int(raw)
            return value if low <= value <= high else None
        return None
    lowered = raw.lower()
    return lowered if lowered in low else None


def view(project_root, read_block, path=None):
    """What the control panel shows for one project: every owned setting, its value, where the
    value comes from, its default and range, and config.yaml values that no longer apply."""
    db_dir = os.path.join(os.fspath(project_root), 'project_memory')
    path = settings_file() if path is None else Path(path)
    entry = entry_for(project_root, path) if path is not None else None
    in_config = _config_values(db_dir, read_block)
    state = 'none' if path is None else 'unreadable' if entry is FAILED else 'locked' if entry else 'not_adopted'
    out = {'state': state, 'revision': entry['revision'] if isinstance(entry, dict) else 0,
           'updated_ms': entry.get('updated_ms') if isinstance(entry, dict) else None,
           'updated_by': entry.get('updated_by') if isinstance(entry, dict) else None,
           'settings': {}, 'outside_edits': []}
    for name, (default, kind, low, high) in OWNED.items():
        item = {'default': default, 'kind': kind}
        if kind == 'int':
            item.update(min=low, max=high)
        elif kind == 'choice':
            item['choices'] = list(low)
        if isinstance(entry, dict) and name in entry['values']:
            item.update(value=entry['values'][name], source='person')
        elif entry is FAILED or isinstance(entry, dict):
            item.update(value=default, source='default')
        elif name in in_config and name not in PERSON_ONLY and _parse_text(name, in_config[name]) is not None:
            item.update(value=_parse_text(name, in_config[name]), source='config')
        else:
            item.update(value=default, source='default')
        out['settings'][name] = item
        if (entry is FAILED or isinstance(entry, dict)) and name in in_config:
            parsed = _parse_text(name, in_config[name])
            if parsed != item['value']:
                out['outside_edits'].append({'name': name, 'config_value': str(in_config[name])[:64]})
    if isinstance(entry, dict) and entry.get('invalid'):
        out['invalid'] = entry['invalid'][:20]
    return out


# ---------------------------------------------------------------- writing
@contextlib.contextmanager
def _locked(folder):
    """settings.lock beside the file; a short wait, then SettingsError SETTINGS_BUSY."""
    import time
    path = os.path.join(os.fspath(folder), LOCK_NAME)
    stream = open(path, 'a+b')
    try:
        deadline = time.monotonic() + 5.0
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise SettingsError('SETTINGS_BUSY', 'Settings are being saved by another window. Try again.')
                time.sleep(0.05)
        yield
    finally:
        try:
            if os.name == 'nt':
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        stream.close()


# Windows (7.0.0 Windows build): a file just written, or one a chat is reading, can stay open for a
# moment (antivirus scans every new file), and replacing it then fails with "access denied" (5) or a
# sharing violation (32, 33). That is waited out on the engine's own schedule
# (memory_db._replace_with_retry); anything else, or a file still busy after it, raises as before.
_BUSY_DELAYS = (0.025, 0.050, 0.100, 0.200, 0.400, 0.400, 0.400)


def _replace(source, target, *, windows=None, sleep=None):
    import time
    windows = os.name == 'nt' if windows is None else windows
    sleep = time.sleep if sleep is None else sleep
    for attempt in range(len(_BUSY_DELAYS) + 1):
        try:
            os.replace(source, target)
            return
        except OSError as error:
            busy = isinstance(error, PermissionError) or getattr(error, 'winerror', None) in (5, 32, 33)
            if not windows or not busy or attempt == len(_BUSY_DELAYS):
                raise
        sleep(_BUSY_DELAYS[attempt])


def _atomic_write(path, data):
    import tempfile
    folder = os.path.dirname(os.fspath(path))
    handle, temp = tempfile.mkstemp(prefix='.pm-settings-', dir=folder)
    try:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != 'nt':
            os.chmod(temp, 0o600)
        _replace(temp, path)
        if os.name != 'nt':
            descriptor = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _state_for_write(path):
    state = _load(path)
    if state is None:
        return {'format': FORMAT, 'projects': {}}
    if state is FAILED:
        raise SettingsError('SETTINGS_UNREADABLE', 'The settings file could not be read safely, so nothing was changed. '
                            'In the control panel, Controls offers to start it again (the unreadable file is kept).')
    return copy.deepcopy(state)


def _seen_values(seen):
    """The values the control panel showed for a project that had no entry yet, checked, defaults left out."""
    if type(seen) is not dict or len(seen) > len(OWNED):
        raise SettingsError('SETTINGS_CHANGED', 'Reload the page to see these settings, then save again.')
    out = {}
    for name, value in seen.items():
        value = check(name, value)
        if value != OWNED[name][0]:
            out[name] = value
    return out


def save(project_root, changes, expected_revision, *, by='control_panel', now_ms=None, path=None, read_block=None, seen=None):
    """Apply `changes` ({name: value or None for the default}) for one project and return its new
    entry. expected_revision is the revision the caller showed (compare-and-set; None = any).
    A project's first entry starts from `seen`, the values the control panel showed the person (it
    always sends them), never from config.yaml as it is at saving time, which a chat could have
    edited meanwhile; without `seen` (Setup's update) it starts from the owned values config.yaml
    sets (read_block reads them). Either way the first change never quietly resets the others."""
    import time
    path = settings_file() if path is None else Path(path)
    if path is None:
        raise SettingsError('SETTINGS_NOT_SUPPORTED', 'Settings are kept by Project Memory Setup, which does not run here.')
    if by not in ('control_panel', 'setup_update'):
        raise SettingsError('INVALID_SETTING', 'Unknown writer.')
    if type(changes) is not dict or len(changes) > len(OWNED) or (not changes and by != 'setup_update'):
        raise SettingsError('INVALID_SETTING', 'Send the settings to change.')
    clean = {name: (None if value is None else check(name, value)) for name, value in changes.items()}
    if not os.path.isdir(os.fspath(project_root)):
        raise SettingsError('PROJECT_NOT_FOUND', 'That project folder is not on this computer any more.')
    folder = os.path.dirname(os.fspath(path))
    os.makedirs(folder, mode=0o700, exist_ok=True)
    with _locked(folder):
        _CACHE.clear()
        state = _state_for_write(path)
        named = project_key(project_root)
        keys = [key for key in state['projects'] if _same(key, named)]
        key = keys[0] if keys else named
        entry = state['projects'].get(key)
        if entry is None:
            if seen is not None:
                start = _seen_values(seen)          # the control panel: what the person saw
            else:
                start = carried(project_root, read_block) if read_block is not None else {}
            entry = {'values': start, 'revision': 0}
        if expected_revision is not None and entry['revision'] != expected_revision:
            raise SettingsError('SETTINGS_CHANGED', 'These settings were changed in another window. Reload to see them.')
        values = dict(entry['values'])
        for name, value in clean.items():
            if value is None or value == OWNED[name][0]:
                values.pop(name, None)
            else:
                values[name] = value
        new = {'values': values, 'revision': entry['revision'] + 1,
               'updated_ms': int(time.time() * 1000) if now_ms is None else int(now_ms), 'updated_by': by}
        state['projects'][key] = new
        if len(state['projects']) > MAX_PROJECTS:
            raise SettingsError('INVALID_SETTING', 'Too many projects in the settings file.')
        out = {'format': FORMAT, 'projects': {k: {f: v[f] for f in ('values', 'revision', 'updated_ms', 'updated_by')}
                                              for k, v in state['projects'].items()}}
        _atomic_write(path, (json.dumps(out, indent=2, sort_keys=True) + '\n').encode('utf-8'))
        _CACHE.clear()
    return copy.deepcopy(new)


def set_aside_unreadable(*, now_ms=None, path=None, projects=()):
    """The person's way out of a settings file that can't be read (the control panel's Start it again): the file
    is renamed beside itself (settings.unreadable-<ms>.json, kept, never deleted) and a new one gives each of
    `projects` (the folders Setup set up) an entry with the default values, so they keep the defaults they had
    while the file couldn't be read and never go back to config.yaml, which a chat in the folder can edit.
    Returns the kept file's name. SETTINGS_READABLE when the file is fine."""
    import time
    path = settings_file() if path is None else Path(path)
    if path is None:
        raise SettingsError('SETTINGS_NOT_SUPPORTED', 'Settings are kept by Project Memory Setup, which does not run here.')
    folder = os.path.dirname(os.fspath(path))
    stamp = int(time.time() * 1000) if now_ms is None else int(now_ms)
    with _locked(folder):
        _CACHE.clear()
        if _load(path) is not FAILED:
            raise SettingsError('SETTINGS_READABLE', 'The settings file can be read, so nothing was changed.')
        aside = os.path.join(folder, 'settings.unreadable-' + str(stamp) + '.json')
        _replace(path, aside)
        fresh = {}
        for root in list(projects)[:MAX_PROJECTS]:
            key = project_key(root)
            if not any(_same(key, k) for k in fresh):
                fresh[key] = {'values': {}, 'revision': 1, 'updated_ms': stamp, 'updated_by': 'control_panel'}
        _atomic_write(path, (json.dumps({'format': FORMAT, 'projects': fresh}, indent=2, sort_keys=True) + '\n').encode('utf-8'))
        _CACHE.clear()
    return os.path.basename(aside)


def adopt(project_root, read_block, *, now_ms=None, path=None):
    """Setup's update to 7.0: give a project its entry once, carrying the owned values its
    config.yaml set (valid ones only). Returns the entry; an existing entry is left as it is."""
    path = settings_file() if path is None else Path(path)
    if path is None:
        return None
    current = entry_for(project_root, path)
    if isinstance(current, dict):
        return copy.deepcopy(current)
    try:
        return save(project_root, {}, None, by='setup_update', now_ms=now_ms, path=path, read_block=read_block)
    except SettingsError:
        return None


def carried(project_root, read_block):
    """The owned values a project's config.yaml sets (valid ones, not the defaults), to start its entry."""
    db_dir = os.path.join(os.fspath(project_root), 'project_memory')
    out = {}
    for name, raw in _config_values(db_dir, read_block).items():
        parsed = _parse_text(name, raw)
        if parsed is not None and parsed != OWNED[name][0] and name not in PERSON_ONLY:
            out[name] = parsed
    return out
