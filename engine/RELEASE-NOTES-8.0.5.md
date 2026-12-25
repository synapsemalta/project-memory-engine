# Project Memory 8.0.5 release candidate

8.0.5 (November 2026): the project's own copy of its chats is really written. API 2, durable schema 8,
continuity schema 3 and INDEX 2 are unchanged, and so is every stored format. Handoff stays disabled and
qualified_profiles stays empty. Everything in RELEASE-NOTES-8.0.4.md and earlier still applies.

## The chat copy is written

- 8.0.0 added a copy of what is said in a project's chats, kept inside the project when the person switches it
  on: the person's messages and the AI's final replies, to be found again later. In 8.0.0 to 8.0.4 it was never
  written. The switch could be on and the control panel showed its card, but the file
  `project_memory/runtime/chat-copy.sqlite` never appeared, and nothing said so.
- The cause: the hook reads a format 8 store through a part that accepts format 7 at most, so it holds three
  values about the store (the format, the project and the store's epoch). The copy step checks that the memory
  is in the folder its store records. It did not find the folder among those three values, took the memory for
  a copy made elsewhere and stopped.
- From 8.0.5 that check reads the store's own values. When the store cannot be read at that moment, the memory
  folder's small files decide, the same ones the hook's front door asks before it lets an event in. A memory
  that was moved out, or a copy that was never moved in, still keeps nothing.
- Nothing has to be switched on again. Where the switch is on, the copy starts with the first message after the
  update. What was said before the update was not kept and is not brought back.

## No echo

A copy that is really written would have brought two echoes. Both are removed.

- PROJECT MEMORY RECALL, the look-up made with every message, leaves out what the asking chat itself said.
  Without this every message would have come back as a memory of itself, and a chat's own lines of a few
  minutes ago would have filled the block. What a chat said stays in the copy: another chat, another app and a
  search find it.
- A search leaves out the message it is asked with (the newest message of the person in the asking chat).
  Everything else that chat said is a result like any other.
- A message is looked up before it is kept. While its own words are weighed it is not yet among the kept lines:
  in a young copy that one line made the asked words look common, and what another chat had said about them
  could fall under the bar.

## What a project with the switch on will notice

- The file `project_memory/runtime/chat-copy.sqlite` appears and grows with the chats, up to its cap (500 MB
  unless changed; at the cap the oldest wording goes first). The control panel's Chat copy card shows its
  numbers and can forget one exchange, one chat or everything.
- A search reply gets the `chat_history` tier, in the room the other tiers leave. PROJECT MEMORY RECALL may show
  `said in a chat` lines from other chats. Both are history to check, never rules.
- Moving a project to another computer takes the copy along, as 8.0.0 describes.

## Going back

- Going back to 8.0.4 or an earlier release works as before. Nothing new is kept there. What 8.0.5 kept stays
  in the file and is read by those releases, which do not leave the asking chat out.

## The check that was missing

- The tests of 8.0.0 handed the copy step the store's full values, which a real hook never holds, and no test
  ran the keeping and the look-up one after the other. 8.0.5 adds a test that goes the way a chat goes
  (`release-tests/test_v805_chat_copy_front_door.py`): through the hook's own entry, and through the hook's
  front door run as its own process, with the switch saved the way Setup saves it. On 8.0.4 it fails where the
  fault was; with the copy written and the echoes still in, it fails where they were.
