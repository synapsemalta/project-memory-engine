# Project Memory 7.0.0 release candidate

7.0.0 adds the control panel (29 Oct 2026): a page in the person's own browser, on their own
computer, that shows each project's memory and lets the person review what chats proposed and set
the few settings only they should change. Project Memory Setup's new Control panel button opens it.
With Project Memory Setup 7.0.0. For both packages (one source).
API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged, so any 6.x project updates
straight to 7.0.0, and going back to 6.7.5 keeps working (below). Handoff stays disabled and
qualified_profiles stays empty. Everything in RELEASE-NOTES-6.7.5.md and earlier still applies.

## The control panel

- Setup starts it with its own Python, on 127.0.0.1 at a port chosen each time, and opens a one-time
  link in the browser. The page trades the link's code, once, for a session key it keeps in that
  browser tab (the tab's own storage, which belongs to that exact address and port) and sends with
  every request. There is no cookie: a browser sends cookies to every server on 127.0.0.1, whatever
  its port, so a test web server on the same computer would get one. A session ends after 20 minutes
  unused, or 12 hours at most. Every change also needs this panel's Origin and JSON, and the server
  checks the Host and the browser's Sec-Fetch-Site. The page loads nothing from anywhere else (a strict
  content policy; its fonts come with it). It stops by itself after 20 minutes without the person
  using it (requests without a session don't count) and keeps running when Setup closes.
- A second click asks the panel already running for a new link: straight to 127.0.0.1, never through
  a proxy. Setup proves it knows that panel's secret without sending it, the panel proves it back, and
  Setup opens only a link of the form `http://127.0.0.1:<that port>/open?t=<code>`.
- It reads each project Setup set up through the engine's own read connections: the Projects home
  (a card per project), each project's dashboard, Memories, Always applies (the 64 KB set every chat is
  given), the Memory map, History and the log, Review, Controls and Updates (this version's notes; it
  does not go online). Projects on an older engine, copies and moved-out projects are read-only. A
  project whose files can't be read is shown with that problem; the others still show.
- How the panel looks for the person (Not now, tracked memories, map layers, the tour) is kept in
  Setup's data folder (`panel/ui.json`); none of it is memory. Logs: `logs/panel.log` (no content).

## Approvals: accept, decline, retire

- The person can accept or decline a proposed decision or constraint, or retire an accepted one with a
  reason. Only the panel can do this: the engine's person-review route (`memory_v70_person_review.py`)
  has no API 2 operation, MCP tool or command; the panel's server calls it in its own process, for the
  browser session that opened its link.
- Accept takes only what the person was shown in full. Before the Accept button works, the panel shows
  that tab everything chats are given while the decision or rule applies: every content field, where
  it came from, its evidence and scope, untruncated (`memory_v70_panel_data.record`, the engine's own
  always-applies item). The server refuses an accept of any version it hasn't shown that session
  (`NOT_SHOWN`). A row's Accept on the Review page opens the memory in full first.
- One guarded write each: the store's write gate, the copied-store and project/epoch checks (the project
  ID and store epoch the page showed, so a restore since then is caught), the checks every API 2 write
  makes first (no paired restore or migration left unfinished), a compare-and-set on the version and
  payload hash the person saw (`STALE_RECORD` otherwise), a new version whose provenance carries
  `approval_attestation` (`approved`, `actor` = the computer account, `source_ref`
  `control-panel:<session>:<operation>`, `method: "control_panel"`, `action`), a `pm_commits` receipt
  (`operation_type: "person_review"`, owner = the panel, no task run), a change event, an embedding
  job (not for a retired record) and the INDEX refresh. Replays by operation ID.
- Accept: proposed to accepted; it joins the always-applies set. Decline: proposed to rejected.
  Retire: an operative decision or rule to deleted, with the person's reason (default "Retired by the
  person in the control panel."); its versions and history stay.

## Settings only the person changes

- The continuity settings that decide when chats are asked for checkpoints and how big those are,
  the tidy-up pass, the room after a compaction, the catch-up size (new) and search by meaning
  (`embeddings.mode`) now live in Setup's `settings.json`, beside its state and outside every project
  folder, so a chat working in the folder cannot change them. Values are checked with the engine's own
  ranges, saved privately and atomically with a revision (two windows never overwrite each other).
- The 7.0 update gives each project its entry once, carrying the valid values its `config.yaml` set;
  `config.yaml` itself is never changed. From then on its values for these keys are ignored, and the
  panel shows any that differ as edits made outside it. A project without an entry reads
  `config.yaml` as before; its first save in the panel keeps the values the page showed, never
  `config.yaml` as it is at saving time. A settings file that cannot be read safely gives the
  defaults, never `config.yaml`'s values; Controls offers to start it again: the unreadable file is
  kept, renamed, and every project Setup set up starts again with the default values.
- `memory_discover` reports `data.person_settings` (`set`, `not_set`, `unreadable`, `none`) and
  `data.budgets` (suggested prepare budget, catch-up size, search must-haves).
- Catch-up size (`continuity.catch_up_max_bytes`, 65,536 to 262,144 bytes, default 262,144): the most
  `memory_prepare_context` and `memory_resume_task` give past the budget sent for the always-applies
  rules and the current request (6.7.4's smart budget, whose ceiling was fixed at 262,144).

## What the panel protects, and what it doesn't

- It makes sure that a click in it is how the person approves, and that nothing else can make one: no
  web page (from the internet or from another port on this computer), no other account on the
  computer, no proxy, and no AI using its tools (there is no tool or command for it).
- It can't stop a program that runs as the same computer account with a shell. Such a program can read
  what that account can, Setup's files included, and could change memory files directly, panel or
  not, as before 7.0. The settings the person owns live outside the project folder so that a chat
  doesn't change them in passing; they are not out of reach of a program running as that account.

## Engine fixes in 7.0.0

- The two readers of `config.yaml` that used the computer's own text encoding (cp1252 on Windows) now
  read UTF-8 like every writer of it and every other reader: on Windows, one accented letter in
  `config.yaml` stopped the engine for that project.

## Setup 7.0.0

- A Control panel button in the header. Before Project Memory is installed it says so.
- Install / update gives each project its settings entry (above). New projects start with the
  engine's own INDEX sizes (100, 120 and 150 lines instead of 60, 60 and 60).
- The panel's files (page, script, fonts and their SIL Open Font License) travel with every release
  and are checked like the other application files.

## Going back to 6.7.5

Setup's Uninstall page, Go back: 6.7.5 does not read `settings.json`, so each project's
`config.yaml` (never changed by the update) decides again. Decisions and rules the person accepted,
declined or retired in the panel stay as the ordinary versions they are. Updating to 7.0.0 again
keeps each project's existing settings entry.
