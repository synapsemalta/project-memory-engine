# Project Memory 8.3.1 release candidate

Read references/API-8.3.1.md first for the current workflow. Use RELEASE-SCOPE.json
and native discovery for version evidence. Older versioned references are historical.
S9 validation is in progress; installation does not qualify automatic saving or
native hosts. Automatic defaults are enabled, subject to host capability, exact
identity and current-input guards. Handoff stays disabled.

Use MEMORY_DIRECT_IO=1 for every local caller. Preserve both stores, history,
vectors, identities, settings and paired backups. Read-only requests use supported
discovery/search/status without task creation, input capture or checkpoints.
For authorized changes, follow API-8.3.1 request capture, context preparation,
native checkpoint, guarded consolidation and receipt verification. Recovered
checkpoints are provisional. Never fabricate user confirmation or hook trust.

The API reference is complete. Never read this skill's scripts to work around a
refusal: read the error's message and retry_action, fix the call and send it again.
