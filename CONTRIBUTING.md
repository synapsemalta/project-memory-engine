# Taking part

Thank you for looking. Reports from people who use Project Memory every day are worth the most, above all from Windows and Linux.

## Something doesn't work

[Open an issue](https://github.com/synapsemalta/project-memory-engine/issues/new/choose). Say what you did, what you expected and what
happened, with your system, your AI app and the version (Setup shows it at the top). Setup's **Diagnostics** page makes a report without your
memories and passwords; read it before you attach it. **Never paste a memory, a chat or a key into an issue**: everybody can read it.

A security problem goes another way: [SECURITY.md](SECURITY.md).

## You want to change something

1. For anything bigger than a small fix, open an issue first, so nobody works for nothing.
2. Fork the repository, change it, and run the tests of the part you touched ([docs/BUILDING.md](docs/BUILDING.md)). A fault that
   you fix gets a test that fails without the fix.
3. Send a pull request that says what changes for the person who uses it.

A pull request is a suggestion: only the maintainer can take it into this repository. Not every good idea fits, and an answer can
take a while.

What every change has to keep:

- A person's memory is never lost: no table, record or database side file of a real memory is dropped or written past the engine.
- Nothing an AI sends counts as the person's OK. Decisions and rules wait until the person accepts them.
- Nothing leaves the computer that the person didn't send. No usage statistics.
- A refusal says in plain words what to do next.
- Tests make their own projects in temporary folders, with made-up names.

## Licence of what you send

By sending a change you agree that it comes under the Apache License, Version 2.0, like the rest (section 5 of the
[licence](LICENSE)), and you say that you may give it. New source files start with these two lines, with your own name if you like:

    # Copyright 2026 <who made it>
    # SPDX-License-Identifier: Apache-2.0
