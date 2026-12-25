# Project Memory 8.1.0 release candidate

8.1.0 (December 2026): a new control panel, and every memory can be deleted, corrected and finished in it. API 2,
durable schema 8, continuity schema 3 and INDEX 2 are unchanged, and so is every stored format. Handoff stays
disabled and qualified_profiles stays empty. Everything in RELEASE-NOTES-8.0.5.md and earlier still applies.

## The control panel is new

- One sky holds every project as its globe, on every page. Reading happens on a page that slides in beside the globes:
  what is read lights up on its globe, and a star that is clicked opens its memory on the page.
- Projects (the start page) shows every project with its facts. Memory map is the same sky with time along the
  bottom. A project has four tabs: Memories, Rules, Chats and Settings. Review, Watcher, History, Updates and Help are
  in the side menu, as before.
- Memories: the whole list, filtered by the words in its first sentence, by topic, by the app that saved them or by a search.
  A memory opens in its row, with every word, who saved it, what it said before and what is close to it.
- Tick boxes on every row act on many memories at once. Every click has an Undo.
- Rules: what every new chat is given, its size, and a way to go through it one by one: keep, drop, not sure.
- Chats: who works now, the kept chats to read and to search, and the notes of earlier chats that wait to be sorted. A single
  message, a chat or all of them can be forgotten.
- Find anything looks through every project by words at once, then by meaning and in the kept chats.
- History has the answers the person gave, memories, checkpoints and what went wrong, for every project or for one.
- Watcher shows a finding once, with every app it concerns. The person's own searches in the panel are no longer counted as
  a chat's reads: three in a row could warn that memory ran out of room.
- The flat drawing of the map, the small overview map and the tour are gone. Without WebGL 2 the globes are drawn plainly.
- It still runs on this computer only, with a one-time link, and loads nothing from anywhere else.

## Delete, correct, finish

- The person's click works on every kind of memory: decisions, rules, notes, tasks and sources. It can accept, decline,
  delete, put back, correct the words, mark a task as done, open it again, and undo the last click. Each click is one
  transaction with a receipt, made from the exact version the person saw: a memory that changed meanwhile is left alone.
- A deleted memory is not returned by any search, by PROJECT MEMORY RECALL, by prepare or in INDEX.md. It can be put back
  with what it was (accepted, recorded, done) for 30 days.
- Then its words are erased: every version, the word index, the search fingerprints and the texts the jobs kept are blanked,
  and the store file is rewritten so that no copy stays on free pages. The background chores do it; Erase now does it at
  once. IDs, dates and receipts stay, so counts and history still add up.
- Only the control panel can make these clicks, in the person's session. No memory call can.
- A click never holds up a chat. The request that saved a memory completes, and a tidy-up pass ends, although the person
  corrected, finished, deleted, answered or erased that memory meanwhile, and nothing is saved again over it. Before, an
  answer to a proposal kept the request that had saved it open.

## Earlier chats

- A project that keeps a copy of its chats keeps them from the day that was switched on. **Bring in earlier chats** on the Chats
  tab adds what was said before: on the person's click, the control panel reads Claude Code's and Codex's own logs of this
  project's chats on this computer and keeps what the person wrote and the last answer of each turn, with their dates.
  Secrets are blanked and long texts cut as for a new message, nothing is added twice, and Stop keeps what was added.
- Never read or kept: tool calls and their results, a helper's own chat, what an app put around a message, chats of another
  project (a chat opened in a project inside this one belongs to that one).
- Logs that Codex has packed (.zst) are read with the zstd program or a newer Python when this computer has one; otherwise
  the page says how many were left out.
- Chats look them up like any kept chat: with every message, and with a search.
- What the person forgot stays forgotten. A chat or a message they made Project Memory forget is left out when earlier chats are
  brought in, now and later. For that the copy keeps a mark without any words: which side said it, when, and four digits. After
  Forget all, only the marks of what was forgotten one by one stay.

## Remembering

- A chat can save what lasts with any checkpoint, in one call: `"remember"`, 1 to 10 facts, each becoming a lasting record (a
  note, a task, a file) or a proposal for the person (a decision, a rule). It took five to seventeen calls before. The hook's
  checkpoint requests ask for it. A fact whose save is refused stays in the checkpoint, word for word.
- The look-up made with every message adds fewer and better lines. A text is judged and shown by its best few sentences; the
  everyday words of any request make no match; a question about a fact is found when it is asked in plain words, too. In
  measurements on three real memories it showed the right line for 15 of 22 questions (13 before) and added nothing to 24
  everyday messages (3 to 12 of them got something before).
- It also reads the newest checkpoints directly, and gives a long chat back what it said before its room was cleared up.
- Search by meaning picks its candidates by one bit per number first: about nine times faster in the largest project
  measured, with the same best results. The bits are made from the vectors that are there; no model is asked.
- A long chat's notes: the list can leave out what is sorted, a pass takes 30 notes instead of 10, and the refusal says
  exactly what completes the request.
- A request is completed on a computer without a search model. Its search vectors are owed, not failed, and are made once a
  model is there.
- An app's own text around a message is not kept as the person's words any more.
- Words in every language and alphabet are found by words, in memories, checkpoint notes and kept chats, with or without their
  accents. A word used to be cut at every letter that is not plain English.

## Going back

- Going back to 8.0.5 or an earlier release works as before. What was deleted stays deleted there (the status is an old one);
  putting it back needs 8.1.0.
