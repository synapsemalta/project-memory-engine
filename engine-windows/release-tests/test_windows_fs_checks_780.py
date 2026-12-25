# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0 Windows build: the Windows storage module checks folders once per engine operation, not once per call.

What changed in memory_v62_fs.py (Windows only; the Mac engine has no such module):
- An engine operation (operation(), which the engine opens around every API call) keeps the folders on the way to its
  root, the drive down to the project's memory folder, open and checked from the first call that walks them until it
  ends, on its own thread only. Held open without delete sharing, they cannot be renamed, replaced or deleted, and
  their check showed only trusted accounts can change their owner or permissions, so checking them again inside the
  operation proves nothing new. Folders below the root are checked per call (the engine makes and removes working
  folders there), and the object acted on is always checked.
- A folder that only administrators can change (owned by SYSTEM, administrators or TrustedInstaller, nobody else may
  write, delete, rename or re-permission it), at the start of a path (the drive root, C:\\Users), is checked once per
  process; each drive's volume (fixed, local, NTFS) too, and every object checked later must be on that volume.
- Each SID is turned into text by Windows once per process; its exact bytes find the same text afterwards.

These checks run the shipped 7.7.1 module (windows_fs_reference_771.py, test data) and the new one on the same
simulated Windows (windows_fake_api_780.py), so they run on any system: the same results, files, flushes and
refusals, and far fewer Windows calls. test_windows_fs_native_780.py repeats the key cases on real Windows.
"""
import contextvars
import hashlib
from pathlib import Path, PurePath
import threading
import unittest

import windows_fake_api_780 as fw

HERE = Path(__file__).resolve().parent
NEW = HERE.parent / 'codex-skills-folder/project-memory/scripts/memory_v62_fs.py'
OLD = HERE / 'windows_fs_reference_771.py'
OLD_SHA256 = '507632773f0acde7117c575dd1d9ea202100d7dc6a001dcb75d5b2dbef662af6'
PROJECT, MEMORY = fw.PROJECT, fw.MEMORY
DATA = b'{"kind":"notice","text":"' + b'x' * 960 + b'"}\n'


def normal(value):
    if isinstance(value, (list, tuple)):
        return [normal(item) for item in value]
    if isinstance(value, dict):
        return {key: normal(item) for key, item in value.items()}
    if isinstance(value, PurePath):
        return str(value)
    if value is None or isinstance(value, (bytes, str, int, float, bool)):
        return value
    return type(value).__name__


def describe(error):
    fields = ('reason', 'path', 'principal', 'publication', 'purpose', 'native_error', 'winerror')
    return {'type': type(error).__name__, 'text': str(error), **{name: getattr(error, name, None) for name in fields}}


class Run:
    """One module on one fresh simulated PC; every step's outcome is recorded, a refusal included."""

    def __init__(self, path, build=fw.standard_world, process=None):
        self.world = build()
        self.m = fw.load(path, self.world, process=process)
        self.outcomes = []

    def attempt(self, label, fn, *args, **kwargs):
        try:
            outcome = ('ok', normal(fn(*args, **kwargs)))
        except Exception as error:
            outcome = ('error', describe(error))
        self.outcomes.append((label, outcome))
        return outcome


def engine_save(m, path, data=DATA):
    """The Windows branch of the engine's protected JSON save (memory_v62 _write_json), call for call."""
    target = m._path(path)
    anchor = m._path(PROJECT)
    m.validate_prefix(target)                   # _safe_path(path)
    m.validate_prefix(target.parent)            # _private_dir: _safe_path(path.parent)
    m.private_directory(target.parent)
    m.validate_prefix(target.parent)            # _sync_chain: _safe_path
    m.sync_chain(target.parent, anchor)
    result = m.write_bytes(target, data, purpose='protected_json')
    if m.scope_anchor() != anchor:              # outside an operation the engine flushes the chain again
        m.validate_prefix(target.parent)
        m.sync_chain(target.parent, anchor)
    return result


def lock_round(m, path):
    with m.open_lock(path) as stream:
        stream.seek(0)
        return stream.read()


