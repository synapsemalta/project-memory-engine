#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Project Memory v6.0.4 session-binding regressions (PM603-TEST-065..072)."""

from __future__ import annotations

import ast
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

from test_continuity_core import HELPER
from test_continuity_core import PM6Acceptance
from test_continuity_core import RELEASE_ROOT
from test_continuity_core import SERVER
from test_continuity_core import last_json
from test_continuity_core import install_scripts


LEGACY_V602_HELPER = Path(__file__).resolve().parent / "fixtures/legacy_v602_helper.py"
LEGACY_V602_SHA256 = "09bdf006085cb06efb8a86c933c3e7efa753a6ca1da251bd987d467c16061ac5"
SHELL_WRAPPER = HELPER.with_name("checkpoint.sh")
POWERSHELL_WRAPPER = HELPER.with_name("checkpoint.ps1")
IDENTITY_ENV_KEYS = (
    "PROJECT_MEMORY_HOST",
    "PROJECT_MEMORY_HOST_SESSION_ID",
    "PROJECT_MEMORY_AGENT_ID",
    "PROJECT_MEMORY_AGENT_TYPE",
    "PROJECT_MEMORY_ADAPTER_MODE",
    "PROJECT_MEMORY_HOOK_CAPABILITIES",
)
NATIVE_CAPABILITIES = (
    "SessionStart,SubagentStart,UserPromptSubmit,PostToolUse,PostToolBatch,"
    "PreCompact,PostCompact"
)


