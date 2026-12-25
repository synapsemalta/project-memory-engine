# Security

Project Memory keeps what people work on, so a hole in it matters.

**Please don't open an issue for a security problem.** Report it privately instead: on this repository's **Security** page with
**Report a vulnerability**, or by e-mail to info@synapsemalta.com. Say how to see the problem, on which system and version, and
what somebody could do with it. Use made-up projects, never a real memory.

You get an answer as soon as we can give one; this is a small project without fixed hours. When the problem is real, a corrected
version comes first and the description after it, with your name if you want.

Corrections are made for the newest version only.

## What it is built to hold

- The install line opens only the released file: its fingerprint stands in the script, not beside the file.
- The control panel answers only on this computer (127.0.0.1), only to a page opened with a one-time link from Setup, and refuses
  requests that other web pages send.
- A project's memory is written only in the folder and on the computer it belongs to. A copy that Setup did not move there is
  refused.
- An AI app can search only the projects set up for it. Private projects stay closed to the others.
- A decision or a rule proposed by an AI applies only after the person accepted it.
- Values that look like passwords or keys are blanked before a checkpoint is saved. This is a net with holes: don't put secrets
  into chats.

Whoever can already run programs as you on your computer can read your files, and your memories with them.
