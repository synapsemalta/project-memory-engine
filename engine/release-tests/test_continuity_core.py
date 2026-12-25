#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Project Memory v6.0 core acceptance matrix (PM6-TEST-001..028)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


RELEASE_ROOT = Path(
    os.environ.get("PROJECT_MEMORY_RELEASE_ROOT", Path(__file__).resolve().parents[1])
).resolve()
HELPER = RELEASE_ROOT / "codex-skills-folder/project-memory/scripts/memory_db.py"
HOOK = HELPER.with_name("continuity_hook.py")
OLD_HELPER = Path(__file__).resolve().parent / "fixtures/legacy_v55_helper.py"
SERVER = RELEASE_ROOT / "codex-plugin-folder/project-memory/mcp-server/project_memory_server.py"


def install_scripts(helper: Path, scripts: Path) -> None:
    """7.0.2: a project gets the release's whole engine folder, as every install does since 6.5 (memory_db.py
    loads memory_v65_config.py and the other modules beside it). A helper of a past version (a fixture) is
    copied alone, as before."""
    helper = Path(helper)
    if helper.resolve() == HELPER.resolve():
        for source in sorted(HELPER.parent.glob("*.py")):
            shutil.copy2(source, scripts / source.name)
    else:
        shutil.copy2(helper, scripts / "memory_db.py")