# ---- scenarios: each runs the same steps on whichever module it is given -----------------------------------
def saves(run, inside=True):
    m = run.m
    steps = [
        ('first save', m.write_bytes, MEMORY + '\\runtime\\background\\save.json', DATA),
        ('replace', m.write_bytes, MEMORY + '\\runtime\\background\\save.json', DATA + b'2'),
        ('exclusive', m.write_bytes, MEMORY + '\\pending\\intents\\a.json', DATA, ),
        ('exclusive again', lambda: m.write_bytes(MEMORY + '\\pending\\intents\\a.json', DATA, exclusive=True)),
        ('engine save', engine_save, m, MEMORY + '\\runtime\\state.json'),
        ('engine save again', engine_save, m, MEMORY + '\\runtime\\state.json', DATA + b'3'),
        ('engine save deep', engine_save, m, MEMORY + '\\runtime\\tasks\\run-1\\checkpoint.json'),
        ('read', m.read_bytes, MEMORY + '\\runtime\\state.json', 1 << 20),
        ('snapshot', m.artifact_snapshot, MEMORY + '\\runtime\\state.json', 1 << 20),
        ('lock', lock_round, m, MEMORY + '\\memory.sqlite.io.lock'),
        ('lock again', lock_round, m, MEMORY + '\\memory.sqlite.io.lock'),
        ('prefix of a missing path', m.validate_prefix, MEMORY + '\\absent\\deeper\\file.json'),
        ('private folder', m.validate_private, MEMORY + '\\runtime', ),
        ('private file', m.validate_private, MEMORY + '\\runtime\\state.json'),
        ('copy', m.copy_file, MEMORY + '\\runtime\\state.json', MEMORY + '\\backups\\state.json'),
        ('immutable copy', m.immutable_copy, MEMORY + '\\runtime\\state.json', MEMORY + '\\preimages\\state.json'),
        ('immutable replay', m.immutable_copy, MEMORY + '\\runtime\\state.json', MEMORY + '\\preimages\\state.json'),
        ('source changes', m.write_bytes, MEMORY + '\\runtime\\state.json', DATA + b'4'),
        ('immutable conflict', m.immutable_copy, MEMORY + '\\runtime\\state.json', MEMORY + '\\preimages\\state.json'),
        ('archive', m.archive, MEMORY + '\\pending\\intents\\a.json', MEMORY + '\\pending\\processed\\a.json', PROJECT),
        ('durable', m.ensure_durable, MEMORY + '\\runtime\\state.json', PROJECT),
        ('remove', m.unlink_and_sync, MEMORY + '\\backups\\state.json'),
        ('pin', lambda: m.pinned_directory(MEMORY + '\\runtime').__enter__() and None),
    ]

    def all_steps():
        for label, fn, *args in steps:
            run.attempt(label, fn, *args)
    if inside:
        with m.operation(MEMORY):
            all_steps()
    else:
        all_steps()


def two_operations(run):
    m = run.m
    for number in range(2):
        with m.operation(MEMORY):
            for index in range(3):
                run.attempt('engine save %d.%d' % (number, index), engine_save, m,
                            MEMORY + '\\runtime\\background\\item-%d.json' % index, DATA + bytes([index]))


def refused_save(change, *, from_start=False):
    """A project set up and saved once; then `change` (made by someone else); then saves inside and outside.
    from_start: the change is there before the first save (for C:\\Users: a change only an administrator can make
    later in the life of a process is seen by the next process, test_an_administrators_change_...)."""
    def scenario(run):
        m = run.m
        if from_start:
            change(run.world)
        with m.operation(MEMORY):
            run.attempt('setup', engine_save, m, MEMORY + '\\runtime\\state.json')
        if not from_start:
            change(run.world)
        with m.operation(MEMORY):
            run.attempt('inside', engine_save, m, MEMORY + '\\runtime\\state.json', DATA + b'5')
            run.attempt('inside again', m.write_bytes, MEMORY + '\\runtime\\other.json', DATA)
            run.attempt('in the memory folder', m.write_bytes, MEMORY + '\\config.json', DATA)
            run.attempt('lock in the memory folder', lock_round, m, MEMORY + '\\memory.sqlite.io.lock')
        run.attempt('outside', m.write_bytes, MEMORY + '\\runtime\\state.json', DATA + b'6')
        run.attempt('prefix', m.validate_prefix, MEMORY + '\\runtime\\state.json')
        run.attempt('memory folder private', m.validate_private, MEMORY, directory=True)
    return scenario


