# Project Memory Setup 8.3.1

Project Memory Setup is for **Macs with Apple silicon** (M1 or newer, not for Intel Macs), **Windows 10 and 11**, and **Linux** with a desktop, each with its own download. Installer and engine both report 8.3.1.

## 1. Choose

Setup detects your apps and local project folders. It combines previously activated projects with saved Codex and Claude Code location metadata. Each row shows the version installed in that project, the apps it is set up for, whether Cowork and Claude Code may save there, and what Setup will do (**Update to …**, **Install**, **Check (up to date)** or **Skip** when unticked).

Projects that need an update are ticked for you; tick any others you want, then click **Install / update N projects**. A newer installation is never downgraded. **Check (up to date)** inspects a project already on the current version; unexpected changes require review. A project moved out of this computer shows **Moved out**, and a memory copied here without being moved in shows **Move in (Move tab)**; both are handled on the **Move** tab (see below).

**Add a project folder…** and **Find an app…** cover anything Setup did not find. Setup does not scan the whole disk or read conversation messages. (The control panel reads the apps’ own logs of one project’s chats, and only when you press **Bring in earlier chats** there.) Host metadata formats may change, and remote or cloud-only folders are not treated as accessible local projects. Folder access is requested only when the operating system requires it: on a Mac, when a project is in your Desktop, Documents or Downloads folder, Setup asks once on this first screen, and while macOS waits for your answer the line beside **Projects** says so. 8.0.2: macOS gives that permission to one copy of Setup at a time, and it counts the control panel and the watcher as the copy of Setup that started them. So when Setup opens it first stops a control panel and a watcher that another copy started (a newer version's Setup opened over an older one, for example) and starts the watcher again afterwards; open the control panel again with its button. A different copy of Setup does not open while one is open: it names the copy to close. Until 8.0.1 two copies asking in turn made the prompt come back again and again, whatever was clicked. macOS still asks once per folder for a copy of Setup it has not seen.

Two options sit under the list. **Local semantic search** sets up search by meaning on this computer. **Search model** shows the model it uses; **Change…** compares the models Setup offers: what each one finds (benchmark scores, and for the light model and 4B what they found on real projects' notes) and what it costs here (download, memory while loaded, how long it stays loaded), and **Measure on this computer** times them on this machine (a model not yet installed is downloaded only after you agree). The light model (EmbeddingGemma 300M, 0.34 GB) is for computers with little memory or no graphics chip; Setup suggests it by itself on a computer with less than 8 GB of memory, on an Intel Mac and on Windows on Arm. **Let Cowork save without asking** (shown when Claude Cowork is ticked) turns Cowork saving on for the selected projects that have no earlier choice; a project you switched off stays off. **Cowork saving…** changes it per project at any time. **Let Claude Code save without asking** (shown when Claude Code is ticked) does the same for Claude Code, and **Claude Code saving…** changes it per project. **Private projects…** marks a project private: other AI apps’ search and Cowork never get its memory (Cowork cannot tell which project a chat belongs to, so a private project is left out of Cowork); its own Claude Code and Codex chats keep it. **Keep Claude Code’s chat logs for a year** (shown when Claude Code is ticked and its logs are kept for less than a year): Claude Code deletes its own chat logs after 30 days; kept for a year, your older chats stay on this computer and can still be opened. The line under it says how much they take on this computer. Setup changes only that one setting in Claude Code’s settings file (`cleanupPeriodDays`), keeps a backup and remembers what was there. A longer period you set yourself is left alone, and so is one your organization manages. **Let your other AI apps search this memory (read-only)** (shown when Setup finds OpenClaw, Cursor, GitHub Copilot CLI, Gemini CLI or Factory Droid without it): adds Project Memory search to those apps, so their AI can look things up in the memory of every project set up on this computer. It can only search: it can never save or change anything. What it finds goes to that app’s AI, as with any search. You can also connect the apps now and add projects later.

## 2. Set up

Setup verifies its package, runs the required engine checks, reuses healthy dependencies, and prepares local semantic search. Public embedding models do not require an Ollama account. An existing model is verified and reused without another download.

After the projects are set up, Setup prepares every saved note for search by meaning (notes carried over from older versions had none). A project that uses another model switches only once all its notes are ready; until then it keeps its current model, and the earlier settings file is kept in the project's `upgrade-audits` folder. With the 4B model this took about 8 minutes per 1,000 notes on an M1 Pro Mac (the 0.6B model is quicker); if Setup is closed or stops first, the rest is prepared in the background, a little at a time while you use the project. **Preparing notes for search by meaning** (on the first page, and under What's left) shows how far each project has got and updates every few seconds; **Finish now** does the rest straight away, and **Stop** keeps what is done. Switching back to a model used before is quick.

For each selected project, setup inspects its stored format, creates paired backups when upgrading, preserves memory history, embeddings, settings and INDEX policy, and verifies the installed files and connection configuration. Routine installation does not start AI chats or use a model.

If an app is using a project that needs changes, finish your work and close that app. Setup waits and continues automatically once its connections stop. It does not kill chats. Unchanged projects do not need a mutating upgrade.

A project that cannot be safely upgraded is listed as **Needs attention** with an explanation. Other selected projects receive their own results. Use **Show technical details** for technical progress, **Stop setup** to stop at a safe point (Setup then says which step it stopped after, and that nothing was changed after it), or **Diagnostics** to inspect an issue. Do not delete project memory to clear an error.

## 3. What's left

After Install / update, Setup shows a short checklist. Each step shows its number while it is still to do, a tick once done and "!" if it needs attention; the line at the top says how many are left.

- **Control panel icon** (7.7.0, not a step): a ticked box beside **Close** puts a Control panel icon on your desktop when you close Setup. Double-click it to open the control panel in your browser. **Put it on my desktop** or **Remove the desktop icon** on this page changes it later. It keeps working after updates; Uninstall and going back to an earlier version remove it.
- **Projects updated**: what happened to each selected project (**Show details** lists them).
- **Allow Project Memory in Codex**: Setup checks hook trust automatically. If the exact definitions are already allowed, the step is ticked. Otherwise click **Allow Project Memory**; **What runs?** lists when each check runs and the program it starts (the exact commands are under **Show technical details**). Setup records your choice and checks it with Codex.
- **Re-import the Cowork plugin**: only when the plugin changed. **Show plugin ZIP** opens its folder; upload it in Claude (Cowork, then Customize → Plugins) and click **Done**. Claude keeps uploaded plugins with your account: uploading it replaces the Project Memory plugin on every computer that uses the same Claude account.
- **Cowork saving**: whether Cowork may save without asking in your Cowork projects. **Change…** opens the per-project switch.
- **Claude Code saving**: the same for your Claude Code projects. Claude Code cannot prove which chat a memory call comes from, so without this switch it can search and keep checkpoints but cannot save records.
- **Claude Code chat logs**: whether Claude Code keeps its chat logs for a year. **Change back…** puts back exactly what was there, after a warning: Claude Code then deletes chat logs older than 30 days (or the period you had) the next time it starts. If you left the option unticked, **Keep for a year** is here instead.
- **Other AI apps can search memory**: which apps have Project Memory search, and which projects each one may search. An app searches only the projects you tick for it with **Choose projects…** (none until you do, never a private project). **Add to the apps found** adds it to apps found since; **Copy settings for another app** copies the entry to paste into any other app that supports MCP servers (its “mcpServers” settings); **Remove…** takes it out of every app Setup added it to (adding it again starts with no projects). Setup changes only its own entry and keeps a backup of the app’s settings file first (removing it puts the file back as it was); a file it can’t safely read is left alone, and the row says so. Install / update keeps Setup’s entries pointing at the new version; an app you took it out of, or uninstalled, is left as it is.
- **Start fresh chats**: chats that were open during setup keep the old connection. Click **Done** once you have started new ones.
- **Old upgrade backups** (7.6.0): each update keeps a full copy of a project's memory. When they pass 1 GB, Setup lists them per project with sizes and **Move old backups to the Trash…** moves all but the last 3 there (every backup a Go back or an unfinished update still needs is kept). Until you empty the Trash you can put them back.
- **Older versions of Project Memory** (8.3.0): each version keeps its program files here, about 150 MB. **Move them to the Trash…** moves the older ones there and says first how much room that gives back. The installed version, the two before it and any version something still uses are kept.
- **Copies set aside by a move** (7.6.0): when a move puts a memory into a folder that already had one, the one already there is renamed beside it, never deleted. Once you have checked the project at its new place, **Move them to the Trash…** clears them.
- **Codex's settings after a move** (7.6.0): Codex keeps a trust entry for each folder it opened. For a project Setup moved in, **Update them…** gives the new place the entry the old place had (or removes the old one when the new place has its own). Setup keeps a copy of Codex's settings file first and changes nothing else; quit Codex first. Codex and Claude Code each ask once about the new place.
- **These projects haven't used the new version yet**: shown when a project this run set up for Codex or Claude Code has not run Project Memory's automatic checks with the new version yet. Click **Copy check prompt**, open a new chat in that project and paste it (in Codex, the first chat may ask you to allow Project Memory first), then click **Check again**. Each project and app is ticked once its run is seen.

The **Setup** tab brings this list back after a run, also after Setup was closed and opened again, until the next run (results older than 30 days are not shown). The line under the title says which run they are from. **Run Setup again** returns to the first page to choose apps and projects again.

Existing project-local hooks may need a separate review in Codex. Open the project and find the small hooks icon beneath its message box, sometimes marked by a yellow dot. Click it to open **Review hooks**, select the Project Memory entries, and choose **Allow selected**. Use **Allow all** only when every displayed entry belongs to Project Memory.

Reopen projects whose connections changed. An installation pass verifies files and configuration; the host still has to load the connection and execute its hooks. For configured local Codex and Claude Code projects, another activation prompt is not needed. If you installed tools only, the fallback activation prompt remains available.

### Claude Code

Reopen the project session after installation. Review any access request shown by Claude. The local files and configuration are installed by setup; actual host execution is checked separately. With Claude Code saving on, Claude Code saves progress, task records and proposals without asking; decisions and rules still need your OK.

### Claude Cowork

Setup can prepare accessible local project files. Cowork may operate in its own environment, so plugin installation, folder access and connection verification still happen in Claude. Use **Show plugin ZIP** and **Copy Cowork prompt** on What's left when needed. With Cowork saving on, Cowork saves checkpoints, progress and task records without asking; decisions and rules still need your OK. A local file check does not prove the Cowork environment can use the host computer's interpreter or search service.

### OpenClaw (7.7.0)

Tick OpenClaw on the first page to set it up (OpenClaw 2026.11.1 or later; OpenClaw itself needs Node.js 24.16 or newer). Setup backs up OpenClaw's settings first, then links a small Project Memory plugin into OpenClaw and adds Project Memory's connection; it changes only its own entries and leaves anything you set yourself. The plugin tells Project Memory when you write a message, when a turn ends and how full the chat is; it never sends the text of your messages anywhere, and if something goes wrong OpenClaw carries on as if it were not there. For this, OpenClaw gives the plugin access to the conversation. With **Let OpenClaw save without asking** on (the **OpenClaw saving…** button changes it per project), OpenClaw saves checkpoints, progress and task records without asking; decisions and rules still need your OK. A project is used by OpenClaw when you point an OpenClaw agent's workspace at its folder; OpenClaw then adds its own files there (for example SOUL.md and a memory folder), and it reads only the first 20,000 characters of the folder's AGENTS.md. If Setup had added its read-only search connection to OpenClaw before, it takes that out, since the full connection includes search. Removing OpenClaw on the first page, Uninstall and going back to an earlier version take out only what Setup added. Helper agents that an OpenClaw chat starts are not recorded yet.

### Permission-mode examples

The app's approval-mode setting is separate from hook trust. Changing it is not required for installer-driven project setup or ordinary saved-memory search. Drawings of the menus are in setup help for the chat-based fallback.

## Control panel

**Control panel**, at the top of Setup, opens your control panel in your browser. It runs only on this computer and only you can use it: the link Setup opens works once, in one browser tab. It closes by itself after 20 minutes without use; click **Control panel** again to reopen it, or to open it in another tab. Setup can be closed meanwhile.

The side menu has the pages and, below them, your projects. Fold it to its icons when you want more room. The panel opens by night; the button with the sun or the moon, at the top right, changes every page to day, and back.

- **Projects**, the start page: a card for every project with its globe, who works there now or who saved last, and its four numbers. A pale card can only be read here, and says why. The four numbers also stand on top, for all your projects together, and a click on one shows what it counts:
  - **Permanent memory**: everything your AI remembers for good: decisions, rules, notes, sources, finished tasks.
  - **Working memory**: the tasks that are still open.
  - **Checkpoints**: how often a chat’s work was kept safe, so it can go on after a break.
  - **Need your OK**: what your AI proposed. No chat uses it before you accept it.

  Beside the cards: what waits for you, what the Watcher found, who works now, and how much was saved on each day. **Cards** or **Table** shows the projects the way you like, in the order you choose.
- **Memory map**: every project is a globe, as big as its memory. Every memory is a star on it; stars that belong together form a continent, one for each topic. A family stands under one sky, a soft outline around a project and those inside it, and light flows between them while they may look things up in each other. Drag the time bar at the bottom to see what your AI knew on an earlier day; **Watch it grow** plays it. A globe's name opens its project; a click on the globe looks inside it.
- **Look inside** (8.3.0; on the map, and beside **Just the globe** in a project): what the memory is made of, each part with its number and one of its things in its own words.
  - **Always applies**: the golden stars close to the sun, the rules every new chat gets first.
  - **Checkpoints**: the small galaxy around the sun. It is the memory bank: every spark is one time a chat’s work was kept safe, the latest at the outer end.
  - **Permanent memory**: the stars on the glass.
  - **Not sorted yet**: faint dust around the globe, notes from chats. Once they are sorted, the sky is clear.

  Point at a star or a spark to read it, click it to open it: a memory opens beside its globe with all its buttons. A name on the right lights its part and leads to its list. **Close it** shows the globe whole again.
- **A project** opens on its **Overview**: its four numbers, what waits for you, what it is about, what a new chat gets, who saved it, and the newest memories. Its globe stands beside the page: what you read lights up on it, and a star you click opens its memory.
- **Its Memories**: what waits for your OK, then every memory by date. The buttons above count them by kind and are filters; pick a topic or an app from the lists, or search. Click a memory to read all of it: who saved it and when, what it said before, and what is close to it. **Edit** corrects its words, **Mark as done** finishes a task, **Pin** keeps it at hand, **Ask about it** copies a question for your AI app, and **Delete** takes it away. Tick several to do it for all of them. Every click has an **Undo**.
- **Recently deleted**: a deleted memory waits here for 30 days and no chat gets it any more. **Put back** returns it as it was. After 30 days, or with **Erase now**, its words are gone for good. Kept chats and checkpoint notes that say the same are not touched.
- **Its Rules**: what every new chat is given in full before it does anything, and how much of a new chat's room it takes. **Go through them one by one** shows one at a time: keep it, drop it, or not sure.
- **Its Chats**: who works there now and how full that chat's room is; the chats the project keeps (when you switched the copy on), to read, to search and to forget; and how many notes of earlier chats are not sorted yet. **Sort them now** runs one chat that keeps what lasts and drops the rest: it says first which app it uses, runs on your own plan of that app for 30 minutes at most, and can be stopped. It accepts nothing for you and changes no project file. **Evening sorting** (8.3.0; in Settings, off until you turn it on) does the same by itself in the hours you choose, for the minutes you choose, while no chat works and the computer is on power; in the morning one line says what it did.
- **Bring in earlier chats** (on the Chats tab, where the project keeps a copy of its chats): the copy starts on the day you switched it on; what was said before is still in Claude Code’s and Codex’s own logs on this computer. One click reads the logs of this project’s chats and adds what you wrote and the final answers, with their dates. Passwords and keys are blanked, nothing is added twice, and nothing leaves this computer. You can stop it, look again later, and forget any chat afterwards. Codex packs its older logs; they are read when this computer can unpack them (a program named zstd), otherwise the page says how many were left out.
- **Settings**: every slider and switch in one place, with a page for each project, one for the panel and one for the Watcher. The five sliders of a project: how much a chat gets when it starts, how much it may read back after a clear-up, how often it saves a checkpoint, how long a checkpoint is, and after how many checkpoints it sorts its notes. A slider says its value while you move it, is saved when you let go, and has a way back to the normal value. The switches: memory with every message, search by meaning, checkpoints, sorting, a copy of the chats, and the project's family. The same page is the **Settings** tab of the project. The settings are kept in Setup's own folder, not in the project, so an AI working in the project can't change them. Whether Claude Code, Claude Cowork and OpenClaw may save without asking, and whether a project is private, are changed here in Setup.
- **Its family**: a project inside another project's folder belongs to it; you can also link two by hand. Their chats can then look things up in each other's memory, and never save there. **Keep separate** turns that off. When a chat asks to look into a project outside its family, you decide here: once, always or not.
- **Hand it over** (in a project's menu, the three dots, and in its settings): one file with a project's decisions, rules, open questions and progress. Addresses, phone numbers, keys and folder paths are taken out unless you untick them. Nothing is sent anywhere.
- **Just the globe** (in a project): the page goes away and the globe takes the window. Turn it, come closer, choose the lines between the stars, or switch on soft music.
- **Review**: decisions and rules your AI proposed wait here for your OK, with every word of them. **Accept** makes one apply in every chat of its project, **Decline** turns it down, **Later** puts it at the end of the list. Below them: memories that say nearly the same or may disagree, to keep one or both. What you pinned is here too.
- **Watcher**: looks at Project Memory's own work in every project, once a minute in the background, and says in one sentence whether something needs a look. A warning says what is wrong, why, and what helps, and has a button where a click can help. It reads times and codes, never what you typed, and sends nothing to the AI. Its switches are in Settings.
- **History**: what was saved, your answers, checkpoints and problems, for every project or for one.
- **Find anything** (Command K, or Ctrl K): looks in every project by words at once, then by meaning, and in your kept chats. A private project is searched by words only.

## Families of projects (7.3.0)

A project set up here whose folder is inside another set-up project's folder is that project's **child**; together they
form a **family**. Setup finds them from the folders, with no question: the project list says "inside Codex", and the
review step lists every family before an update.

- **Inside a family**, chats read each other's memory, read-only, nearest first (the parent and children, then
  further), and say which project an answer came from. Saving never crosses: each chat saves only to its own project.
  A new chat is told which memory it uses and its family.
- **Families…** (first page) shows each family with a switch per child: untick **shares with its family** to make a
  child separate. A private project never shares, family or not.
- **Outside the family**, a project asks first. When a chat thinks another project holds the answer, Project Memory
  refuses and keeps the ask; Families… (and the project's page in the control panel) shows it with **Allow once** (its
  next search, within a day), **Always** (that pair, until **Undo**) or **No**.
- **Other memories inside your projects**: copies (a backup, rehearsal or upgrade-audit folder, or a memory copied from
  another folder) and memories Setup does not know. Copies are never read as family. For each one: **Set up…** adds it
  to the list (ticked) for Install / update, **Move…** opens the Move tab, and **Retire…** backs it up and moves it into
  Project Memory's archive folder (Retired memories, in Setup's data folder). Nothing is deleted.

