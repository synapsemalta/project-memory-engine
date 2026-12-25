# Project Memory 8.0.2 release candidate

8.0.2 (November 2026): the control panel counts every memory, and Setup on a Mac no longer sets off a loop of
macOS folder prompts. API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged, and so is every
stored format. Going back to 8.0.1 works as before. Handoff stays disabled and qualified_profiles stays empty.
Everything in RELEASE-NOTES-8.0.1.md and earlier still applies.

## The control panel counts every memory

- A project's card, its page and the totals counted only the memories the globe draws: a project's decisions
  and rules and its newest other memories, 520 in all. In a larger project the Permanent number was too low,
  and it fell as new memories arrived although nothing was lost. The numbers now cover every memory.
- The numbers come from the store. The panel's data (`summary()` and `detail()` of `memory_v70_panel_data`)
  carries `counts`: the memories in the store, how many of them the reply holds, and the ones its load limit
  left out (2,000 records other than decisions and rules are loaded), by kind and status. A number is never cut
  short by that limit.
- The Memories page, search, the ready questions, the log and the topic counts cover every memory the page
  holds. The Working memory and Permanent memory tiles open exactly the list they count.
- A memory the globe does not draw can be opened from any list. Its page says that it is not drawn, and the map
  stays as it is.

## Setup on a Mac: no loop of folder prompts

- macOS keeps its permission for the Desktop, Documents and Downloads folders for the exact copy of Project
  Memory Setup that asked, and the watcher and the control panel count as the copy that started them. When
  another copy of Setup was opened while they ran (a new version, for example), macOS asked again for each side
  in turn, whatever was answered.
- Setup now stops a watcher and a control panel that another copy started before it looks into any project,
  and starts the watcher again afterwards. The control panel opens again from its button.
- While another copy of Setup is open, Setup reads no project and names the copy to close.
- macOS still asks once per folder when a new copy of Setup is opened for the first time. That is macOS's rule
  for an app without a publisher's signature.
- Windows is unchanged.