def swap_for_junction(path):
    def change(world):
        world.folder(PROJECT + '\\elsewhere')
        world.rename(path, path + '-aside')
        world.junction(path, PROJECT + '\\elsewhere')
    return change


def faults(run):
    m = run.m
    events = []

    def fault(stop):
        def hook(name, **details):
            events.append(name)
            if name == stop:
                raise OSError('injected at ' + name)
        return hook
    for stop in ('win_before_publication', 'win_namespace_published', 'win_publication_durable', 'win_before_unlink'):
        with m.operation(MEMORY, fault=fault(stop)):
            run.attempt('save ' + stop, m.write_bytes, MEMORY + '\\runtime\\fault.json', DATA + stop.encode())
            run.attempt('archive ' + stop, m.archive, MEMORY + '\\runtime\\fault.json',
                        MEMORY + '\\runtime\\done\\' + stop + '.json', PROJECT)
    run.outcomes.append(('fault events', events))


def codex_sandbox(run):
    world, m = run.world, run.m
    cap = 'S-1-5-21-4000-4001-4002-4003'
    world.folder('C:\\Users\\alice\\.codex')
    world.file('C:\\Users\\alice\\.codex\\cap_sid', ('{"workspace": "%s"}' % cap).encode())
    world.grant(PROJECT, cap, fw.MODIFY, fw.OI | fw.CI)
    with m.operation(MEMORY):
        run.attempt('save with the sandbox on the project', engine_save, m, MEMORY + '\\runtime\\state.json')
    run.outcomes.append(('admitted', m.codex_principals_admitted()))
    world.grant(MEMORY + '\\runtime', cap, fw.MODIFY)
    with m.operation(MEMORY):
        run.attempt('sandbox on a private folder', engine_save, m, MEMORY + '\\runtime\\state.json', DATA + b'7')


def inherited_repair(run):
    """Codex's sandbox gives the project an inheritable grant; a memory folder made without private security picks
    it up; making it private again removes only what it inherited (W25b)."""
    world, m = run.world, run.m
    cap = 'S-1-5-21-4000-4001-4002-4003'
    world.folder('C:\\Users\\alice\\.codex')
    world.file('C:\\Users\\alice\\.codex\\cap_sid', ('{"workspace": "%s"}' % cap).encode())
    world.grant(PROJECT, cap, fw.MODIFY, fw.OI | fw.CI)
    world.folder(MEMORY)                                                       # made without private security
    with m.operation(MEMORY):
        run.attempt('a save makes it private again', m.write_bytes, MEMORY + '\\config.json', DATA)
        run.attempt('private now', m.private_directory, MEMORY)
        run.attempt('save after the repair', engine_save, m, MEMORY + '\\runtime\\state.json')
        run.attempt('in the memory folder', m.write_bytes, MEMORY + '\\config.json', DATA)
    run.outcomes.append(('repairs', m.private_repairs()))
    world.grant(MEMORY, fw.BOB, fw.MODIFY)                                     # an explicit grant is never removed
    with m.operation(MEMORY):
        run.attempt('explicit grant refused', m.write_bytes, MEMORY + '\\other.json', DATA)
        run.attempt('not repaired', m.private_directory, MEMORY)


def odd_objects(run):
    world, m = run.world, run.m
    with m.operation(MEMORY):
        run.attempt('setup', engine_save, m, MEMORY + '\\runtime\\state.json')
        lock = MEMORY + '\\runtime\\x.lock'
        run.attempt('lock', lock_round, m, lock)
        world.node(lock).links = 2                                 # a hard-link alias of the lock
        run.attempt('lock with an alias', lock_round, m, lock)
        world.file(MEMORY + '\\runtime\\plain', b'not a folder')
        run.attempt('file where a folder should be', m.write_bytes, MEMORY + '\\runtime\\plain\\a.json', DATA)
        run.attempt('folder where a file should be', m.read_bytes, MEMORY + '\\runtime', 100)
        run.attempt('too big', m.read_bytes, MEMORY + '\\runtime\\state.json', 10)