## Where to keep projects (7.3.0)

Someone new is told once, on the first page: keep each project in its own folder inside one **Projects** folder in your
home folder (/Users/you/Projects on a Mac, C:\Users\you\Projects on Windows). **Create it** makes that folder (only
when you click it), and **Add a project folder…** opens there. When a project sits somewhere risky, a line under the
list says why in plain words: outside your home folder (on Windows a folder there can be read or changed by every user
of the PC), in a folder a sync service keeps (iCloud, OneDrive, Dropbox, Google Drive, Box), or on an external or network
drive. **Move…** is offered; nothing moves by itself, and projects you already use keep their folders.

## Finding older work

Every checkpoint a chat saves can be found again later, not only the latest ones: when a chat searches the project’s memory, it also gets what earlier checkpoints said, by their words and, with search by meaning, by what they mean, each with its date. Chats are told these are history (what a chat noted at the time), not rules or decisions. The search is prepared in the background a few seconds at a time, newest first, so a project with many checkpoints takes a while the first time; nothing waits for it. Its index is a file of its own in the project’s Project Memory folder (`runtime/checkpoint-index.sqlite`, about 5 MB for 2,000 checkpoints by words, plus about 1 KB per note for search by meaning). It is rebuilt from the checkpoints when needed, so backups and moves leave it out. The 90-day clean-up of old dead-end checkpoints removes them from it too.

