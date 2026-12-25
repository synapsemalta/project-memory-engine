# Project Memory 8.3.1 release candidate

8.3.1 (December 2026): Project Memory is open source, under the Apache License, Version 2.0. How it saves, searches and shows
memories is the same as in 8.3.0. API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged, and so is every
stored format. Handoff stays disabled and qualified_profiles stays empty. Everything in RELEASE-NOTES-8.3.0.md and earlier
still applies.

## The licence

- LICENSE holds the Apache License, Version 2.0, and NOTICE says who made Project Memory. Every source file says both in its
  first lines. Parts made by others keep their own licence: the TOML reader in this package is Tomli (MIT, its text is in
  memory_v65_toml.py), and Setup's Third-party notices list all of them.
- The plugin manifests and the Python packages' metadata said MIT. They say Apache-2.0 now.
- Setup's Terms of Use are the licence, in plain words first and then in full, with what happens to a person's data.

## Corrected

- On a Mac, an app opened from Setup ("Open Claude", "Open Codex") inherited Setup's own environment: where its window toolkit
  keeps its parts, and which copy of Setup had started a helper. The app handed both on to every program a chat started, and a
  program with the same toolkit (Qt) then stopped at once. Setup keeps them to itself now.

## Tidied

- Reports from the time of 6.1 and 6.2 left the package: CHANGES.patch, PACKAGE-PLAN.json, RELEASE-REPORT.md, REPORT.md,
  RELEASE-VERIFICATION.md, REVIEW-R7-CONTRACTS.md, SPECIFICATION.md and the folder validation-evidence. Nothing read them.
- START-HERE.md and AGENTS.md describe the package as it is today, and so do the descriptions of both plugins.
- Setup's guide shows its own drawings where it showed pictures of other companies' menus.