def last_json(text: str) -> dict:
    for line in reversed(text.splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise AssertionError(f"no JSON object in output:\n{text[-2000:]}")


class PM6Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.suite_root = Path(tempfile.mkdtemp(prefix="pm6-acceptance."))
        cls.counter = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.suite_root, ignore_errors=True)

    def new_project(self, name: str, helper: Path = HELPER) -> Path:
        type(self).counter += 1
        root = self.suite_root / f"{self.counter:02d}-{name}"
        pm = root / "project_memory"
        scripts = pm / "scripts"
        scripts.mkdir(parents=True)
        install_scripts(helper, scripts)
        (pm / "config.yaml").write_text(
            'project_name: "PM6 acceptance fixture"\n'
            'goal: "Verify continuity behavior"\n'
            'stack: "Python, SQLite"\n\n'
            'embeddings:\n  mode: off\n',
            encoding="utf-8",
        )
        result = self.run_cli(root, "upgrade", helper=scripts / "memory_db.py")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return root

    @staticmethod
    def db(root: Path) -> Path:
        return root / "project_memory" / "memory.sqlite"

    @staticmethod
    def cdb(root: Path) -> Path:
        return root / "project_memory" / "runtime" / "continuity.sqlite"

    @staticmethod
    def project_helper(root: Path) -> Path:
        return root / "project_memory" / "scripts" / "memory_db.py"

    def run_cli(
        self,
        root: Path,
        *args: str,
        helper: Path | None = None,
        direct: bool = False,
        check: bool = False,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        executable = str(helper or self.project_helper(root))
        argv = [sys.executable, executable]
        if direct:
            argv.append("--direct-io")
        argv += [str(self.db(root)), *map(str, args)]
        effective_env = dict(os.environ)
        if env:
            effective_env.update(env)
        result = subprocess.run(
            argv, text=True, capture_output=True, check=False, env=effective_env,
            timeout=45,
        )
        if check and result.returncode != 0:
            self.fail(
                f"command failed ({result.returncode}): {' '.join(argv)}\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            )
        return result

    def write_json(self, root: Path, name: str, payload: dict) -> Path:
        path = root / f".{name}.json"
        path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        return path

    @staticmethod
    def payload(**overrides) -> dict:
        base = {
            "payload_version": 1,
            "objective": "Deliver Project Memory v6 safely",
            "current_subtask": "Verify the continuity lifecycle",
            "exact_next_action": "Run the next named acceptance assertion",
            "last_completed": "Fresh v6 fixture upgraded",
            "user_constraints": ["Never promote provisional guesses"],
            "working_files": [],
            "evidence": ["fixture upgrade completed"],
            "test_state": ["acceptance test running"],
            "provisional_hypotheses": ["The next assertion should pass"],
            "open_questions": [],
            "active_task_ids": ["TASK-0001"],
            "relevant_decision_ids": ["DEC-0001"],
            "active_subagents": [],
        }
        base.update(overrides)
        return base

    def checkpoint(
        self,
        root: Path,
        payload: dict | None = None,
        *,
        session: str = "session-a",
        agent: str = "root",
        model: str = "test-model-a",
        trigger: str = "policy",
        idem: str | None = None,
        direct: bool = False,
    ) -> dict:
        path = self.write_json(root, f"checkpoint-{session}-{agent}", payload or self.payload())
        args = [
            "checkpoint", "--from-json", str(path), "--trigger", trigger,
            "--host", "test", "--host-session-id", session,
            "--agent-id", agent, "--agent-type", "root" if agent == "root" else "subagent",
            "--model", model,
        ]
        if idem:
            args += ["--idempotency-key", idem]
        result = self.run_cli(root, *args, direct=direct, check=True)
        return last_json(result.stdout)

    def compact(
        self,
        root: Path,
        phase: str,
        *,
        session: str = "session-a",
        agent: str = "root",
        turn: str = "turn-1",
        trigger: str = "auto",
        extra: dict | None = None,
        direct: bool = False,
    ) -> dict:
        event = {
            "host": "test", "session_id": session, "turn_id": turn,
            "agent_id": agent, "agent_type": "root" if agent == "root" else "subagent",
            "hook_event_name": "PreCompact" if phase == "pre" else "PostCompact",
        }
        if extra:
            event.update(extra)
        path = self.write_json(root, f"compact-{phase}-{session}-{agent}-{turn}", event)
        result = self.run_cli(
            root, "compaction_event", "--phase", phase, "--trigger", trigger,
            "--from-json", str(path), "--host", "test",
            "--host-session-id", session, "--agent-id", agent,
            "--agent-type", "root" if agent == "root" else "subagent",
            direct=direct, check=True,
        )
        return last_json(result.stdout)

    def resume(
        self,
        root: Path,
        *,
        session: str = "session-a",
        agent: str = "root",
        max_chars: int | None = None,
        direct: bool = False,
    ) -> dict:
        args = [
            "resume", "--format", "json", "--host", "test",
            "--host-session-id", session, "--agent-id", agent,
        ]
        if max_chars is not None:
            args += ["--max-chars", str(max_chars)]
        return last_json(self.run_cli(root, *args, direct=direct, check=True).stdout)

    def status(self, root: Path, session: str = "session-a", agent: str = "root", **kwargs) -> dict:
        result = self.run_cli(
            root, "continuity_status", "--host", "test",
            "--host-session-id", session, "--agent-id", agent,
            check=True, **kwargs,
        )
        return last_json(result.stdout)

    @staticmethod
    def query(path: Path, sql: str, params=()):
        conn = sqlite3.connect(path)
        try:
            conn.row_factory = sqlite3.Row
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    # PM6-TEST-001
    def test_001_normal_checkpoint(self):
        root = self.new_project("normal-checkpoint")
        self.run_cli(
            root, "continuity_tick", "--count", "3", "--host", "test",
            "--host-session-id", "session-a", check=True,
        )
        result = self.checkpoint(root)
        rows = self.query(self.cdb(root), "SELECT * FROM checkpoints")
        self.assertEqual(len(rows), 1)
        canonical = json.dumps(json.loads(rows[0]["payload_json"]), sort_keys=True,
                               separators=(",", ":"), ensure_ascii=False)
        self.assertEqual(hashlib.sha256(canonical.encode()).hexdigest(),
                         rows[0]["payload_sha256"])
        self.assertIn(result["checkpoint_id"],
                      (root / "project_memory" / "CURRENT.md").read_text())
        self.assertEqual(self.status(root)["tool_calls_since_checkpoint"], 0)

    # PM6-TEST-002
    def test_002_duplicate_checkpoint(self):
        root = self.new_project("duplicate-checkpoint")
        first = self.checkpoint(root)
        second = self.checkpoint(root)
        self.assertEqual(first["checkpoint_id"], second["checkpoint_id"])
        self.assertTrue(second["deduplicated"])
        self.assertEqual(self.query(self.cdb(root), "SELECT COUNT(*) c FROM checkpoints")[0]["c"], 1)

    # PM6-TEST-003
    def test_003_automatic_compaction_mid_subtask(self):
        root = self.new_project("automatic-compaction")
        cp = self.checkpoint(root)
        pre = self.compact(root, "pre")
        post = self.compact(root, "post")
        capsule = self.resume(root)
        self.assertIsNotNone(pre["snapshot_id"])
        self.assertEqual(post["generation"], 1)
        self.assertEqual(capsule["checkpoint_id"], cp["checkpoint_id"])
        self.assertIn("Run the next named acceptance assertion", capsule["capsule"])

    # PM6-TEST-004
    def test_004_manual_compaction_default_fail_open(self):
        root = self.new_project("manual-compaction")
        self.checkpoint(root)
        pre = self.compact(root, "pre", trigger="manual")
        post = self.compact(root, "post", trigger="manual")
        self.assertFalse(pre["manual_block_recommended"])
        self.assertTrue(pre["fail_open"] and post["fail_open"])
        self.assertEqual(self.resume(root)["generation"], 1)

    # PM6-TEST-005
    def test_005_large_output_recovery_uses_preoperation_checkpoint(self):
        root = self.new_project("large-output")
        payload = self.payload(
            current_subtask="Checkpoint immediately before producing a huge diagnostic",
            exact_next_action="Resume by validating the saved diagnostic checksum",
            evidence=["planned output size: 500000 characters"],
        )
        cp = self.checkpoint(root, payload)
        self.compact(root, "pre", extra={"context_usage": 0.96})
        self.compact(root, "post", extra={"context_usage": 0.99})
        recovered = self.resume(root)
        self.assertEqual(recovered["checkpoint_id"], cp["checkpoint_id"])
        self.assertIn("saved diagnostic checksum", recovered["capsule"])

    # PM6-TEST-006
    def test_006_missing_pre_hook_still_recovers(self):
        root = self.new_project("missing-pre")
        cp = self.checkpoint(root)
        self.run_cli(
            root, "continuity_tick", "--count", "5", "--host", "test",
            "--host-session-id", "session-a", check=True,
        )
        post = self.compact(root, "post")
        recovered = self.resume(root)
        self.assertTrue(post["semantic_checkpoint_missing"] is False)
        self.assertEqual(recovered["checkpoint_id"], cp["checkpoint_id"])
        health = self.run_cli(root, "healthcheck", check=True).stdout
        self.assertIn("no matching pre event", health)

    # PM6-TEST-007
    def test_007_failing_pre_hook_writes_pending_and_fails_open(self):
        root = self.new_project("failing-pre")
        lock = Path(str(self.cdb(root)) + ".lock")
        lock.write_text("pid=999999 ts=test\n", encoding="utf-8")
        event = self.write_json(root, "locked-event", {
            "host": "test", "session_id": "session-a", "turn_id": "locked-turn",
            "agent_id": "root", "hook_event_name": "PreCompact",
        })
        result = self.run_cli(
            root, "compaction_event", "--phase", "pre", "--trigger", "auto",
            "--from-json", str(event), "--host", "test",
            "--host-session-id", "session-a", check=True,
        )
        data = last_json(result.stdout)
        self.assertTrue(data["fail_open"])
        self.assertFalse(data["ok"])
        pending = list((root / "project_memory" / "runtime" / "pending").glob("*.json"))
        self.assertEqual(len(pending), 1)
        lock.unlink()
        imported = self.resume(root)
        self.assertEqual(len(imported["pending_imported"]), 1)
        self.assertEqual(list((root / "project_memory" / "runtime" / "pending").glob("*.json")), [])

    # PM6-TEST-008
    def test_008_duplicate_post_hook(self):
        root = self.new_project("duplicate-post")
        self.checkpoint(root)
        self.compact(root, "pre")
        first = self.compact(root, "post")
        second = self.compact(root, "post")
        self.assertFalse(first["deduplicated"])
        self.assertTrue(second["deduplicated"])
        self.assertEqual(first["generation"], second["generation"])
        self.assertEqual(
            self.query(self.cdb(root), "SELECT COUNT(*) c FROM compaction_events WHERE phase='post'")[0]["c"],
            1,
        )

    # PM6-TEST-009
    def test_009_delayed_session_start_injects_once_per_generation(self):
        root = self.new_project("delayed-start")
        self.checkpoint(root)
        self.compact(root, "pre")
        self.compact(root, "post")
        event = {
            "hook_event_name": "SessionStart", "source": "compact",
            "cwd": str(root), "session_id": "session-a", "turn_id": "later-turn",
        }
        argv = [sys.executable, str(HOOK), "--host", "test"]
        first = subprocess.run(argv, input=json.dumps(event), text=True, capture_output=True,
                               check=False, timeout=30)
        second = subprocess.run(argv, input=json.dumps(event), text=True, capture_output=True,
                                check=False, timeout=30)
        self.assertIn("RECOVERY REQUIRED", first.stdout)
        self.assertEqual(second.stdout.strip(), "")
        self.assertFalse(self.status(root)["resume_capsule_needed"])

    # PM6-TEST-010
    def test_010_multiple_compactions_have_distinct_generations(self):
        root = self.new_project("multiple-compactions")
        self.checkpoint(root)
        for turn in ("turn-1", "turn-2"):
            self.compact(root, "pre", turn=turn)
            self.compact(root, "post", turn=turn)
        status = self.status(root)
        self.assertEqual(status["compaction_generation"], 2)
        marker = json.loads(next((root / "project_memory" / "runtime" / "sessions").glob("*/resume_required.json")).read_text())
        self.assertEqual(marker["generation"], 2)
        generations = [r["generation"] for r in self.query(
            self.cdb(root), "SELECT generation FROM compaction_events WHERE phase='post' ORDER BY compaction_event_id"
        )]
        self.assertEqual(generations, [1, 2])

    # PM6-TEST-011
    def test_011_model_change_resumes_same_checkpoint(self):
        root = self.new_project("model-change")
        cp = self.checkpoint(root, model="model-before")
        self.compact(root, "pre", extra={"model": "model-before"})
        self.compact(root, "post", extra={"model": "model-after"})
        recovered = self.resume(root)
        self.assertEqual(recovered["checkpoint_id"], cp["checkpoint_id"])

    # PM6-TEST-012
    def test_012_subagent_compaction_does_not_overwrite_root(self):
        root = self.new_project("subagent")
        root_cp = self.checkpoint(root)
        root_current = (root / "project_memory" / "CURRENT.md").read_bytes()
        child_cp = self.checkpoint(
            root, self.payload(current_subtask="Child-only analysis"),
            agent="worker-1",
        )
        self.compact(root, "pre", agent="worker-1")
        self.compact(root, "post", agent="worker-1")
        self.assertEqual((root / "project_memory" / "CURRENT.md").read_bytes(), root_current)
        self.assertNotEqual(root_cp["checkpoint_id"], child_cp["checkpoint_id"])
        self.assertEqual(self.status(root, agent="root")["compaction_generation"], 0)
        self.assertEqual(self.status(root, agent="worker-1")["compaction_generation"], 1)
        self.assertTrue(list((root / "project_memory" / "runtime" / "agents").glob("*.md")))

    # PM6-TEST-013
    def test_013_human_file_edit_requires_reconciliation(self):
        root = self.new_project("human-edit")
        work = root / "work.txt"
        work.write_text("before\n", encoding="utf-8")
        self.checkpoint(root, self.payload(working_files=[{"path": "work.txt", "symbols": ["alpha"]}]))
        work.write_text("after\n", encoding="utf-8")
        recovered = self.resume(root)
        self.assertTrue(recovered["reconciliation"]["required"])
        self.assertIn("RECONCILIATION REQUIRED", recovered["capsule"])
        self.assertIn("work.txt", recovered["reconciliation"]["changed_files"])

    # PM6-TEST-014
    def test_014_deleted_working_file_changes_next_action(self):
        root = self.new_project("deleted-file")
        work = root / "delete-me.txt"
        work.write_text("present\n", encoding="utf-8")
        self.checkpoint(root, self.payload(
            exact_next_action="Continue editing delete-me.txt",
            working_files=[{"path": "delete-me.txt"}],
        ))
        work.unlink()
        recovered = self.resume(root)
        self.assertIn("delete-me.txt", recovered["reconciliation"]["missing_files"])
        self.assertIn("Reconcile the checkpoint", recovered["capsule"])
        self.assertNotIn("Continue editing delete-me.txt", recovered["capsule"])

    # PM6-TEST-015
    def test_015_provisional_hypothesis_never_becomes_decision(self):
        root = self.new_project("provisional")
        before = self.query(self.db(root), "SELECT COUNT(*) c FROM decisions")[0]["c"]
        self.checkpoint(root, self.payload(
            provisional_hypotheses=["Hypothesis: choose the red architecture"],
        ))
        self.resume(root)
        after = self.query(self.db(root), "SELECT COUNT(*) c FROM decisions")[0]["c"]
        self.assertEqual(before, after)
        fts = "\n".join(
            " ".join(str(value or "") for value in row)
            for row in self.query(
                self.db(root),
                "SELECT summary, details, tags, extra FROM mem_fts",
            )
        )
        self.assertNotIn("red architecture", fts)

    # PM6-TEST-016
    def test_016_promotion_retry_repairs_status_without_duplicates(self):
        root = self.new_project("promotion-retry")
        cp = self.checkpoint(root)
        plan = {
            "checkpoint_id": cp["checkpoint_id"],
            "items": [{
                "item_key": "validated-decision", "kind": "decision",
                "status": "accepted", "summary": "Use the validated architecture",
                "rationale": "Acceptance evidence passed", "tags": "architecture,validated,decision",
            }],
        }
        plan_path = self.write_json(root, "promotion", plan)
        first = last_json(self.run_cli(
            root, "promote_checkpoint", "--from-json", str(plan_path), check=True
        ).stdout)
        conn = sqlite3.connect(self.cdb(root))
        try:
            conn.execute("UPDATE checkpoints SET status='active' WHERE checkpoint_id=?", (cp["checkpoint_id"],))
            conn.commit()
        finally:
            conn.close()
        second = last_json(self.run_cli(
            root, "promote_checkpoint", "--from-json", str(plan_path), check=True
        ).stdout)
        self.assertEqual(first["durable_ids"][0]["ref_id"], second["durable_ids"][0]["ref_id"])
        self.assertTrue(second["durable_ids"][0]["reused"])
        self.assertEqual(self.query(self.db(root), "SELECT COUNT(*) c FROM decisions")[0]["c"], 1)
        self.assertEqual(self.status(root)["latest_promotion_status"], "promoted")

    # PM6-TEST-017
    def test_017_secret_redaction_everywhere(self):
        root = self.new_project("redaction")
        secrets = [
            "sk-ABCDEFGHIJKLMNOPQRSTUVWX",
            "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456",
            "Bearer abcdefghijklmnopqrstuvwxyz123456",
            "MT84 MALT 0110 0001 2345 MTLC AST0 01S",
        ]
        payload = self.payload(
            evidence=[f"credential {value}" for value in secrets],
            user_constraints=["password=supersecretvalue", "Never expose credentials"],
            credentials={"api_key": secrets[0], "password": "supersecretvalue"},
        )
        self.checkpoint(root, payload)
        self.compact(root, "pre", extra={"recent_commands": secrets})
        projection_text = "\n".join(
            p.read_text(errors="ignore") for p in (root / "project_memory").rglob("*.md")
        )
        database_text = ""
        for db_path in (self.db(root), self.cdb(root)):
            conn = sqlite3.connect(db_path)
            try:
                database_text += "\n".join(conn.iterdump())
            finally:
                conn.close()
        combined = projection_text + database_text
        for secret in secrets + ["supersecretvalue"]:
            self.assertNotIn(secret, combined)
        self.assertIn("[REDACTED]", combined)

    # PM6-TEST-018
    def test_018_transcript_privacy(self):
        root = self.new_project("transcript-privacy")
        self.checkpoint(root)
        transcript_content = "FULL TRANSCRIPT MUST NEVER BE STORED 84f73a"
        self.compact(root, "pre", extra={
            "transcript_path": "/local/session/transcript.jsonl",
            "transcript_offset": 4242,
            "transcript_content": transcript_content,
        })
        conn = sqlite3.connect(self.cdb(root))
        try:
            dumps = "\n".join(conn.iterdump())
        finally:
            conn.close()
        self.assertIn("/local/session/transcript.jsonl", dumps)
        self.assertIn("4242", dumps)
        self.assertNotIn(transcript_content, dumps)

    # PM6-TEST-019
    def test_019_embeddings_unavailable_does_not_block_writes(self):
        root = self.new_project("embeddings-unavailable")
        config = root / "project_memory" / "config.yaml"
        text = config.read_text().replace("mode: off", "mode: auto\n  endpoint: http://127.0.0.1:9")
        config.write_text(text, encoding="utf-8")
        step = self.run_cli(
            root, "add_step", "--type", "implementation", "--summary",
            "Write succeeds while embeddings are unavailable", "--tags",
            "embeddings,offline,continuity", check=True,
            env={"MEMORY_EMBED_ENDPOINT": "http://127.0.0.1:9"},
        )
        cp = self.checkpoint(root)
        self.assertRegex(step.stdout.strip(), r"STEP-\d+")
        self.assertTrue(cp["ok"])
        self.assertGreaterEqual(self.query(self.db(root), "SELECT COUNT(*) c FROM steps")[0]["c"], 2)

    # PM6-TEST-020
    def test_020_corrupt_continuity_preserved_without_touching_durable(self):
        root = self.new_project("corrupt-continuity")
        self.checkpoint(root)
        before = self.db(root).read_bytes()
        cdb = self.cdb(root)
        with cdb.open("r+b") as f:
            f.write(b"\x00" * 64)
        corrupt = cdb.read_bytes()
        backup = Path(str(cdb) + ".bak").read_bytes()
        result = self.run_cli(
            root, "continuity_tick", "--count", "0", "--host", "test",
            "--host-session-id", "session-a", check=True,
        )
        self.assertIn("RECOVERY_REQUIRED", result.stderr)
        self.assertEqual(before, self.db(root).read_bytes())
        self.assertEqual(cdb.read_bytes(), corrupt)
        self.assertEqual(Path(str(cdb) + ".bak").read_bytes(), backup)

    # PM6-TEST-021
    def test_021_older_helper_refuses_schema_v5_writes(self):
        root = self.new_project("older-helper")
        result = self.run_cli(
            root, "add_step", "--type", "test", "--summary", "must refuse",
            "--tags", "downgrade,guard,test", helper=OLD_HELPER,
        )
        self.assertEqual(result.returncode, 5)
        self.assertIn("downgrade guard", result.stderr)

    # PM6-TEST-022
    def test_022_copy_writeback_is_atomic_and_backed_up(self):
        root = self.new_project("copy-writeback")
        self.checkpoint(root)
        self.checkpoint(root, self.payload(current_subtask="Second checkpoint for backup"))
        self.run_cli(
            root, "add_step", "--type", "implementation", "--summary",
            "Exercise durable copy-writeback", "--tags",
            "copy,writeback,backup", check=True,
        )
        self.assertEqual(self.query(self.db(root), "PRAGMA quick_check")[0][0], "ok")
        self.assertEqual(self.query(self.cdb(root), "PRAGMA quick_check")[0][0], "ok")
        self.assertTrue(Path(str(self.db(root)) + ".bak").exists())
        self.assertTrue(Path(str(self.cdb(root)) + ".bak").exists())
        self.assertFalse(Path(str(self.db(root)) + "-journal").exists())
        self.assertFalse(Path(str(self.cdb(root)) + "-journal").exists())

    # PM6-TEST-023
    def test_023_direct_mcp_wal_parity(self):
        root = self.new_project("direct-mcp")
        spec = importlib.util.spec_from_file_location("pm6_server_acceptance", SERVER)
        self.assertIsNotNone(spec and spec.loader)
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        module.ALLOWED_ROOTS[:] = [str(root.resolve())]
        module.DIRECT_IO = True
        payload = self.payload(current_subtask="Direct MCP checkpoint")
        path = self.write_json(root, "direct-mcp-checkpoint", payload)
        cp_result = module.invoke(
            str(root), "checkpoint", from_json=str(path), trigger="mcp-test",
            host="mcp", host_session_id="direct", agent_id="root",
            agent_type="root", model="direct-model",
        )
        self.assertTrue(cp_result["ok"], cp_result)
        cp = last_json(cp_result["stdout"])
        event = self.write_json(root, "direct-mcp-event", {
            "host": "mcp", "session_id": "direct", "turn_id": "one",
            "agent_id": "root",
        })
        pre = module.invoke(str(root), "compaction_event", phase="pre", trigger="auto",
                            from_json=str(event), host="mcp", host_session_id="direct",
                            agent_id="root", agent_type="root")
        post = module.invoke(str(root), "compaction_event", phase="post", trigger="auto",
                             from_json=str(event), host="mcp", host_session_id="direct",
                             agent_id="root", agent_type="root")
        resume = module.invoke(str(root), "resume", host="mcp", host_session_id="direct",
                               agent_id="root", format="json")
        self.assertTrue(pre["ok"] and post["ok"] and resume["ok"])
        self.assertEqual(last_json(resume["stdout"])["checkpoint_id"], cp["checkpoint_id"])
        self.assertEqual(self.query(self.db(root), "PRAGMA journal_mode")[0][0].lower(), "wal")

    # PM6-TEST-024
    def test_024_concurrent_sessions_keep_separate_markers(self):
        root = self.new_project("concurrent-sessions")
        one = self.checkpoint(root, self.payload(current_subtask="Session one"), session="one")
        two = self.checkpoint(root, self.payload(current_subtask="Session two"), session="two")
        self.assertNotEqual(one["checkpoint_id"], two["checkpoint_id"])
        rows = self.query(self.cdb(root), "SELECT DISTINCT host_session_key FROM checkpoints")
        self.assertEqual({r[0] for r in rows}, {"test:one", "test:two"})
        markers = list((root / "project_memory" / "runtime" / "sessions").glob("*/resume_required.json"))
        self.assertEqual(len(markers), 2)
        keys = {json.loads(p.read_text())["host_session_key"] for p in markers}
        self.assertEqual(keys, {"test:one", "test:two"})

    # PM6-TEST-025
    def test_025_cowork_portable_policy_without_hooks(self):
        root = self.new_project("cowork-portable")
        self.checkpoint(root)
        self.compact(root, "post")
        env = {"PROJECT_MEMORY_ADAPTER_MODE": "portable-policy"}
        status = self.status(root, env=env)
        boot = self.run_cli(root, "boot", env=env, check=True).stdout
        self.assertEqual(status["adapter_mode"], "portable-policy")
        self.assertEqual(status["hook_capabilities"], [])
        self.assertIn("RESUME REQUIRED", boot)

    # PM6-TEST-026
    def test_026_capsule_budget_preserves_authoritative_fields(self):
        root = self.new_project("capsule-budget")
        huge = "0123456789" * 400
        payload = self.payload(
            objective="OBJECTIVE-SENTINEL " + huge,
            current_subtask="CURRENT-SENTINEL " + huge,
            exact_next_action="NEXT-ACTION-SENTINEL " + huge,
            user_constraints=["CONSTRAINT-SENTINEL " + huge] * 5,
            evidence=[huge] * 10,
            provisional_hypotheses=[huge] * 8,
            active_task_ids=["TASK-SENTINEL", *[f"TASK-{i:04d}" for i in range(100)]],
            relevant_decision_ids=["DEC-SENTINEL", *[f"DEC-{i:04d}" for i in range(100)]],
        )
        self.checkpoint(root, payload)
        first = self.resume(root, max_chars=1200)["capsule"]
        second = self.resume(root, max_chars=1200)["capsule"]
        self.assertEqual(first, second)
        self.assertLessEqual(len(first), 1200)
        lower = first.lower()
        for label in ("objective:", "exact next action:", "user constraints:", "durable pointers:"):
            self.assertIn(label, lower)
        self.assertIn("OBJECTIVE-SENTINEL", first)
        self.assertIn("NEXT-ACTION-SENTINEL", first)
        self.assertIn("CONSTRAINT-SENTINEL", first)
        self.assertIn("TASK-SENTINEL", first)
        current = (root / "project_memory" / "CURRENT.md").read_text()
        for heading in (
            "## Objective", "## Current Subtask", "## Exact Next Action",
            "## Working Files", "## Evidence and Test State",
            "## Provisional, Not Durable", "## User Constraints", "## Memory Pointers",
        ):
            self.assertIn(heading, current)

    # PM6-TEST-027
    def test_027_healthcheck_severity_and_repair_guidance(self):
        root = self.new_project("healthcheck-inconsistencies")
        cp = self.checkpoint(root)
        self.compact(root, "pre")
        self.compact(root, "post")
        marker = next((root / "project_memory" / "runtime" / "sessions").glob("*/resume_required.json"))
        marker_data = json.loads(marker.read_text())
        marker_data["required"] = False
        marker.write_text(json.dumps(marker_data), encoding="utf-8")
        conn = sqlite3.connect(self.cdb(root))
        try:
            conn.execute("UPDATE checkpoints SET payload_sha256='bad' WHERE checkpoint_id=?", (cp["checkpoint_id"],))
            conn.execute("UPDATE compaction_events SET generation=-1 WHERE phase='post'")
            conn.commit()
        finally:
            conn.close()
        conn = sqlite3.connect(self.db(root))
        try:
            conn.execute(
                "INSERT INTO checkpoint_promotions(checkpoint_id,item_key,kind,ref_id,promoted_ts) "
                "VALUES (?,?,?,?,?)",
                (cp["checkpoint_id"], "broken", "step", "STEP-9999", "2026-01-01T00:00:00Z"),
            )
            conn.commit()
        finally:
            conn.close()
        health = self.run_cli(root, "healthcheck", check=True).stdout
        self.assertIn("[CRITICAL]", health)
        self.assertIn("[WARNING]", health)
        self.assertIn("restore continuity.sqlite.bak", health)
        self.assertIn("refresh_projections", health)
        self.assertIn("retry the original idempotent promotion plan", health)

    # PM6-TEST-028
    def test_028_upgrade_preserves_all_v55_rows_and_ids(self):
        root = self.new_project("v55-seed", helper=OLD_HELPER)
        old = self.project_helper(root)
        self.run_cli(root, "new_session", helper=old, check=True)
        self.run_cli(
            root, "add_step", "--type", "implementation", "--summary", "v5.5 seed step",
            "--tags", "legacy,seed,upgrade", helper=old, check=True,
        )
        self.run_cli(
            root, "upsert_task", "--status", "in_progress", "--summary", "v5.5 task",
            "--tags", "legacy,task,upgrade", helper=old, check=True,
        )
        self.run_cli(
            root, "upsert_decision", "--status", "accepted", "--summary", "v5.5 decision",
            "--rationale", "seed rationale", "--tags", "legacy,decision,upgrade",
            helper=old, check=True,
        )
        self.run_cli(
            root, "upsert_artifact", "--path", "legacy-output.txt", "--description",
            "v5.5 artifact", "--tags", "legacy,artifact,upgrade", helper=old, check=True,
        )
        tables = {"sessions": "session_id", "steps": "step_id", "tasks": "task_id",
                  "decisions": "decision_id", "artifacts": "artifact_id"}
        before = {table: [r[0] for r in self.query(self.db(root), f"SELECT {column} FROM {table}")]
                  for table, column in tables.items()}
        install_scripts(HELPER, old.parent)
        upgrade = self.run_cli(root, "upgrade", helper=old, check=True)
        after = {table: [r[0] for r in self.query(self.db(root), f"SELECT {column} FROM {table}")]
                 for table, column in tables.items()}
        for table, ids in before.items():
            self.assertTrue(set(ids).issubset(after[table]), table)
        self.assertEqual(len(after["tasks"]), len(before["tasks"]))
        self.assertEqual(len(after["decisions"]), len(before["decisions"]))
        self.assertEqual(len(after["artifacts"]), len(before["artifacts"]))
        self.assertEqual(len(after["steps"]), len(before["steps"]) + 1)
        self.assertTrue(Path(str(self.db(root)) + ".pre-v6.bak").exists())
        self.assertIn("Row counts before", upgrade.stdout)
        self.assertIn("Row counts after", upgrade.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