Other AI apps can use the same search through Project Memory search, for the projects you choose for each app (see **1. Choose** and **3. What’s left**). The first page’s **Let other AI apps search the projects you choose (read-only)** starts unticked. Claude Code’s hooks only work in Claude Code: if another app runs them, Project Memory ignores those calls.

## Move a project to another computer

A project's memory belongs to one folder on one computer. To use it on another computer, Mac or Windows, move it with the **Move** tab. Copying the folder over is not enough: a copied memory does not save until it is moved in, so two computers never save two different versions of it.

**Move out** (on the old computer). Close Codex and Claude, choose the project and click **Move out…**, then choose where to save the move file (a USB stick, AirDrop or a cloud drive are all fine). Setup packs the project's memory, its search data and its settings into that one file. After that the memory on this computer is read-only: it can still be read and searched, and Codex and Claude are told it moved, but nothing new is saved there. The project's own files are not in the move file; copy them over as you normally would.

The move file ends in `.pmmove`. Inside it is an ordinary zip file: the memory, a list of everything it holds with a fingerprint of each part, and a short read-me. Setup uses the fingerprints to check that the file is complete and unchanged. It holds the project's saved notes and decisions, so keep it private.

**Move in** (on the new computer). Open Setup, choose the **Move** tab, choose the move file and the project's folder on this computer, and click **Move in…**. Setup checks the file and shows what it will do before anything changes. It then puts the memory in place, connects the apps ticked on the Setup tab and gets search ready, as Install / update does (a Claude Code connection that came with a copied project folder is pointed at this folder). If the folder already has a Project Memory folder (for example because the whole project folder was copied over), it is renamed aside, never deleted. Start new chats on the new computer: the memory is all there, and requests that were in progress on the old computer are captured again in the first chat.

