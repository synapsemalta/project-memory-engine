# What's new in 7.0.2

## A full check-up of the engine
- The engine's automated checks now pass, with no known failures. Some were written for older versions and had been failing for reasons that had nothing to do with your memory; where a check was written for an older rule, it now checks today's rule. A few that need files from old development builds are skipped and say why.
- The checks that a save is never reported wrong when it is interrupted halfway now test the way saves really happen today.

## Fixed
- Project Memory's status no longer lists hook events your apps never send.
- The hook inside the Codex and Claude Code plugins had been left at an old version; it now matches the engine. (Setup's own hooks were always current.)
- The shell scripts in the package can be run directly again.

# Also new in 7.0.1

## The Memory map is easier to read
- Simple or Everything, at the top of the map. Simple shows what is saved for good and anything that needs your OK. Everything shows every layer, as before.
- Topics are numbered biggest first, the same on the globe and in the list beside it. Step into a topic and its memories are numbered too.

## See where a memory came from
- Click a chat and the globe turns to what it saved; the rest dims. Its panel lists what it saved and what it was working on, as the chat recorded it.
- A memory's Trail shows the chat it started in, what that chat was working on, who saved or accepted it, which chats it was given, and what it replaced. Click any step to open it.
- Project Memory keeps the note of which chats were given a memory for every chat that saved something, and for a day for the rest.

## Also fixed
- After an update, the Move page no longer shows results from the version before.

# Also new in 7.0

### A control panel for your memory
- Open it from Project Memory Setup: click Control panel. It opens in your browser and runs only on this computer.
- See every project at a glance: what it remembers, when it last saved, and what applies in every chat.
- Explore a project on the Memory map and replay its history.

### You decide what becomes a rule
- When a chat proposes a decision or a rule, it waits in Review until you accept it.
- Before you accept one, the panel shows all of it, exactly as chats will be given it.
- Accept it, decline it, or leave it for later. Retire one that no longer applies: its history stays.

### Settings only you change
- Controls: how often chats save a checkpoint and how big it is, how much a chat gets back when it catches up (64 to 256 KB), and search by meaning.
- They now live outside your project folders, so an AI working in a folder can't change them.
- Your settings came across when you updated. A chat uses a change from its next step.

### Good to know
- The panel opens in one browser tab and closes by itself after 20 minutes without use. Click Control panel in Setup to open it again, or in another tab.
- No web page, other account on the computer or AI tool can approve anything for you. A program running under your own account can still change files on your computer directly, as with any file.
- A project still on an older version is read-only here until you update it in Setup.
- Going back to 6.7.5 from Setup's Uninstall page works as before.
