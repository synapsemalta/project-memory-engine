# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.7 (F48): Project Memory's private Python must carry everything the code it runs imports.

The first 6.6.7 builds bundled only mcp and tzdata, while the activation helper's check for
running memory helpers (F23) imports psutil through pmsetup.project_setup. Every project update
then stopped with "No module named 'psutil'", and a
person had no way to fix it. The tests ran on a full Python that has psutil, so nothing caught it.

These tests close that gap:
1. every script the private Python runs (APPLICATION_FILES), followed through every Setup module
   it imports (inside functions too), imports only the standard library, its own files, the
   engine's modules and the packages in pmsetup.RUNTIME_REQUIREMENTS;
2. activate.RUNTIME_MODULES names every Setup module the activation helper can load;
3. the shared probe (build, frozen self-test, Install / update) passes on a complete Python and
   stops, naming psutil, on one without it;
4. the build installs exactly RUNTIME_REQUIREMENTS and runs the probe; the frozen self-test runs
   it on the application files copied the way a release gets them; Install / update runs it on
   the prepared release and puts nothing in place when it fails;
5. a project that needs attention shows its next step, and an unexpected activation failure is
   worded plainly with a next step.
"""
import ast
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pmsetup import APPLICATION_FILES, RUNTIME_PROBE, RUNTIME_REQUIREMENTS
from pmsetup.system import SetupError, digest

PINS = dict(item.split('==') for item in RUNTIME_REQUIREMENTS)
# Import names the private Python provides: the pinned packages, plus what mcp brings.
RUNTIME_IMPORTS = {'mcp', 'tzdata', 'psutil', 'anyio', 'httpx', 'certifi'}
# The engine's own modules: the private Python finds them in the installed engine package.
ENGINE_MODULES = {'memory_v62', 'memory_v65_windows_job'}
LOCAL = ({p.stem for p in ROOT.glob('*.py')} | {p.stem for p in (ROOT / 'cowork-server').glob('*.py')}
         | {p.stem for p in (ROOT / 'cowork-bridge').glob('*.py')}
         | {p.stem for p in (ROOT / 'search-server').glob('*.py')})       # 7.2: the search connector's own files
IMPORT_ERRORS = {'ImportError', 'ModuleNotFoundError'}


def optional_imports(tree):
    """Imports inside `try: ... except ImportError` are optional extras (certifi in downloads.py)."""
    found = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        caught = set()
        for handler in node.handlers:
            kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
            caught |= {kind.id for kind in kinds if isinstance(kind, ast.Name)}
        if caught & IMPORT_ERRORS:
            found |= {id(sub) for inner in node.body for sub in ast.walk(inner)
                      if isinstance(sub, (ast.Import, ast.ImportFrom))}
    return found


def imports(path):
    """(module, line) for every import in a file, also inside functions."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    optional = optional_imports(tree)
    for node in ast.walk(tree):
        if id(node) in optional:
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            module = ('pmsetup' + ('.' + node.module if node.module else '')) if node.level else node.module
            yield module, node.lineno
            if module == 'pmsetup':
                for alias in node.names:
                    yield 'pmsetup.' + alias.name, node.lineno


def setup_source(name):
    path = ROOT.joinpath(*name.split('.')).with_suffix('.py')
    return path if path.is_file() else None


def closure(entry):
    """Every Setup file the private Python can load from `entry`, and the outside names it imports."""
    seen, queue, outside = set(), [ROOT / entry], {}
    while queue:
        path = queue.pop()
        if path in seen:
            continue
        seen.add(path)
        for name, line in imports(path):
            if name.split('.')[0] == 'pmsetup':
                queue += [p for p in (setup_source(name), ROOT / 'pmsetup/__init__.py') if p]
            else:
                outside.setdefault(name.split('.')[0], f'{path.relative_to(ROOT).as_posix()}:{line}')
    return seen, outside


def test_every_script_the_private_python_runs_imports_only_what_it_carries():
    allowed = set(sys.stdlib_module_names) | LOCAL | ENGINE_MODULES | RUNTIME_IMPORTS | {'__future__'}
    problems = {}
    for entry in APPLICATION_FILES:
        if entry.endswith('.py'):
            outside = closure(entry)[1]
            missing = {name: where for name, where in outside.items() if name not in allowed}
            if missing:
                problems[entry] = missing
    assert problems == {}, ('These run in the private Python but import packages it does not carry. Add the '
                            'package to pmsetup.RUNTIME_REQUIREMENTS (and RUNTIME_IMPORTS here) or drop the '
                            'import: ' + repr(problems))


