# Adapter maintenance in 8.3.1

Adapter repair replaces only the listed host integration code in an existing
8.3.1 installation. It never opens a memory database, restores a database, edits
host settings or grants hook/plugin trust. Whole-engine upgrades use the separate
paired-preservation procedure.

Use a reviewed adapter release and obtain its `ADAPTER-RELEASE.json` SHA-256 from
the release evidence. Every listed source file is checked against that manifest.
A project package names its affected hosts; shared helpers require all affected
hosts to be named. Application repair covers the native Cowork connector. Codex
and Claude Code adapters reside in each selected project. Signed `.app` bundles
are never edited.

From a verified engine package, preview a repair:

```sh
python3 -B ADAPTER-UPDATE.py update --kind project --target /absolute/project \
  --release /absolute/adapter-release --manifest-sha256 RELEASE_SHA256 \
  --operation-id NEW_UUID
```

Stop **every caller of that target**, inspect the preview, and add
`--apply --quiesced` only after callers have actually stopped. Keep them stopped
until the operation commits. The maintenance lock serializes repair commands;
it cannot stop or reload a host process for you.

The same tool lives in an installed project's
`project_memory/scripts/pm_adapter_setup.py`. The installed application provides
`adapter_setup.py -- <engine arguments>` using its verified retained engine and
private interpreter. Use `--kind application --target /absolute/release/app` for
the installed Cowork connector. No target is inferred from a recent chat.

After interruption, inspect the exact operation and retry with the same manifest
hash and operation UUID. Do not use a new UUID to repair a lost reply.

```sh
python3 -B ADAPTER-UPDATE.py status --kind project --target /absolute/project \
  --operation-id ORIGINAL_UUID
```

The retained operation keeps prior and installed source bytes, hashes, modes,
protected configuration observations, and its receipt. Partial file replacement
is recoverable. Unrelated edits, aliases, a changed package or changed protected
settings refuse continuation and preserve the evidence for review. A committed
retry returns its historical receipt; it does not reinstall code or claim the
release is still active.

To revert the current repair, preview with a fresh rollback operation UUID:

```sh
python3 -B ADAPTER-UPDATE.py rollback --kind project --target /absolute/project \
  --original-operation-id UPDATE_UUID --operation-id ROLLBACK_UUID
```

Apply with `--apply --quiesced` after stopping callers. Rollback gets a new
activation generation even when the previous adapter bytes/version return.
Current stores, newer saves, pending effects and legitimate settings changes
remain. Older capability passes cannot qualify the new activation. Restart the
affected processes and perform the capability checks. If a host asks for hook or
plugin approval, the person supplies it.

Updating the installed Cowork connector does not replace an imported Claude
plugin. Export a new reviewable artifact from the installed app:

```sh
python3 -B adapter_setup.py --export-plugin /absolute/new-plugin.zip
```

The ZIP contains the current verified activation and matching source hashes.
Import it through Claude and review any requested permissions. The command never
imports it or clicks approval. Connection alone does not prove model tool
discovery, saving, recovery or automatic checkpointing.

The development builder is `tools/package_adapter_650.py`, with explicit source,
destination, target, hosts and release version. Generated packages have no
capability grants. Real-host update/rollback drills and Windows/Intel native
qualification remain separate release gates.
