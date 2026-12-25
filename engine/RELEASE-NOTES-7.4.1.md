# Project Memory 7.4.1 release candidate

7.4.1 (November 2026): a Project Memory Setup hotfix on top of 7.4.0. The engine is 7.4.0's with only its version
stamp changed. API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged. Going back to 7.4.0 works as
before. Handoff stays disabled and qualified_profiles stays empty. Everything in RELEASE-NOTES-7.4.0.md and earlier
still applies.

## The Families window closes again (found 3 Nov on the 7.4.0 release candidate)

- Setup's Families window had a method named done(text), which replaced Qt's own QDialog.done(int). Every way of
  closing the window (Close, the window's close button, Move..., quitting Setup) called it with a number, raised
  "TypeError: QLabel.setText(int)" in an error box and left the window open, so Setup could only be force-quit.
  The same code shipped in 7.3.0.
- The method is renamed, and the stored Move action no longer hides the window's own move. A new test opens and
  closes the window every way.

## The projects table's columns can be widened

- Every column of the projects table can be dragged wider or narrower, the Project column included, so a long
  project name no longer needs a wider window. The columns are fitted to their contents once, when the projects
  first appear; after that the widths are the person's and a refresh of the list keeps them.