class PM603Acceptance(unittest.TestCase):
    run_cli = PM6Acceptance.run_cli
    new_project = PM6Acceptance.new_project
    write_json = PM6Acceptance.write_json
    checkpoint = PM6Acceptance.checkpoint
    db = staticmethod(PM6Acceptance.db)
    cdb = staticmethod(PM6Acceptance.cdb)
    project_helper = staticmethod(PM6Acceptance.project_helper)
    payload = staticmethod(PM6Acceptance.payload)
    query = staticmethod(PM6Acceptance.query)

    @classmethod
    def setUpClass(cls):
        cls.suite_root = Path(tempfile.mkdtemp(prefix="pm603-acceptance."))
        cls.counter = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.suite_root, ignore_errors=True)

    def run_cli_isolated(
        self,
        root: Path,
        *args: str,
        helper: Path | None = None,
        direct: bool = False,
        check: bool = False,
        env: dict[str, str | None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        executable = str(helper or self.project_helper(root))
        argv = [sys.executable, executable]
        if direct:
            argv.append("--direct-io")
        argv += [str(self.db(root)), *map(str, args)]
        effective_env = dict(os.environ)
        for key in IDENTITY_ENV_KEYS:
            effective_env.pop(key, None)
        effective_env["PYTHONDONTWRITEBYTECODE"] = "1"
        if env:
            for key, value in env.items():
                if value is None:
                    effective_env.pop(key, None)
                else:
                    effective_env[key] = str(value)
        result = subprocess.run(
            argv, text=True, capture_output=True, check=False,
            env=effective_env, timeout=45,
        )
        if check and result.returncode != 0:
            self.fail(
                f"command failed ({result.returncode}): {' '.join(argv)}\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            )
        return result

    def run_cli(
        self,
        root: Path,
        *args: str,
        helper: Path | None = None,
        direct: bool = False,
        check: bool = False,
        env: dict[str, str | None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Keep inherited fixture helpers on the isolated identity environment."""
        return self.run_cli_isolated(
            root, *args, helper=helper, direct=direct, check=check, env=env
        )

    @contextmanager
    def isolated_process_identity(self, **overrides: str):
        previous = {key: os.environ.get(key) for key in IDENTITY_ENV_KEYS}
        try:
            for key in IDENTITY_ENV_KEYS:
                os.environ.pop(key, None)
            os.environ.update({key: str(value) for key, value in overrides.items()})
            yield
        finally:
            for key in IDENTITY_ENV_KEYS:
                os.environ.pop(key, None)
            for key, value in previous.items():
                if value is not None:
                    os.environ[key] = value

    def seed_native(
        self,
        root: Path,
        session: str,
        *,
        host: str = "claude-code",
        agent: str = "root",
    ) -> dict:
        result = self.run_cli_isolated(
            root, "adapter_heartbeat", "--hook-event", "SessionStart",
            "--capabilities", NATIVE_CAPABILITIES,
            "--host", host, "--host-session-id", session,
            "--agent-id", agent,
            "--agent-type", "root" if agent == "root" else "subagent",
            check=True,
        )
        return last_json(result.stdout)

    def latest_project_session(self, root: Path) -> str:
        rows = self.query(
            self.db(root),
            "SELECT session_id FROM sessions ORDER BY start_ts DESC LIMIT 1",
        )
        if not rows:
            self.run_cli_isolated(root, "new_session", check=True)
            rows = self.query(
                self.db(root),
                "SELECT session_id FROM sessions ORDER BY start_ts DESC LIMIT 1",
            )
        self.assertTrue(rows)
        return str(rows[0][0])

    def checkpoint_path(self, root: Path, name: str, payload: dict) -> Path:
        return self.write_json(root, f"pm603-{name}", payload)

    def run_checkpoint(
        self,
        root: Path,
        path: Path,
        *,
        trigger: str = "pm603-test",
        identity_args: tuple[str, ...] = (),
        env: dict[str, str | None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return self.run_cli_isolated(
            root, "checkpoint", "--from-json", str(path), "--trigger", trigger,
            *identity_args, env=env,
        )

    def logical_continuity_snapshot(self, root: Path) -> dict:
        cdb = self.cdb(root)
        conn = sqlite3.connect(cdb)
        try:
            tables = (
                "continuity_meta", "host_sessions", "agent_state", "checkpoints",
                "emergency_snapshots", "compaction_events",
            )
            rows = {
                table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                for table in tables
            }
        finally:
            conn.close()
        pm = root / "project_memory"
        projections: dict[str, bytes] = {}
        for base in (pm / "CURRENT.md", pm / "runtime/sessions", pm / "runtime/agents"):
            if base.is_file():
                projections[base.relative_to(pm).as_posix()] = base.read_bytes()
            elif base.is_dir():
                for path in sorted(item for item in base.rglob("*") if item.is_file()):
                    projections[path.relative_to(pm).as_posix()] = path.read_bytes()
        return {"rows": rows, "projections": projections}

    def assert_identity_error(
        self,
        result: subprocess.CompletedProcess[str] | dict,
        code: str,
        *,
        forbidden: str | None = None,
    ) -> None:
        if isinstance(result, dict):
            rc = int(result.get("rc", 0))
            text = str(result.get("stdout") or "") + "\n" + str(
                result.get("stderr") or ""
            )
        else:
            rc = result.returncode
            text = result.stdout + "\n" + result.stderr
        self.assertEqual(rc, 6, text)
        self.assertIn(code, text.lower(), text)
        if forbidden:
            self.assertNotIn(forbidden, text)

    @staticmethod
    def load_server(name: str):
        spec = importlib.util.spec_from_file_location(name, SERVER)
        if spec is None or spec.loader is None:
            raise AssertionError("could not import packaged MCP server")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def rebind_arguments(
        self,
        root: Path,
        source_checkpoint_id: str,
        destination_session: str,
        *,
        dry_run: bool,
    ) -> list[str]:
        help_result = self.run_cli_isolated(root, "rebind_checkpoint", "--help")
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        help_text = help_result.stdout + help_result.stderr

        def choose(*names: str) -> str:
            for name in names:
                if name in help_text:
                    return name
            self.fail(f"rebind_checkpoint help is missing one of {names}:\n{help_text}")
            raise AssertionError("unreachable")

        args = [
            "rebind_checkpoint",
            choose("--source-checkpoint-id", "--checkpoint-id"),
            source_checkpoint_id,
            choose("--to-host", "--host"), "claude-code",
            choose("--to-host-session-id", "--host-session-id"), destination_session,
            choose("--to-agent-id", "--agent-id"), "root",
        ]
        args.append(choose("--dry-run") if dry_run else choose("--confirm"))
        return args

    # PM603-TEST-065
    def test_065_single_fresh_native_session_auto_binds_identityless_checkpoint(self):
        root = self.new_project("native-auto-bind")
        self.seed_native(root, "native-one")
        payload = self.payload(current_subtask="PM603-065 native auto-bind")
        result = self.run_checkpoint(
            root, self.checkpoint_path(root, "065", payload)
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        checkpoint = last_json(result.stdout)
        self.assertEqual(checkpoint["host_session_key"], "claude-code:native-one")
        rows = self.query(
            self.cdb(root),
            "SELECT checkpoint_id,host_session_key FROM checkpoints",
        )
        self.assertEqual(
            [(row[0], row[1]) for row in rows],
            [(checkpoint["checkpoint_id"], "claude-code:native-one")],
        )
        self.assertFalse(any(str(row[1]).startswith("portable:") for row in rows))
        self.assertFalse(any(re.match(r"claude-code:S-", str(row[1])) for row in rows))
        status = last_json(self.run_cli_isolated(
            root, "continuity_status", "--host", "claude-code",
            "--host-session-id", "native-one", "--agent-id", "root",
            check=True,
        ).stdout)
        self.assertEqual(status["checkpoint_id"], checkpoint["checkpoint_id"])

    # PM603-TEST-066
    def test_066_multiple_fresh_native_sessions_refuse_ambiguous_checkpoint_atomically(self):
        root = self.new_project("native-ambiguity")
        self.seed_native(root, "native-a")
        self.seed_native(root, "native-b")
        sentinel = "PM603-066-PAYLOAD-MUST-NOT-LEAK"
        path = self.checkpoint_path(
            root, "066", self.payload(current_subtask=sentinel)
        )
        before = self.logical_continuity_snapshot(root)
        result = self.run_checkpoint(root, path)
        self.assert_identity_error(result, "identity_ambiguous", forbidden=sentinel)
        self.assertEqual(self.logical_continuity_snapshot(root), before)
        self.assertNotIn("portable:", result.stdout + result.stderr)

        explicit = self.run_checkpoint(
            root, path,
            identity_args=(
                "--host", "claude-code", "--host-session-id", "native-b",
                "--agent-id", "root", "--agent-type", "root",
            ),
        )
        self.assertEqual(explicit.returncode, 0, explicit.stderr + explicit.stdout)
        self.assertEqual(
            last_json(explicit.stdout)["host_session_key"], "claude-code:native-b"
        )

    # PM603-TEST-067
    def test_067_identity_precedence_and_subagent_binding_are_isolated(self):
        root = self.new_project("identity-precedence-subagent")
        # 7.0.2: `status` is now the API-2 status operation; it takes the chat's identity in its request JSON
        # (host_session_key, agent_id), not as flags. The legacy status read with identity flags is
        # continuity_status, checked here with the other legacy commands.
        status_help = self.run_cli_isolated(root, "status", "--help")
        self.assertEqual(status_help.returncode, 0, status_help.stderr + status_help.stdout)
        self.assertIn("--request-json", status_help.stdout + status_help.stderr)
        for command in (
            "boot", "continuity_status", "add_step", "upsert_task", "upsert_decision",
            "upsert_artifact", "set_index_snapshot",
        ):
            with self.subTest(identity_help=command):
                help_result = self.run_cli_isolated(root, command, "--help")
                self.assertEqual(
                    help_result.returncode, 0,
                    help_result.stderr + help_result.stdout,
                )
                help_text = help_result.stdout + help_result.stderr
                for option in ("--host", "--host-session-id", "--agent-id"):
                    self.assertIn(option, help_text, (command, help_text))

        self.seed_native(root, "shared-native", agent="root")
        root_path = self.checkpoint_path(
            root, "067-root", self.payload(current_subtask="Root state")
        )
        root_result = self.run_checkpoint(
            root, root_path,
            identity_args=(
                "--host", "claude-code", "--host-session-id", "shared-native",
                "--agent-id", "root", "--agent-type", "root",
                "--model", "root-model",
            ),
        )
        self.assertEqual(root_result.returncode, 0, root_result.stderr + root_result.stdout)
        root_checkpoint = last_json(root_result.stdout)
        root_current = (root / "project_memory/CURRENT.md").read_bytes()
        self.seed_native(root, "shared-native", agent="worker-1")

        worker_path = self.checkpoint_path(
            root, "067-worker", self.payload(current_subtask="Worker-only state")
        )
        worker = self.run_checkpoint(
            root, worker_path,
            env={
                "PROJECT_MEMORY_HOST": "claude-code",
                "PROJECT_MEMORY_HOST_SESSION_ID": "shared-native",
                "PROJECT_MEMORY_AGENT_ID": "worker-1",
                "PROJECT_MEMORY_AGENT_TYPE": "subagent",
            },
        )
        self.assertEqual(worker.returncode, 0, worker.stderr + worker.stdout)
        worker_json = last_json(worker.stdout)
        self.assertEqual(worker_json["host_session_key"], "claude-code:shared-native")
        self.assertEqual(worker_json["agent_id"], "worker-1")
        self.assertEqual((root / "project_memory/CURRENT.md").read_bytes(), root_current)
        root_state = self.query(
            self.cdb(root),
            "SELECT last_checkpoint_id FROM agent_state "
            "WHERE host_session_key=? AND agent_id='root'",
            ("claude-code:shared-native",),
        )
        self.assertEqual(root_state[0][0], root_checkpoint["checkpoint_id"])
        self.assertTrue(list((root / "project_memory/runtime/agents").glob("*.md")))

        explicit_identity = (
            "--host", "claude-code", "--host-session-id", "shared-native",
            "--agent-id", "root", "--agent-type", "root",
        )
        explicit_boot = self.run_cli_isolated(
            root, "boot", "--no-repair-index", "--boot-load-steps", "1",
            *explicit_identity,
        )
        self.assertEqual(
            explicit_boot.returncode, 0,
            explicit_boot.stderr + explicit_boot.stdout,
        )
        self.assertIn("[boot] Validation complete", explicit_boot.stdout)
        self.assertNotIn(
            "identity_ambiguous",
            explicit_boot.stderr + explicit_boot.stdout,
        )

        # 7.0.2: the legacy status read that takes identity flags is continuity_status (`status` is the API op).
        explicit_status = self.run_cli_isolated(
            root, "continuity_status", *explicit_identity,
        )
        self.assertEqual(
            explicit_status.returncode, 0,
            explicit_status.stderr + explicit_status.stdout,
        )
        self.assertNotIn(
            "identity_ambiguous",
            explicit_status.stderr + explicit_status.stdout,
        )

        explicit_step_summary = "PM603-067 explicit CLI identity"
        steps_before = self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0]
        explicit_step = self.run_cli_isolated(
            root, "add_step", "--type", "maintenance",
            "--summary", explicit_step_summary,
            "--tags", "identity,cli,continuity", *explicit_identity,
        )
        self.assertEqual(
            explicit_step.returncode, 0,
            explicit_step.stderr + explicit_step.stdout,
        )
        self.assertNotIn(
            "identity_ambiguous",
            explicit_step.stderr + explicit_step.stdout,
        )
        self.assertEqual(
            self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0],
            steps_before + 1,
        )
        explicit_step_id = self.query(
            self.db(root), "SELECT step_id FROM steps WHERE summary=?",
            (explicit_step_summary,),
        )[0][0]
        selected_state = self.query(
            self.cdb(root),
            "SELECT last_durable_step_id FROM agent_state "
            "WHERE host_session_key=? AND agent_id='root'",
            ("claude-code:shared-native",),
        )
        self.assertEqual(selected_state[0][0], explicit_step_id)

        explicit_path = self.checkpoint_path(
            root, "067-explicit", self.payload(current_subtask="Explicit wins")
        )
        explicit = self.run_checkpoint(
            root, explicit_path,
            identity_args=(
                "--host", "codex", "--host-session-id", "explicit-session",
                "--agent-id", "root", "--agent-type", "root",
            ),
            env={
                "PROJECT_MEMORY_HOST": "claude-code",
                "PROJECT_MEMORY_HOST_SESSION_ID": "shared-native",
                "PROJECT_MEMORY_AGENT_ID": "worker-1",
            },
        )
        self.assertEqual(explicit.returncode, 0, explicit.stderr + explicit.stdout)
        self.assertEqual(
            last_json(explicit.stdout)["host_session_key"], "codex:explicit-session"
        )

        no_root = self.new_project("native-subagent-no-root")
        self.seed_native(no_root, "worker-only", agent="worker-2")
        missing_path = self.checkpoint_path(
            no_root, "067-missing-root", self.payload(current_subtask="No root candidate")
        )
        before = self.logical_continuity_snapshot(no_root)
        missing = self.run_checkpoint(no_root, missing_path)
        self.assert_identity_error(missing, "identity_required")
        self.assertEqual(self.logical_continuity_snapshot(no_root), before)

        warning_root = self.new_project("durable-save-ambiguity-warning")
        self.seed_native(warning_root, "warning-a")
        self.seed_native(warning_root, "warning-b")
        warning_summary = "PM603-067 identity-free durable save commits once"
        warning_before = self.query(
            self.db(warning_root), "SELECT COUNT(*) FROM steps"
        )[0][0]
        warning_result = self.run_cli_isolated(
            warning_root, "add_step", "--type", "maintenance",
            "--summary", warning_summary,
            "--tags", "identity,retry-safety,continuity",
        )
        self.assertEqual(
            warning_result.returncode, 0,
            warning_result.stderr + warning_result.stdout,
        )
        self.assertEqual(
            self.query(self.db(warning_root), "SELECT COUNT(*) FROM steps")[0][0],
            warning_before + 1,
        )
        self.assertEqual(
            self.query(
                self.db(warning_root),
                "SELECT COUNT(*) FROM steps WHERE summary=?",
                (warning_summary,),
            )[0][0],
            1,
        )
        warning = last_json(warning_result.stderr)
        self.assertTrue(warning.get("durable_committed"), warning)
        self.assertFalse(warning.get("continuity_updated"), warning)
        self.assertNotIn("retry", warning, warning)
        retry_safety = warning.get("retry_safe") is False or bool(re.search(
            r"do not retry", json.dumps(warning, sort_keys=True), re.IGNORECASE,
        ))
        self.assertTrue(retry_safety, warning)

    # PM603-TEST-068
    def test_068_mcp_omitted_identity_uses_shared_strict_resolver(self):
        root = self.new_project("mcp-strict-resolver")
        self.seed_native(root, "mcp-a")
        self.seed_native(root, "mcp-b")
        module = self.load_server("pm603_mcp_strict")
        module.ALLOWED_ROOTS[:] = [str(root.resolve())]
        module.DIRECT_IO = True
        server_tree = ast.parse(SERVER.read_text(encoding="utf-8"))
        server_functions = {
            node.name: node for node in ast.walk(server_tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for function_name in (
            "memory_boot", "memory_add_step", "memory_upsert_task",
            "memory_upsert_decision", "memory_upsert_artifact",
            "memory_set_index_snapshot",
        ):
            with self.subTest(mcp_identity_signature=function_name):
                self.assertIn(function_name, server_functions)
                function = server_functions[function_name]
                parameters = {
                    argument.arg for argument in (
                        list(function.args.posonlyargs) + list(function.args.args) +
                        list(function.args.kwonlyargs)
                    )
                }
                self.assertTrue(
                    {"host", "host_session_id", "agent_id"}.issubset(parameters),
                    (function_name, sorted(parameters)),
                )

        with self.isolated_process_identity():
            explicit_boot = module.invoke(
                str(root), "boot", boot_load_steps=1, no_repair_index=True,
                host="claude-code", host_session_id="mcp-b", agent_id="root",
                agent_type="root",
            )
        self.assertTrue(explicit_boot["ok"], explicit_boot)
        self.assertNotIn(
            "identity_ambiguous",
            explicit_boot["stdout"] + explicit_boot["stderr"],
        )

        mcp_step_summary = "PM603-068 explicit MCP identity"
        mcp_steps_before = self.query(
            self.db(root), "SELECT COUNT(*) FROM steps"
        )[0][0]
        with self.isolated_process_identity():
            explicit_step = module.invoke(
                str(root), "add_step", type="maintenance",
                summary=mcp_step_summary, tags="identity,mcp,continuity",
                host="claude-code", host_session_id="mcp-b", agent_id="root",
                agent_type="root",
            )
        self.assertTrue(explicit_step["ok"], explicit_step)
        self.assertTrue(explicit_step.get("durable_committed"), explicit_step)
        self.assertEqual(
            self.query(self.db(root), "SELECT COUNT(*) FROM steps")[0][0],
            mcp_steps_before + 1,
        )
        mcp_step_id = self.query(
            self.db(root), "SELECT step_id FROM steps WHERE summary=?",
            (mcp_step_summary,),
        )[0][0]
        mcp_state = self.query(
            self.cdb(root),
            "SELECT last_durable_step_id FROM agent_state "
            "WHERE host_session_key=? AND agent_id='root'",
            ("claude-code:mcp-b",),
        )
        self.assertEqual(mcp_state[0][0], mcp_step_id)

        sentinel = "PM603-068-MCP-PAYLOAD-MUST-NOT-LEAK"
        path = self.checkpoint_path(
            root, "068", self.payload(current_subtask=sentinel)
        )
        before = self.logical_continuity_snapshot(root)
        with self.isolated_process_identity():
            refused = module.invoke(
                str(root), "checkpoint", from_json=str(path), trigger="mcp-test"
            )
        self.assertFalse(refused["ok"], refused)
        self.assert_identity_error(refused, "identity_ambiguous", forbidden=sentinel)
        self.assertEqual(self.logical_continuity_snapshot(root), before)

        with self.isolated_process_identity():
            accepted = module.invoke(
                str(root), "checkpoint", from_json=str(path), trigger="mcp-test",
                host="claude-code", host_session_id="mcp-b", agent_id="root",
                agent_type="root",
            )
        self.assertTrue(accepted["ok"], accepted)
        self.assertEqual(
            last_json(accepted["stdout"])["host_session_key"], "claude-code:mcp-b"
        )

    # PM603-TEST-069
    def test_069_shell_only_and_portable_policy_preserve_safe_fallback(self):
        for mode in ("shell-only", "portable-policy"):
            with self.subTest(mode=mode):
                root = self.new_project("portable-" + mode)
                project_session = self.latest_project_session(root)
                env = {"PROJECT_MEMORY_ADAPTER_MODE": mode}
                path = self.checkpoint_path(
                    root, "069-" + mode,
                    self.payload(current_subtask=f"{mode} fallback"),
                )
                result = self.run_checkpoint(root, path, env=env)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                checkpoint = last_json(result.stdout)
                self.assertEqual(
                    checkpoint["host_session_key"], f"portable:{project_session}"
                )
                status = last_json(self.run_cli_isolated(
                    root, "continuity_status", env=env, check=True,
                ).stdout)
                self.assertEqual(status["checkpoint_id"], checkpoint["checkpoint_id"])
                resumed = last_json(self.run_cli_isolated(
                    root, "resume", "--format", "json", env=env, check=True,
                ).stdout)
                self.assertEqual(resumed["checkpoint_id"], checkpoint["checkpoint_id"])
                health = self.run_cli_isolated(root, "healthcheck", env=env, check=True)
                self.assertNotRegex(
                    (health.stdout + health.stderr).lower(),
                    r"portable checkpoint.*fresh native|fresh native.*portable checkpoint",
                )

    # PM603-TEST-070
    def test_070_checkpoint_front_doors_forward_identity_on_both_platforms(self):
        self.assertTrue(SHELL_WRAPPER.is_file(), SHELL_WRAPPER)
        self.assertTrue(POWERSHELL_WRAPPER.is_file(), POWERSHELL_WRAPPER)
        self.assertTrue(SHELL_WRAPPER.stat().st_mode & stat.S_IXUSR)
        shell_text = SHELL_WRAPPER.read_text(encoding="utf-8")
        powershell_text = POWERSHELL_WRAPPER.read_text(encoding="utf-8")
        for text in (shell_text, powershell_text):
            for token in ("memory_db.py", "checkpoint", "--from-json", "--trigger"):
                self.assertIn(token, text)
        self.assertNotRegex(shell_text, r"(?m)^\s*eval\b")
        self.assertNotRegex(powershell_text, r"(?i)invoke-expression|\biex\b")
        syntax = subprocess.run(
            ["bash", "-n", str(SHELL_WRAPPER)], text=True,
            capture_output=True, check=False, timeout=15,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        root = self.new_project("shell-front-door")
        self.seed_native(root, "wrapper-native")
        installed = root / "project_memory/scripts/checkpoint.sh"
        shutil.copy2(SHELL_WRAPPER, installed)
        installed.chmod(installed.stat().st_mode | stat.S_IXUSR)
        path = self.checkpoint_path(
            root, "070", self.payload(current_subtask="Wrapper identity forwarding")
        )
        env = dict(os.environ)
        for key in IDENTITY_ENV_KEYS:
            env.pop(key, None)
        env.update({
            "PROJECT_MEMORY_HOST": "claude-code",
            "PROJECT_MEMORY_HOST_SESSION_ID": "wrapper-native",
            "PROJECT_MEMORY_AGENT_ID": "root",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        result = subprocess.run(
            [str(installed), str(path), "pm603-wrapper-test"],
            cwd=root, text=True, capture_output=True, check=False,
            env=env, timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(
            last_json(result.stdout)["host_session_key"],
            "claude-code:wrapper-native",
        )

    # PM603-TEST-071
    def test_071_healthcheck_detects_portable_checkpoint_overlapping_fresh_native_session(self):
        root = self.new_project("healthcheck-split-chain")
        project_session = self.latest_project_session(root)
        portable_path = self.checkpoint_path(
            root, "071-portable", self.payload(current_subtask="Legacy portable chain")
        )
        portable = self.run_checkpoint(
            root, portable_path,
            identity_args=(
                "--host", "portable", "--host-session-id", project_session,
                "--agent-id", "root", "--agent-type", "root",
            ),
        )
        self.assertEqual(portable.returncode, 0, portable.stderr + portable.stdout)
        portable_id = last_json(portable.stdout)["checkpoint_id"]
        self.seed_native(root, "native-health")
        health = self.run_cli_isolated(root, "healthcheck", check=True)
        health_text = (health.stdout + health.stderr).lower()
        self.assertIn("[warning]", health_text)
        self.assertRegex(health_text, r"portable.*native|native.*portable")
        self.assertIn(portable_id.lower(), health_text)
        self.assertIn("rebind_checkpoint", health_text)

        portable_only = self.new_project("healthcheck-portable-control")
        portable_session = self.latest_project_session(portable_only)
        path = self.checkpoint_path(
            portable_only, "071-control", self.payload(current_subtask="Portable only")
        )
        self.run_checkpoint(
            portable_only, path,
            identity_args=(
                "--host", "portable", "--host-session-id", portable_session,
                "--agent-id", "root", "--agent-type", "root",
            ),
        )
        control = self.run_cli_isolated(portable_only, "healthcheck", check=True)
        self.assertNotRegex(
            (control.stdout + control.stderr).lower(),
            r"portable checkpoint.*fresh native|fresh native.*portable checkpoint",
        )

        stale = self.new_project("healthcheck-stale-native-control")
        stale_session = self.latest_project_session(stale)
        stale_path = self.checkpoint_path(
            stale, "071-stale", self.payload(current_subtask="Stale native control")
        )
        self.run_checkpoint(
            stale, stale_path,
            identity_args=(
                "--host", "portable", "--host-session-id", stale_session,
                "--agent-id", "root", "--agent-type", "root",
            ),
        )
        self.seed_native(stale, "native-stale")
        conn = sqlite3.connect(self.cdb(stale))
        try:
            rows = conn.execute(
                "SELECT key,value FROM continuity_meta "
                "WHERE key LIKE 'adapter_heartbeat:%'"
            ).fetchall()
            self.assertTrue(rows)
            for key, raw in rows:
                payload = json.loads(raw)
                payload["last_seen_ts"] = "2000-01-01T00:00:00Z"
                conn.execute(
                    "UPDATE continuity_meta SET value=? WHERE key=?",
                    (json.dumps(payload, sort_keys=True), key),
                )
            conn.commit()
        finally:
            conn.close()
        stale_health = self.run_cli_isolated(stale, "healthcheck", check=True)
        self.assertNotRegex(
            (stale_health.stdout + stale_health.stderr).lower(),
            r"portable checkpoint.*fresh native|fresh native.*portable checkpoint",
        )

    # PM603-TEST-072
    def test_072_rebind_checkpoint_is_dry_run_idempotent_clone_not_rewrite(self):
        self.assertTrue(LEGACY_V602_HELPER.is_file(), LEGACY_V602_HELPER)
        self.assertEqual(
            hashlib.sha256(LEGACY_V602_HELPER.read_bytes()).hexdigest(),
            LEGACY_V602_SHA256,
        )
        legacy_text = LEGACY_V602_HELPER.read_text(encoding="utf-8")
        self.assertRegex(legacy_text, r"SKILL_VERSION\s*=\s*['\"]6\.0\.2['\"]")
        root = self.new_project("legacy-v602-rebind", helper=LEGACY_V602_HELPER)
        project_session = self.latest_project_session(root)
        source_path = self.checkpoint_path(
            root, "072-source", self.payload(current_subtask="Stranded v6.0.2 state")
        )
        source_result = self.run_checkpoint(
            root, source_path,
            identity_args=(
                "--host", "portable", "--host-session-id", project_session,
                "--agent-id", "root", "--agent-type", "root",
            ),
        )
        self.assertEqual(
            source_result.returncode, 0, source_result.stderr + source_result.stdout
        )
        source_id = last_json(source_result.stdout)["checkpoint_id"]
        source_before = self.query(
            self.cdb(root), "SELECT * FROM checkpoints WHERE checkpoint_id=?",
            (source_id,),
        )[0]
        conn = sqlite3.connect(self.cdb(root))
        try:
            source_columns = [
                row[1] for row in conn.execute(
                    "PRAGMA table_info(checkpoints)"
                ).fetchall()
            ]
        finally:
            conn.close()
        source_before_map = dict(zip(source_columns, tuple(source_before)))

        install_scripts(HELPER, self.project_helper(root).parent)
        upgraded = self.run_cli_isolated(root, "upgrade", check=True)
        self.assertIn("6.0.4", upgraded.stdout + upgraded.stderr)
        self.seed_native(root, "rebind-target")
        destination_path = self.checkpoint_path(
            root, "072-destination", self.payload(current_subtask="Destination parent")
        )
        destination_result = self.run_checkpoint(
            root, destination_path,
            identity_args=(
                "--host", "claude-code", "--host-session-id", "rebind-target",
                "--agent-id", "root", "--agent-type", "root",
                "--model", "destination-model",
            ),
        )
        self.assertEqual(
            destination_result.returncode, 0,
            destination_result.stderr + destination_result.stdout,
        )
        destination = last_json(destination_result.stdout)

        dry_args = self.rebind_arguments(
            root, source_id, "rebind-target", dry_run=True,
        )
        before_dry = self.logical_continuity_snapshot(root)
        dry = self.run_cli_isolated(root, *dry_args)
        self.assertEqual(dry.returncode, 0, dry.stderr + dry.stdout)
        self.assertIn("dry", (dry.stdout + dry.stderr).lower())
        self.assertIn(source_id, dry.stdout + dry.stderr)
        self.assertEqual(self.logical_continuity_snapshot(root), before_dry)

        apply_args = self.rebind_arguments(
            root, source_id, "rebind-target", dry_run=False,
        )
        applied = self.run_cli_isolated(root, *apply_args)
        self.assertEqual(applied.returncode, 0, applied.stderr + applied.stdout)
        applied_json = last_json(applied.stdout)
        clone_id = (
            applied_json.get("new_checkpoint_id") or
            applied_json.get("destination_checkpoint_id") or
            applied_json.get("checkpoint_id")
        )
        self.assertTrue(clone_id, applied_json)
        self.assertNotEqual(clone_id, source_id)
        clone = self.query(
            self.cdb(root), "SELECT * FROM checkpoints WHERE checkpoint_id=?",
            (clone_id,),
        )[0]
        clone_map = dict(zip(source_columns, tuple(clone)))
        self.assertEqual(clone_map["host_session_key"], "claude-code:rebind-target")
        self.assertEqual(clone_map["agent_id"], "root")
        self.assertEqual(clone_map["payload_sha256"], source_before_map["payload_sha256"])
        self.assertEqual(clone_map["parent_checkpoint_id"], destination["checkpoint_id"])
        self.assertIn(
            source_id,
            json.dumps(applied_json, sort_keys=True) + " " +
            " ".join(str(value) for value in clone_map.values()),
        )
        source_after = self.query(
            self.cdb(root), "SELECT * FROM checkpoints WHERE checkpoint_id=?",
            (source_id,),
        )[0]
        source_after_map = dict(zip(source_columns, tuple(source_after)))
        for field in (
            "host_session_key", "agent_id", "payload_json", "payload_sha256",
            "created_ts",
        ):
            self.assertEqual(source_after_map[field], source_before_map[field], field)

        count_before_retry = self.query(
            self.cdb(root), "SELECT COUNT(*) FROM checkpoints"
        )[0][0]
        retry = self.run_cli_isolated(root, *apply_args)
        self.assertEqual(retry.returncode, 0, retry.stderr + retry.stdout)
        self.assertEqual(
            self.query(self.cdb(root), "SELECT COUNT(*) FROM checkpoints")[0][0],
            count_before_retry,
        )
        retry_json = last_json(retry.stdout)
        retry_clone = (
            retry_json.get("new_checkpoint_id") or
            retry_json.get("destination_checkpoint_id") or
            retry_json.get("checkpoint_id")
        )
        self.assertEqual(retry_clone, clone_id)

        conn = sqlite3.connect(self.cdb(root))
        try:
            conn.execute(
                "UPDATE checkpoints SET payload_sha256='bad' WHERE checkpoint_id=?",
                (source_id,),
            )
            conn.commit()
        finally:
            conn.close()
        count_before_corrupt = self.query(
            self.cdb(root), "SELECT COUNT(*) FROM checkpoints"
        )[0][0]
        corrupt_args = self.rebind_arguments(
            root, source_id, "different-target", dry_run=False,
        )
        corrupt = self.run_cli_isolated(root, *corrupt_args)
        self.assertNotEqual(corrupt.returncode, 0, corrupt.stdout + corrupt.stderr)
        self.assertRegex((corrupt.stdout + corrupt.stderr).lower(), r"checksum|hash")
        self.assertEqual(
            self.query(self.cdb(root), "SELECT COUNT(*) FROM checkpoints")[0][0],
            count_before_corrupt,
        )


del PM6Acceptance  # Prevent unittest discovery from running the imported v6 class twice.


if __name__ == "__main__":
    unittest.main(verbosity=2)
