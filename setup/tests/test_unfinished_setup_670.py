# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.0 Windows build 2 (W24): a stuck unfinished first setup gets a safe way out.

"This unfinished setup belongs to a different project or package" used to stop a project for
good. Now an unfinished setup that holds nothing saved is moved aside whole (nothing deleted)
and the project starts fresh; one that may hold saved work still stops, with a plain next step.
"""
import json
import os
from pathlib import Path
import sqlite3
import subprocess

from test_activation import invoke, ROOT


def interrupted(package, project, python):
    code = """
import activate,sys
from pathlib import Path
original=activate.migrate_pair
def crash(*args,**kw):
 original(*args,**kw)
 raise OSError('simulated interruption after migration')
activate.migrate_pair=crash
activate.activate(Path(sys.argv[1]),Path(sys.argv[2]),Path(sys.executable),'codex',apply=True)
"""
    first = subprocess.run([str(python), '-c', code, str(package), str(project)], cwd=ROOT, capture_output=True, text=True,
                           env=dict(os.environ, MEMORY_DIRECT_IO='1', PYTHONDONTWRITEBYTECODE='1'))
    assert first.returncode != 0 and 'simulated interruption' in first.stderr
    memory = project / 'project_memory'
    assert json.loads((memory / 'setup-activation.json').read_text())['state'] == 'initializing'
    return memory


def from_older_setup(memory):
    marker = memory / 'setup-activation.json'
    state = json.loads(marker.read_text())
    state['package_sha256'] = '0' * 64          # an earlier Setup's package
    marker.write_text(json.dumps(state))


def test_unfinished_setup_from_an_earlier_setup_is_moved_aside_and_redone(package, tmp_path, private_python):
    project = tmp_path.resolve() / 'trading'; project.mkdir()
    memory = interrupted(package, project, private_python)
    (memory / 'left-behind.txt').write_text('keep me')
    from_older_setup(memory)
    plan = invoke(package, project, private_python, 'codex')
    assert plan.returncode == 0, plan.stderr
    planned = json.loads(plan.stdout)
    assert planned['mode'] == 'fresh_after_unfinished' and 'nothing is deleted' in planned['unfinished_setup']
    assert (memory / 'left-behind.txt').exists()                          # the plan changed nothing
    done = invoke(package, project, private_python, 'codex', apply=True, quiesced=True)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    aside = project / result['unfinished_setup_set_aside']
    assert aside.name.startswith('project_memory-unfinished-')
    assert (aside / 'left-behind.txt').read_text() == 'keep me'           # moved whole, nothing deleted
    assert json.loads((memory / 'setup-activation.json').read_text())['state'] == 'installed'


def test_unfinished_setup_that_was_already_used_is_never_moved(package, tmp_path, private_python):
    project = tmp_path.resolve() / 'used'; project.mkdir()
    memory = interrupted(package, project, private_python)
    # Stand-in store with one real-looking saved note (the engine's write guards are not needed
    # to read it): a first setup that was already used must never be moved without the person.
    for suffix in ('', '-wal', '-shm'):
        Path(str(memory / 'memory.sqlite') + suffix).unlink(missing_ok=True)
    with sqlite3.connect(memory / 'memory.sqlite') as conn:
        conn.execute('CREATE TABLE pm_commits (receipt_id TEXT, operation_type TEXT)')
        conn.executemany('INSERT INTO pm_commits VALUES (?,?)', [('r1', 'migrate_project'), ('r2', 'commit_memory')])
    from_older_setup(memory)
    before = sorted(p.name for p in project.iterdir())
    done = invoke(package, project, private_python, 'codex', apply=True, quiesced=True)
    assert done.returncode != 0 or '"ok": false' in done.stdout or 'FRESH_RESUME_IDENTITY' in (done.stdout + done.stderr)
    assert 'may already hold saved work' in done.stdout + done.stderr
    assert sorted(p.name for p in project.iterdir()) == before


def test_same_folder_spelled_differently_resumes_as_before(package, tmp_path, private_python):
    project = tmp_path.resolve() / 'Spelled'; project.mkdir()
    memory = interrupted(package, project, private_python)
    marker = memory / 'setup-activation.json'
    state = json.loads(marker.read_text())
    state['project'] = str(project.parent / '.' / project.name)   # same folder, other spelling
    marker.write_text(json.dumps(state))
    done = invoke(package, project, private_python, 'codex', apply=True, quiesced=True)
    assert done.returncode == 0, done.stderr
    assert 'unfinished_setup_set_aside' not in json.loads(done.stdout)
    assert not any(p.name.startswith('project_memory-unfinished-') for p in project.iterdir())


def test_moved_aside_note_on_the_project_line():
    from pmsetup import finish_steps
    _, note = finish_steps.result_row({'state': 'installed', 'changed': True,
                                       'unfinished_setup_set_aside': 'project_memory-unfinished-20261025-0410'}, {})
    assert 'project_memory-unfinished-20261025-0410' in note and 'nothing was deleted' in note


def test_unreadable_unfinished_setup_is_never_moved(package, tmp_path, private_python):
    project = tmp_path.resolve() / 'unreadable'; project.mkdir()
    memory = interrupted(package, project, private_python)
    for suffix in ('', '-wal', '-shm'):
        Path(str(memory / 'memory.sqlite') + suffix).unlink(missing_ok=True)
    (memory / 'memory.sqlite').write_bytes(b'not a database' * 100)
    from_older_setup(memory)
    done = invoke(package, project, private_python, 'codex', apply=True, quiesced=True)
    assert 'cannot read safely' in done.stdout + done.stderr
    assert (memory / 'memory.sqlite').read_bytes() == b'not a database' * 100
