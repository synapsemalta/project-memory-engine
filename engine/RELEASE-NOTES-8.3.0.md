# Project Memory 8.3.0 release candidate

8.3.0 (December 2026): the memory finds more, and it needs the person less. API 2, durable schema 8, continuity schema 3 and
INDEX 2 are unchanged, and so is every stored format. Handoff stays disabled and qualified_profiles stays empty. Everything
in RELEASE-NOTES-8.2.0.md and earlier still applies.

## Finding more

- A chat asks its question in three wordings at once (`also`). Notes that say the same thing in quite different words are
  found a third more often, and nothing the question finds by itself is pushed out.
- Checkpoint history, by far the largest part of a memory, is ranked anew: rare words count more, a text the search model has
  not read yet is no longer behind all others, and a passage that suits every question stands back. A search brings up to 14
  of these texts instead of 6, in the same room.
- Projects nobody works in are read to the end by the search model too. Before, that work stood still until a chat came back.
- A second search model for computers with little memory or no graphics chip: EmbeddingGemma 300M, 0.34 GB. Setup explains it
  beside the others and suggests it by itself where it fits. A project that never changes its model is as it was.

## Needing you less

- "Always do this" becomes a rule to approve. When a message holds a sentence that sounds like a standing instruction, the
  chat is told, and saves it as proposed. It applies after the person's OK, as every rule. The sentence is found on this
  computer by a list of words; no text goes anywhere, and pasted text is left out.
- Evening sorting (off until it is turned on): in the hours the person chooses, for the minutes they choose, the Watcher lets
  Claude Code or Codex sort the notes that wait, on this computer, with the person's own plan. Only while no chat works and
  the computer is on power. It never accepts a rule. In the morning the control panel says what it did. One step of such a
  chat now sorts up to 20 notes, where it took a step for each before, so an evening gets further on less of the plan. "Sort
  them now" in the control panel works the same way.
- "Remember this" is done sooner: once the fact is saved, one more call completes the request.
- A chat that works for more than half an hour no longer loses its turn to save.
- A checkpoint that names its request may file waiting messages in the same call.
- What a helper agent reports is no longer kept as the person's own words, and what was kept so is not shown as theirs.
- The Watcher's "Background work is stuck" no longer comes up for work that was done long ago.

## The memory map

- A click on a globe looks inside it. Close to the sun stand the rules that always apply, around it the checkpoints (the
  memory bank) as one spiral with the latest at its outer end, on the glass the permanent memory, as before, and outside it,
  as faint dust, the notes that are not sorted yet. Every star and spark is one real record or checkpoint: pointing tells it, a
  click opens it, a memory with all its buttons beside the globe. Four names say what each layer is and how much it holds, and
  lead to its list. A globe's name still opens its project. Reduced motion, the keyboard, phones and browsers without WebGL 2
  are served.
- A family shares one sky: a soft outline around a project and those inside it, and a stream of light between them while they
  may search each other. Kept separate, they share the sky without the stream.

## Room and safety

- Daily backups (off until a folder is chosen; Setup, Move): one file for each project and day, the last 7 days and the last 4
  weeks. The memory is only read while it is made, no chat waits for it, and each file is read back before it counts. It comes
  back through Move in: the memory that is there then is put aside, renamed. The files have no password. What the person
  deletes stays in older backups until those are removed, at most five weeks later.
- Older versions of Project Memory can go to the Trash with one click (Setup, What's left). The installed version, the two
  before it and any version that something still uses are kept.
- A move file with a changed part is refused in plain words. Before, some of them gave an unclear error.
- On macOS 27 the message windows of earlier Setup versions end Setup (macOS fails while it draws them). Setup draws its own
  now. The memory, the chats and the control panel were never affected.

## Going back

- Going back to 8.2.0 or an earlier release works as before. A project on the light search model has to be switched to another
  model first: earlier releases do not know how it wants a question written, and would find less.