**Moved out from this computer** lists the projects moved out from here. **Make the file again…** saves a new move file if the first one went missing. **Undo the move…** makes the memory here save again; do this only if it has not been moved in on another computer, or both would save their own versions.

**Use this copy here…** If the old computer is gone and you only have a copy of the project folder, choose that folder under Move in and Setup offers to use the copy. Do this only when no other computer uses that memory any more. The same button helps when a project folder was renamed or moved on this computer: its memory then shows **Move in (Move tab)** too.

**Daily backups** (8.3.0). On the same page: **Choose folder…** and pick a place, best on another disk or a cloud drive. From then on one file for each project and day goes there, the first time after three in the morning that the computer is on, and only when the memory changed. The last 7 days and the last 4 weeks are kept. **Back up now** makes them at once; **Turn off** ends it and leaves the files where they are. A disk that is not connected is waited for; after a week the Watcher says so. To bring one back, choose the backup file under **Move in** with the project's folder: the memory that is there then is put aside, renamed, never deleted. The files have no password, so choose a place only you can open. What you delete in the control panel stays in the backups made before that until they are removed, at most five weeks later.

**Moved a folder on this computer** (7.6.0). Moved a project folder in Finder (or File Explorer), with other projects inside it? Choose just that folder under Move in: Setup finds its memory and every memory inside it, and **Use these copies here…** moves them all in, one after the other, with the progress on the button, then sets them up together. Setup never moves a folder itself and nothing is deleted. "Save without asking" comes along to the new place. The old place stays in the Setup tab's list as a folder that is gone: **Forget missing projects…** there (or **Forget…** in the Families window) takes it off the list (the memory is never touched), and a chat still open at the old place is told once that the project moved.

