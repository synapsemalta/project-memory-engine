# Project Memory 8.2.0 release candidate

8.2.0 (December 2026): the control panel redesigned, and a Watcher that speaks plainly. API 2, durable schema 8, continuity
schema 3 and INDEX 2 are unchanged, and so is every stored format. Handoff stays disabled and qualified_profiles stays
empty. Everything in RELEASE-NOTES-8.1.0.md and earlier still applies.

## The control panel

- Projects, the start page, is a dashboard: a card for every project with its globe, what it did lately and its four numbers.
  The same four numbers stand on top for all projects together: Permanent memory, Working memory, Checkpoints, Need your OK.
  Each opens what it counts. Beside them: what waits for an OK, what the Watcher found, which chats work now, and how many
  memories were saved on each day. The projects can also be shown as a table, in the order the person likes.
- Memory map is the one page with the large sky: every project as its globe, time along the bottom.
- A project opens on an Overview: its four numbers, what it is about, what a new chat is given, which app saved how much, and
  the newest memories. Memories, Rules, Chats and Settings are beside it.
- Settings is a page of its own in the side menu: a page for the panel, a page for the Watcher and one for each project, with
  five sliders (how much a chat gets when it starts, how much it may read back after a clear-up, how often it saves a
  checkpoint, how large one is, when notes are sorted) and the switches. A slider says its value while it moves, is saved
  when it is let go, and goes back to the normal value with one click. The checks are those of before: the engine's own
  limits, and nothing is written over a change made elsewhere meanwhile.
- The side menu has names and the person's projects, and folds to its icons. Every page has the same look, by night or by day;
  the button with the sun or the moon changes all of it. It opens by night at first.
- Moved: the Watcher's switches and its list of checks are in Settings. Pinned memories are under Review, in Help and in Find
  anything. "Hand it over" is in the menu of a project and in its settings. "What went wrong" in History is called Problems.
- Gone: the large globes beside Review, Watcher, History, Updates and Help (small ones stand there; the large ones are on the
  map and on each project's page), and "More settings", which had what is now in Settings.
- It still runs on this computer only, with a one-time link, and loads nothing from anywhere else.

## The Watcher

- Every warning says in one or two plain sentences what is wrong, why the Watcher thinks so, and what helps. Where a click
  helps, there is a button: do the waiting work now, open Setup, open the settings of the project.
- The red warning "Memory cannot save here" came up when a chat had only named the scope of its task wrongly in one call. It
  is given for a memory that really takes no saves: one that was copied or moved, needs an update or has to be repaired, a
  full disk, or an app that may not save there. A save that goes through ends it.
- "A chat works without checkpoints", and the red form of "A chat has not saved its work", go by what the chat has done
  since, not by the clock: a break of the person is no longer counted as quiet time.
- What a chat puts right by itself within two minutes is not shown. What stays is shown as before, and as a notification
  when it is red.

## Remembering

- A fact saved with `remember` is found by its meaning at once, not after the next background run.
- A refusal for a missing lease number says what to send, so a chat needs one call less.
- A hook no longer answers with a database error when several tool calls end at the moment a recovery is completed. Nothing
  was lost by it before.

## Going back

- Going back to 8.1.0 or an earlier release works as before. The choices made in the redesigned panel (day or night, a folded
  menu, cards or a table) are kept in the panel's own file, which earlier panels leave alone.
