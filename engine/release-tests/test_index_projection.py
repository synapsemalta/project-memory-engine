#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Preserved INDEX projection acceptance through v6.0.4 (PM602-TEST-041..064)."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import inspect
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from test_continuity_core import HELPER
from test_continuity_core import PM6Acceptance
from test_continuity_core import RELEASE_ROOT
from test_continuity_core import SERVER
from test_continuity_core import last_json
from test_continuity_core import install_scripts


LEGACY_V601_HELPER = Path(__file__).resolve().parent / "fixtures/legacy_v601_helper.py"
INDEX_TABLES = {"index_snapshot", "index_item_policy", "index_projection_state"}
SOURCE_TABLES = (
    "sessions", "steps", "tasks", "decisions", "artifacts",
    "index_snapshot", "index_item_policy",
)


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"could not import {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PM602Acceptance(unittest.TestCase):
    new_project = PM6Acceptance.new_project
    run_cli = PM6Acceptance.run_cli
    write_json = PM6Acceptance.write_json
    checkpoint = PM6Acceptance.checkpoint
    compact = PM6Acceptance.compact
    resume = PM6Acceptance.resume
    status = PM6Acceptance.status
    query = staticmethod(PM6Acceptance.query)
    db = staticmethod(PM6Acceptance.db)
    cdb = staticmethod(PM6Acceptance.cdb)
    project_helper = staticmethod(PM6Acceptance.project_helper)
    payload = staticmethod(PM6Acceptance.payload)

    @classmethod
    def setUpClass(cls):
        cls.suite_root = Path(tempfile.mkdtemp(prefix="pm602-acceptance."))
        cls.counter = 0
        cls.mdb = load_module("pm602_memory_db", HELPER)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.suite_root, ignore_errors=True)

    def raw_project(self, name: str, config: str, helper: Path = HELPER,
                    upgrade: bool = True) -> Path:
        type(self).counter += 1
        root = self.suite_root / f"{self.counter:02d}-{name}"
        scripts = root / "project_memory" / "scripts"
        scripts.mkdir(parents=True)
        from test_continuity_core import install_scripts
        install_scripts(helper, scripts)
        if "embeddings:" not in config:
            config = config.rstrip() + "\nembeddings:\n  mode: off\n"
        (root / "project_memory" / "config.yaml").write_text(
            config, encoding="utf-8"
        )
        if upgrade:
            result = self.run_cli(root, "upgrade", helper=scripts / "memory_db.py")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return root

    @staticmethod
    def only_id(output: str, prefix: str) -> str:
        match = re.search(rf"\b({re.escape(prefix)}-\d+)\b", output)
        if not match:
            raise AssertionError(f"no {prefix} id in output:\n{output}")
        return match.group(1)

    def upsert_task(self, root: Path, status: str, summary: str, *extra: str) -> str:
        result = self.run_cli(
            root, "upsert_task", "--status", status, "--summary", summary,
            "--tags", "index,task,fixture", *extra, check=True,
        )
        return self.only_id(result.stdout, "TASK")

    def upsert_decision(self, root: Path, status: str, summary: str,
                        *extra: str) -> str:
        result = self.run_cli(
            root, "upsert_decision", "--status", status, "--summary", summary,
            "--tags", "index,decision,fixture", *extra, check=True,
        )
        return self.only_id(result.stdout, "DEC")

    def upsert_artifact(self, root: Path, path: str, description: str,
                        *extra: str) -> str:
        result = self.run_cli(
            root, "upsert_artifact", "--path", path, "--description", description,
            "--tags", "index,artifact,fixture", *extra, check=True,
        )
        return self.only_id(result.stdout, "ART")

    def render(self, root: Path, generated: str = "2026-08-20T12:00:00Z") -> dict:
        conn = sqlite3.connect(self.db(root))
        conn.row_factory = sqlite3.Row
        try:
            return self.mdb.render_index_projection(
                conn, str(self.db(root)), generated_ts=generated
            )
        finally:
            conn.close()

    def state(self, root: Path) -> sqlite3.Row:
        return self.query(
            self.db(root), "SELECT * FROM index_projection_state WHERE singleton=1"
        )[0]

    def assert_clean_projection(self, root: Path) -> None:
        state = self.state(root)
        self.assertEqual(state["source_revision"], state["projected_revision"])
        self.assertEqual(state["format_version"], 2)
        self.assertEqual(state["generator_version"], "6.0.4")
        content = (root / "project_memory" / "INDEX.md").read_bytes()
        self.assertEqual(hashlib.sha256(content).hexdigest(), state["content_sha256"])

    def server_module(self, root: Path, name: str):
        module = load_module(name, SERVER)
        module.ALLOWED_ROOTS[:] = [str(root.resolve())]
        module.DIRECT_IO = module.mdb.direct_io_enabled(None)
        return module

    # PM602-TEST-041
    def test_041_new_install_schema_triggers_defaults_and_clean_projection(self):
        root = self.raw_project(
            "new-install",
            'project_name: "New install"\ngoal: "Schema 6"\nstack: "Python"\n',
        )
        tables = {
            row[0] for row in self.query(
                self.db(root), "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        self.assertTrue(INDEX_TABLES.issubset(tables))
        triggers = {
            row[0] for row in self.query(
                self.db(root), "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        }
        self.assertEqual(triggers.intersection(self.mdb._index_trigger_names()),
                         set(self.mdb._index_trigger_names()))
        self.assertEqual(len(self.mdb._index_trigger_names()), 21)
        state = self.state(root)
        self.assertEqual(state["singleton"], 1)
        policy = self.mdb.index_config(str(root / "project_memory"))
        self.assertEqual(
            (policy["target_lines"], policy["review_lines"], policy["max_lines"]),
            (100, 120, 150),
        )
        config = (root / "project_memory/config.yaml").read_text()
        for line in ("index_target_lines: 100", "index_review_lines: 120",
                     "index_max_lines: 150"):
            self.assertIn(line, config)
        self.assert_clean_projection(root)

    # PM602-TEST-042
    def test_042_migration_matrix_preserves_explicit_and_inserts_only_when_absent(self):
        legacy = self.raw_project(
            "policy-legacy",
            "project_name: legacy\ncontext_budget:\n  index_max_lines: 60\n",
        )
        custom = self.raw_project(
            "policy-custom",
            "project_name: custom\ncontext_budget:\n"
            "  index_target_lines: 77\n  index_review_lines: 88\n"
            "  index_max_lines: 99\n",
        )
        partial = self.raw_project(
            "policy-partial",
            "project_name: partial\ncontext_budget:\n"
            "  index_target_lines: 80\n  index_max_lines: 130\n",
        )
        absent = self.raw_project("policy-absent", "project_name: absent\n")
        cases = (
            (legacy, (60, 60, 60), {"index_max_lines"}),
            (custom, (77, 88, 99), {
                "index_target_lines", "index_review_lines", "index_max_lines"
            }),
            (partial, (80, 120, 130), {
                "index_target_lines", "index_max_lines"
            }),
            (absent, (100, 120, 150), {
                "index_target_lines", "index_review_lines", "index_max_lines"
            }),
        )
        for root, expected, present in cases:
            with self.subTest(root=root.name):
                policy = self.mdb.index_config(str(root / "project_memory"))
                self.assertEqual(
                    (policy["target_lines"], policy["review_lines"],
                     policy["max_lines"]), expected
                )
                self.assertEqual(
                    {key for key, value in policy["present"].items() if value}, present
                )

    # PM602-TEST-043
    def test_043_adopt_defaults_is_atomic_backed_up_and_idempotent(self):
        root = self.new_project("adopt-defaults", helper=LEGACY_V601_HELPER)
        old_helper = self.project_helper(root)
        config = root / "project_memory/config.yaml"
        before = config.read_bytes()
        install_scripts(HELPER, old_helper.parent)
        first = self.run_cli(
            root, "upgrade", "--adopt-index-defaults", helper=old_helper, check=True
        )
        backup = root / "project_memory/config.yaml.pre-v6.0.4.bak"
        self.assertEqual(backup.read_bytes(), before)
        self.assertIn("INDEX policy defaults adopted", first.stdout)
        policy = self.mdb.index_config(str(root / "project_memory"))
        self.assertEqual(
            (policy["target_lines"], policy["review_lines"], policy["max_lines"]),
            (100, 120, 150),
        )
        after = config.read_bytes()
        backup_hash = hashlib.sha256(backup.read_bytes()).hexdigest()
        steps = self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0]
        second = self.run_cli(
            root, "upgrade", "--adopt-index-defaults", helper=old_helper, check=True
        )
        self.assertIn("already current", second.stdout.lower())
        self.assertEqual(config.read_bytes(), after)
        self.assertEqual(hashlib.sha256(backup.read_bytes()).hexdigest(), backup_hash)
        self.assertEqual(self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0],
                         steps)

    # PM602-TEST-044
    def test_044_status_normalization_keeps_active_unresolved_and_unknown_mandatory(self):
        root = self.new_project("status-normalization")
        active_ids = [
            self.upsert_task(root, status, f"Task {status}")
            for status in ("blocked", "on-hold", "IN PROGRESS", "todo", "mystery")
        ]
        completed = self.upsert_task(root, "completed", "Optional completed")
        unresolved = [
            self.upsert_decision(root, status, f"Decision {status}")
            for status in ("pending", "under-review", "mystery")
        ]
        settled = self.upsert_decision(root, "accepted", "Optional accepted")
        retired = self.upsert_decision(root, "rejected", "Hidden by class")
        rendered = self.render(root)
        for ref_id in active_ids + unresolved:
            self.assertIn(ref_id, rendered["mandatory_ids"])
        for ref_id in (completed, settled, retired):
            self.assertNotIn(ref_id, rendered["mandatory_ids"])
        self.assertTrue(any("unknown task statuses" in x for x in rendered["findings"]))
        self.assertTrue(any("unknown decision statuses" in x for x in rendered["findings"]))

    # PM602-TEST-045
    def test_045_visibility_group_policy_deletion_and_orphans(self):
        root = self.new_project("item-policy")
        pinned = self.upsert_task(
            root, "completed", "Pinned completed", "--index-visibility", "pinned",
            "--index-group", "  ### Lantern Works  ",
        )
        hidden = self.upsert_task(
            root, "completed", "Hidden completed", "--index-visibility", "hidden"
        )
        active_hidden = self.upsert_task(
            root, "active", "Mandatory hidden", "--index-visibility", "hidden"
        )
        grouped = self.upsert_decision(
            root, "accepted", "Grouped accepted", "--index-group", "Client A"
        )
        artifact = self.upsert_artifact(
            root, "deliverables/a.txt", "General artifact", "--index-group", "General"
        )
        rendered = self.render(root)
        self.assertIn(pinned, rendered["mandatory_ids"])
        self.assertNotIn(hidden, rendered["selected_ids"])
        self.assertIn(active_hidden, rendered["mandatory_ids"])
        self.assertIn(grouped, rendered["selected_ids"])
        self.assertIn(artifact, rendered["selected_ids"])
        self.assertIn("### Lantern Works", rendered["text"])
        self.assertIn("### Client A", rendered["text"])
        self.assertTrue(any("hidden policy ignored" in x for x in rendered["findings"]))

        result = self.run_cli(
            root, "set_index_policy", "--kind", "artifact", "--id", artifact,
            "--visibility", "auto", "--clear-group", check=True,
        )
        self.assertIn("policy deleted", result.stdout.lower())
        self.assertEqual(self.query(
            self.db(root), "SELECT COUNT(*) FROM index_item_policy "
            "WHERE kind='artifact' AND ref_id=?", (artifact,)
        )[0][0], 0)
        conn = sqlite3.connect(self.db(root))
        try:
            conn.execute(
                "INSERT INTO index_item_policy(kind,ref_id,visibility,group_name,updated_ts) "
                "VALUES ('task','TASK-9999','auto','Orphan','2026-08-20T00:00:00Z')"
            )
            conn.commit()
        finally:
            conn.close()
        self.assertTrue(any(
            "orphan INDEX policy" in x for x in self.render(root)["findings"]
        ))

    # PM602-TEST-046
    def test_046_group_balanced_weighted_optional_selection_and_caps(self):
        root = self.new_project("balanced-selection")
        conn = sqlite3.connect(self.db(root))
        try:
            stamp = "2026-08-20T12:00:00Z"
            for number in range(1, 21):
                group = "Alpha" if number % 2 else "Beta"
                conn.execute(
                    "INSERT INTO decisions(decision_id,status,summary,updated_ts,tags) "
                    "VALUES (?,?,?,?,?)",
                    (f"DEC-{8000 + number}", "accepted", f"Decision {number}",
                     stamp, "selection,decision,test"),
                )
                conn.execute(
                    "INSERT INTO index_item_policy(kind,ref_id,visibility,group_name,updated_ts) "
                    "VALUES ('decision',?,'auto',?,?)",
                    (f"DEC-{8000 + number}", group, stamp),
                )
            for number in range(1, 21):
                group = "Alpha" if number % 2 else "Beta"
                conn.execute(
                    "INSERT INTO artifacts(artifact_id,path,description,updated_ts,tags) "
                    "VALUES (?,?,?,?,?)",
                    (f"ART-{8000 + number}", f"out/{number}.txt", f"Artifact {number}",
                     stamp, "selection,artifact,test"),
                )
                conn.execute(
                    "INSERT INTO index_item_policy(kind,ref_id,visibility,group_name,updated_ts) "
                    "VALUES ('artifact',?,'auto',?,?)",
                    (f"ART-{8000 + number}", group, stamp),
                )
            for number in range(1, 11):
                group = "Alpha" if number % 2 else "Beta"
                conn.execute(
                    "INSERT INTO tasks(task_id,status,summary,updated_ts,tags) "
                    "VALUES (?,?,?,?,?)",
                    (f"TASK-{8000 + number}", "completed", f"Task {number}", stamp,
                     "selection,task,test"),
                )
                conn.execute(
                    "INSERT INTO index_item_policy(kind,ref_id,visibility,group_name,updated_ts) "
                    "VALUES ('task',?,'auto',?,?)",
                    (f"TASK-{8000 + number}", group, stamp),
                )
            conn.commit()
        finally:
            conn.close()
        first = self.render(root)
        second = self.render(root)
        self.assertEqual(first["text"], second["text"])
        selected = first["selected_ids"]
        self.assertEqual(sum(x.startswith("DEC-") for x in selected), 10)
        self.assertEqual(sum(x.startswith("ART-") for x in selected), 10)
        self.assertEqual(sum(x.startswith("TASK-") for x in selected), 5)
        self.assertLessEqual(first["line_count"], 100)
        self.assertLessEqual(first["char_count"], 16000)
        self.assertLess(first["line_count"], 100)
        self.assertLessEqual(abs(
            first["visible_group_counts"].get("Alpha", 0) -
            first["visible_group_counts"].get("Beta", 0)
        ), 1)

    # PM602-TEST-047
    def test_047_mandatory_overflow_preserves_rows_and_search(self):
        root = self.new_project("mandatory-overflow")
        searchable = self.upsert_task(root, "active", "Overflow searchable canary")
        config = root / "project_memory/config.yaml"
        original = config.read_text()
        config.write_text(
            original.replace("index_target_lines: 100", "index_target_lines: 20")
            .replace("index_review_lines: 120", "index_review_lines: 25")
            .replace("index_max_lines: 150", "index_max_lines: 30"),
            encoding="utf-8",
        )
        config_bytes = config.read_bytes()
        conn = sqlite3.connect(self.db(root))
        try:
            for number in range(1, 46):
                conn.execute(
                    "INSERT INTO tasks(task_id,status,summary,updated_ts,tags) "
                    "VALUES (?,?,?,?,?)",
                    (f"TASK-{9000 + number}", "active", "Mandatory " + "x" * 180,
                     "2026-08-20T12:00:00Z", "overflow,mandatory,test"),
                )
            conn.execute(
                "INSERT INTO artifacts(artifact_id,path,description,updated_ts,tags) "
                "VALUES ('ART-9999','optional.txt','Optional should omit',?,?)",
                ("2026-08-20T12:00:00Z", "overflow,optional,test"),
            )
            conn.commit()
        finally:
            conn.close()
        before = self.query(self.db(root), "SELECT COUNT(*) FROM tasks")[0][0]
        rendered = self.render(root)
        self.assertEqual(rendered["overflow_mode"], "mandatory_above_max")
        self.assertGreater(rendered["line_count"], 30)
        self.assertEqual(rendered["optional_entries"], 0)
        self.assertEqual(len(rendered["mandatory_ids"]), before)
        self.assertEqual(config.read_bytes(), config_bytes)
        self.assertEqual(self.query(self.db(root), "SELECT COUNT(*) FROM tasks")[0][0],
                         before)
        search = self.run_cli(root, "search", "overflow searchable canary", check=True)
        self.assertIn(searchable, search.stdout)

    # PM602-TEST-048
    def test_048_exact_v2_format_line_caps_elision_and_metrics(self):
        root = self.new_project("exact-format")
        self.upsert_task(root, "active", "Control\ntext\t" + "T" * 400)
        long_path = "deep/" + ("folder/" * 40) + "name`with`ticks.txt"
        artifact = self.upsert_artifact(root, long_path, "D" * 400)
        self.run_cli(root, "refresh_index", "--force", check=True)
        text = (root / "project_memory/INDEX.md").read_text()
        header = text.splitlines()[0]
        for token in (
            "format=2", "generator=6.0.4", "source_revision=", "generated=",
            "snapshot_source=", "snapshot_as_of=", "config_sha256=",
        ):
            self.assertIn(token, header)
        headings = [
            "## State Snapshot", "## Active Tasks", "## Recently Completed Tasks",
            "## Decisions", "## Artifacts", "## Latest",
        ]
        positions = [text.find(item) for item in headings if item in text]
        self.assertEqual(positions, sorted(positions))
        self.assertRegex(text, r"(?m)^- last_session: (?:S-[^\s]+|none)$")
        self.assertRegex(text, r"(?m)^- last_step: (?:STEP-\d+|none)$")
        entity_lines = [line for line in text.splitlines() if "(last_step:" in line]
        self.assertTrue(entity_lines)
        self.assertTrue(all(len(line) <= 240 for line in entity_lines))
        self.assertIn(artifact, text)
        self.assertIn("…", text)
        self.assertTrue(text.endswith("\n"))
        state = self.state(root)
        self.assertEqual(state["line_count"], len(text.splitlines()))
        self.assertEqual(state["char_count"], len(text))
        self.assertEqual(state["byte_count"], len(text.encode()))
        self.assertEqual(state["longest_line_chars"],
                         max(map(len, text.splitlines())))

    # PM602-TEST-049
    def test_049_snapshot_migration_placeholders_curated_survival_and_fallback(self):
        legacy = self.new_project("snapshot-migrate", helper=LEGACY_V601_HELPER)
        helper = self.project_helper(legacy)
        step = self.query(
            self.db(legacy), "SELECT step_id FROM steps ORDER BY rowid DESC LIMIT 1"
        )[0][0]
        (legacy / "project_memory/INDEX.md").write_text(
            "# Project Index\n\n## State Snapshot\n- Keep this durable orientation.\n"
            "- Second meaningful bullet.\n\n## Latest\n"
            f"- last_session: none\n- last_step: {step}\n",
            encoding="utf-8",
        )
        install_scripts(HELPER, helper.parent)
        self.run_cli(legacy, "upgrade", helper=helper, check=True)
        migrated = self.query(
            self.db(legacy), "SELECT * FROM index_snapshot WHERE singleton=1"
        )[0]
        self.assertEqual(migrated["source"], "migrated")
        self.assertEqual(migrated["as_of_step_id"], step)
        self.assertIn("Keep this durable orientation", migrated["bullets_json"])

        placeholder = self.new_project("snapshot-placeholder", helper=LEGACY_V601_HELPER)
        old = self.project_helper(placeholder)
        (placeholder / "project_memory/INDEX.md").write_text(
            "# Project Index\n\n## State Snapshot\n- rebuilt from DB\n"
            "- update with current project state\n- (none)\n\n## Latest\n- last_step: none\n",
            encoding="utf-8",
        )
        install_scripts(HELPER, old.parent)
        self.run_cli(placeholder, "upgrade", helper=old, check=True)
        self.assertEqual(self.query(
            self.db(placeholder), "SELECT COUNT(*) FROM index_snapshot"
        )[0][0], 0)

        curated = self.new_project("snapshot-curated")
        payload = curated / ".snapshot.json"
        payload.write_text(json.dumps(["Curated one", "Curated two"]), encoding="utf-8")
        self.run_cli(
            curated, "set_index_snapshot", "--from-json", str(payload), check=True
        )
        before = self.query(
            self.db(curated), "SELECT bullets_json,source FROM index_snapshot"
        )[0]
        self.run_cli(curated, "refresh_index", "--force", check=True)
        after = self.query(
            self.db(curated), "SELECT bullets_json,source FROM index_snapshot"
        )[0]
        self.assertEqual(tuple(before), tuple(after))
        self.run_cli(curated, "set_index_snapshot", "--clear", check=True)
        fallback = self.render(curated)
        self.assertEqual(fallback["snapshot_source"], "generated")
        self.assertTrue(any("Latest durable work" in x for x in fallback["snapshot_bullets"]))

    # PM602-TEST-050
    def test_050_end_session_and_snapshot_commit_together_once(self):
        root = self.new_project("end-session-snapshot")
        step_output = self.run_cli(
            root, "add_step", "--type", "implementation", "--summary",
            "Final session work", "--tags", "session,snapshot,transaction", check=True,
        ).stdout
        step = self.only_id(step_output, "STEP")
        payload = root / ".end-snapshot.json"
        payload.write_text(json.dumps({
            "bullets": ["Closed with a single durable snapshot."],
            "as_of_step_id": step,
        }), encoding="utf-8")
        result = self.run_cli(
            root, "end_session", "--snapshot-from-json", str(payload), check=True
        )
        self.assertIn("Closed session", result.stdout)
        self.assertEqual(self.query(
            self.db(root), "SELECT COUNT(*) FROM sessions WHERE end_ts IS NOT NULL"
        )[0][0], 1)
        row = self.query(self.db(root), "SELECT * FROM index_snapshot")[0]
        self.assertEqual(row["as_of_step_id"], step)
        self.assertIn("single durable snapshot", row["bullets_json"])
        self.assert_clean_projection(root)
        self.assertEqual(
            (root / "project_memory/INDEX.md").read_text().count(
                "Closed with a single durable snapshot."
            ), 1
        )

    # PM602-TEST-051
    def test_051_semantic_command_matrix_always_finishes_clean(self):
        root = self.new_project("auto-refresh-matrix")

        def run(*args: str):
            result = self.run_cli(root, *args, check=True)
            self.assert_clean_projection(root)
            return result

        run("end_session")
        run("new_session")
        run("add_step", "--type", "implementation", "--summary", "Matrix step",
            "--tags", "matrix,step,projection")
        task = self.only_id(run(
            "upsert_task", "--status", "active", "--summary", "Matrix task",
            "--tags", "matrix,task,projection"
        ).stdout, "TASK")
        decision = self.only_id(run(
            "upsert_decision", "--status", "pending", "--summary", "Matrix decision",
            "--tags", "matrix,decision,projection"
        ).stdout, "DEC")
        self.only_id(run(
            "upsert_artifact", "--path", "matrix.txt", "--description", "Matrix",
            "--tags", "matrix,artifact,projection"
        ).stdout, "ART")
        run("add_step", "--type", "implementation", "--summary", "Related update",
            "--task", task, "--decision", decision,
            "--tags", "matrix,related,projection")
        conn = sqlite3.connect(self.db(root))
        try:
            conn.execute(
                "INSERT INTO sessions(session_id,start_ts) VALUES "
                "('S-20000101-0000','2000-01-01T00:00:00Z')"
            )
            conn.commit()
        finally:
            conn.close()
        run("close_orphans")
        run("end_session")

    # PM602-TEST-052
    def test_052_promotion_migrate_upgrade_refresh_and_repair_single_final_projection(self):
        root = self.new_project("finalizer-matrix")
        checkpoint = self.checkpoint(root)
        plan = self.write_json(root, "projection-promotion", {
            "checkpoint_id": checkpoint["checkpoint_id"],
            "items": [{
                "item_key": "projection-step", "kind": "step",
                "type": "implementation", "summary": "Promoted finalizer step",
                "tags": "promotion,index,projection",
            }],
        })
        self.run_cli(root, "promote_checkpoint", "--from-json", str(plan), check=True)
        self.assert_clean_projection(root)
        steps_after_promotion = self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0]
        self.run_cli(root, "migrate", check=True)
        self.assert_clean_projection(root)
        self.run_cli(root, "upgrade", check=True)
        self.assertEqual(self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0],
                         steps_after_promotion)
        self.run_cli(root, "refresh_index", "--force", check=True)
        self.assert_clean_projection(root)
        index = root / "project_memory/INDEX.md"
        before_steps = self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0]
        before = index.read_bytes()
        preview = self.run_cli(root, "rebuild_index", check=True)
        self.assertIn("preview only", preview.stderr)
        self.assertEqual(index.read_bytes(), before)
        index.write_text("tampered\n", encoding="utf-8")
        boot = self.run_cli(root, "boot", check=True)
        self.assertIn("INDEX refreshed from durable revision", boot.stdout)
        self.assert_clean_projection(root)
        self.assertEqual(self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0],
                         before_steps)

    # PM602-TEST-053
    def test_053_all_source_table_sql_triggers_advance_revision_and_boot_repairs(self):
        root = self.new_project("sql-trigger-matrix")
        start = self.state(root)["source_revision"]
        session = self.query(
            self.db(root), "SELECT session_id FROM sessions ORDER BY start_ts DESC LIMIT 1"
        )[0][0]
        conn = sqlite3.connect(self.db(root))
        try:
            operations = (
                ("INSERT INTO sessions(session_id,start_ts) VALUES ('S-SQL','2026-08-20T00:00:00Z')",
                 "UPDATE sessions SET summary_path='x' WHERE session_id='S-SQL'",
                 "DELETE FROM sessions WHERE session_id='S-SQL'"),
                (f"INSERT INTO steps(step_id,ts,session_id,type,summary) VALUES "
                 f"('STEP-9901','2026-08-20T00:00:00Z','{session}','test','sql')",
                 "UPDATE steps SET summary='sql2' WHERE step_id='STEP-9901'",
                 "DELETE FROM steps WHERE step_id='STEP-9901'"),
                ("INSERT INTO tasks(task_id,status,summary) VALUES ('TASK-9901','active','sql')",
                 "UPDATE tasks SET summary='sql2' WHERE task_id='TASK-9901'",
                 "DELETE FROM tasks WHERE task_id='TASK-9901'"),
                ("INSERT INTO decisions(decision_id,status,summary) VALUES ('DEC-9901','pending','sql')",
                 "UPDATE decisions SET summary='sql2' WHERE decision_id='DEC-9901'",
                 "DELETE FROM decisions WHERE decision_id='DEC-9901'"),
                ("INSERT INTO artifacts(artifact_id,path) VALUES ('ART-9901','sql.txt')",
                 "UPDATE artifacts SET description='sql2' WHERE artifact_id='ART-9901'",
                 "DELETE FROM artifacts WHERE artifact_id='ART-9901'"),
                ("INSERT INTO index_snapshot(singleton,bullets_json,source,updated_ts) "
                 "VALUES (1,'[\"sql\"]','curated','2026-08-20T00:00:00Z')",
                 "UPDATE index_snapshot SET bullets_json='[\"sql2\"]' WHERE singleton=1",
                 "DELETE FROM index_snapshot WHERE singleton=1"),
                ("INSERT INTO index_item_policy(kind,ref_id,visibility,updated_ts) "
                 "VALUES ('task','TASK-ORPHAN','auto','2026-08-20T00:00:00Z')",
                 "UPDATE index_item_policy SET visibility='hidden' WHERE ref_id='TASK-ORPHAN'",
                 "DELETE FROM index_item_policy WHERE ref_id='TASK-ORPHAN'"),
            )
            for triplet in operations:
                for statement in triplet:
                    conn.execute(statement)
            conn.commit()
        finally:
            conn.close()
        dirty = self.state(root)
        self.assertEqual(dirty["source_revision"] - start, 21)
        self.assertNotEqual(dirty["source_revision"], dirty["projected_revision"])
        self.run_cli(root, "boot", check=True)
        self.assert_clean_projection(root)

    # PM602-TEST-054
    def test_054_boot_repairs_all_drift_classes_and_busy_lock_stays_untrusted(self):
        cases = ("missing", "dirty", "hash", "config", "generator")
        for case in cases:
            with self.subTest(case=case):
                root = self.new_project(f"boot-{case}")
                index = root / "project_memory/INDEX.md"
                if case == "missing":
                    index.unlink()
                elif case == "dirty":
                    conn = sqlite3.connect(self.db(root))
                    conn.execute(
                        "INSERT INTO tasks(task_id,status,summary) "
                        "VALUES ('TASK-9701','active','dirty')"
                    )
                    conn.commit()
                    conn.close()
                elif case == "hash":
                    index.write_text(index.read_text() + "tamper\n", encoding="utf-8")
                elif case == "config":
                    config = root / "project_memory/config.yaml"
                    config.write_text(
                        config.read_text().replace(
                            "index_target_lines: 100", "index_target_lines: 99"
                        ), encoding="utf-8"
                    )
                else:
                    conn = sqlite3.connect(self.db(root))
                    conn.execute(
                        "UPDATE index_projection_state SET generator_version='6.0.1'"
                    )
                    conn.commit()
                    conn.close()
                result = self.run_cli(root, "boot", check=True)
                self.assertIn("index_trusted: true", result.stdout)
                self.assert_clean_projection(root)

        busy = self.new_project("boot-lock-busy")
        conn = sqlite3.connect(self.db(busy))
        conn.execute(
            "INSERT INTO tasks(task_id,status,summary) "
            "VALUES ('TASK-9702','active','busy')"
        )
        conn.commit()
        conn.close()
        lock = Path(str(self.db(busy)) + ".lock")
        lock.write_text(json.dumps({
            "nonce": "other", "pid": 999999, "hostname": "other",
            "created_ts": "2026-08-20T12:00:00Z",
            "heartbeat_ts": self.mdb.utc_now(),
        }), encoding="utf-8")
        try:
            result = self.run_cli(busy, "boot")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("index_trusted: false", result.stdout)
            self.assertIn("durable DB output only", result.stdout)
        finally:
            lock.unlink(missing_ok=True)

    # PM602-TEST-055
    def test_055_projection_failure_reports_durable_success_in_cli_and_mcp(self):
        root = self.new_project("cli-projection-failure")
        before = self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0]
        result = self.run_cli(
            root, "add_step", "--type", "implementation", "--summary",
            "CLI failure canary", "--tags", "failure,projection,cli",
            env={"PROJECT_MEMORY_FAIL_INDEX_REPLACE": "1"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("durable write committed", result.stderr)
        self.assertIn("projection_status: stale", result.stderr)
        self.assertIn("refresh_index", result.stderr)
        self.assertEqual(self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0],
                         before + 1)
        self.run_cli(root, "refresh_index", check=True)
        self.assert_clean_projection(root)

        mcp_root = self.new_project("mcp-projection-failure")
        server = self.server_module(mcp_root, "pm602_server_failure")
        before = self.query(self.db(mcp_root), "SELECT COUNT(*) FROM steps")[0][0]
        old = os.environ.get("PROJECT_MEMORY_FAIL_INDEX_REPLACE")
        os.environ["PROJECT_MEMORY_FAIL_INDEX_REPLACE"] = "1"
        try:
            response = server.invoke(
                str(mcp_root), "add_step", type="implementation",
                summary="MCP failure canary", tags="failure,projection,mcp",
            )
        finally:
            if old is None:
                os.environ.pop("PROJECT_MEMORY_FAIL_INDEX_REPLACE", None)
            else:
                os.environ["PROJECT_MEMORY_FAIL_INDEX_REPLACE"] = old
        self.assertTrue(response["ok"], response)
        self.assertTrue(response["durable_committed"])
        self.assertEqual(response["projection"]["status"], "stale")
        self.assertEqual(response["projection"]["recovery_command"], "refresh_index")
        self.assertEqual(self.query(self.db(mcp_root), "SELECT COUNT(*) FROM steps")[0][0],
                         before + 1)

    # PM602-TEST-056
    def test_056_both_projection_crash_windows_recover_on_boot(self):
        db_first = self.new_project("crash-db-first")
        old_hash = hashlib.sha256(
            (db_first / "project_memory/INDEX.md").read_bytes()
        ).hexdigest()
        conn = sqlite3.connect(self.db(db_first))
        conn.execute(
            "INSERT INTO decisions(decision_id,status,summary) "
            "VALUES ('DEC-9601','pending','db first')"
        )
        conn.commit()
        conn.close()
        self.assertEqual(hashlib.sha256(
            (db_first / "project_memory/INDEX.md").read_bytes()
        ).hexdigest(), old_hash)
        self.run_cli(db_first, "boot", check=True)
        self.assert_clean_projection(db_first)
        self.assertIn("DEC-9601", (db_first / "project_memory/INDEX.md").read_text())

        file_first = self.new_project("crash-file-first")
        conn = sqlite3.connect(self.db(file_first))
        conn.execute(
            "INSERT INTO decisions(decision_id,status,summary) "
            "VALUES ('DEC-9602','pending','file first')"
        )
        conn.commit()
        conn.close()
        rendered = self.render(file_first)
        (file_first / "project_memory/INDEX.md").write_text(
            rendered["text"], encoding="utf-8"
        )
        state = self.state(file_first)
        self.assertNotEqual(state["source_revision"], state["projected_revision"])
        self.run_cli(file_first, "boot", check=True)
        self.assert_clean_projection(file_first)

    # PM602-TEST-057
    def test_057_copy_writeback_backup_stage_fsync_and_atomic_failure(self):
        root = self.new_project("copy-fault")
        before = self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0]
        self.run_cli(
            root, "add_step", "--type", "implementation", "--summary",
            "Copy writeback canary", "--tags", "copy,atomic,backup", check=True,
        )
        backup = Path(str(self.db(root)) + ".bak")
        self.assertEqual(self.query(backup, "SELECT COUNT(*) FROM steps")[0][0], before)

        source = root / "source.bin"
        destination = root / "destination.bin"
        source.write_bytes(b"new-authoritative-content")
        destination.write_bytes(b"old-authoritative-content")
        fsync_calls = []
        real_fsync = self.mdb.os.fsync

        def recording_fsync(fd):
            fsync_calls.append(fd)
            return real_fsync(fd)

        with mock.patch.object(self.mdb.os, "fsync", side_effect=recording_fsync):
            self.mdb._streamed_atomic_copy(str(source), str(destination))
        self.assertEqual(destination.read_bytes(), source.read_bytes())
        self.assertTrue(fsync_calls)

        destination.write_bytes(b"still-safe")
        with mock.patch.object(
            self.mdb, "_replace_with_retry", side_effect=OSError("injected")
        ):
            with self.assertRaises(OSError):
                self.mdb._streamed_atomic_copy(str(source), str(destination))
        self.assertEqual(destination.read_bytes(), b"still-safe")
        source_text = inspect.getsource(self.mdb._streamed_atomic_copy)
        self.assertNotIn("truncate", source_text.lower())

    # PM602-TEST-058
    def test_058_direct_wal_busy_and_windows_retry_have_no_truncate_fallback(self):
        root = self.new_project("wal-busy")
        helper_conn = self.mdb.get_conn(str(self.db(root)), direct_io=True)
        try:
            self.assertEqual(helper_conn.execute("PRAGMA journal_mode").fetchone()[0],
                             "wal")
            self.assertEqual(helper_conn.execute("PRAGMA busy_timeout").fetchone()[0],
                             30000)
        finally:
            self.mdb.finish_conn(helper_conn, wrote_data=False)

        busy_db = root / "busy.sqlite"
        holder = sqlite3.connect(busy_db)
        contender = sqlite3.connect(busy_db, timeout=0.05)
        try:
            holder.execute("PRAGMA journal_mode=WAL")
            holder.execute("CREATE TABLE busy(value TEXT)")
            holder.commit()
            holder.execute("BEGIN IMMEDIATE")
            holder.execute("INSERT INTO busy VALUES ('uncommitted')")
            contender.execute("PRAGMA busy_timeout=50")
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                contender.execute("INSERT INTO busy VALUES ('contender')")
        finally:
            holder.rollback()
            contender.close()
            holder.close()
        self.assertEqual(self.query(self.db(root), "PRAGMA quick_check")[0][0], "ok")

        attempts = []
        sleeps = []

        def replace_then_succeed(source, destination):
            attempts.append((source, destination))
            if len(attempts) < 8:
                raise PermissionError("sharing violation")

        with mock.patch.object(self.mdb.os, "replace", side_effect=replace_then_succeed), \
                mock.patch.object(self.mdb.time, "sleep", side_effect=sleeps.append):
            self.mdb._replace_with_retry("stage", "destination")
        self.assertEqual(len(attempts), 8)
        self.assertEqual(sleeps, [0.025, 0.05, 0.1, 0.2, 0.4, 0.4, 0.4])
        source = inspect.getsource(self.mdb._replace_with_retry)
        self.assertNotIn("truncate", source.lower())
        self.assertNotIn("open(destination", source)

    # PM602-TEST-059
    def test_059_lock_nonce_heartbeat_takeover_release_and_order(self):
        root = self.new_project("lock-ownership")
        db = str(self.db(root))
        token = self.mdb.acquire_lock(db)
        self.assertIsNotNone(token)
        refreshed = self.mdb.refresh_lock_heartbeat(db, token)
        self.assertEqual(refreshed["nonce"], token["nonce"])
        self.assertTrue(Path(db + ".lock").is_file())
        self.mdb.release_lock(db, token)
        self.assertFalse(Path(db + ".lock").exists())

        old = self.mdb.acquire_lock(db)
        self.assertIsNotNone(old)
        payload = dict(old)
        payload["heartbeat_ts"] = "2000-01-01T00:00:00Z"
        Path(db + ".lock").write_text(json.dumps(payload), encoding="utf-8")
        new = self.mdb.acquire_lock(db)
        self.assertIsNotNone(new)
        self.assertNotEqual(old["nonce"], new["nonce"])
        self.mdb.release_lock(db, old)
        self.assertTrue(Path(db + ".lock").exists())
        self.mdb.release_lock(db, new)
        self.assertFalse(Path(db + ".lock").exists())

        executor = inspect.getsource(self.mdb.execute_command)
        upgrade = inspect.getsource(self.mdb.cmd_upgrade)
        self.assertIn("acquire_lock(args.db_path)", executor)
        self.assertIn("acquire_lock(cpath)", upgrade)
        self.assertLess(executor.find("acquire_lock(args.db_path)"),
                        executor.find("get_conn(args.db_path"))

    # PM602-TEST-060
    def test_060_health_threshold_severities_for_lines_and_characters(self):
        root = self.new_project("health-bands")
        policy = self.mdb.index_config(str(root / "project_memory"))

        def output(lines: int, chars: int, overflow: str = "none") -> str:
            conn = sqlite3.connect(self.db(root))
            conn.execute(
                "UPDATE index_projection_state SET line_count=?,char_count=?,overflow_mode=?",
                (lines, chars, overflow),
            )
            conn.commit()
            conn.close()
            return self.run_cli(root, "healthcheck", check=True).stdout

        at_target = output(policy["target_lines"], policy["target_chars"])
        self.assertIn("[OK] INDEX revision", at_target)
        at_review = output(policy["review_lines"], 1)
        self.assertIn("[WARNING] INDEX revision", at_review)
        urgent = output(round(0.90 * policy["max_lines"]), 1)
        self.assertIn("INDEX curation is urgent", urgent)
        at_max = output(policy["max_lines"], 1)
        self.assertNotIn("[CRITICAL] Mandatory INDEX content", at_max)
        over_max = output(policy["max_lines"] + 1, 1, "mandatory_above_max")
        self.assertIn("[CRITICAL] Mandatory INDEX content", over_max)
        char_review = output(1, policy["review_chars"])
        self.assertIn("[WARNING] INDEX revision", char_review)
        char_urgent = output(1, round(0.90 * policy["max_chars"]))
        self.assertIn("INDEX curation is urgent", char_urgent)
        char_over = output(1, policy["max_chars"] + 1, "mandatory_above_max")
        self.assertIn("[CRITICAL] Mandatory INDEX content", char_over)

    # PM602-TEST-061
    def test_061_upgrade_preserves_fts_mapping_and_vector_identity(self):
        root = self.new_project("retrieval-preservation", helper=LEGACY_V601_HELPER)
        old = self.project_helper(root)
        step_result = self.run_cli(
            root, "add_step", "--type", "implementation", "--summary",
            "Retrieval canary", "--tags", "retrieval,vector,upgrade",
            helper=old, check=True,
        )
        step = self.only_id(step_result.stdout, "STEP")
        vector = struct.pack("<fff", 0.25, -0.75, 1.5)
        conn = sqlite3.connect(self.db(root))
        try:
            conn.execute(
                "INSERT INTO embeddings(kind,ref_id,model,dim,vec,updated_ts) "
                "VALUES (?,?,?,?,?,?)",
                ("steps", step, "fixture-vector", 3, vector,
                 "2026-08-20T00:00:00Z"),
            )
            conn.commit()
        finally:
            conn.close()
        fts_before = {
            tuple(row) for row in self.query(
                self.db(root), "SELECT kind,ref_id FROM mem_fts ORDER BY kind,ref_id"
            )
        }
        vectors_before = [tuple(row) for row in self.query(
            self.db(root),
            "SELECT kind,ref_id,model,dim,hex(vec) FROM embeddings ORDER BY 1,2,3",
        )]
        install_scripts(HELPER, old.parent)
        self.run_cli(root, "upgrade", helper=old, check=True)
        fts_after = {
            tuple(row) for row in self.query(
                self.db(root), "SELECT kind,ref_id FROM mem_fts ORDER BY kind,ref_id"
            )
        }
        vectors_after = [tuple(row) for row in self.query(
            self.db(root),
            "SELECT kind,ref_id,model,dim,hex(vec) FROM embeddings ORDER BY 1,2,3",
        )]
        self.assertTrue(fts_before.issubset(fts_after))
        self.assertEqual(len(fts_after), len(fts_before) + 1)
        self.assertEqual(vectors_after, vectors_before)

    # PM602-TEST-062
    def test_062_frozen_v601_reads_schema6_but_refuses_writes(self):
        root = self.new_project("v601-downgrade-guard")
        status = self.run_cli(root, "status", helper=LEGACY_V601_HELPER)
        search = self.run_cli(
            root, "search", "Project Memory", helper=LEGACY_V601_HELPER
        )
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(search.returncode, 0, search.stderr)
        before = self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0]
        write = self.run_cli(
            root, "add_step", "--type", "implementation", "--summary", "Blocked",
            "--tags", "downgrade,guard,test", helper=LEGACY_V601_HELPER,
        )
        self.assertEqual(write.returncode, 5)
        self.assertIn("downgrade guard", write.stderr.lower())
        self.assertEqual(self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0],
                         before)

    # PM602-TEST-063
    def test_063_cli_mcp_new_command_and_upgrade_state_parity(self):
        cli = self.new_project("cli-new-tools")
        mcp = self.new_project("mcp-new-tools")
        cli_task = self.upsert_task(cli, "completed", "CLI policy target")
        mcp_task = self.upsert_task(mcp, "completed", "MCP policy target")
        snapshot = cli / ".cli-snapshot.json"
        snapshot.write_text(json.dumps(["CLI snapshot"]), encoding="utf-8")
        cli_snapshot = self.run_cli(
            cli, "set_index_snapshot", "--from-json", str(snapshot), check=True
        )
        cli_policy = self.run_cli(
            cli, "set_index_policy", "--kind", "task", "--id", cli_task,
            "--visibility", "pinned", "--group", "Parity", check=True,
        )
        cli_refresh = self.run_cli(cli, "refresh_index", "--force", check=True)
        self.assertIn("INDEX State Snapshot stored", cli_snapshot.stdout)
        self.assertIn("INDEX policy stored", cli_policy.stdout)
        self.assertIn("INDEX refreshed", cli_refresh.stdout)

        server = self.server_module(mcp, "pm602_server_parity")
        payload = mcp / ".mcp-snapshot.json"
        payload.write_text(json.dumps(["MCP snapshot"]), encoding="utf-8")
        mcp_snapshot = server.invoke(
            str(mcp), "set_index_snapshot", from_json=str(payload)
        )
        mcp_policy = server.invoke(
            str(mcp), "set_index_policy", kind="task", id=mcp_task,
            visibility="pinned", group="Parity",
        )
        mcp_refresh = server.invoke(str(mcp), "refresh_index", force=True)
        for response in (mcp_snapshot, mcp_policy, mcp_refresh):
            self.assertTrue(response["ok"], response)
            self.assertTrue(response["durable_committed"])
            self.assertIsInstance(response["projection"], dict)
            self.assertIn("source_revision", response["projection"])
        state = server.upgrade_state(str(mcp))
        for key in (
            "schema6_tables", "dirty_trigger_count", "dirty_trigger_expected",
            "projection", "projection_needs_refresh", "index_format_version",
            "index_policy_state", "index_policy",
        ):
            self.assertIn(key, state)
        self.assertEqual(state["dirty_trigger_count"], 21)
        self.assertFalse(state["projection_needs_refresh"])
        self.assert_clean_projection(cli)
        self.assert_clean_projection(mcp)

    # PM602-TEST-064
    def test_064_final_packages_archives_report_gate_and_windows_parity(self):
        # 6.1 documented replacement; retained legacy assertion follows for old trees.
        if (RELEASE_ROOT / "release/verify_v610.py").exists():
            # 7.0.2: verify_v620 pins the 6.2.0 release and byte parity of the two trees; Windows-only fixes now live
            # in the Windows tree only. Each tree is held to the release contract, for the same release.
            from release_contract_702 import verify_windows_peer
            key = ("PROJECT_MEMORY_WINDOWS_RELEASE_ROOT" if (RELEASE_ROOT / "project-memory-mac-linux.skill").exists()
                   else "PROJECT_MEMORY_MAC_LINUX_RELEASE_ROOT")
            self.assertTrue(os.environ.get(key), "Missing peer source: set " + key)
            verify_windows_peer(self, RELEASE_ROOT, os.environ[key])
            return
        has_mac_skill = (RELEASE_ROOT / "project-memory-mac-linux.skill").is_file()
        has_windows_skill = (RELEASE_ROOT / "project-memory-windows.skill").is_file()
        self.assertNotEqual(
            has_mac_skill, has_windows_skill,
            "release root must contain exactly one platform standalone skill",
        )
        if has_mac_skill:
            mac_root = RELEASE_ROOT
            peer_raw = os.environ.get("PROJECT_MEMORY_WINDOWS_RELEASE_ROOT")
            if not peer_raw:
                self.fail(
                    "Windows release source unavailable: set "
                    "PROJECT_MEMORY_WINDOWS_RELEASE_ROOT to the canonical upgraded "
                    "Windows v6.0.4 distribution before the release can pass."
                )
            windows_root = Path(peer_raw).resolve()
        else:
            windows_root = RELEASE_ROOT
            peer_raw = os.environ.get("PROJECT_MEMORY_MAC_LINUX_RELEASE_ROOT")
            if not peer_raw:
                self.fail(
                    "Mac/Linux release source unavailable: set "
                    "PROJECT_MEMORY_MAC_LINUX_RELEASE_ROOT to the canonical upgraded "
                    "Mac/Linux v6.0.4 distribution before the release can pass."
                )
            mac_root = Path(peer_raw).resolve()
        self.assertTrue(mac_root.is_dir(), mac_root)
        self.assertTrue(windows_root.is_dir(), windows_root)

        roots = ((mac_root, "mac-linux"), (windows_root, "windows"))
        for root, _ in roots:
            sync = subprocess.run(
                [sys.executable, str(root / "release/sync_release_copies.py"),
                 "--check"], cwd=root, text=True, capture_output=True,
                check=False, timeout=30,
            )
            self.assertEqual(sync.returncode, 0, sync.stderr + sync.stdout)

        helper = HELPER.read_bytes()
        hook = HELPER.with_name("continuity_hook.py").read_bytes()
        common_paths = (
            "codex-skills-folder/project-memory/scripts/memory_db.py",
            "codex-skills-folder/project-memory/scripts/continuity_hook.py",
            "codex-skills-folder/project-memory/SKILL.md",
            "codex-skills-folder/project-memory/references/CONTINUITY.md",
            "codex-skills-folder/project-memory/references/HOST-COMPATIBILITY.md",
            "codex-skills-folder/project-memory/references/UPGRADE.md",
            "codex-skills-folder/project-memory/references/init_guide.md",
        )
        for relative in common_paths:
            self.assertEqual(
                (windows_root / relative).read_bytes(),
                (mac_root / relative).read_bytes(),
                relative,
            )

        helper_copies = (
            "codex-skills-folder/project-memory/scripts/memory_db.py",
            "codex-plugin-folder/project-memory/skills/project-memory/scripts/memory_db.py",
            "codex-plugin-folder/project-memory/mcp-server/memory_db.py",
            "claude-plugin-folder/project-memory/skills/project-memory/scripts/memory_db.py",
            "claude-plugin-folder/project-memory/mcp-server/memory_db.py",
        )
        hook_copies = (
            "codex-skills-folder/project-memory/scripts/continuity_hook.py",
            "codex-plugin-folder/project-memory/hooks/continuity_hook.py",
            "codex-plugin-folder/project-memory/skills/project-memory/scripts/continuity_hook.py",
            "claude-plugin-folder/project-memory/hooks/continuity_hook.py",
            "claude-plugin-folder/project-memory/skills/project-memory/scripts/continuity_hook.py",
        )
        for root, platform_name in roots:
            for relative in helper_copies:
                self.assertEqual((root / relative).read_bytes(), helper, relative)
            for relative in hook_copies:
                self.assertEqual((root / relative).read_bytes(), hook, relative)
            for relative in (
                "codex-plugin-folder/project-memory/.codex-plugin/plugin.json",
                "claude-plugin-folder/project-memory/.claude-plugin/plugin.json",
            ):
                self.assertEqual(
                    json.loads((root / relative).read_text(encoding="utf-8"))["version"],
                    "6.0.4",
                )
            for relative in (
                "codex-plugin-folder/project-memory/mcp-server/pyproject.toml",
                "claude-plugin-folder/project-memory/mcp-server/pyproject.toml",
            ):
                self.assertRegex(
                    (root / relative).read_text(encoding="utf-8"),
                    r'(?m)^version\s*=\s*"6\.0\.4"\s*$',
                )
            runner = (root / "release-tests/run_acceptance_tests.py").read_text(
                encoding="utf-8"
            )
            verifier = (root / "VERIFY-PACKAGE.py").read_text(encoding="utf-8")
            builder = (root / "release/build_release.py").read_text(encoding="utf-8")
            self.assertIn("EXPECTED_TOTAL = 97", runner)
            self.assertIn("97/97", verifier)
            self.assertIn('"--platform"', verifier)
            self.assertIn('"--platform"', builder)
            self.assertIn("required=True", builder)
            self.assertIn("FIXED_ZIP_TIME = (2026, 9, 8, 0, 0, 0)", builder)
            self.assertIn("v6.0.4", (root / "READ-ME-FIRST.txt").read_text(
                encoding="utf-8"
            ))

            standalone = root / f"project-memory-{platform_name}.skill"
            plugin = root / "project-memory.plugin"
            claude_zip = root / "project-memory-claude-code.zip"
            archives = (standalone, plugin, claude_zip)
            self.assertTrue(all(path.is_file() for path in archives), archives)
            self.assertEqual(plugin.read_bytes(), claude_zip.read_bytes())
            archive_names: dict[Path, set[str]] = {}
            for archive_path in archives:
                with zipfile.ZipFile(archive_path) as archive:
                    infos = archive.infolist()
                    names = [info.filename for info in infos]
                    self.assertTrue(names)
                    self.assertEqual(len(names), len(set(names)))
                    self.assertEqual(
                        {info.date_time for info in infos},
                        {(2026, 9, 8, 0, 0, 0)},
                    )
                    for name in names:
                        pure = PurePosixPath(name)
                        self.assertFalse(pure.is_absolute(), name)
                        self.assertNotIn("..", pure.parts, name)
                        self.assertNotIn(".git", pure.parts, name)
                        self.assertNotIn("Backups", pure.parts, name)
                    archive_names[archive_path] = set(names)

            setup_member = (
                "scripts/setup_embeddings.ps1" if platform_name == "windows"
                else "scripts/setup_embeddings.sh"
            )
            wrong_setup = (
                "scripts/setup_embeddings.sh" if platform_name == "windows"
                else "scripts/setup_embeddings.ps1"
            )
            checkpoint_member = (
                "scripts/checkpoint.ps1" if platform_name == "windows"
                else "scripts/checkpoint.sh"
            )
            wrong_checkpoint = (
                "scripts/checkpoint.sh" if platform_name == "windows"
                else "scripts/checkpoint.ps1"
            )
            self.assertIn(setup_member, archive_names[standalone])
            self.assertNotIn(wrong_setup, archive_names[standalone])
            self.assertIn(checkpoint_member, archive_names[standalone])
            self.assertNotIn(wrong_checkpoint, archive_names[standalone])
            with zipfile.ZipFile(standalone) as archive:
                self.assertEqual(archive.read("scripts/memory_db.py"), helper)
                self.assertEqual(archive.read("scripts/continuity_hook.py"), hook)
                self.assertEqual(
                    archive.read(checkpoint_member),
                    (root / "codex-skills-folder/project-memory" /
                     checkpoint_member).read_bytes(),
                )
            for archive_path in (plugin, claude_zip):
                with zipfile.ZipFile(archive_path) as archive:
                    self.assertEqual(
                        archive.read("skills/project-memory/scripts/memory_db.py"),
                        helper,
                    )
                    self.assertEqual(
                        archive.read("hooks/continuity_hook.py"), hook
                    )

            checksum_entries: dict[str, str] = {}
            for line in (root / "SHA256SUMS.txt").read_text(
                    encoding="utf-8").splitlines():
                fields = line.split()
                self.assertEqual(len(fields), 2, line)
                checksum_entries[fields[1]] = fields[0]
            self.assertEqual(
                set(checksum_entries), {path.name for path in archives}
            )
            for path in archives:
                self.assertEqual(
                    checksum_entries[path.name],
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                )

        self.assertTrue(
            (windows_root / "OPTIONAL-SETUP-LOCAL-SEMANTIC-SEARCH.bat").is_file()
        )
        self.assertTrue((windows_root / "setup_embeddings.ps1").is_file())


del PM6Acceptance  # Prevent unittest discovery from running the imported class twice.


if __name__ == "__main__":
    unittest.main(verbosity=2)