## Go back, uninstall and troubleshoot

The **Uninstall** tab offers two things. When the previous version of Project Memory is still kept on this computer, **Go back to …** returns to it; everything saved since the update stays, including what you accepted, declined or retired in the control panel. Going back from 7.0, each project's config file decides its settings again. **Disconnect apps** removes selected unchanged setup-managed connections while keeping project memory folders, databases, embeddings, history and backups. Shared search resources are retained. Uninstalling the last project also removes Project Memory search from your other AI apps. Claude Code’s chat-log period chosen in Setup stays as it is, so removing Project Memory never makes Claude Code delete older chats; Setup says so, and **Change back…** on its results page puts the old period back.

**Diagnostics** reports actual local observations and pending host checks. Its Back button restores your previous selections and progress. For each project Setup set up, it says when a message was last recorded. Copy or save the report for support (**Save report…** offers your Downloads folder and says where it saved it); memory contents and credentials are excluded. An installed component, granted hook permission and observed hook execution are different states.

If an update says a memory file has a second name (a hard link: the Claude app keeps files attached to a Cowork chat this way), **Make separate copies** gives each name its own copy with the same content, then **Run Setup again** finishes the update (7.6.0). Attach an export or a copy instead of the memory's own files.

If setup reports a changed configuration, unknown database format, inaccessible folder, active caller or interrupted upgrade, follow the specific remedy. Keep paired backups together. Never replace only one database or manually clear a migration journal.

**Help** opens this guide, the Terms of Use (the Apache License 2.0, in plain words and in full) and the third-party notices (the open-source software Setup includes, installs or downloads, with their licences).

Setup is not signed with an Apple or Microsoft certificate, so your computer warns you the first time you open a download of it.
