# Cowork host dispatcher — development transport

This folder contains root admission, verified code snapshots, isolated API2 worker
dispatch and a runnable local MCP stdio server. The installer includes it in a
reviewable plugin ZIP using the installed private interpreter. It has not yet been
connected to a real Cowork session. Native qualification is false.

`project_memory_cowork_roots.py` reads the setup activation registry, with an exact
root and an explicit `cowork` host entry. No ancestor, global latest project,
relative path, symlink or junction is a substitute. Registry/source reads are
bounded and checked for changes during reading. Native macOS and Windows storage
guards run before reads. Linux VM execution is refused; live FUSE/network stores
are unsupported.

Activation records Python helper hashes and the two named helper policy assets.
Neither databases, runtime files nor arbitrary JSON documents are included. The
literal API2/schema8/3 engine contract is read without executing the engine.
Supported engine versions are6.4.2 and6.5.0; unknown contracts require review.

A snapshot contains only approved Python files and policy assets in a private
directory. Before delegating a call, use `snapshot.revalidate()` to check fresh
activation, source bytes, the copied bytes and the exact snapshot inventory.
Snapshots never import an engine or open SQLite themselves.

The platform guards are exact, unchanged copies of the canonical development
sources. A regression compares their bytes:

- `pm_cowork_storage.py`: Mac canonical `memory_v65_storage.py`.
- `pm_cowork_windows_fs.py`: Windows canonical `memory_v62_fs.py`.

Do not edit these copies independently. Windows tests on a Mac are not native
Windows ACL/reparse or host qualification.

Each request uses a fresh isolated worker and the selected project's approved
engine. The 18-tool MCP catalog requires explicit roots for memory operations,
excludes legacy API1/add_step and paginates the project list. Reply sizes and worker
concurrency are bounded. Lost worker outcomes retain the original operation ID
and report unknown commitment; cleanup cannot replace a known committed receipt.
SDK identity and confirmation callbacks are not invented or forwarded. Existing
protected preparation therefore refuses when current native capture is absent.

The combined routing, dispatcher and stdio suite passes61 tests, including a positive saved-record search with no
database changes, checkpoint replay/read-back, and recovery-package delivery
whose exact text bytes plus framing match the shared ledger. Duplicate recovery
delivery returns references; required-core overflow returns no partial package.
These are synthetic-client tests using disposable stores, not Cowork evidence.

MCP cancellation shields termination/reaping from the SDK's level cancellation
and repeated raw asyncio cancellation. Tests include an uncooperative worker,
a checkpoint committed before cancellation, and a lost reply after timeout.
Inspection finds the original receipt and a same-operation retry does not save
twice. A read-only receipt inspection is not reported as a new commit.

The persistent server now checks public code/plugin fingerprints and project hook
activity before client calls. No calls means idle; two completed calls without a
new hook observation produce an explicitly unconfirmed project-level warning on
the next report. Reconnect starts a fresh RAM window. Diagnostics are finalized
inside recovery accounting and cannot invalidate a known receipt. The four pure
health modules are exact canonical copies maintained by tools/sync_engine_650.py.

The plugin launches this source with the installed private Python using structured
arguments and an explicit native activation registry. No runtime download is
needed for this connector. The separate embedding bridge retains its existing
launcher and dependencies. The standalone pyproject is an alternative package
description; no wheel or native Cowork qualification follows from these tests.
Real host proofs, H5 import/permissions and H7 review if needed remain. A connection
alone does not establish an Assisted tier or automatic checkpointing.
