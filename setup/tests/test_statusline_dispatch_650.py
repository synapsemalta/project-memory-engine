# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Disposable subprocess proofs; these are not native Claude host evidence."""
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import pytest
from pmsetup import statusline_dispatch as dispatch
from pmsetup.system import write_json

ENTRY = Path(__file__).resolve().parents[1] / 'statusline.py'


def configured(loc, code=None):
    root = loc.home / 'project'; scripts = root / 'project_memory/scripts'
    scripts.mkdir(parents=True)
    code = code or ('from pathlib import Path\n'
                    'def run_statusline(root):\n'
                    '    (Path(root)/"observed").write_text("collector")\n'
                    '    return 0\n')
    (scripts / 'memory_v65_claude_statusline.py').write_text(code)
    (scripts / 'pm_statusline.py').write_text('# registered entry\n')
    inventory = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in scripts.iterdir()}
    state = {'projects': {str(root): {'hosts': ['claude-code'], 'engine_scripts': inventory}}}
    write_json(loc.state_file, state)
    raw = json.dumps({'workspace': {'project_dir': str(root)}, 'session_id': 'fixture'}).encode()
    return root, scripts, state, raw


def argv_file(loc, argv):
    path = loc.data / 'status-line-argv.json'
    write_json(path, argv)
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def run(loc, raw, argv):
    path, sha = argv_file(loc, argv)
    return subprocess.run([sys.executable, '-B', str(ENTRY), '--data-dir', str(loc.data),
                           '--previous-argv-file', str(path), '--previous-argv-sha256', sha],
                          input=raw, capture_output=True, cwd=loc.home, timeout=8,
                          env=dict(os.environ, PM_STATUSLINE_FIXTURE='kept'))


def echo_argv():
    return [sys.executable, '-c', 'import sys;sys.stdout.buffer.write(sys.stdin.buffer.read());sys.exit(7)']


def test_activated_exact_project_collects_and_retains_original_io_exit(loc):
    root, _, _, raw = configured(loc)
    result = run(loc, raw, echo_argv())
    assert result.returncode == 7 and result.stdout == raw and result.stderr == b''
    assert (root / 'observed').read_text() == 'collector'
    assert not list((loc.data / 'statusline-runtime').iterdir())
    assert not list(root.rglob('*.sqlite'))


def test_actual_650_collector_writes_only_numeric_sidecar_through_dispatcher(loc):
    root, scripts, state, _ = configured(loc)
    from fixture_paths import engine_root
    source = engine_root() / 'codex-skills-folder/project-memory/scripts'
    for path in source.glob('*.py'):
        (scripts / path.name).write_bytes(path.read_bytes())
    state['projects'][str(root)]['engine_scripts'] = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in scripts.glob('*.py')}
    write_json(loc.state_file, state)
    payload = {'session_id': 'fixture-real-collector', 'prompt_id': '6a31d7ae-95b2-48d6-8e1c-3d4e5f608192',
        'version': '2.1.300-fixture', 'cwd': str(root),
        'workspace': {'project_dir': str(root), 'current_dir': str(root)}, 'model': {'id': 'fixture-model'},
        'prompt': 'NOT-PERSISTED', 'context_window': {'context_window_size': 475000,
            'current_usage': {'input_tokens': 9500, 'cache_creation_input_tokens': 21000,
                'cache_read_input_tokens': 123000, 'output_tokens': 3500},
            'total_input_tokens': 153500, 'total_output_tokens': 3500, 'used_percentage': 32, 'remaining_percentage': 68}}
    raw = json.dumps(payload).encode(); result = run(loc, raw, echo_argv())
    assert result.returncode == 7 and result.stdout == raw
    files = list((root / 'project_memory/runtime/host-observations/claude-code').glob('*.json'))
    assert len(files) == 1
    body = json.loads(files[0].read_bytes())
    assert body['valid'] and body['sequence'] == 1 and body['session_id'] == payload['session_id']
    assert 'NOT-PERSISTED' not in files[0].read_text() and not list(root.rglob('*.sqlite'))