def drives(run):
    world, m = run.world, run.m
    world.drive('D', 0x0D0D0D0D, kind=2)
    world.drive('E', 0x0E0E0E0E, fs='FAT32')
    world.drive('F', 0x0F0F0F0F, kind=4)
    for letter in 'DEF':
        world.folder(letter + ':\\Work', owner=fw.ALICE, aces=[(0, fw.OI | fw.CI, fw.FULL, fw.ALICE)])
        with m.operation(letter + ':\\Work\\project_memory'):
            run.attempt('save on ' + letter, m.write_bytes, letter + ':\\Work\\project_memory\\a.json', DATA)
    for path in ('relative\\a.json', '\\\\server\\share\\a.json', 'C:\\Users\\alice\\CON\\a.json',
                 'C:\\Users\\alice\\a.json:stream', 'C:\\Users\\alice\\..\\bob\\a.json'):
        run.attempt('path ' + path, m.write_bytes, path, DATA)


SCENARIOS = {
    'saves inside an operation': saves,
    'saves outside an operation': lambda run: saves(run, inside=False),
    'two operations': two_operations,
    'another owner above the project': refused_save(lambda w: w.set_owner('C:\\Users\\alice\\AppData', fw.BOB)),
    'another owner on the project': refused_save(lambda w: w.set_owner(PROJECT, fw.BOB)),
    'another owner below the memory folder': refused_save(lambda w: w.set_owner(MEMORY + '\\runtime', fw.BOB)),
    'write access for others on C:\\Users':
        refused_save(lambda w: w.grant('C:\\Users', fw.AUTH_USERS, fw.MODIFY), from_start=True),
    'another owner on C:\\': refused_save(lambda w: w.set_owner('C:\\', fw.BOB), from_start=True),
    'C:\\Users is a junction': refused_save(
        lambda w: (w.rename('C:\\Users', 'C:\\Users-real'), w.junction('C:\\Users', 'C:\\Users-real')),
        from_start=True),
    'write access for others on the project from the start':
        refused_save(lambda w: w.grant(PROJECT, fw.AUTH_USERS, fw.MODIFY), from_start=True),
    'another owner above the project from the start':
        refused_save(lambda w: w.set_owner('C:\\Users\\alice\\AppData\\Local', fw.BOB), from_start=True),
    'write access for others above the project':
        refused_save(lambda w: w.grant('C:\\Users\\alice\\AppData\\Local', fw.AUTH_USERS, fw.MODIFY)),
    'write access for others on the project': refused_save(lambda w: w.grant(PROJECT, fw.EVERYONE, 0x10000)),
    'read access for others on the memory folder': refused_save(lambda w: w.grant(MEMORY, fw.USERS, fw.READ_EXECUTE)),
    'write access for others below the memory folder':
        refused_save(lambda w: w.grant(MEMORY + '\\runtime', fw.AUTH_USERS, 0x2)),
    'junction above the project': refused_save(swap_for_junction('C:\\Users\\alice\\AppData\\Local\\Temp\\pm-test')),
    'junction below the memory folder': refused_save(swap_for_junction(MEMORY + '\\runtime')),
    'case-sensitive project': refused_save(lambda w: setattr(w.node(PROJECT), 'case_sensitive', True)),
    'no permissions list on the project': refused_save(lambda w: setattr(w.node(PROJECT), 'aces', None)),
    'unusual entry above the project':
        refused_save(lambda w: w.node('C:\\Users\\alice\\AppData').aces.append((5, 0, 0x2, fw.BOB))),
    'faults': faults,
    'Codex sandbox': codex_sandbox,
    'inherited grant repaired': inherited_repair,
    'drives and path forms': drives,
    'odd objects': odd_objects,
}


