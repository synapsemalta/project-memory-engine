# System card

**Project Memory Engine 8.3.1**, 25 December 2026. What it is, how it works, what it needs, how it was tested and what it can't do.

| | |
|---|---|
| **What it is** | A memory for the AI apps you already use. It is not an AI itself |
| **Works with** | Claude Code, Codex, Cowork (Claude desktop) and OpenClaw, with your own account there |
| **Runs on** | Mac with Apple silicon, Windows 10 and 11, Linux with a desktop |
| **Where the memory is** | In each project's own folder, on your computer |
| **Account, cloud copy, statistics** | None |
| **Licence** | Free and open source, Apache 2.0 |
| **Created by** | Liam Debono, Synapse Malta. Not connected to or endorsed by Anthropic, OpenAI or the makers of OpenClaw |

## What it remembers

| | What it is | How it gets in |
|---|---|---|
| **Always applies** | Your rules and decisions. Every new chat gets them first, in full | The AI proposes one, you accept it |
| **Permanent memory** | Facts, results, open tasks, files worth knowing | The AI saves them while it works |
| **Checkpoints** | Where a job stands: the goal, the step, what is done, what is open | The AI saves one every so often, and when a message matters |
| **Chats** | What was said, word for word | Only if you switch it on for a project |

## Continuity: what happens when a chat is full

Every AI app has this problem. When a chat gets too long, the app squeezes it: the old messages become a summary ("compaction").
Details vanish, and the AI starts to guess. The engine is built around that moment.

<p align="center"><img src="images/continuity.jpg" alt="In steps: checkpoints, the chat is squeezed, the recovery card, the recovery package, and on it goes" width="560"></p>

1. **Checkpoints.** While the AI works, the engine asks it for a short note every so often: the goal, the step it is on, the exact next
   step, what is done, the files, what you asked for, what is open. The engine reads each one back to be sure that it was saved.
2. **The app squeezes the chat.** The engine notices. What the chat had looked up before no longer counts as current.
3. **The recovery card.** A small card comes with the next message. It says which job the chat was on, which request is open, and what
   to read first.
4. **The recovery package.** What matters comes back: your request, your rules in full, and the heart of the last checkpoint. It is kept
   small on purpose, so it doesn't fill the chat again.
5. **A fresh checkpoint.** The AI compares this with your files, saves a new checkpoint and takes the next step.

A chat you clear on purpose gets the card as well. One you close and open again still has its history and goes straight on.

**From one app to another.** The memory belongs to the project, not to the app. Stop in Codex and carry on in Claude Code, or the other
way round. The other app doesn't need a single earlier chat in that project. In the test below, Codex had written every memory; Claude
Code had saved nothing there, and answered 25 of 25.

| | Checkpoints | Recovery card |
|---|---|---|
| **Claude Code, Codex** | asked for while the AI works | comes by itself |
| **OpenClaw** | asked for at the end of a turn | comes by itself |
| **Cowork** | the AI saves them on its own, nothing can ask for them | none: the AI looks its last checkpoint up |

## How it works

Small programs that your AI app starts by itself (hooks) tell each chat which memory is its own, bring the few saved things that fit your
message, and ask for checkpoints. A server on your computer (MCP) gives the AI its calls: search, checkpoint, remember, propose. The
memory itself is two SQLite files. More in [How it works](HOW-IT-WORKS.md).

A search looks for the words and for the meaning, and one question can come in three wordings at once. For the meaning it needs a small
search model, which runs on your computer too. Setup picks one that fits your hardware, and you can choose another.

| Search model | Runs well on | Download | Memory while loaded | Reads 1,000 notes in | English (MTEB) | Many languages (MMTEB) |
|---|---|---:|---:|---:|---:|---:|
| EmbeddingGemma 300M | small computers: under 8 GB, or no graphics chip | 0.34 GB | 0.4 to 0.6 GB | 40 s | 55.7 | 62.5 |
| **Qwen3 Embedding 0.6B**, the usual one | most computers | 0.64 GB | 1.0 to 2.4 GB | 80 s | 61.8 | 64.6 |
| Qwen3 Embedding 4B | 12 GB of memory or more | 2.5 GB | 4.4 GB | 8 min | 68.5 | 69.6 |
| Qwen3 Embedding 8B | 48 GB, or a Mac with a Max or Ultra chip | 4.7 GB | about 7 GB | about 16 min | 69.4 | 70.9 |

Times are from an M1 Pro, the one for 8B is an estimate. Scores are out of 100, from the MTEB results and the makers' tables. On our own
notes (177 questions about four projects) the light model had the right one among the first five 80% of the time, the usual one 71%.
Without any model, search by words still works.