def test_the_private_python_carries_psutil_for_the_activation_helper():
    outside = closure('activate.py')[1]
    assert outside['psutil'].startswith('pmsetup/project_setup.py:')
    assert {'mcp', 'tzdata', 'psutil'} <= set(PINS) and PINS['psutil'] == '7.0.0'
    assert set(PINS) <= RUNTIME_IMPORTS


def test_activate_lists_every_setup_module_it_can_load():
    import activate
    seen = closure('activate.py')[0]
    modules = {'pmsetup.' + p.stem for p in seen if p.parent == ROOT / 'pmsetup' and p.name != '__init__.py'}
    assert 'pmsetup.project_setup' in modules
    assert sorted(activate.RUNTIME_MODULES) == sorted(modules), (
        'activate.RUNTIME_MODULES must name every Setup module the activation helper can load')


def release_app(target):
    from pmsetup.engine import copy_application
    copy_application(ROOT, target / 'app')
    return target / 'app'


def run_probe(python, app, hide=()):
    prefix = ''.join(f'import sys;sys.modules[{name!r}]=None\n' for name in hide)
    return subprocess.run([str(python), '-I', '-B', '-c', prefix + RUNTIME_PROBE, str(app)],
                          capture_output=True, text=True, timeout=180)


@pytest.fixture
def pinned_python():
    """The engine's test Python (PROJECT_MEMORY_TEST_PYTHON) or the prepared private runtime,
    when it carries exactly the runtime's pins (the containers and hosted test runs do)."""
    configured = os.environ.get('PROJECT_MEMORY_TEST_PYTHON')
    python = Path(configured) if configured else ROOT / '.runtime/python' / (
        'python.exe' if sys.platform == 'win32' else 'bin/python3')
    if not python.is_file():
        pytest.skip('no engine test Python or prepared private runtime here')
    code = ('import importlib.metadata as m,json\nfound={}\n'
            f'for n in {sorted(PINS)!r}:\n'
            '    try:found[n]=m.version(n)\n'
            '    except Exception:found[n]=None\n'
            'print(json.dumps(found))\n')
    found = json.loads(subprocess.run([str(python), '-I', '-c', code], capture_output=True,
                                      text=True, timeout=60, check=True).stdout)
    if found != PINS:
        pytest.skip(f'the test Python carries {found}, not the private runtime pins {PINS}')
    return python


def test_the_probe_loads_the_activation_helper_and_everything_it_needs(pinned_python, tmp_path):
    app = release_app(tmp_path)
    result = run_probe(pinned_python, app)
    assert result.returncode == 0, result.stderr[-2000:]
    report = json.loads(result.stdout)
    assert {name: report[name] for name in PINS} == PINS
    assert not list(app.rglob('__pycache__')), 'the probe must not write into the release (-B)'


def test_the_probe_stops_a_private_python_without_psutil(pinned_python, tmp_path):
    result = run_probe(pinned_python, release_app(tmp_path), hide=('psutil',))
    assert result.returncode != 0 and 'psutil' in result.stderr.splitlines()[-1]


def test_the_probe_stops_when_a_module_the_activator_loads_later_cannot_load(pinned_python, tmp_path):
    # pmsetup.project_setup is only imported when a project is updated; the probe loads it anyway.
    app = release_app(tmp_path)
    module = app / 'pmsetup/project_setup.py'
    text = module.read_text(encoding='utf-8')
    assert text.count('\nimport psutil\n') == 1
    module.write_text(text.replace('\nimport psutil\n', '\nimport psutil\nimport a_package_the_private_python_does_not_carry\n'),
                      encoding='utf-8')
    result = run_probe(pinned_python, app)
    assert result.returncode != 0 and 'a_package_the_private_python_does_not_carry' in result.stderr


def test_the_build_installs_the_pins_and_runs_the_probe():
    source = (ROOT / 'tools/build.py').read_text(encoding='utf-8')
    assert "'--dest',wheels,*RUNTIME_REQUIREMENTS]" in source
    assert "'--find-links',wheels,*RUNTIME_REQUIREMENTS]" in source
    assert "checked([python,'-I','-B','-c',RUNTIME_PROBE,ROOT])" in source
    assert "'mcp==1.30.0','tzdata==2026.5'" not in source


