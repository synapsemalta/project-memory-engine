# Project Memory Setup

The app that installs Project Memory, sets up projects and keeps them up to date, on Mac, Windows and Linux. It carries the
memory engine, the control panel and a private Python, so a person needs nothing else.

What it does and what every page means: docs/USER-GUIDE.md. Licence: docs/TERMS-OF-USE.md (the Apache License 2.0, in plain
words and in full), docs/NOTICE.txt, and docs/THIRD-PARTY-NOTICES.md for the parts made by others.

## What is where

- `main.py` starts the app. `pmsetup/` holds its pages and everything they do.
- `hook.py`, `statusline.py` and `watch_service.py` run beside the AI apps, `panel.py` serves the control panel on this
  computer only, and `panel/` is the page it shows (built from its own source).
- `cowork-server/`, `search-server/`, `cowork-bridge/` and `openclaw-plugin/` connect the apps.
- `payloads/` holds the packed engine for Mac and Linux and the one for Windows. `release.json` pins them, the private Python
  and Ollama, each with its fingerprint.
- `core_acceptance.py` runs the engine's own checks on temporary projects before an installation counts.

## Building the app

Python 3.13 is needed. In a private environment:

    python -m pip install -r requirements-build.txt
    python tools/build.py

`tools/build.py` fetches the pinned Python, checks its fingerprint, builds the app into `dist/`, and starts it once in a
temporary folder to check that it carries the right engine. On a Mac, BUILD-SETUP-APP.command beside this folder does both
steps with a double-click.

The result is not signed with an Apple or Microsoft certificate. Uninstalling never deletes a project's memory.
