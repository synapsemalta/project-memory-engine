# Documented 6.1 replacements for retained packaging assertions

Case 040 now checks software 6.1.0, core schemas 7/2, INDEX 2, all core/facade/hook copies, manifest hashes, normalized nested artifacts and unchanged frozen fixture digests. The compatibility engine intentionally stays 6.0.4/schema6/continuity1. All forbidden runtime/metadata checks remain.

Case 064 now checks Mac/Linux and Windows source parity for every common core/reference/test/release file, platform launchers, matching nested artifacts and source-bound acceptance evidence. Missing or non-native evidence still refuses strict certification. Review construction is allowed only under an explicit candidate name and recorded gate results. Tests exercise negative gates; no missing mandatory category is counted as passed.

The other 95 retained regression cases and frozen 5.5/6.0/6.0.1/6.0.2 fixture bytes are unchanged. The original R2 archives remain frozen outside the 6.1 directory.
