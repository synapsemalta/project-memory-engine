#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Preserved Project Memory v6.0.1 regressions (PM601-TEST-029..040)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

from test_continuity_core import HELPER
from test_continuity_core import HOOK
from test_continuity_core import PM6Acceptance
from test_continuity_core import RELEASE_ROOT
from test_continuity_core import last_json
from test_continuity_core import install_scripts


BLOCK_REASON = (
    "Manual compaction requires a semantic checkpoint. Save one, then retry compaction."
)
LEGACY_V60_HELPER = Path(__file__).resolve().parent / "fixtures/legacy_v60_helper.py"
LEGACY_V602_HELPER = Path(__file__).resolve().parent / "fixtures/legacy_v602_helper.py"
LEGACY_V602_SHA256 = "09bdf006085cb06efb8a86c933c3e7efa753a6ca1da251bd987d467c16061ac5"
# 7.0.2: both shipped hook manifests also register Stop (added after 6.0.1). Each set is still the manifest's.
CODEX_CAPABILITIES = {
    "SessionStart", "SubagentStart", "UserPromptSubmit", "PostToolUse",
    "PreCompact", "PostCompact", "Stop",
}
CLAUDE_CAPABILITIES = CODEX_CAPABILITIES | {"PostToolBatch"}


class PM601Acceptance(unittest.TestCase):
    new_project = PM6Acceptance.new_project
    run_cli = PM6Acceptance.run_cli
    write_json = PM6Acceptance.write_json
    checkpoint = PM6Acceptance.checkpoint
    compact = PM6Acceptance.compact
    resume = PM6Acceptance.resume
    status = PM6Acceptance.status
    db = staticmethod(PM6Acceptance.db)
    cdb = staticmethod(PM6Acceptance.cdb)
    project_helper = staticmethod(PM6Acceptance.project_helper)
    payload = staticmethod(PM6Acceptance.payload)
    query = staticmethod(PM6Acceptance.query)

    @classmethod
    def setUpClass(cls):
        cls.suite_root = Path(tempfile.mkdtemp(prefix="pm601-acceptance."))
        cls.counter = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.suite_root, ignore_errors=True)

    @staticmethod
    def _hook_module():
        spec = importlib.util.spec_from_file_location("pm601_hook", HOOK)
        if spec is None or spec.loader is None:
            raise AssertionError("could not import canonical hook")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _run_hook(root: Path, host: str, event: dict) -> subprocess.CompletedProcess[str]:
        clean_env = dict(os.environ)
        for key in (
            "PROJECT_MEMORY_ADAPTER_MODE", "PROJECT_MEMORY_HOOK_CAPABILITIES",
            "PROJECT_MEMORY_HOST",
        ):
            clean_env.pop(key, None)
        payload = dict(event)
        payload.setdefault("cwd", str(root))
        payload.setdefault("session_id", f"{host}-session")
        payload.setdefault("agent_id", "root")
        if host == "claude-code":
            # 7.2: Claude Code always names its transcript, in its own folder.
            payload.setdefault("transcript_path", f"/home/user/.claude/projects/fixture/{payload['session_id']}.jsonl")
        return subprocess.run(
            [sys.executable, str(HOOK), "--host", host],
            input=json.dumps(payload), text=True, capture_output=True,
            check=False, timeout=30, env=clean_env,
        )

    @staticmethod
    def _enable_manual_guard(root: Path) -> None:
        path = root / "project_memory/config.yaml"
        text = path.read_text(encoding="utf-8")
        old = "block_manual_compact_without_checkpoint: false"
        if old not in text:
            raise AssertionError("continuity guard default was not generated")
        path.write_text(text.replace(old, "block_manual_compact_without_checkpoint: true"),
                        encoding="utf-8")

    def _standalone_status(self, root: Path, host: str, session: str) -> dict:
        result = self.run_cli(
            root, "continuity_status", "--host", host,
            "--host-session-id", session, "--agent-id", "root", check=True,
        )
        return last_json(result.stdout)

    # PM601-TEST-029
    def test_029_codex_manual_precompact_uses_universal_stop_shape(self):
        root = self.new_project("codex-manual-shape")
        self._enable_manual_guard(root)
        result = self._run_hook(root, "codex", {
            "hook_event_name": "PreCompact", "trigger": "manual",
            "session_id": "codex-manual", "turn_id": "turn-29",
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "continue": False,
            "stopReason": BLOCK_REASON,
        })

    # PM601-TEST-030
    def test_030_claude_manual_precompact_uses_decision_block_shape(self):
        root = self.new_project("claude-manual-shape")
        self._enable_manual_guard(root)
        result = self._run_hook(root, "claude-code", {
            "hook_event_name": "PreCompact", "trigger": "manual",
            "session_id": "claude-manual", "turn_id": "turn-30",
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "decision": "block",
            "reason": BLOCK_REASON,
        })

    # PM601-TEST-031
    def test_031_automatic_and_postcompact_paths_are_fail_open(self):
        root = self.new_project("compact-fail-open")
        self._enable_manual_guard(root)
        for host in ("codex", "claude-code", "portable"):
            for name, trigger in (("PreCompact", "auto"),
                                  ("PostCompact", "auto"),
                                  ("PostCompact", "manual")):
                with self.subTest(host=host, event=name, trigger=trigger):
                    result = self._run_hook(root, host, {
                        "hook_event_name": name, "trigger": trigger,
                        "session_id": f"{host}-{name}-{trigger}",
                        "turn_id": "turn-31",
                    })
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), "")

    # PM601-TEST-032
    def test_032_project_discovery_is_capability_and_major_version_safe(self):
        module = self._hook_module()

        def fixture(name: str, version: str | None, capabilities: bool = True,
                    helper: bool = True) -> tuple[Path, Path]:
            root = self.suite_root / f"discovery-{name}"
            nested = root / "one/two/three"
            nested.mkdir(parents=True)
            pm = root / "project_memory"
            (pm / "scripts").mkdir(parents=True)
            (pm / "memory.sqlite").write_bytes(b"fixture")
            if helper:
                markers = "\n".join(
                    f"def {item}():\n    pass"
                    for item in ("cmd_checkpoint", "cmd_resume", "cmd_compaction_event",
                                 "cmd_continuity_status")
                ) if capabilities else ""
                version_line = f'SKILL_VERSION = "{version}"\n' if version else ""
                (pm / "scripts/memory_db.py").write_text(
                    version_line + markers + "\n", encoding="utf-8"
                )
            return root, nested

        for name, version in (("v600", "6.0"), ("v601", "6.0.1"),
                              ("future", "6.9.7")):
            root, nested = fixture(name, version)
            found = module._find_project(str(nested))
            self.assertIsNotNone(found, version)
            self.assertEqual(Path(found[0]), root.resolve())

        _, old_nested = fixture("v55", "5.5", capabilities=True)
        self.assertIsNone(module._find_project(str(old_nested)))
        _, no_helper_nested = fixture("no-helper", None, helper=False)
        self.assertIsNone(module._find_project(str(no_helper_nested)))

    # PM601-TEST-033
    def test_033_native_heartbeat_persists_then_expires(self):
        root = self.new_project("heartbeat-freshness")
        event = {
            "hook_event_name": "SessionStart", "source": "startup",
            "session_id": "heartbeat-codex", "turn_id": "turn-33",
        }
        result = self._run_hook(root, "codex", event)
        self.assertEqual(result.returncode, 0, result.stderr)
        fresh = self._standalone_status(root, "codex", "heartbeat-codex")
        self.assertEqual(fresh["adapter_mode"], "native-hooks")
        self.assertEqual(fresh["hook_capabilities_source"], "heartbeat")
        self.assertEqual(set(fresh["hook_capabilities"]), CODEX_CAPABILITIES)
        self.assertTrue(fresh["hook_heartbeat_fresh"])
        self.assertEqual(fresh["hook_last_event"], "SessionStart")
        self.assertIsNotNone(fresh["hook_last_seen_ts"])

        conn = sqlite3.connect(self.cdb(root))
        try:
            row = conn.execute(
                "SELECT key, value FROM continuity_meta "
                "WHERE key LIKE 'adapter_heartbeat:%codex%'"
            ).fetchone()
            self.assertIsNotNone(row)
            payload = json.loads(row[1])
            payload["last_seen_ts"] = "2000-01-01T00:00:00Z"
            conn.execute("UPDATE continuity_meta SET value=? WHERE key=?",
                         (json.dumps(payload, sort_keys=True), row[0]))
            conn.commit()
        finally:
            conn.close()

        stale = self._standalone_status(root, "codex", "heartbeat-codex")
        self.assertEqual(stale["adapter_mode"], "shell-only")
        self.assertEqual(stale["hook_capabilities_source"], "heartbeat")
        self.assertEqual(stale["hook_capabilities"], [])
        self.assertFalse(stale["hook_heartbeat_fresh"])
        self.assertGreater(stale["hook_heartbeat_age_seconds"], 24 * 60 * 60)

    # PM601-TEST-034
    def test_034_reported_capabilities_match_each_host_manifest(self):
        root = self.new_project("host-capabilities")
        cases = (
            ("codex", "codex-capabilities",
             RELEASE_ROOT / "codex-plugin-folder/project-memory/hooks/hooks.json",
             CODEX_CAPABILITIES),
            ("claude-code", "claude-capabilities",
             RELEASE_ROOT / "claude-plugin-folder/project-memory/hooks/hooks.json",
             CLAUDE_CAPABILITIES),
        )
        for host, session, manifest_path, expected in cases:
            with self.subTest(host=host):
                result = self._run_hook(root, host, {
                    "hook_event_name": "SessionStart", "source": "startup",
                    "session_id": session, "turn_id": "turn-34",
                })
                self.assertEqual(result.returncode, 0, result.stderr)
                actual_manifest = set(json.loads(
                    manifest_path.read_text(encoding="utf-8")
                )["hooks"].keys())
                status = self._standalone_status(root, host, session)
                self.assertEqual(set(status["hook_capabilities"]), actual_manifest)
                self.assertEqual(actual_manifest, expected)
        self.assertNotIn("PostToolBatch", self._standalone_status(
            root, "codex", "codex-capabilities"
        )["hook_capabilities"])

    # PM601-TEST-035
    def test_035_optional_scalar_collections_normalize_without_character_splitting(self):
        root = self.new_project("optional-normalization")
        payload = self.payload(
            test_state="Not run", active_subagents="agent-1", notes="One note",
            future_field={"preserved": True},
        )
        result = self.checkpoint(root, payload)
        row = self.query(
            self.cdb(root), "SELECT payload_json FROM checkpoints WHERE checkpoint_id=?",
            (result["checkpoint_id"],),
        )[0]
        stored = json.loads(row["payload_json"])
        self.assertEqual(stored["test_state"], ["Not run"])
        self.assertEqual(stored["active_subagents"], ["agent-1"])
        self.assertEqual(stored["notes"], ["One note"])
        self.assertEqual(stored["future_field"], {"preserved": True})
        current = (root / "project_memory/CURRENT.md").read_text(encoding="utf-8")
        self.assertIn("- Not run", current)
        self.assertNotIn("\n- N\n- o\n- t\n", current)
        self.assertIn("agent-1", self.resume(root)["capsule"])

        for field, value in (("test_state", 7), ("active_subagents", False),
                             ("notes", {"bad": True})):
            with self.subTest(field=field):
                bad = self.payload(**{field: value})
                path = self.write_json(root, f"bad-{field}", bad)
                outcome = self.run_cli(
                    root, "checkpoint", "--from-json", str(path), "--trigger", "test",
                    "--host", "test", "--host-session-id", f"bad-{field}",
                )
                self.assertEqual(outcome.returncode, 6)
                self.assertIn(field, outcome.stderr)

    # PM601-TEST-036
    def test_036_legacy_scalar_checkpoint_resumes_without_rewriting_hash(self):
        root = self.new_project("legacy-scalar-read")
        cp = self.checkpoint(root)
        conn = sqlite3.connect(self.cdb(root))
        try:
            row = conn.execute(
                "SELECT payload_json FROM checkpoints WHERE checkpoint_id=?",
                (cp["checkpoint_id"],),
            ).fetchone()
            payload = json.loads(row[0])
            payload["test_state"] = "Not run"
            payload["active_subagents"] = "legacy-agent"
            payload["notes"] = "legacy note"
            raw = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False)
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            conn.execute(
                "UPDATE checkpoints SET payload_json=?, payload_sha256=? "
                "WHERE checkpoint_id=?", (raw, digest, cp["checkpoint_id"]),
            )
            conn.commit()
        finally:
            conn.close()

        resumed = self.resume(root)
        self.assertIn("Not run", resumed["capsule"])
        self.assertIn("legacy-agent", resumed["capsule"])
        after = self.query(
            self.cdb(root),
            "SELECT payload_json,payload_sha256 FROM checkpoints WHERE checkpoint_id=?",
            (cp["checkpoint_id"],),
        )[0]
        self.assertEqual(after["payload_json"], raw)
        self.assertEqual(after["payload_sha256"], digest)

    # PM601-TEST-037
    def test_037_resume_then_durable_save_synchronizes_every_projection(self):
        root = self.new_project("durable-save-sync")
        cp = self.checkpoint(root)
        self.compact(root, "pre")
        self.compact(root, "post")
        self.resume(root)
        saved_output = self.run_cli(
            root, "add_step", "--type", "implementation", "--summary",
            "Durable recovery save", "--tags", "recovery,durable,projection",
            check=True,
        ).stdout
        saved = next(
            line.strip() for line in saved_output.splitlines()
            if re.fullmatch(r"STEP-\d+", line.strip())
        )
        state = self.query(
            self.cdb(root), "SELECT * FROM agent_state WHERE agent_id='root'"
        )[0]
        marker = json.loads(next(
            (root / "project_memory/runtime/sessions").glob("*/resume_required.json")
        ).read_text(encoding="utf-8"))
        current_json = json.loads(next(
            (root / "project_memory/runtime/sessions").glob("*/current.json")
        ).read_text(encoding="utf-8"))
        current_md = (root / "project_memory/CURRENT.md").read_text(encoding="utf-8")
        self.assertFalse(bool(state["resume_required"]))
        self.assertFalse(marker["required"])
        self.assertFalse(current_json["resume_required"])
        self.assertEqual(marker["generation"], state["compaction_generation"])
        self.assertEqual(current_json["generation"], state["compaction_generation"])
        self.assertEqual(current_json["checkpoint_id"], cp["checkpoint_id"])
        self.assertEqual(current_json["last_durable_step_id"], saved)
        self.assertIn("- resume_required: false", current_md)
        self.assertIn(f"- last_durable_step: {saved}", current_md)

    # PM601-TEST-038
    def test_038_recovered_and_promotion_retry_keep_projections_synchronized(self):
        root = self.new_project("recovered-promotion-sync")
        cp = self.checkpoint(root)
        self.compact(root, "pre")
        self.compact(root, "post")
        recovered_event = self.write_json(root, "recovered", {
            "host": "test", "session_id": "session-a", "turn_id": "turn-38",
            "agent_id": "root", "successful_post_recovery_save": True,
        })
        self.run_cli(
            root, "compaction_event", "--phase", "recovered", "--trigger", "unknown",
            "--from-json", str(recovered_event), "--host", "test",
            "--host-session-id", "session-a", "--agent-id", "root", check=True,
        )
        marker = json.loads(next(
            (root / "project_memory/runtime/sessions").glob("*/resume_required.json")
        ).read_text(encoding="utf-8"))
        current_json_path = next(
            (root / "project_memory/runtime/sessions").glob("*/current.json")
        )
        self.assertFalse(marker["required"])
        self.assertFalse(json.loads(current_json_path.read_text())["resume_required"])
        self.assertIn("- resume_required: false",
                      (root / "project_memory/CURRENT.md").read_text())

        plan = {
            "checkpoint_id": cp["checkpoint_id"],
            "items": [{
                "item_key": "sync-step", "kind": "step",
                "type": "implementation", "summary": "Promoted synchronized step",
                "tags": "promotion,sync,continuity",
            }],
        }
        plan_path = self.write_json(root, "sync-promotion", plan)
        before_steps = self.query(self.db(root), "SELECT COUNT(*) c FROM steps")[0]["c"]
        first = last_json(self.run_cli(
            root, "promote_checkpoint", "--from-json", str(plan_path), check=True
        ).stdout)
        second = last_json(self.run_cli(
            root, "promote_checkpoint", "--from-json", str(plan_path), check=True
        ).stdout)
        self.assertEqual(self.query(self.db(root), "SELECT COUNT(*) c FROM steps")[0]["c"],
                         before_steps + 1)
        self.assertEqual(first["last_durable_step_id"], second["last_durable_step_id"])
        self.assertTrue(second["durable_ids"][0]["reused"])
        current_json = json.loads(current_json_path.read_text(encoding="utf-8"))
        self.assertEqual(current_json["last_durable_step_id"],
                         first["last_durable_step_id"])
        self.assertEqual(current_json["checkpoint_status"], "promoted")
        current_md = (root / "project_memory/CURRENT.md").read_text(encoding="utf-8")
        self.assertIn("- checkpoint_status: promoted", current_md)
        self.assertIn(f"- last_durable_step: {first['last_durable_step_id']}", current_md)
        (root / "project_memory/CURRENT.md").write_text(
            current_md + "\nmanual edit\n", encoding="utf-8"
        )
        health = self.run_cli(root, "healthcheck", check=True).stdout
        self.assertIn("CURRENT.md checksum does not match", health)
        self.assertIn("refresh_projections", health)

    # PM601-TEST-039
    def test_039_v600_patch_upgrade_preserves_vectors_and_is_idempotent(self):
        root = self.new_project("v600-upgrade", helper=LEGACY_V60_HELPER)
        old_helper = self.project_helper(root)
        self.run_cli(
            root, "add_step", "--type", "implementation", "--summary", "Vector seed",
            "--tags", "vector,upgrade,seed", helper=old_helper, check=True,
        )
        self.checkpoint(root, self.payload(test_state="Not run"))
        step_id = self.query(
            self.db(root), "SELECT step_id FROM steps ORDER BY rowid DESC LIMIT 1"
        )[0][0]
        vector = struct.pack("<fff", 0.125, -0.5, 1.25)
        conn = sqlite3.connect(self.db(root))
        try:
            conn.execute(
                "INSERT INTO embeddings(kind,ref_id,model,dim,vec,updated_ts) "
                "VALUES (?,?,?,?,?,?)",
                ("steps", step_id, "fixture-vector-v1", 3, vector,
                 "2026-08-13T00:00:00Z"),
            )
            conn.commit()
        finally:
            conn.close()

        durable_tables = ("sessions", "steps", "tasks", "decisions", "artifacts",
                          "files", "embeddings", "checkpoint_promotions")
        continuity_tables = ("host_sessions", "agent_state", "checkpoints",
                             "emergency_snapshots", "compaction_events")
        before_durable = {
            table: self.query(self.db(root), f"SELECT COUNT(*) c FROM {table}")[0]["c"]
            for table in durable_tables
        }
        before_continuity = {
            table: self.query(self.cdb(root), f"SELECT COUNT(*) c FROM {table}")[0]["c"]
            for table in continuity_tables
        }
        vector_before = self.query(
            self.db(root),
            "SELECT kind,ref_id,model,dim,hex(vec) AS vec_hex FROM embeddings",
        )[0]
        legacy_patch_backup = (
            root / "project_memory/memory.sqlite.pre-v6.0.2.bak"
        )
        legacy_patch_backup.write_bytes(b"preserve-existing-v6.0.2-backup\n")
        preserved_backups = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (root / "project_memory").glob("*.bak")
        }

        install_scripts(HELPER, old_helper.parent)
        first = self.run_cli(root, "upgrade", helper=old_helper, check=True)
        after_durable = {
            table: self.query(self.db(root), f"SELECT COUNT(*) c FROM {table}")[0]["c"]
            for table in durable_tables
        }
        after_continuity = {
            table: self.query(self.cdb(root), f"SELECT COUNT(*) c FROM {table}")[0]["c"]
            for table in continuity_tables
        }
        self.assertEqual(after_durable["steps"], before_durable["steps"] + 1)
        for table in durable_tables:
            if table != "steps":
                self.assertEqual(after_durable[table], before_durable[table], table)
        self.assertEqual(after_continuity, before_continuity)
        vector_after = self.query(
            self.db(root),
            "SELECT kind,ref_id,model,dim,hex(vec) AS vec_hex FROM embeddings",
        )[0]
        self.assertEqual(tuple(vector_after), tuple(vector_before))
        self.assertTrue(Path(str(self.db(root)) + ".pre-v6.0.4.bak").is_file())
        self.assertTrue(Path(str(self.cdb(root)) + ".pre-v6.0.4.bak").is_file())
        for name, digest in preserved_backups.items():
            path = root / "project_memory" / name
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)

        step_count = after_durable["steps"]
        patch_backup_hashes = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (root / "project_memory").rglob("*.pre-v6.0.4.bak")
        }
        second = self.run_cli(root, "upgrade", helper=old_helper, check=True)
        self.assertIn("already current", second.stdout.lower())
        self.assertEqual(self.query(self.db(root), "SELECT COUNT(*) c FROM steps")[0]["c"],
                         step_count)
        for path in (root / "project_memory").rglob("*.pre-v6.0.4.bak"):
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                             patch_backup_hashes[path.name])
        self.assertIn("v6.0.4", first.stdout)

    # PM601-TEST-040
    def test_040_final_tree_archives_versions_and_canonical_bytes_are_clean(self):
        # 6.1 documented replacement; retained legacy assertion follows for old trees.
        if (RELEASE_ROOT / "release/verify_v610.py").exists():
            # 7.0.2: verify_v620 (behind verify_v610.py) is pinned to the 6.2.0 release. Today's tree is held to the
            # same contract without the pins (release_contract_702), plus the shipped VERIFY-PACKAGE.py.
            from release_contract_702 import verify_release_tree
            verify_release_tree(self, RELEASE_ROOT)
            return
        forbidden_dirs = {"__MACOSX", "__pycache__", ".pytest_cache", ".coverage-cache",
                          ".venv", "venv"}
        forbidden_files = {".DS_Store", ".coverage", "memory.sqlite",
                           "continuity.sqlite", "memory.sqlite.lock",
                           "continuity.sqlite.lock", "memory.sqlite.probe.json"}

        bad_disk = []
        for path in RELEASE_ROOT.rglob("*"):
            rel = path.relative_to(RELEASE_ROOT)
            if any(part in forbidden_dirs for part in rel.parts):
                bad_disk.append(str(rel))
            elif path.is_file() and (
                path.name in forbidden_files or path.name.startswith("._") or
                path.suffix in {".pyc", ".pyo", ".swp", ".swo"} or
                path.name.endswith(("-wal", "-shm", "-journal"))
            ):
                bad_disk.append(str(rel))
        self.assertEqual(bad_disk, [])

        canonical_helper = HELPER.read_bytes()
        canonical_hook = HOOK.read_bytes()
        helper_copies = [
            RELEASE_ROOT / "codex-plugin-folder/project-memory/skills/project-memory/scripts/memory_db.py",
            RELEASE_ROOT / "codex-plugin-folder/project-memory/mcp-server/memory_db.py",
            RELEASE_ROOT / "claude-plugin-folder/project-memory/skills/project-memory/scripts/memory_db.py",
            RELEASE_ROOT / "claude-plugin-folder/project-memory/mcp-server/memory_db.py",
        ]
        hook_copies = [
            RELEASE_ROOT / "codex-plugin-folder/project-memory/hooks/continuity_hook.py",
            RELEASE_ROOT / "codex-plugin-folder/project-memory/skills/project-memory/scripts/continuity_hook.py",
            RELEASE_ROOT / "claude-plugin-folder/project-memory/hooks/continuity_hook.py",
            RELEASE_ROOT / "claude-plugin-folder/project-memory/skills/project-memory/scripts/continuity_hook.py",
        ]
        for path in helper_copies:
            self.assertEqual(path.read_bytes(), canonical_helper, path)
        for path in hook_copies:
            self.assertEqual(path.read_bytes(), canonical_hook, path)

        helper_text = canonical_helper.decode("utf-8")
        self.assertRegex(helper_text, r"SKILL_VERSION\s*=\s*['\"]6\.0\.4['\"]")
        self.assertRegex(helper_text, r"SCHEMA_VERSION\s*=\s*['\"]6['\"]")
        self.assertRegex(helper_text, r"CONTINUITY_SCHEMA_VERSION\s*=\s*['\"]1['\"]")
        self.assertRegex(helper_text, r"INDEX_FORMAT_VERSION\s*=\s*2")
        self.assertNotIn("SKILL_VERSION = '6.0'", canonical_hook.decode("utf-8"))
        for rel in (
            "codex-plugin-folder/project-memory/.codex-plugin/plugin.json",
            "claude-plugin-folder/project-memory/.claude-plugin/plugin.json",
        ):
            self.assertEqual(json.loads((RELEASE_ROOT / rel).read_text())["version"], "6.0.4")
        self.assertIn('version = "6.0.4"', (RELEASE_ROOT /
            "codex-plugin-folder/project-memory/mcp-server/pyproject.toml").read_text())
        self.assertIn("__version__ = '6.0.4'", (RELEASE_ROOT /
            "codex-plugin-folder/project-memory/mcp-server/project_memory_server.py").read_text())
        self.assertEqual(
            hashlib.sha256(LEGACY_V602_HELPER.read_bytes()).hexdigest(),
            LEGACY_V602_SHA256,
        )
        self.assertRegex(
            LEGACY_V602_HELPER.read_text(encoding="utf-8"),
            r"SKILL_VERSION\s*=\s*['\"]6\.0\.2['\"]",
        )

        archives = list(RELEASE_ROOT.glob("project-memory-*.skill"))
        archives += [RELEASE_ROOT / "project-memory.plugin",
                     RELEASE_ROOT / "project-memory-claude-code.zip"]
        optional_outer = os.environ.get("PROJECT_MEMORY_OUTER_ARCHIVE")
        if optional_outer:
            archives.append(Path(optional_outer))
        self.assertTrue(all(path.is_file() for path in archives), archives)

        archive_bad = []
        for archive_path in archives:
            with zipfile.ZipFile(archive_path) as archive:
                names = archive.namelist()
                for name in names:
                    parts = Path(name).parts
                    if (name.startswith(("/", "\\")) or ".." in parts or
                            any(part in forbidden_dirs for part in parts) or
                            any(part.startswith("._") for part in parts) or
                            Path(name).name in forbidden_files or
                            Path(name).suffix in {".pyc", ".pyo", ".swp", ".swo"} or
                            Path(name).name.endswith(("-wal", "-shm", "-journal"))):
                        archive_bad.append(f"{archive_path.name}:{name}")
        self.assertEqual(archive_bad, [])


del PM6Acceptance  # Prevent unittest discovery from running the imported v6 class twice.


if __name__ == "__main__":
    unittest.main(verbosity=2)