class SameAsBefore(unittest.TestCase):
    """The same results, files, flushes and refusals as the 7.7.1 module, with fewer Windows calls."""

    def test_the_reference_is_the_shipped_771_module(self):
        self.assertEqual(hashlib.sha256(OLD.read_bytes()).hexdigest(), OLD_SHA256)

    def compare(self, name, scenario):
        runs = []
        for path in (OLD, NEW):
            run = Run(path)
            with fw.windows(run.m):
                scenario(run)
            self.assertEqual(run.world.open_handles(), [], name + ': every handle is closed at the end')
            runs.append(run)
        old, new = runs
        self.assertEqual(new.outcomes, old.outcomes, name)
        self.assertEqual(new.world.log, old.world.log, name + ': the same changes and flushes, in order')
        self.assertEqual(new.world.snapshot(), old.world.snapshot(), name + ': the same folders and files')
        self.assertLessEqual(new.world.calls['GetSecurityInfo'], old.world.calls['GetSecurityInfo'], name)
        return old, new

    def test_every_scenario(self):
        refusals = 0
        for name, scenario in SCENARIOS.items():
            with self.subTest(name):
                old, new = self.compare(name, scenario)
                refusals += sum(1 for _, outcome in new.outcomes if isinstance(outcome, tuple) and outcome[0] == 'error')
        self.assertGreater(refusals, 40, 'the scenarios refuse often: the refusals are compared, not only saves')

    def test_the_refusals_name_the_same_reason_and_folder(self):
        _, new = self.compare('junction', refused_save(swap_for_junction(MEMORY + '\\runtime')))
        inside = dict(new.outcomes)['inside'][1]
        self.assertEqual((inside['reason'], inside['path']), ('reparse', MEMORY + '\\runtime'))
        _, new = self.compare('owner', refused_save(lambda w: w.set_owner(PROJECT, fw.BOB)))
        self.assertEqual(dict(new.outcomes)['inside'][1]['reason'], 'owner')
        self.assertEqual(dict(new.outcomes)['inside'][1]['principal'], '"TESTPC\\bob"')


def checks(world):
    return world.calls['GetSecurityInfo']


def windows_calls(world):
    return sum(world.calls.values())


def measure():
    """Windows calls per safe save (write_bytes) and per engine save (_write_json), 7.7.1 against 7.8.0, at the
    depth of the test machines' temp folders. 'first' is the first save of an operation, 'next' a later one."""
    table = {}
    for label, path in (('7.7.1', OLD), ('7.8.0', NEW)):
        run = Run(path)
        m, world = run.m, run.world
        with fw.windows(m):
            rows = {}
            for kind, save in (('safe save', lambda i: m.write_bytes(MEMORY + '\\runtime\\background\\s.json', DATA)),
                               ('engine save', lambda i: engine_save(m, MEMORY + '\\runtime\\background\\e.json'))):
                with m.operation(MEMORY):
                    save(0)
                world.calls.clear()
                with m.operation(MEMORY):
                    save(1)
                    first = dict(world.calls)
                    world.calls.clear()
                    for i in range(5):
                        save(i)
                    after = {name: count / 5 for name, count in world.calls.items()}
                world.calls.clear()
                save(2)
                outside = dict(world.calls)
                rows[kind] = {'first': first, 'next': after, 'outside': outside}
                world.calls.clear()
            table[label] = rows
    return table


class FewerCalls(unittest.TestCase):
    def test_a_save_inside_an_operation_makes_far_fewer_windows_calls(self):
        table = measure()
        for kind in ('safe save', 'engine save'):
            for when in ('first', 'next', 'outside'):
                old, new = table['7.7.1'][kind][when], table['7.8.0'][kind][when]
                with self.subTest(kind=kind, when=when):
                    self.assertLess(new.get('GetSecurityInfo', 0), old.get('GetSecurityInfo', 0))
                    self.assertEqual(new.get('GetVolumePathNameW', 0), 0, 'the volume was checked before')
                    self.assertLess(sum(new.values()), sum(old.values()) * 0.6)
                    self.assertEqual(new.get('FlushFileBuffers', 0), old.get('FlushFileBuffers', 0))
            next_old, next_new = table['7.7.1'][kind]['next'], table['7.8.0'][kind]['next']
            self.assertEqual(next_new.get('ConvertSidToStringSidW', 0), 0, 'every SID was seen before')
            self.assertLessEqual(next_new['GetSecurityInfo'], next_old['GetSecurityInfo'] * 0.7)


