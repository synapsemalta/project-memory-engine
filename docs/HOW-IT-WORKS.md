# How it works

## Where a memory lives

Each project has its own memory, in the folder `project_memory` inside the project's folder. The two files that matter are SQLite
databases:

- `memory.sqlite` keeps what lasts: decisions, rules, facts and results, open tasks, files worth knowing. Every record has its
  history: who said it, when, what it replaced.
- `continuity.sqlite` keeps what is under way: which chat works on which request, and the checkpoints.

Beside them lie a readable index, the engine's own files and a folder `runtime` with what can be made again, such as the search index.
A memory is written only in the folder and on the computer it belongs to. Setup moves it to another place, and makes daily
backups if you switch them on.

## How a chat gets it

Setup connects your AI apps in two ways.

**Hooks** are small programs the app starts by itself, at the start of a chat, with each message, after a tool was used, before and after the
app shortens a chat, and at the end of a turn. They tell the chat which memory belongs to it, add the few saved things that fit your message, ask
for a checkpoint when enough has happened, and hand the last checkpoint over after the chat was shortened.

**A server on your computer** (it speaks MCP, the protocol AI apps use for tools) gives the AI its calls: search, checkpoint, remember,
propose. The rules that always apply come first with every search, in full.

An app without hooks, such as Cowork, does the same with the calls alone.

## How something becomes memory

1. While it works, the AI saves checkpoints: the goal, the step it is on, what is done, what you asked for, what is open.
2. A fact that will still matter next month becomes a lasting record right away.
3. A rule ("from now on...") or a decision is saved as a proposal. It waits on the control panel's Review page and applies only after
   you accept it. No AI can accept one.
4. What is left in old checkpoints is sorted later, by the AI in a chat, or in the evening if you switch that on: worth keeping, to be
   proposed, or not needed.

## When a chat is full

When a chat gets too long, the app squeezes it into a summary, and details vanish. Four things keep the work whole:

- **Checkpoints**, saved while the AI works: the goal, the step, what is done, your rules, the exact next step.
- **The recovery card**, which comes with the next message: which job this was, and what to read first.
- **The recovery package**: your request, your rules in full and the heart of the last checkpoint, kept small on purpose.
- **A fresh checkpoint** once the AI has compared all this with your files. Then it takes the next step.

The memory belongs to the project and not to the app, so a job can stop in Codex and go on in Claude Code, or the other way round, even
if the other app never had a chat there. The [system card](SYSTEM-CARD.md#continuity-what-happens-when-a-chat-is-full) shows it step by step.

## How it finds things

A search looks for the words (SQLite's full-text search) and for the meaning (a small language model that turns texts into
numbers, run by Ollama on your computer). A question can come in three wordings at once. Results are ordered by how well words and
meaning fit, and older versions of a record stand behind the valid one. Without the model, search by words alone still works.

## What it refuses

A memory is no use when it is wrong or gone, so the engine rather says no. It refuses to write on shared network folders, into a copy
of a memory that was never moved in, or over a newer version of a record. It refuses to call a request finished while something it
promised was not saved. Each refusal says what to do next, and nothing sent is lost.

## What leaves your computer

Nothing by itself. For search by meaning, Setup downloads Ollama (when it isn't there yet) and the search model from their makers;
everything else is in the app. What your AI app reads from the memory during a chat goes to that app's provider, like any file you
show it.

## Reading on

- [The system card](SYSTEM-CARD.md): what it needs, how it was tested, what it can't do
- [The technical specification](Project-Memory-Engine-Technical-Specification.pdf): every part, how the parts talk, what is stored where, and the limits (PDF, 61 pages)
- [What every call does](../engine/codex-skills-folder/project-memory/references/API-8.3.1.md)
- [The guide to Setup and the control panel](../setup/docs/USER-GUIDE.md)
- [Building and testing](BUILDING.md)