## What it needs

| | |
|---|---|
| **Computer** | A Mac with Apple silicon (M1 or newer) and macOS 14 or newer. Windows 10 or 11, 64-bit. Linux with a desktop and glibc 2.34 or newer (ARM: 2.39) |
| **An AI app** | At least one of the four, with your own account there. The engine uses that app's AI and needs no key |
| **Disk** | 3 GB free on a Mac, 8 GB on Windows and Linux; 1 GB if you leave out the search by meaning |
| **Internet** | For the download and, once, for the search model. After that the engine works without it |

## How it was tested

**Does it help?** 25 questions about one real project, each in a brand new chat, on 23 December 2026. Same models, same files; only one
side had the memory.

| | Opus 5.6<br>with | <br>without | Sonnet 5.6<br>with | <br>without | GPT-6.3 Astra<br>with | <br>without |
|---|---:|---:|---:|---:|---:|---:|
| **All questions** (25) | **25** | 18 | **25** | 17½ | **24** | 17½ |
| Facts no file holds (6) | **6** | 0 | **6** | 0 | **6** | 0 |
| What was done, from old checkpoints (8) | **8** | 4 | **8** | 4 | **7** | 4 |
| Decisions (5) | **5** | 4 | **5** | 4 | **5** | 4 |
| Saved facts and results (7) | **7** | 6 | **7** | 6 | **7** | 6 |
| A related project (2) | **2** | 1 | **2** | ½ | **2** | ½ |
| Asked in other words (8) | **8** | 5½ | **8** | 5 | **7** | 5 |
| Trick questions it should not answer (3) | 3 | 3 | 3 | 3 | 3 | 3 |
| Time per answer, median | 16.7 s | **15.8 s** | 17.5 s | **12.5 s** | 34.7 s | **16.9 s** |
| Cost of all 25 chats, list price | $8.94 | **$5.45** | $5.03 | **$2.71** | | |

The second and the seventh row are part of the others. **The fine print:** one project, one try for each question, marked by the AI
that helps to build this. One point more or less is luck; six against none is not. Codex ran without its hooks in this test, and on a
ChatGPT plan, so it has no price.

**Does it find things?** 72 questions about another, bigger memory: what a chat received held the right one 67 times with a search model,
62 times by words alone.

**Does it run?** On the Mac 4,916 tests of the engine and 1,755 of Setup pass, and the control panel, an update and a whole installation
with scripted chats are tried from beginning to end. On Windows and Linux the tests ran on hosted computers, on Linux on 14 systems and
both kinds of processor.

## What it can't do

- **Force an AI to follow a rule.** Every chat gets your rules in full. Following them is still up to the AI.
- **Bring back what was never saved.** The AI writes the checkpoints. What happened after the last one can be lost.
- **Save tokens.** A chat reads its memory before it answers: in the test the chats cost 1.6 times (Opus) to 1.9 times (Sonnet) as much.
- **Keep passwords safe.** What looks like a password or a key is blanked before a checkpoint is saved, but that is a net with holes. Leave
  them out of chats.
- **Live in two places.** A memory works in one folder on one computer at a time. Setup moves it. Shared network folders are refused.
- **Get past Smart App Control.** Some Windows 11 PCs block every new program without a paid certificate, and this one has none.

**Still new:** nobody has worked with the Windows and Linux versions for a day yet, and OpenClaw on Windows is built in but not tried.

## Who decides, and what stays private

- A rule or a decision counts only after you accepted it. No AI can accept one.
- You can read, correct and delete every memory. A deleted one can be put back for 30 days, then it is erased for good.
- An AI app can search only the projects you set up for it, and a project can be marked private.
- Nothing leaves your computer by itself. What a chat reads from the memory goes to that chat's AI, like any file you show it.
- When the engine can't be sure, it says no: it won't write into a copy of a memory that was never moved in, or over a newer version of a
  record. Each refusal says what to do next.
- Found a hole? [Report it privately](../SECURITY.md).

## What you can set, for each project

How much a chat gets when it starts, how much it may read back after a squeeze, how often it saves a checkpoint and how long that is, when
it tidies up; which apps may save without asking; the copy of your chats; daily backups; the evening tidy-up; the search model.

---

<p align="center"><img src="images/synapse-malta.png" alt="The logo of Synapse Malta" width="88"></p>
<p align="center"><b>Synapse Malta</b> · <a href="https://synapsemalta.com">synapsemalta.com</a><br>Created by <b>Liam Debono</b><br>
© 2026 Synapse Malta (Liam Debono). Licensed under the <a href="../LICENSE">Apache License, Version 2.0</a>.</p>