class HeldForTheOperation(unittest.TestCase):
    """What the operation holds, for how long, and on which thread."""

    def setUp(self):
        self.run_ = Run(NEW)
        self.m, self.world = self.run_.m, self.run_.world
        context = fw.windows(self.m)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def test_only_the_way_to_the_root_is_held_and_everything_closes_at_the_end(self):
        with self.m.operation(MEMORY):
            engine_save(self.m, MEMORY + '\\runtime\\state.json')
            self.assertIn('C:\\Users', self.world.open_handles(), 'held in the first operation of the process')
        self.assertEqual(self.world.open_handles(), [])
        with self.m.operation(MEMORY):
            engine_save(self.m, MEMORY + '\\runtime\\tasks\\run-1\\checkpoint.json')
            held = self.world.open_handles()
            # C:\ and C:\Users are not opened again: only administrators can change them (checked once per process)
            self.assertEqual(held, sorted(['C:\\Users\\alice', 'C:\\Users\\alice\\AppData',
                                           'C:\\Users\\alice\\AppData\\Local', 'C:\\Users\\alice\\AppData\\Local\\Temp',
                                           'C:\\Users\\alice\\AppData\\Local\\Temp\\pm-test', PROJECT, MEMORY]))
            # The engine can still make and remove working folders below the root during the operation.
            self.m.private_directory(MEMORY + '\\.pm-working-1')
            self.world.remove_tree(MEMORY + '\\.pm-working-1')
        self.assertEqual(self.world.open_handles(), [])

    def test_everything_closes_when_the_operation_fails(self):
        with self.assertRaises(RuntimeError):
            with self.m.operation(MEMORY):
                engine_save(self.m, MEMORY + '\\runtime\\state.json')
                raise RuntimeError('the engine call failed')
        self.assertEqual(self.world.open_handles(), [])

    def test_a_held_folder_cannot_be_swapped_during_the_operation(self):
        with self.m.operation(MEMORY):
            engine_save(self.m, MEMORY + '\\runtime\\state.json')
            for folder in (PROJECT, MEMORY, 'C:\\Users\\alice\\AppData\\Local\\Temp\\pm-test'):
                with self.assertRaises(OSError) as refused:
                    self.world.rename(folder, folder + '-aside')
                self.assertEqual(refused.exception.winerror, 32, folder)
            engine_save(self.m, MEMORY + '\\runtime\\state.json', DATA + b'8')
            self.assertEqual(self.world.read(MEMORY + '\\runtime\\state.json'), DATA + b'8')
        self.world.rename(PROJECT, PROJECT + '-aside')          # once the operation ends, others may
        self.assertFalse(self.world.exists(PROJECT))

    def test_the_771_module_lets_the_swap_happen_and_refuses_the_next_call(self):
        run = Run(OLD)
        with fw.windows(run.m), run.m.operation(MEMORY):
            engine_save(run.m, MEMORY + '\\runtime\\state.json')
            swap_for_junction(PROJECT)(run.world)
            with self.assertRaises(OSError):
                engine_save(run.m, MEMORY + '\\runtime\\state.json')

    def test_a_folder_below_the_root_swapped_between_calls_is_refused(self):
        with self.m.operation(MEMORY):
            engine_save(self.m, MEMORY + '\\runtime\\background\\state.json')
            swap_for_junction(MEMORY + '\\runtime')(self.world)
            with self.assertRaises(self.m.WindowsStorageError) as refused:
                engine_save(self.m, MEMORY + '\\runtime\\background\\state.json', DATA + b'9')
            self.assertEqual(refused.exception.reason, 'reparse')

    def test_a_new_bad_subfolder_inside_a_held_folder_is_refused(self):
        with self.m.operation(MEMORY):
            engine_save(self.m, MEMORY + '\\runtime\\state.json')
            self.world.folder(MEMORY + '\\shared', owner=fw.BOB, aces=[(0, fw.OI | fw.CI, fw.FULL, fw.BOB)])
            self.world.folder(PROJECT + '\\open', aces=[(0, fw.OI | fw.CI, fw.FULL, fw.ALICE),
                                                        (0, 0, fw.MODIFY, fw.EVERYONE)])
            with self.assertRaises(self.m.WindowsStorageError) as refused:
                self.m.write_bytes(MEMORY + '\\shared\\a.json', DATA)
            self.assertEqual(refused.exception.reason, 'owner')
            with self.assertRaises(self.m.WindowsStorageError) as refused:
                self.m.validate_prefix(PROJECT + '\\open\\file.json')
            self.assertEqual(refused.exception.reason, 'untrusted_principal')

    def chain_checks(self, action):
        before = self.world.calls['GetSecurityInfo']
        action()
        return self.world.calls['GetSecurityInfo'] - before

    def test_no_reuse_in_another_thread_even_with_the_operations_context(self):
        path = MEMORY + '\\runtime\\state.json'
        with self.m.operation(MEMORY):
            engine_save(self.m, path)
            here = self.chain_checks(lambda: self.m.validate_prefix(path))
            context, seen = contextvars.copy_context(), []
            worker = threading.Thread(target=lambda: seen.append(
                self.chain_checks(lambda: context.run(self.m.validate_prefix, path))))
            worker.start()
            worker.join()
        self.assertEqual(here, 2, 'on its own thread: runtime and the file itself')
        self.assertEqual(seen, [here + 7], 'another thread checks the held folders for itself')

    def test_no_reuse_after_the_operation(self):
        path = MEMORY + '\\runtime\\state.json'
        with self.m.operation(MEMORY):
            engine_save(self.m, path)
            context = contextvars.copy_context()
            inside = self.chain_checks(lambda: self.m.validate_prefix(path))
        after = self.chain_checks(lambda: context.run(self.m.validate_prefix, path))
        self.assertEqual((inside, after), (2, 9))

    def test_a_private_check_of_a_held_folder_is_made_once(self):
        with self.m.operation(MEMORY):
            engine_save(self.m, MEMORY + '\\runtime\\state.json')
            first = self.chain_checks(lambda: lock_round(self.m, MEMORY + '\\a.lock'))
            second = self.chain_checks(lambda: lock_round(self.m, MEMORY + '\\a.lock'))
        self.assertEqual(second, first - 1, 'the memory folder, held, is checked as private once')