def test_the_frozen_self_test_probes_the_application_files_a_release_gets():
    source = (ROOT / 'main.py').read_text(encoding='utf-8')
    assert "copy_application(loc.bundle, Path(raw) / 'app')" in source
    assert "run([python, '-I', '-B', '-c', RUNTIME_PROBE, Path(raw) / 'app'], timeout=120)" in source
    assert 'for item in RUNTIME_REQUIREMENTS' in source


def fixture_engine(loc, monkeypatch, calls, probe_result):
    import pmsetup.engine as module
    bundle = loc.home / 'fixture-setup-bundle'
    bundle.mkdir()
    module.copy_application(ROOT, bundle / 'app-source')
    for item in (bundle / 'app-source').iterdir():
        item.rename(bundle / item.name)
    binary = bundle / 'runtime/python' / ('python.exe' if loc.system == 'Windows' else 'bin/python3')
    binary.parent.mkdir(parents=True)
    binary.write_text('fixture runtime is never executed')
    archive = bundle / 'payloads/fixture.zip'
    archive.parent.mkdir()
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('engine/VERIFY-PACKAGE.py', '# fixture verifier never executed\n')
    monkeypatch.setattr(loc, 'bundle', bundle)
    engine = module.Engine(loc, emit=lambda stage, message, percent=None: None)
    monkeypatch.setattr(engine, 'manifest', lambda: {'payloads': {loc.platform_key: {
        'file': archive.name, 'sha256': digest(archive), 'root': 'engine'}}})

    def run(argv, **kw):
        calls.append([str(x) for x in argv])
        if RUNTIME_PROBE in calls[-1]:
            return probe_result
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(module, 'run', run)
    return engine


def test_install_probes_the_prepared_release_before_putting_it_in_place(loc, monkeypatch):
    calls = []
    engine = fixture_engine(loc, monkeypatch, calls, subprocess.CompletedProcess([], 0, '{}', ''))
    assert engine.prepare_release() == loc.release / 'package/engine'
    probe = next(call for call in calls if RUNTIME_PROBE in call)
    assert probe[1:4] == ['-I', '-B', '-c'] and Path(probe[-1]).name == 'app'
    assert not list((loc.release / 'app').rglob('__pycache__'))


def test_install_stops_plainly_and_installs_nothing_when_the_private_python_is_incomplete(loc, monkeypatch):
    calls = []
    failed = subprocess.CompletedProcess([], 1, '', "ModuleNotFoundError: No module named 'psutil'\n")
    engine = fixture_engine(loc, monkeypatch, calls, failed)
    with pytest.raises(SetupError) as error:
        engine.prepare_release()
    assert error.value.code == 'RUNTIME_CHECK' and not loc.release.exists()
    assert 'nothing was installed' in str(error.value)
    assert 'unchanged' in error.value.remedy and "No module named 'psutil'" in error.value.remedy
    assert not any('VERIFY-PACKAGE.py' in ' '.join(call) for call in calls)


def test_a_project_that_needs_attention_shows_its_next_step():
    from pmsetup.finish_steps import result_row
    outcome, note = result_row({'state': 'failed', 'message': 'Something went wrong.',
                                'remedy': 'Run Install / update again.'}, {})
    assert outcome == 'Needs attention' and note == 'Something went wrong. Run Install / update again.'
    assert result_row({'state': 'paused', 'message': 'Paused at a safe project boundary.'}, {})[1] == \
        'Paused at a safe project boundary.'


def test_an_unexpected_activation_failure_is_plain_and_has_a_next_step():
    import activate
    report = activate.failure(ModuleNotFoundError("No module named 'psutil'"))
    assert report['ok'] is False and report['code'] == 'ACTIVATION_FAILED'
    assert report['message'].startswith('Setup hit an unexpected problem while updating this project')
    assert "No module named 'psutil'" in report['message']
    assert 'Run Install / update again' in report['remedy'] and 'Diagnostics' in report['remedy']
    known = activate.failure(SetupError('CALLERS_ACTIVE', 'Helpers are running.', 'Quit the app first.'))
    assert known == {'ok': False, 'code': 'CALLERS_ACTIVE', 'message': 'Helpers are running.',
                     'remedy': 'Quit the app first.'}


def test_the_release_gets_the_same_application_files_as_before():
    from pmsetup.engine import Engine, copy_application
    source = inspect.getsource(Engine.prepare_release)
    assert 'copy_application(self.loc.bundle, app)' in source
    assert 'RUNTIME_PROBE, stage / "app"], timeout=120)' in source
    copy_source = inspect.getsource(copy_application)
    assert 'ignore_patterns("__pycache__")' in copy_source and 'APPLICATION_FILES' in copy_source
