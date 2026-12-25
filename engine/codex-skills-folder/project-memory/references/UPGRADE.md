# Upgrade to 6.2.1

Use the top-level START-HERE.md and UPGRADE.py from the verified platform archive. The updater admits an existing schema 8/3 pair, requires explicitly quiesced callers, takes paired online backups, preserves data and configuration, and installs the project-local MCP workflow. It does not migrate older schemas. Extraction and boot do not automatically install anything. Resume an interrupted helper-only install from the exact archive using --resume --apply --quiesced; changed memory refuses automatic resume. Never restore one database or old scripts alone.
