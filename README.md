<p align="center"><img src="docs/images/cover.jpg" alt="Project Memory Engine: a glass globe full of small lights" width="100%"></p>

# Project Memory Engine

**Your AI forgets everything the moment you open a new chat. This gives it a memory.**

One memory for Claude Code, Codex, Cowork and OpenClaw. It lives in your project's folder, on your own computer. Free and open
source, for Mac, Windows and Linux.

[Get it](#get-it) · [Does it help?](#does-it-help) · [How it works](docs/HOW-IT-WORKS.md) · [System card](docs/SYSTEM-CARD.md) · [Technical specification](docs/Project-Memory-Engine-Technical-Specification.pdf) · [Build it yourself](docs/BUILDING.md) · [User guide](setup/docs/USER-GUIDE.md)

## What it does

- **Tell it once.** Say "invoices go out on the 1st" in Codex on Monday. On Thursday, in a new chat, Claude Code knows.
- **It survives compaction.** When a chat is full, the app squeezes it into a summary and details vanish. The engine saves
  checkpoints while the AI works. Afterwards a recovery card says which job it was, a recovery package brings back your request, your
  rules and the last checkpoint, and the AI [carries on where it stopped](docs/SYSTEM-CARD.md#continuity-what-happens-when-a-chat-is-full).
- **Switch apps in the middle of a job.** Stop in Codex, go on in Claude Code, or the other way round, even if you never opened a chat
  there before. It is the same memory.
- **You stay in charge.** A rule or a decision your AI proposes counts only after you accept it. Every memory can be read,
  corrected, deleted and put back.
- **You can look inside.** In the control panel every project is a globe: your rules at the core, everything it learnt around them.
- **It stays with you.** No account, no cloud copy, no usage statistics. The search model runs on your computer too. Only what a chat
  reads from the memory goes to that chat's AI, like any file you show it.

<p align="center"><img src="docs/images/panel.jpg" alt="The control panel, with made-up projects: inside a globe stand the rules that always apply, the checkpoints around them, and on the glass what is kept for good" width="100%"></p>

## Does it help?

25 questions about one real project, each asked in a brand new chat, on 23 December 2026. Same models, same files; only one side
had the memory.

| Right answers, of 25 | With the engine | Without |
|---|---:|---:|
| Claude Opus 5.6, in Claude Code | 25 | 18 |
| Claude Sonnet 5.6, in Claude Code | 25 | 17½ |
| GPT-6.3 Astra, in Codex | 24 | 17½ |

Six of the answers are in no file at all, because they only ever came up in a chat. With the engine all three models gave 6 of 6,
without it 0 of 6.

[All the numbers](docs/SYSTEM-CARD.md#how-it-was-tested), by kind of question.

**The fine print.** One project, 25 questions, one try each, marked by the AI that helps to build this. One point more or less is
luck; six against none is not. And remembering isn't free: a chat reads its memory before it answers, so the 25 chats cost 1.6
times (Opus) to 1.9 times (Sonnet) as much as those without.

## Get it

Copy one line, paste it and press Enter. It downloads the right file, checks that it's the original and opens Setup. It needs no
password. The lines are longer than their boxes, so copy them with the button at the right end.

**Mac and Linux**, in the Terminal app:

    curl -fsSL https://github.com/synapsemalta/project-memory-engine/releases/latest/download/install.sh | sh

**Windows**, in PowerShell (it's in the Start menu):

    irm https://github.com/synapsemalta/project-memory-engine/releases/latest/download/install.ps1 | iex

You can read them first: [install.sh](install.sh), [install.ps1](install.ps1). Or tell your Claude Code or Codex to install Project
Memory from this page.

In Setup, tick your apps, add a project folder and press **Install / update**. Open a new chat in that folder and tell it something
worth keeping.

**What it runs on:** a Mac with Apple silicon (M1 or newer) and macOS 14 or newer; Windows 10 or 11, 64-bit; a Linux with a desktop
and glibc 2.34 or newer (ARM: 2.39).

<details>
<summary><b>Rather download it yourself?</b></summary>

The files are on the [Releases page](https://github.com/synapsemalta/project-memory-engine/releases/latest), and `SHA256SUMS.txt` beside
them holds their fingerprints. They are not signed with a paid Apple or Microsoft certificate, so your computer warns you about a
file that came with the browser:

- **Mac** (`Project-Memory-8.3.1-Mac.zip`): unzip it in your Downloads folder. `READ ME FIRST - Mac.txt` beside the app has one line
  to paste into Terminal; after that the app opens like any other. (Without Terminal: try to open the app, then System Settings,
  Privacy & Security, "Open Anyway".)
- **Windows** (`Project-Memory-8.3.1-Windows-Setup.exe`): SmartScreen says "Windows protected your PC". Click "More info", then "Run
  anyway".
- **Linux** (`Project-Memory-8.3.1-Linux.tar.gz`): no warning. Unpack it and start `project-memory-setup` in the folder.

</details>

One thing neither way changes: some Windows 11 PCs have Smart App Control on. It blocks programs that are new to Windows and not signed
with a paid certificate, so Project Memory can't be installed there yet.

### What works where

| | Mac | Windows | Linux |
|---|:-:|:-:|:-:|
| Claude Code | ✓ | ✓ | ✓ |
| Codex | ✓ | ✓ | ✓ |
| Cowork (Claude desktop) | ✓ | ✓ | |
| OpenClaw | ✓ | built in, not tried yet | |

Earlier versions have been in daily use on a Mac for months. The Windows and Linux versions passed their tests on hosted
machines, and nobody has worked with them for a day yet. If you try one, please [tell us how it went](https://github.com/synapsemalta/project-memory-engine/issues).

Uninstalling (in Setup) takes out what Setup added and leaves every project's memory where it is.

## Build it yourself

Every file is in this repository once. One command puts the packages together and compares them with the released ones, another
looks into a downloaded app and compares it with this source:

    python3 tools/assemble.py --check
    python3 tools/assemble.py --compare ~/Downloads/"Project Memory Setup"

| Folder | What is in it |
|---|---|
| `engine/` | The memory engine. This is the Mac version, and Windows and Linux build on it |
| `engine-windows/`, `engine-linux/` | Only the files that are different there |
| `setup/` | The Setup app for Mac and Windows, with the server of the control panel |
| `setup-linux/` | Only the files that are different on Linux |
| `panel/` | The page of the control panel |
| `docs/` | How it works, the system card, the technical specification, and how to build it |
| `tools/` | Puts the packages together and runs the tests |

[docs/BUILDING.md](docs/BUILDING.md) says how to build the app from there and how to run the tests. Ideas, faults
and changes are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). For a security problem, please read [SECURITY.md](SECURITY.md) first.

## Licence and names

Copyright 2026 Synapse Malta (Liam Debono). Licensed under the [Apache License, Version 2.0](LICENSE): you may use it, change it
and pass it on, also in something you sell, as long as the licence and the [NOTICE](NOTICE) go with it. Parts made by others keep
their own licences, listed in the [third-party notices](setup/docs/THIRD-PARTY-NOTICES.md).

The names Project Memory, Project Memory Engine and Synapse Malta and the logo stand for the original and its maker. The licence
covers the code, not these names. You may say that your work is based on Project Memory. Please don't name your product Project
Memory, and don't suggest that it is the official version or that Synapse Malta stands behind it.

Codex, ChatGPT, Claude, Claude Code, Cowork and OpenClaw belong to their owners. This project is not connected to them.
