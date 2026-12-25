# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: Run the check for me finds Codex inside the ChatGPT or Codex app.

Setup once said "Codex's command line program was not found on this computer" although Codex is installed
as the ChatGPT desktop app, whose program sits inside the app bundle. check_all now asks Setup's own locator
(codex_cli.cli_candidates), never choosing the private copy Setup keeps for its hook review.
"""
import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from pmsetup import check_all
from pmsetup.codex_cli import cli_candidates
from pmsetup.system import Host


def _program(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'#!/bin/sh\nexit 0\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _chatgpt(loc, system):
    """A fixture ChatGPT app with Codex's program inside, as the desktop app ships it."""
    loc.system = system
    if system == 'Darwin':
        app = loc.home / 'Applications/ChatGPT.app'
        return app, _program(app / 'Contents/Resources/codex-cli/bin/codex')
    app = loc.home / 'AppData/Local/Programs/ChatGPT/ChatGPT.exe'
    return app, _program(app.parent / 'resources/codex-cli/bin/codex.exe')


def _private_copy(loc):
    program = _program(loc.data / 'support/codex/0.160.1-mac-arm64/codex')
    (program.parent / 'installed.json').write_text(json.dumps(
        {'binary': 'codex', 'sha256': hashlib.sha256(program.read_bytes()).hexdigest()}), encoding='utf-8')
    return program.resolve()


@pytest.mark.parametrize('system', ['Darwin', 'Windows'])
def test_codex_is_found_inside_the_chatgpt_app_with_nothing_on_path(loc, system):
    app, program = _chatgpt(loc, system)
    host = Host('codex', 'ChatGPT', True, str(app))
    assert check_all.find_cli('codex', loc=loc, app=host, which=lambda _: None) == str(program.resolve())


def test_the_app_program_comes_before_setups_private_copy_and_the_copy_is_never_chosen(loc):
    app, program = _chatgpt(loc, 'Darwin')
    private = _private_copy(loc)
    host = Host('codex', 'ChatGPT', True, str(app))
    rows = list(cli_candidates(loc, host, which=lambda _: None))
    assert (private, 'setup') in rows, 'the fixture private copy should be visible to the locator'
    assert check_all.find_cli('codex', loc=loc, app=host, which=lambda _: None) == str(program.resolve())
    # With no app at all the private copy is still skipped (whatever else this computer has installed).
    assert check_all.find_codex_app_cli(loc, None, which=lambda _: None) != str(private)


def test_without_setups_locations_the_old_search_is_unchanged(loc):
    # The 7.5.0 call (no loc) keeps looking on PATH and in the usual folders only.
    assert check_all.find_codex_app_cli(None) is None
    found = check_all.find_cli('codex', which=lambda _: None, home=loc.home)
    assert found is None or 'ChatGPT.app' not in found


def test_run_the_check_for_me_starts_the_program_inside_the_app(loc, tmp_path):
    system = 'Windows' if os.name == 'nt' else 'Darwin'
    app, program = _chatgpt(loc, system)
    state = {'integrations': {'codex': {'hook_trust': {'status': 'trusted'}}}}
    started = []
    result = check_all.run_app_check(loc.data, state, 'codex', tmp_path, run=lambda command, **_: started.append(command),
                                     now=0, loc=loc, app=Host('codex', 'ChatGPT', True, str(app)))
    assert started and started[0][0] == str(program.resolve())
    assert started[0][1:3] == ['exec', '-s'] and 'read-only' in started[0]
    assert not any('bypass' in part or 'dangerously' in part for part in started[0])
    # Nothing answered in this fixture, so the check is not counted as done.
    assert result['ok'] is False and 'did not answer' in result['reason']


def test_setup_passes_its_locations_and_the_detected_app_to_the_check():
    source = (Path(check_all.__file__).parent / 'gui.py').read_text(encoding='utf-8')
    assert 'check_all.run_app_check(data,state,h,root,loc=loc,app=apps.get(h))' in source
