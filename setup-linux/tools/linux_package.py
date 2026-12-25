# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.5 for Linux: how Project Memory Setup is packed for Linux.

One download for every Linux and both chips: Project-Memory-<version>-Linux.tar.gz unpacks to one folder holding
the start script (project-memory-setup, which picks the copy for this computer's chip and checks its C library),
the note people read first, and the program built once per chip (x86_64/ and aarch64/, each the PyInstaller folder
"Project Memory Setup" with Setup's own Python inside).

tools/build.py uses strip(), glibc_report() and write_tar() when it builds on Linux. The machine that holds both
chips' builds runs
    python tools/linux_package.py combine <x86_64 BUILD-REPORT.json> <aarch64 BUILD-REPORT.json> <output folder>
which checks both builds and writes the download and LINUX-PACKAGE.json beside it. Plain words in what people read,
no em dashes.
"""
from __future__ import annotations
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import sys
import tarfile
import tempfile

NAME = 'READ ME FIRST - Linux.txt'
START = 'project-memory-setup'          # pmsetup/rollback.py LINUX_START and setup_copy.running_copy use this name
PROGRAM = 'Project Memory Setup'
CHIPS = {'linux-x64': 'x86_64', 'linux-arm64': 'aarch64'}
# The oldest GNU C library each chip's copy runs on. PySide6 6.10.2's Linux wheels need glibc 2.34 (x86_64) and 2.39
# (aarch64); a build whose files ask for more fails here, so the start script and the note never promise too much.
GLIBC_FLOOR = {'linux-x64': (2, 34), 'linux-arm64': (2, 39)}
ARCHIVE_TIME = 1797984000               # 23 Dec 2026 00:00 UTC, the 8.3.0 sealing day: the same input, the same bytes
# Libraries every Linux desktop has, which must come from the computer itself and never from the build machine: the
# C library, the compiler's runtime (a desktop's graphics driver can need a newer one than a bundled copy), graphics,
# the core X11 and Wayland client libraries, fonts, GLib, D-Bus, GTK and their own helpers. A copy from the build
# machine would load first (the program's folder leads the library search) and clash with the system's own versions.
# The xcb utility libraries and xkbcommon stay bundled: Qt needs them and many desktops lack one of them.
SYSTEM_LIBRARIES = re.compile(r'''^(?:
    ld-linux[\w.-]*|libc|libm|libdl|libpthread|librt|libutil|libresolv|libnsl|libanl|libmvec|libcrypt
  | libBrokenLocale|libthread_db|libnss_\w+
  | libstdc\+\+|libgcc_s
  | libGL|libEGL|libGLX|libGLdispatch|libOpenGL|libGLESv1_CM|libGLESv2|libglapi|libdrm|libgbm|libepoxy
  | libX11|libX11-xcb|libxcb|libxcb-dri2|libxcb-dri3|libxcb-glx|libxcb-present|libXau|libXdmcp|libXext
  | libXrender|libXi|libXfixes|libXcursor|libXrandr|libXinerama|libXcomposite|libXdamage|libICE|libSM
  | libwayland-client|libwayland-cursor|libwayland-egl|libwayland-server
  | libfontconfig|libfreetype|libharfbuzz|libgraphite2|libexpat|libpng16|libbz2|libbrotlicommon|libbrotlidec
  | libglib-2\.0|libgobject-2\.0|libgio-2\.0|libgmodule-2\.0|libgthread-2\.0|libpcre|libpcre2-8|libffi
  | libmount|libblkid|libselinux|libuuid
  | libdbus-1|libsystemd|libcap|libgcrypt|libgpg-error|liblzma|liblz4|libzstd|libz
  | libgtk-3|libgdk-3|libgdk_pixbuf-2\.0|libcairo|libcairo-gobject|libpango-1\.0|libpangocairo-1\.0
  | libpangoft2-1\.0|libatk-1\.0|libatk-bridge-2\.0|libatspi|libfribidi|libthai|libdatrie|libpixman-1
  | libasound|libcom_err|libp11-kit|libusb-1\.0|libkrb5\w*|libgssapi_krb5|libk5crypto|libkeyutils
)\.so(?:\.\d+)*$''', re.X)


# ------------------------------------------------------------------------------------------------ what people read
def folder_name(version):
    return f'Project-Memory-{version}-Linux'


def archive_name(version):
    return folder_name(version) + '.tar.gz'


def start_script(version):
    floor = {chip: '.'.join(map(str, GLIBC_FLOOR[key])) for key, chip in CHIPS.items()}
    return f'''#!/bin/sh
# Starts Project Memory Setup {version} for Linux: the copy for this computer's chip, from this folder.
self=$(readlink -f -- "$0" 2>/dev/null) || self=$0
here=$(CDPATH= cd -- "$(dirname -- "$self")" && pwd -P) || exit 1
case "$(uname -m)" in
    x86_64|amd64) chip=x86_64; need={floor['x86_64']} ;;
    aarch64|arm64) chip=aarch64; need={floor['aarch64']} ;;
    *) echo "Project Memory Setup runs on 64-bit Intel or AMD (x86_64) and ARM (aarch64) computers. This one is $(uname -m)." >&2
       exit 1 ;;
esac
have=$(getconf GNU_LIBC_VERSION 2>/dev/null | sed -n 's/^glibc //p')
if [ -z "$have" ]; then
    echo "Project Memory Setup needs a Linux with the GNU C library (glibc), as Ubuntu, Debian, Fedora, Arch and openSUSE have." >&2
    exit 1
fi
if [ "$(printf '%s\\n%s\\n' "$need" "$have" | sort -t. -k1,1n -k2,2n | head -n 1)" != "$need" ]; then
    echo "Project Memory Setup needs glibc $need or newer on this computer, which has glibc $have. See \\"{NAME}\\"." >&2
    exit 1
fi
program="$here/$chip/{PROGRAM}/{PROGRAM}"
if [ ! -x "$program" ]; then
    echo "The $chip copy of Project Memory Setup is missing from $here. Unpack the whole download again." >&2
    exit 1
fi
exec "$program" "$@"
'''


def readme(version):
    title = f'READ ME FIRST: Project Memory Setup {version} for Linux'
    folder, archive = folder_name(version), archive_name(version)
    x64, arm = ('.'.join(map(str, GLIBC_FLOOR[key])) for key in ('linux-x64', 'linux-arm64'))
    return title + '\n' + '=' * len(title) + f'''

Project Memory Setup installs Project Memory for Claude Code and for Codex (the command line app)
on this computer, for your own account. It needs no administrator password.

This one download works on 64-bit Intel and AMD computers (x86_64) and on 64-bit ARM computers
(aarch64). The start script picks the right copy by itself.


Which Linux it runs on
----------------------

Setup needs a Linux with a desktop (X11 or Wayland) and the GNU C library (glibc):

- Intel or AMD: glibc {x64} or newer. For example Ubuntu 22.04 or newer, Linux Mint 21 or newer,
  Debian 12 or newer, Fedora, AlmaLinux, Rocky Linux or Red Hat Enterprise Linux 9 or newer,
  Arch Linux and openSUSE Tumbleweed.
- ARM: glibc {arm} or newer. For example Ubuntu 24.04 or newer, Debian 13 or newer and Fedora 40
  or newer.

To see which glibc your computer has, run this line in a terminal:

   getconf GNU_LIBC_VERSION


Starting Setup
--------------

1. Unpack the download in your Downloads folder. In a terminal:

   cd ~/Downloads
   tar -xzf {archive}

   Or right-click the file in your file manager and choose Extract Here. You get a folder called
   "{folder}" with this note inside.

2. Start Setup:

   ~/Downloads/{folder}/{START}

   Some file managers also start it when you double-click "{START}" (choose Run if
   yours asks).

3. Choose your projects and press Install / update.

Keep the unpacked folder in Downloads, on your Desktop or in Documents. If you ever want to come
back to this version, Setup's Go back page looks for it there.


What Setup adds to this computer
--------------------------------

- Its own folder, ~/.local/share/Project Memory: the engine, its own copy of Python and, if you
  turn it on, the search model.
- Small helpers that start when you log in (the background watcher and, if you use it, the search
  model): systemd user services, or autostart entries where your session does not use systemd.
- A Project Memory icon that opens the control panel, in your apps menu and on your desktop.
- In each project you choose: a project_memory folder and the settings that connect Claude Code
  and Codex to it.

Setup's Uninstall page removes what Setup added.


Not on Linux yet
----------------

Cowork and the Claude desktop app's connectors (the Claude desktop app has no Linux version),
OpenClaw, and search for other apps.


If Setup does not start
-----------------------

Start it from a terminal as in step 2: the terminal shows the reason.

- "needs glibc ... or newer": this Linux is older than the ones listed above.
- "needs a Linux with the GNU C library": some Linux versions, such as Alpine, use another C
  library. Setup does not run there.
'''


# ------------------------------------------------------------------------------------------------ what a build holds
def strip(internal):
    """Remove the system libraries the freezer collected from the build machine (SYSTEM_LIBRARIES) from a built
    program's _internal folder. Setup's own Python (runtime/) is never touched. Returns what was removed."""
    internal = Path(internal)
    removed = []
    for path in sorted(internal.rglob('*')):
        relative = path.relative_to(internal)
        if relative.parts[0] == 'runtime' or not (path.is_file() or path.is_symlink()):
            continue
        if SYSTEM_LIBRARIES.match(path.name):
            removed.append(relative.as_posix())
            path.unlink()
    return removed


def _sections(stream):
    """The section table of a 64-bit little-endian ELF file, as (name, type, flags, address, offset, size, link,
    info, alignment, entry size) tuples; None when the file is no such ELF file."""
    head = stream.read(64)
    if len(head) < 64 or head[:4] != b'\x7fELF' or head[4] != 2 or head[5] != 1:
        return None
    (offset,) = struct.unpack_from('<Q', head, 0x28)
    size, count, _ = struct.unpack_from('<HHH', head, 0x3A)
    if not offset or size != 64 or not count:
        return []
    stream.seek(offset)
    table = stream.read(size * count)
    return [struct.unpack_from('<IIQQQQIIQQ', table, index * 64) for index in range(count)]


def elf_needed(path):
    """The libraries a 64-bit little-endian ELF file loads by name (its DT_NEEDED entries), in order; None when
    the file is no such ELF file."""
    with open(path, 'rb') as stream:
        sections = _sections(stream)
        if sections is None:
            return None
        found = []
        for _name, kind, _flags, _address, start, length, link, _info, _align, _entry in sections:
            if kind != 6:                                # SHT_DYNAMIC
                continue
            stream.seek(sections[link][4])
            strings = stream.read(sections[link][5])
            stream.seek(start)
            data = stream.read(length)
            for position in range(0, len(data) - 15, 16):
                tag, value = struct.unpack_from('<qQ', data, position)
                if tag == 0:                             # DT_NULL
                    break
                if tag == 1:                             # DT_NEEDED
                    found.append(strings[value:strings.index(b'\0', value)].decode('ascii', 'replace'))
        return found


def elf_versions(path):
    """The symbol versions a 64-bit little-endian ELF file asks of the libraries it uses (GLIBC_2.34,
    GLIBCXX_3.4.29 and so on): its .gnu.version_r section. None when the file is no such ELF file; an empty set
    when it names none (or carries no section table)."""
    with open(path, 'rb') as stream:
        sections = _sections(stream)
        if sections is None:
            return None
        found = set()
        for _name, kind, _flags, _address, start, length, link, entries, _align, _entry in sections:
            if kind != 0x6ffffffe:                       # SHT_GNU_verneed
                continue
            stream.seek(sections[link][4])
            strings = stream.read(sections[link][5])
            stream.seek(start)
            data = stream.read(length)
            position = 0
            for _ in range(entries):
                _version, needs, _file, aux, following = struct.unpack_from('<HHIII', data, position)
                item = position + aux
                for _ in range(needs):
                    _hash, _flag, _other, name, after = struct.unpack_from('<IHHII', data, item)
                    found.add(strings[name:strings.index(b'\0', name)].decode('ascii', 'replace'))
                    if not after:
                        break
                    item += after
                if not following:
                    break
                position += following
        return found


def _number(text):
    parts = text.split('.')
    return tuple(int(part) for part in parts) if all(part.isdigit() for part in parts) else None


def glibc_report(folder, key):
    """The newest glibc (and libstdc++) symbol version any ELF file in a built program asks for, and the file
    that asks for it. 'within_floor' is False when the build needs a newer glibc than GLIBC_FLOOR[key].
    'system_libraries' names every library the program's files load that the program does not carry: the ones
    each computer must have (its desktop's own)."""
    folder = Path(folder)
    newest = {'GLIBC': ((0,), None), 'GLIBCXX': ((0,), None)}
    elf, unreadable, needed = 0, [], set()
    carried = {p.name for p in folder.rglob('*') if p.is_file() or p.is_symlink()}
    for path in sorted(p for p in folder.rglob('*') if p.is_file() and not p.is_symlink()):
        relative = path.relative_to(folder).as_posix()
        try:
            versions = elf_versions(path)
            needed.update(elf_needed(path) or ())
        except (OSError, struct.error, ValueError, IndexError):
            unreadable.append(relative)
            continue
        if versions is None:
            continue
        elf += 1
        for version in versions:
            family, _, number = version.partition('_')
            # GLIBC_ABI_DT_RELR: packed relocations, which glibc reads from 2.36 on.
            value = (2, 36) if version == 'GLIBC_ABI_DT_RELR' else _number(number)
            if family in newest and value and value > newest[family][0]:
                newest[family] = (value, relative)
    glibc, glibcxx = newest['GLIBC'], newest['GLIBCXX']
    return {'key': key, 'elf_files': elf, 'unreadable': unreadable,
            'glibc': '.'.join(map(str, glibc[0])), 'glibc_needed_by': glibc[1],
            'glibcxx': '.'.join(map(str, glibcxx[0])), 'glibcxx_needed_by': glibcxx[1],
            'floor': '.'.join(map(str, GLIBC_FLOOR[key])), 'within_floor': glibc[0] <= GLIBC_FLOOR[key],
            'system_libraries': sorted(needed - carried)}


# ------------------------------------------------------------------------------------------------ archives
def _members(folder, name):
    """(path, name in the archive) for a folder and everything in it, in name order; links are not followed."""
    yield folder, name
    for root, directories, files in os.walk(folder, followlinks=False):
        directories.sort()
        for entry in sorted(directories + files):
            path = Path(root) / entry
            yield path, name + '/' + path.relative_to(folder).as_posix()


def write_tar(archive, entries):
    """A .tar.gz of [(path, name in the archive)]: folders whole, symbolic links kept as links, owner root, one
    fixed time, permissions as built (executable or not), so the same input gives the same bytes."""
    archive = Path(archive)
    temporary = archive.with_name(archive.name + '.part')

    def normal(info):
        info.uid = info.gid = 0
        info.uname = info.gname = ''
        info.mtime = ARCHIVE_TIME
        if info.isdir():
            info.mode = 0o755
        elif info.isreg():
            info.mode = 0o755 if info.mode & 0o111 else 0o644
        return info
    with open(temporary, 'wb') as raw, gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0, compresslevel=9) as packed, \
            tarfile.open(fileobj=packed, mode='w', format=tarfile.PAX_FORMAT) as tar:
        for path, name in entries:
            path = Path(path)
            for member, member_name in (_members(path, name) if path.is_dir() and not path.is_symlink() else [(path, name)]):
                info = normal(tar.gettarinfo(str(member), arcname=member_name))
                if info.isreg():
                    with open(member, 'rb') as data:
                        tar.addfile(info, data)
                else:
                    tar.addfile(info)
    os.replace(temporary, archive)
    return archive


def sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def combine(reports, output):
    """Check both chips' builds and write the one download, Project-Memory-<version>-Linux.tar.gz, with
    LINUX-PACKAGE.json beside it."""
    output = Path(output)
    chips, version = {}, None
    for report_path in map(Path, reports):
        report = json.loads(report_path.read_text(encoding='utf-8'))
        linux = report.get('linux') or {}
        key = linux.get('key')
        if key not in CHIPS or CHIPS[key] in chips:
            raise SystemExit(f'{report_path}: not one build per chip ({key!r})')
        if version not in (None, report.get('product_version')):
            raise SystemExit('The two builds are of different versions.')
        version = report.get('product_version')
        archive = report_path.parent / report['archive']
        if sha(archive) != report.get('archive_sha256'):
            raise SystemExit(f'{archive} is not the archive its build report names.')
        if not (report.get('frozen_self_test') or {}).get('ok') or not linux.get('glibc', {}).get('within_floor'):
            raise SystemExit(f'{report_path}: the {CHIPS[key]} build did not pass its own checks.')
        chips[CHIPS[key]] = {'key': key, 'archive': archive, 'report': report}
    if set(chips) != set(CHIPS.values()):
        raise SystemExit('Both chips are needed: ' + ', '.join(sorted(CHIPS.values())))
    output.mkdir(parents=True, exist_ok=True)
    folder = folder_name(version)
    with tempfile.TemporaryDirectory(prefix='pm-linux-package-') as scratch:
        top = Path(scratch) / folder
        top.mkdir()
        for chip, item in sorted(chips.items()):
            (top / chip).mkdir()
            with tarfile.open(item['archive'], 'r:gz') as source:
                names = source.getnames()
                if not names or any(not (n == PROGRAM or n.startswith(PROGRAM + '/')) for n in names):
                    raise SystemExit(f'{item["archive"]} does not hold one "{PROGRAM}" folder.')
                source.extractall(top / chip, filter='tar')
            program = top / chip / PROGRAM / PROGRAM
            if not (program.is_file() and os.access(program, os.X_OK)):
                raise SystemExit(f'The {chip} build has no program to start.')
        script = top / START
        script.write_text(start_script(version), encoding='utf-8')
        script.chmod(0o755)
        note = top / NAME
        note.write_text(readme(version), encoding='utf-8')
        note.chmod(0o644)
        archive = write_tar(output / archive_name(version), [(top, folder)])
    result = {'version': version, 'archive': archive.name, 'archive_sha256': sha(archive),
              'archive_bytes': archive.stat().st_size, 'folder': folder, 'start_script': START, 'readme': NAME,
              'chips': {chip: {'key': item['key'], 'build_archive_sha256': item['report']['archive_sha256'],
                               'glibc': item['report']['linux']['glibc'],
                               'system_libraries': item['report']['linux']['glibc'].get('system_libraries', []),
                               'removed_system_libraries': len(item['report']['linux']['removed_system_libraries'])}
                        for chip, item in sorted(chips.items())}}
    (output / 'LINUX-PACKAGE.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    return result


def main(argv):
    if len(argv) == 4 and argv[0] == 'combine':
        print(json.dumps(combine(argv[1:3], argv[3]), indent=1))
    elif len(argv) == 3 and argv[0] == 'glibc':
        print(json.dumps(glibc_report(argv[1], argv[2]), indent=1))
    elif len(argv) == 2 and argv[0] in ('readme', 'start'):
        sys.stdout.write((readme if argv[0] == 'readme' else start_script)(argv[1]))
    else:
        raise SystemExit('usage: linux_package.py combine <x86_64 BUILD-REPORT.json> <aarch64 BUILD-REPORT.json> <output>\n'
                         '       linux_package.py glibc <built program folder> <linux-x64|linux-arm64>\n'
                         '       linux_package.py readme|start <version>')


if __name__ == '__main__':
    main(sys.argv[1:])
