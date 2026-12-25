# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.5 for Linux: the one download (tools/linux_package.py) - the start script, the note, the system libraries a
build leaves out, the C library check, the archives and the two chips put together."""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import linux_package as lp  # noqa: E402


# ------------------------------------------------------------------------------------------------ the start script
def _stub(folder, name, text):
    path = folder / name
    path.write_text('#!/bin/sh\n' + text + '\n')
    path.chmod(0o755)


def _download(tmp_path, chips=('x86_64', 'aarch64')):
    top = tmp_path / lp.folder_name('8.0.5')
    for chip in chips:
        program = top / chip / lp.PROGRAM / lp.PROGRAM
        program.parent.mkdir(parents=True)
        program.write_text(f'#!/bin/sh\necho "started {chip} $*"\n')
        program.chmod(0o755)
    script = top / lp.START
    script.write_text(lp.start_script('8.0.5'))
    script.chmod(0o755)
    return top


def _start(top, tmp_path, machine, glibc, *arguments, via=None):
    tools = tmp_path / ('bin-' + machine + '-' + (glibc or 'none'))
    tools.mkdir(exist_ok=True)
    _stub(tools, 'uname', f'echo {machine}')
    _stub(tools, 'getconf', f'echo "glibc {glibc}"' if glibc else 'exit 1')
    environment = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH']}
    return subprocess.run(['/bin/sh', str(via or top / lp.START), *arguments], capture_output=True, text=True,
                          env=environment, timeout=30)


@pytest.mark.skipif(os.name == 'nt', reason='a POSIX shell script')
def test_the_start_script_starts_the_copy_for_this_chip(tmp_path):
    top = _download(tmp_path)
    started = _start(top, tmp_path, 'x86_64', '2.35', '--page', 'setup')
    assert started.returncode == 0, started.stderr
    assert started.stdout.strip() == 'started x86_64 --page setup'
    started = _start(top, tmp_path, 'aarch64', '2.39')
    assert (started.returncode, started.stdout.strip()) == (0, 'started aarch64')
    started = _start(top, tmp_path, 'amd64', '2.34')
    assert (started.returncode, started.stdout.strip()) == (0, 'started x86_64')
    # A link to the script elsewhere (a person's own bin folder) still finds the download's folder.
    link = tmp_path / 'project-memory-setup-link'
    link.symlink_to(top / lp.START)
    started = _start(top, tmp_path, 'x86_64', '2.40', via=link)
    assert (started.returncode, started.stdout.strip()) == (0, 'started x86_64')


@pytest.mark.skipif(os.name == 'nt', reason='a POSIX shell script')
def test_the_start_script_says_why_it_cannot_start(tmp_path):
    top = _download(tmp_path, chips=('x86_64',))
    old = _start(top, tmp_path, 'x86_64', '2.31')
    assert old.returncode == 1 and 'needs glibc 2.34 or newer' in old.stderr and '2.31' in old.stderr
    assert old.stdout == ''
    arm_old = _start(top, tmp_path, 'aarch64', '2.36')
    assert arm_old.returncode == 1 and 'needs glibc 2.39 or newer' in arm_old.stderr
    other_library = _start(top, tmp_path, 'x86_64', None)
    assert other_library.returncode == 1 and 'GNU C library' in other_library.stderr
    other_chip = _start(top, tmp_path, 'riscv64', '2.40')
    assert other_chip.returncode == 1 and 'riscv64' in other_chip.stderr
    missing = _start(top, tmp_path, 'aarch64', '2.41')
    assert missing.returncode == 1 and 'aarch64 copy' in missing.stderr and 'Unpack the whole download' in missing.stderr


def test_what_people_read_is_plain():
    for text in (lp.readme('8.0.5'), lp.start_script('8.0.5')):
        assert '\u2014' not in text and '\u2013' not in text
        assert text.isascii()
    note = lp.readme('8.0.5')
    for expected in ('Project-Memory-8.0.5-Linux.tar.gz', 'Project-Memory-8.0.5-Linux/project-memory-setup',
                     'glibc 2.34 or newer', 'glibc 2.39 or newer', '~/.local/share/Project Memory', 'Go back'):
        assert expected in note
    assert max(len(line) for line in note.splitlines()) <= 100


# ------------------------------------------------------------------------------------------------ system libraries
def test_strip_takes_out_the_system_libraries_only(tmp_path):
    internal = tmp_path / '_internal'
    kept = ['libxcb-cursor.so.0', 'libxcb-icccm.so.4', 'libxkbcommon.so.0', 'libxkbcommon-x11.so.0',
            'libpython3.13.so.1.0', 'PySide6/Qt/lib/libQt6Core.so.6', 'PySide6/Qt/lib/libicui18n.so.73',
            'PySide6/Qt/plugins/platforms/libqxcb.so', 'runtime/python/lib/libz.so.1', 'runtime/python/bin/python3.13',
            'libzstd_helper.txt', 'base_library.zip']
    removed = ['libstdc++.so.6', 'libgcc_s.so.1', 'libfontconfig.so.1', 'libfreetype.so.6', 'libglib-2.0.so.0',
               'libdbus-1.so.3', 'libz.so.1', 'libxcb.so.1', 'libX11.so.6', 'libEGL.so.1', 'libwayland-client.so.0',
               'libgtk-3.so.0', 'libpcre2-8.so.0', 'libharfbuzz.so.0']
    for name in kept + removed:
        path = internal / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'x')
    (internal / 'libGL.so').symlink_to('libGL.so.1')
    (internal / 'libGL.so.1').write_bytes(b'x')
    result = lp.strip(internal)
    assert sorted(result) == sorted(removed + ['libGL.so', 'libGL.so.1'])
    for name in kept:
        assert (internal / name).is_file(), name
    for name in removed:
        assert not (internal / name).exists(), name


# ------------------------------------------------------------------------------------------------ the C library check
def _elf(needs, needed=()):
    """A minimal 64-bit little-endian ELF file whose .gnu.version_r asks the given {library: [versions]} and whose
    .dynamic section loads the libraries named in needed."""
    strings = bytearray(b'\0')
    offsets = {}
    for text in [*needed, *(text for library, versions in needs.items() for text in [library, *versions])]:
        if text not in offsets:
            offsets[text] = len(strings)
            strings += text.encode() + b'\0'
    records = bytearray()
    libraries = list(needs.items())
    for index, (library, versions) in enumerate(libraries):
        size = 16 + 16 * len(versions)
        following = size if index + 1 < len(libraries) else 0
        records += struct.pack('<HHIII', 1, len(versions), offsets[library], 16, following)
        for number, version in enumerate(versions):
            after = 16 if number + 1 < len(versions) else 0
            records += struct.pack('<IHHII', 0, 0, number + 2, offsets[version], after)
    dynamic = b''.join(struct.pack('<qQ', 1, offsets[name]) for name in needed) + struct.pack('<qQ', 0, 0)
    head_size = 64
    strings_at = head_size
    records_at = strings_at + len(strings)
    dynamic_at = records_at + len(records)
    table_at = dynamic_at + len(dynamic)
    head = bytearray(b'\x7fELF' + bytes([2, 1, 1]) + bytes(9))
    head += struct.pack('<HHIQQQIHHHHHH', 3, 62, 1, 0, 0, table_at, 0, 64, 0, 0, 64, 4, 1)
    sections = struct.pack('<IIQQQQIIQQ', 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    sections += struct.pack('<IIQQQQIIQQ', 0, 3, 0, 0, strings_at, len(strings), 0, 0, 1, 0)
    sections += struct.pack('<IIQQQQIIQQ', 0, 0x6ffffffe, 2, 0, records_at, len(records), 1, len(libraries), 4, 0)
    sections += struct.pack('<IIQQQQIIQQ', 0, 6, 3, 0, dynamic_at, len(dynamic), 1, 0, 8, 16)
    return bytes(head) + bytes(strings) + bytes(records) + dynamic + sections


def test_the_symbol_versions_of_an_elf_file_are_read(tmp_path):
    library = tmp_path / 'libsample.so.1'
    library.write_bytes(_elf({'libc.so.6': ['GLIBC_2.34', 'GLIBC_2.17'], 'libstdc++.so.6': ['GLIBCXX_3.4.29']}))
    assert lp.elf_versions(library) == {'GLIBC_2.34', 'GLIBC_2.17', 'GLIBCXX_3.4.29'}
    text = tmp_path / 'notes.txt'
    text.write_text('not a program')
    assert lp.elf_versions(text) is None
    report = lp.glibc_report(tmp_path, 'linux-x64')
    assert (report['glibc'], report['glibc_needed_by'], report['glibcxx'], report['elf_files']) == \
        ('2.34', 'libsample.so.1', '3.4.29', 1)
    assert report['within_floor'] is True and report['floor'] == '2.34'


def test_the_libraries_each_computer_must_have_are_named(tmp_path):
    program = tmp_path / 'program'
    program.write_bytes(_elf({'libc.so.6': ['GLIBC_2.17']}, needed=['libQt6Core.so.6', 'libGL.so.1', 'libc.so.6']))
    (tmp_path / 'lib').mkdir()
    (tmp_path / 'lib' / 'libQt6Core.so.6').write_bytes(
        _elf({'libc.so.6': ['GLIBC_2.28']}, needed=['libglib-2.0.so.0', 'libc.so.6']))
    assert lp.elf_needed(program) == ['libQt6Core.so.6', 'libGL.so.1', 'libc.so.6']
    text = tmp_path / 'notes.txt'
    text.write_text('not a program')
    assert lp.elf_needed(text) is None
    report = lp.glibc_report(tmp_path, 'linux-x64')
    assert report['system_libraries'] == ['libGL.so.1', 'libc.so.6', 'libglib-2.0.so.0']
    assert (report['glibc'], report['glibc_needed_by'], report['elf_files']) == ('2.28', 'lib/libQt6Core.so.6', 2)


def test_a_build_that_needs_a_newer_c_library_is_over_its_floor(tmp_path):
    (tmp_path / 'libnew.so').write_bytes(_elf({'libc.so.6': ['GLIBC_2.35', 'GLIBC_PRIVATE']}))
    assert lp.glibc_report(tmp_path, 'linux-x64')['within_floor'] is False
    assert lp.glibc_report(tmp_path, 'linux-arm64')['within_floor'] is True
    (tmp_path / 'librelr.so').write_bytes(_elf({'libc.so.6': ['GLIBC_ABI_DT_RELR', 'GLIBC_2.17']}))
    report = lp.glibc_report(tmp_path, 'linux-arm64')
    assert (report['glibc'], report['glibc_needed_by']) == ('2.36', 'librelr.so')


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='reads a real program of this Linux')
def test_a_real_program_of_this_linux_names_its_glibc_versions():
    versions = lp.elf_versions(Path(sys.executable).resolve())
    assert versions is not None and any(v.startswith('GLIBC_2.') for v in versions)


# ------------------------------------------------------------------------------------------------ archives
def _tree(folder):
    (folder / 'sub').mkdir(parents=True)
    program = folder / 'program'
    program.write_text('#!/bin/sh\necho hi\n')
    program.chmod(0o755)
    (folder / 'sub' / 'data.txt').write_text('data')
    (folder / 'sub' / 'data.txt').chmod(0o600)
    (folder / 'link').symlink_to('sub/data.txt')


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permissions and links')
def test_an_archive_is_the_same_bytes_for_the_same_input_and_keeps_links_and_modes(tmp_path):
    _tree(tmp_path / 'tree')
    first = lp.write_tar(tmp_path / 'first.tar.gz', [(tmp_path / 'tree', 'Top')])
    os.utime(tmp_path / 'tree' / 'program', (1_000_000_000, 1_000_000_000))
    second = lp.write_tar(tmp_path / 'second.tar.gz', [(tmp_path / 'tree', 'Top')])
    assert first.read_bytes() == second.read_bytes()
    with tarfile.open(first) as archive:
        members = {m.name: m for m in archive.getmembers()}
    assert list(members) == ['Top', 'Top/link', 'Top/program', 'Top/sub', 'Top/sub/data.txt']
    assert members['Top/program'].mode == 0o755 and members['Top/sub/data.txt'].mode == 0o644
    assert members['Top/link'].issym() and members['Top/link'].linkname == 'sub/data.txt'
    assert {(m.uid, m.gid, m.mtime) for m in members.values()} == {(0, 0, lp.ARCHIVE_TIME)}


def _chip_build(folder, key, version='8.0.5', ok=True, within=True):
    folder.mkdir(parents=True)
    built = folder / 'built' / lp.PROGRAM
    (built / '_internal').mkdir(parents=True)
    program = built / lp.PROGRAM
    program.write_text('#!/bin/sh\necho started\n')
    program.chmod(0o755)
    (built / '_internal' / 'payload.txt').write_text(key)
    archive = lp.write_tar(folder / f'Project-Memory-{version}-{key}-candidate.tar.gz', [(built, lp.PROGRAM)])
    report = {'product_version': version, 'archive': archive.name, 'archive_sha256': lp.sha(archive),
              'frozen_self_test': {'ok': ok},
              'linux': {'key': key, 'chip': lp.CHIPS[key], 'removed_system_libraries': ['libstdc++.so.6'],
                        'glibc': {'glibc': '2.34', 'within_floor': within}}}
    path = folder / 'BUILD-REPORT.json'
    path.write_text(json.dumps(report))
    return path


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permissions and links')
def test_both_chips_become_one_download(tmp_path):
    from pmsetup import rollback
    from pmsetup.system import Locations
    x64 = _chip_build(tmp_path / 'x64', 'linux-x64')
    arm = _chip_build(tmp_path / 'arm', 'linux-arm64')
    result = lp.combine([arm, x64], tmp_path / 'out')
    archive = tmp_path / 'out' / 'Project-Memory-8.0.5-Linux.tar.gz'
    assert result['archive'] == archive.name and result['archive_sha256'] == lp.sha(archive)
    assert json.loads((tmp_path / 'out' / 'LINUX-PACKAGE.json').read_text()) == result
    assert set(result['chips']) == {'x86_64', 'aarch64'}
    unpacked = tmp_path / 'Downloads'
    with tarfile.open(archive) as source:
        source.extractall(unpacked, filter='tar')
    top = unpacked / 'Project-Memory-8.0.5-Linux'
    assert sorted(p.name for p in top.iterdir()) == sorted([lp.START, lp.NAME, 'aarch64', 'x86_64'])
    assert os.access(top / lp.START, os.X_OK) and not os.access(top / lp.NAME, os.X_OK)
    for chip, key in (('x86_64', 'linux-x64'), ('aarch64', 'linux-arm64')):
        program = top / chip / lp.PROGRAM / lp.PROGRAM
        assert os.access(program, os.X_OK)
        assert (program.parent / '_internal' / 'payload.txt').read_text() == key
        # setup_copy.running_copy: the frozen program's folder, its chip folder, then the download's folder.
        assert (program.parent.parent.parent / lp.START).is_file()
    # Go back finds the unpacked download in Downloads and starts its script.
    home = tmp_path
    loc = Locations('Linux', home, home / '.local/share/Project Memory', ROOT)
    assert rollback.find_setup(loc, '8.0.5', roots=[unpacked]) == top / lp.START


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permissions and links')
def test_a_download_needs_two_good_builds(tmp_path):
    x64 = _chip_build(tmp_path / 'x64', 'linux-x64')
    with pytest.raises(SystemExit, match='Both chips'):
        lp.combine([x64], tmp_path / 'out')
    twice = _chip_build(tmp_path / 'x64b', 'linux-x64')
    with pytest.raises(SystemExit, match='one build per chip'):
        lp.combine([x64, twice], tmp_path / 'out')
    failed = _chip_build(tmp_path / 'arm-failed', 'linux-arm64', ok=False)
    with pytest.raises(SystemExit, match='did not pass'):
        lp.combine([x64, failed], tmp_path / 'out')
    over = _chip_build(tmp_path / 'arm-over', 'linux-arm64', within=False)
    with pytest.raises(SystemExit, match='did not pass'):
        lp.combine([x64, over], tmp_path / 'out')
    changed = _chip_build(tmp_path / 'arm-changed', 'linux-arm64')
    report = json.loads(changed.read_text())
    with open(changed.parent / report['archive'], 'ab') as archive:
        archive.write(b'x')
    with pytest.raises(SystemExit, match='not the archive'):
        lp.combine([x64, changed], tmp_path / 'out')
    older = _chip_build(tmp_path / 'arm-older', 'linux-arm64', version='8.0.4')
    with pytest.raises(SystemExit, match='different versions'):
        lp.combine([x64, older], tmp_path / 'out')
    assert not (tmp_path / 'out' / 'Project-Memory-8.0.5-Linux.tar.gz').exists()