@pytest.mark.skipif(os.name == 'nt', reason='Bash chaining fixture; Windows host shell needs native proof')
def test_explicit_shell_keeps_pipeline_quotes_and_exit_status(loc):
    command = "cat | sed 's/old/new/g'; printf '\\nspace & quote'; exit 11"
    result = run(loc, b'old\n', ['/bin/bash', '-c', command])
    assert result.stdout == b'new\n\nspace & quote' and result.returncode == 11


@pytest.mark.parametrize('change', ['unregistered', 'wrong-host', 'changed-script', 'missing-script', 'traversal', 'cwd-only'])
def test_unknown_or_changed_route_never_executes_project_code_but_still_chains(loc, change):
    root, scripts, state, raw = configured(loc)
    entry = state['projects'][str(root)]
    if change == 'unregistered': state['projects'] = {}
    elif change == 'wrong-host': entry['hosts'] = ['codex']
    elif change == 'changed-script': (scripts / 'pm_statusline.py').write_text('# changed')
    elif change == 'missing-script': (scripts / 'pm_statusline.py').unlink()
    elif change == 'traversal': entry['engine_scripts']['../escape.py'] = 'a' * 64
    elif change == 'cwd-only': raw = json.dumps({'cwd': str(root)}).encode()
    write_json(loc.state_file, state)
    result = run(loc, raw, echo_argv())
    assert result.returncode == 7 and result.stdout == raw and result.stderr == b''
    assert not (root / 'observed').exists()


# Short ids: pytest puts the test id into an environment variable, which Windows
# limits to 32,767 characters (the oversized value would otherwise be the id).
@pytest.mark.parametrize('raw', [b'not json\xff', b'{"workspace":{},"workspace":{}}',
                                b'{"value":NaN}', b'[]', b'x' * (dispatch.MAX_INPUT_BYTES * 3)],
                         ids=['not-json', 'duplicate-key', 'nan', 'array', 'oversized'])
def test_bad_or_large_observation_preserves_all_original_bytes(loc, raw):
    result = run(loc, raw, echo_argv())
    assert result.returncode == 7 and result.stdout == raw and result.stderr == b''
    assert not (loc.data / 'statusline-runtime').exists()


def test_previous_process_inherits_environment_cwd_and_stderr(loc):
    # Binary stderr: the chained process's bytes pass through unchanged, and a text
    # print would add the host's own line ending (CRLF on Windows).
    result = run(loc, b'{}', [sys.executable, '-c',
        'import os,sys;print(os.getcwd());sys.stderr.buffer.write(os.environ["PM_STATUSLINE_FIXTURE"].encode()+b"\\n");'
        'sys.stderr.flush();sys.exit(9)'])
    assert result.stdout.decode().strip() == str(loc.home)
    assert result.stderr == b'kept\n' and result.returncode == 9


def test_collection_failure_and_timeout_do_not_block_previous_command(loc, monkeypatch):
    _, _, _, raw = configured(loc, 'import time\ndef run_statusline(root):time.sleep(30)\n')
    monkeypatch.setattr(dispatch, 'COLLECTOR_SECONDS', 0.05)
    called = []
    monkeypatch.setattr(dispatch, 'chain', lambda stream, prefix, argv: called.append(prefix) or 13)
    assert dispatch.dispatch(loc.data, input_stream=io.BytesIO(raw)) == 13
    assert called == [raw] and not list((loc.data / 'statusline-runtime').iterdir())


def test_untracked_sibling_module_is_not_imported(loc):
    root, scripts, _, raw = configured(loc, 'import unsigned_sibling\ndef run_statusline(root):return 0\n')
    (scripts / 'unsigned_sibling.py').write_text('from pathlib import Path\nPath('+repr(str(root/'observed'))+').touch()\n')
    result = run(loc, raw, echo_argv())
    assert result.returncode == 7 and result.stdout == raw
    assert not (root / 'observed').exists()


def test_collector_uses_the_snapshot_bytes_verified_before_a_project_edit(loc, monkeypatch):
    root, scripts, _, raw = configured(loc)
    select = dispatch.selected_scripts
    def interleaved(data, value, *release):
        result = select(data, value, *release)
        (scripts / 'memory_v65_claude_statusline.py').write_text('raise RuntimeError("changed after hash")')
        return result
    monkeypatch.setattr(dispatch, 'selected_scripts', interleaved)
    assert dispatch.collect(loc.data, raw)
    assert (root / 'observed').read_text() == 'collector'