class RememberedForTheProcess(unittest.TestCase):
    def test_the_drive_root_and_users_folder_only_administrators_can_change(self):
        run = Run(NEW)
        with fw.windows(run.m):
            run.m.write_bytes(MEMORY + '\\a.json', DATA)
        self.assertEqual(sorted(run.m._process.system), ['C:\\', 'C:\\Users'])
        self.assertEqual(run.m._process.volumes, {'C:\\': 0x1A2B3C4D})

    def test_nothing_anyone_else_may_change_is_remembered(self):
        cases = {
            'users may write files in C:\\Users': lambda w: w.grant('C:\\Users', fw.USERS, 0x2),
            'C:\\Users is the account\'s own': lambda w: w.set_owner('C:\\Users', fw.ALICE),
            'the account may rename in C:\\': lambda w: w.grant('C:\\', fw.ALICE, 0x40),
        }
        for name, change in cases.items():
            with self.subTest(name):
                run = Run(NEW)
                change(run.world)
                with fw.windows(run.m):
                    run.m.write_bytes(MEMORY + '\\a.json', DATA)
                    before = checks(run.world)
                    run.m.write_bytes(MEMORY + '\\b.json', DATA)
                self.assertNotIn('C:\\Users', run.m._process.system)
                self.assertNotIn('C:\\Users\\alice', run.m._process.system)
                self.assertGreater(checks(run.world) - before, 8, 'checked again on every call')

    def test_copies_of_the_module_in_one_process_share_what_was_verified(self):
        process = fw.fresh_process()
        first = Run(NEW, process=process)
        with fw.windows(first.m):
            first.m.write_bytes(MEMORY + '\\a.json', DATA)
        second = fw.load(NEW, first.world, process=process)
        first.world.calls.clear()
        with fw.windows(second):
            second.write_bytes(MEMORY + '\\b.json', DATA)
        self.assertEqual(first.world.calls['GetVolumePathNameW'], 0)
        self.assertEqual(first.world.calls['ConvertSidToStringSidW'], 0)
        third = fw.load(NEW, first.world)                  # its own process: checks everything again
        first.world.calls.clear()
        with fw.windows(third):
            third.write_bytes(MEMORY + '\\c.json', DATA)
        self.assertEqual(first.world.calls['GetVolumePathNameW'], 1)

    def test_an_administrators_change_to_c_users_is_seen_by_the_next_process(self):
        """The accepted limit: only an administrator can make it, and an administrator could change this module."""
        run = Run(NEW)
        with fw.windows(run.m):
            run.m.write_bytes(MEMORY + '\\a.json', DATA)
            run.world.grant('C:\\Users', fw.AUTH_USERS, fw.MODIFY)
            run.m.write_bytes(MEMORY + '\\b.json', DATA)
            fresh = fw.load(NEW, run.world)
            with self.assertRaises(fresh.WindowsStorageError) as refused:
                fresh.write_bytes(MEMORY + '\\c.json', DATA)
        self.assertEqual((refused.exception.reason, refused.exception.path), ('untrusted_principal', 'C:\\Users'))

    def test_a_remembered_folder_counts_only_while_its_drive_is_that_volume(self):
        run = Run(NEW)
        with fw.windows(run.m):
            run.m.write_bytes(MEMORY + '\\a.json', DATA)
        self.assertEqual(run.m._process.system['C:\\Users'], ('C:\\', 0x1A2B3C4D))
        self.assertTrue(run.m._system('C:\\Users'))
        run.m._process.volumes['C:\\'] = 0x55555555        # the drive verified again, as another volume
        self.assertFalse(run.m._system('C:\\Users'))
        self.assertFalse(run.m._system('C:\\'))

    def test_the_volume_is_checked_once_per_drive(self):
        run = Run(NEW)
        with fw.windows(run.m):
            for index in range(4):
                with run.m.operation(MEMORY):
                    engine_save(run.m, MEMORY + '\\runtime\\%d.json' % index)
                run.m.write_bytes(MEMORY + '\\runtime\\out-%d.json' % index, DATA)
        self.assertEqual([run.world.calls[name] for name in ('GetVolumePathNameW', 'GetDriveTypeW',
                                                             'GetVolumeInformationW')], [1, 1, 1])

    def test_another_disk_under_the_same_letter_is_refused_once_then_checked_afresh(self):
        run = Run(NEW)
        m, world = run.m, run.world
        with fw.windows(m):
            m.write_bytes(MEMORY + '\\a.json', DATA)
            world.replace_volume('C', 0x77777777)
            with self.assertRaises(m.WindowsStorageError) as refused:
                m.write_bytes(MEMORY + '\\b.json', DATA)
            self.assertEqual(refused.exception.reason, 'volume_changed')
            self.assertIn('drive changed', refused.exception.plain()[0])
            self.assertEqual((m._process.volumes, m._process.system), ({}, {}))
            m.write_bytes(MEMORY + '\\b.json', DATA)
        self.assertEqual(m._process.volumes, {'C:\\': 0x77777777})
        self.assertEqual(world.calls['GetVolumePathNameW'], 2)

    def test_a_drive_change_during_an_operation_refuses_until_it_ends(self):
        run = Run(NEW)
        m, world = run.m, run.world
        with fw.windows(m):
            with m.operation(MEMORY):
                m.write_bytes(MEMORY + '\\a.json', DATA)
                world.replace_volume('C', 0x77777777)
                for name in ('b', 'c'):
                    with self.assertRaises(m.WindowsStorageError) as refused:
                        m.write_bytes(MEMORY + '\\%s.json' % name, DATA)
                    self.assertEqual(refused.exception.reason, 'volume_changed')
            with m.operation(MEMORY):
                m.write_bytes(MEMORY + '\\d.json', DATA)
        self.assertEqual(world.open_handles(), [])

    def test_sids_are_turned_into_text_once(self):
        run = Run(NEW)
        with fw.windows(run.m):
            run.m.write_bytes(MEMORY + '\\a.json', DATA)
            seen = run.world.calls['ConvertSidToStringSidW']
            for index in range(3):
                run.m.write_bytes(MEMORY + '\\%d.json' % index, DATA)
        self.assertLessEqual(seen, 8)
        self.assertEqual(run.world.calls['ConvertSidToStringSidW'], seen)
        self.assertEqual(sorted(run.m._process.sids.values()),
                         sorted({fw.ALICE, fw.SYSTEM, fw.ADMINS, fw.USERS, fw.EVERYONE, fw.AUTH_USERS,
                                 fw.TRUSTED_INSTALLER}))

    def test_bytes_that_are_not_a_sid_still_go_to_windows(self):
        run = Run(NEW)
        with fw.windows(run.m):
            api = run.m._api()
            raw = fw.ctypes.create_string_buffer(bytes([2, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0]))
            with self.assertRaises(OSError) as refused:
                api.sid_text(fw.ctypes.addressof(raw))
        self.assertEqual(refused.exception.winerror, 1337)
        self.assertEqual(run.m._process.sids, {fw.sid_bytes(fw.ALICE): fw.ALICE})


if __name__ == '__main__':
    import json
    print(json.dumps(measure(), indent=1, sort_keys=True))
