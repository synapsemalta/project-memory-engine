# Building and testing

## What is where

Every file is in this repository once.

| Folder | What it holds |
|---|---|
| `engine/` | The memory engine as Mac and Linux get it. The scripts are in `codex-skills-folder/project-memory/scripts`, the tests in `release-tests`, what every call does in `codex-skills-folder/project-memory/references/API-8.3.1.md`. |
| `engine-windows/`, `engine-linux/` | Only the files that differ there or exist only there. `REMOVED.txt` names those Windows does not get. |
| `setup/`, `setup-linux/` | The Setup app (Python, Qt), the server of the control panel and the connections to the AI apps; for Linux again only what differs. |
| `panel/` | The control panel's page: plain JavaScript, WebGL and CSS, without a framework. `build.py` joins its parts. |
| `install.sh`, `install.ps1` | The one-line install for Mac and Linux, and for Windows: fetch the file of the release, compare its fingerprint with the one in the script, open Setup. |
| `tools/` | `assemble.py` puts the packages together, `test.py` runs the tests, `release.json` and `released.json` describe the released packages. |

An installed Project Memory has the engine's scripts in five places, because each app loads its own copy. `tools/assemble.py`
makes those copies, so here you change a file in one place only. A change in `engine/` that Windows needs as well goes into the
file of the same name in `engine-windows/`, if there is one.

## Putting the packages together

    python3 tools/assemble.py            # into build/, a few seconds; Python 3.11 or newer, nothing else
    python3 tools/assemble.py --check    # and compares every file with the released ones

Without a change of yours, `--check` says that all files are the released ones.

## Was the download made from this source?

    python3 tools/assemble.py --compare ~/Downloads/"Project Memory Setup"

Give it the folder with the downloaded app: on a Mac or on Linux the unpacked folder, on Windows the folder where Setup is
installed (`%LOCALAPPDATA%\Programs\Project Memory Setup`). It compares every file of Project Memory in there with this source:
the engine for each system, the control panel, Setup's programs. It can't look into the copy that Setup's window runs from,
because that one is packed together with Python, nor into the parts made by others (Python, Qt).

## Building the app

It needs Python 3.13. On each system the app is built on that system.

    python3.13 -m venv .venv
    .venv/bin/python -m pip install -r setup/requirements-build.txt pytest-timeout
    .venv/bin/python tools/assemble.py
    cd build/application
    ../../.venv/bin/python tools/build.py

(On Windows: `.venv\Scripts\python`.) `tools/build.py` fetches the pinned private Python and checks its fingerprint, builds the app
into `build/application/dist`, and starts it once in a temporary folder to see that it carries the right engine. On Windows it also
makes the installer when [Inno Setup 6](https://jrsoftware.org/isinfo.php) is there, signed with a certificate it makes for itself.
If you publish a changed version, please give it a name and an icon of its own (`setup/tools/app-icon.icns` and `.ico`).

On a Mac, `tools/BUILD-SETUP-APP.command` does the same with a double-click, in the folder `--check` makes
(`build/Project_Memory_8.3.1_Setup_Build`).

## Tests

    .venv/bin/python tools/test.py engine release-tests/test_continuity_core.py
    .venv/bin/python tools/test.py setup tests/test_help_menu_674.py
    .venv/bin/python tools/test.py panel

Without a file name all tests of that part run: about 1,750 for Setup (10 minutes) and about 5,000 for the engine (about two hours
one after the other). The control panel is tested in a real browser, in 48 steps; that needs Node.js and Playwright with Chromium.

Every run gets its own packages and its own home folder. Tests never touch your projects, your settings or a memory you use. Some
tests are skipped: those that need another system or older releases. The tests of Codex's own hook review talk to a real Codex
program, which `tools/test.py codex` fetches once; without it they are left out.

A few tests give a step a fixed time and can fail on a busy computer. Run such a file again by itself before you look for a fault.

## Before you send a change

- The tests of the part you touched pass, and a corrected fault has a test that failed before.
- `python3 tools/assemble.py --check` names exactly the files you meant to change.
- New files that are yours start with the two licence lines ([CONTRIBUTING.md](../CONTRIBUTING.md)).