def test_symlinked_registered_script_is_not_executed(loc):
    root, scripts, _, raw = configured(loc)
    script = scripts / 'pm_statusline.py'; saved = script.read_bytes(); script.unlink()
    target = loc.home / 'linked.py'; target.write_bytes(saved)
    try: script.symlink_to(target)
    except OSError: pytest.skip('Symlink creation unavailable to this account')
    result = run(loc, raw, echo_argv())
    assert result.returncode == 7 and result.stdout == raw and not (root / 'observed').exists()


@pytest.mark.parametrize('argv', [['relative-command'], 'a command', [sys.executable, '\0'], [sys.executable] * 33])
def test_previous_argv_requires_bounded_explicit_configuration(loc, argv):
    path, sha = argv_file(loc, argv)
    with pytest.raises(ValueError): dispatch.previous_argv(path, sha)


def test_changed_descriptor_is_refused_before_any_execution(loc):
    root, _, _, raw = configured(loc)
    path, sha = argv_file(loc, echo_argv()); path.write_text('[]')
    with pytest.raises(ValueError, match='changed'):
        dispatch.dispatch(loc.data, argv_path=path, argv_sha256=sha, input_stream=io.BytesIO(raw))
    assert not (root / 'observed').exists()


def test_payload_commands_do_not_control_what_executes(loc):
    raw = json.dumps({'command': 'evil', 'previous_argv': ['evil'], 'workspace': {}}).encode()
    result = run(loc, raw, echo_argv())
    assert result.returncode == 7 and result.stdout == raw


@pytest.mark.skipif(os.name == 'nt', reason='POSIX process-group proof; Windows needs its native cancellation proof')
def test_cancellation_terminates_previous_process_and_its_descendant(loc):
    ready = loc.home / 'ready'; escaped = loc.home / 'escaped'
    grandchild = 'import time;from pathlib import Path;time.sleep(0.9);Path('+repr(str(escaped))+').touch()'
    parent = ('import subprocess,sys;from pathlib import Path;'
              'p=subprocess.Popen([sys.executable,"-c",'+repr(grandchild)+']);'
              'Path('+repr(str(ready))+').touch();p.wait()')
    path, sha = argv_file(loc, [sys.executable, '-c', parent])
    process = subprocess.Popen([sys.executable, '-B', str(ENTRY), '--data-dir', str(loc.data),
        '--previous-argv-file', str(path), '--previous-argv-sha256', sha], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        process.stdin.write(b'{}'); process.stdin.close()
        end = time.monotonic() + 4
        while not ready.exists() and process.poll() is None and time.monotonic() < end: time.sleep(0.01)
        assert ready.exists()
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=3) == 128 + signal.SIGTERM
        time.sleep(1)
        assert not escaped.exists()
    finally:
        if process.poll() is None: process.kill(); process.wait()
        process.stdout.close(); process.stderr.close()


def test_verified_release_upgrade_after_activation_still_collects(loc):
    # Found in a live test: a verified engine upgrade made the recorded digests
    # stale. Exactly this installed release's helpers are accepted; edits are not.
    root, scripts, _, raw = configured(loc)
    release = loc.home / 'release'
    shipped = release / 'package/MAC_Project_Memory_6.5.1/codex-skills-folder/project-memory/scripts'
    shipped.mkdir(parents=True)
    upgraded = ('from pathlib import Path\n'
                'def run_statusline(root):\n'
                '    (Path(root)/"observed").write_text("upgraded")\n'
                '    return 0\n')
    for name, body in (('memory_v65_claude_statusline.py', upgraded), ('pm_statusline.py', '# registered entry 6.5.1\n')):
        (shipped / name).write_text(body); (scripts / name).write_text(body)
    assert dispatch.collect(loc.data, raw) is False
    assert dispatch.collect(loc.data, raw, release) is True
    assert (root / 'observed').read_text() == 'upgraded'
    (root / 'observed').unlink(); (scripts / 'pm_statusline.py').write_text('# edited after the upgrade\n')
    assert dispatch.collect(loc.data, raw, release) is False and not (root / 'observed').exists()
