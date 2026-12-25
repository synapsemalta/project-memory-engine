#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only verifier for a Project Memory v6.0.4 distribution folder."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import zipfile


RELEASE_VERSION = "6.0.4"
ROOT = Path(__file__).resolve().parent
CANONICAL_HELPER = ROOT / "codex-skills-folder/project-memory/scripts/memory_db.py"
CANONICAL_HOOK = ROOT / "codex-skills-folder/project-memory/scripts/continuity_hook.py"
CANONICAL_CHECKPOINT_SH = ROOT / "codex-skills-folder/project-memory/scripts/checkpoint.sh"
CANONICAL_CHECKPOINT_PS1 = ROOT / "codex-skills-folder/project-memory/scripts/checkpoint.ps1"
FIXED_ZIP_TIME = (2026, 9, 8, 0, 0, 0)
PLATFORMS = ("mac-linux", "windows")
PLATFORM_REQUIRED_PATHS = {
    "mac-linux": (
        "AGENTS-SNIPPET-mac-linux.md",
        "DOUBLE-CLICK-ME-TO-SETUP.command",
        "setup_embeddings.sh",
        "codex-skills-folder/project-memory/scripts/checkpoint.sh",
        "codex-skills-folder/project-memory/scripts/checkpoint.ps1",
        "codex-skills-folder/project-memory/scripts/setup_embeddings.sh",
    ),
    "windows": (
        "AGENTS-SNIPPET-windows.md",
        "OPTIONAL-SETUP-LOCAL-SEMANTIC-SEARCH.bat",
        "setup_embeddings.ps1",
        "codex-skills-folder/project-memory/scripts/checkpoint.sh",
        "codex-skills-folder/project-memory/scripts/checkpoint.ps1",
        "codex-skills-folder/project-memory/scripts/setup_embeddings.ps1",
    ),
}
LEGACY_FIXTURE_HASHES = {
    "legacy_v55_helper.py": "0cd0745d8ebe92307aa87e05727ef06edb002b75fd4a5052f0c4e04348f8f003",
    "legacy_v60_helper.py": "c3215410cf8782bf664bcfa6c66b4e58187c2980ddf4a35e4ea40bbecccb222f",
    "legacy_v601_helper.py": "070e766a947c9e1ad22325b27a6dbcb8cca7cacaa8dd12108f8996221c4c7f4e",
    "legacy_v602_helper.py": "09bdf006085cb06efb8a86c933c3e7efa753a6ca1da251bd987d467c16061ac5",
}

FORBIDDEN_DIRS = {
    "__MACOSX", "__pycache__", ".pytest_cache", ".coverage-cache", ".git",
    ".mypy_cache", ".ruff_cache", ".venv", "venv", "htmlcov",
}
PROTECTED_DIRS = {"backups"}
FORBIDDEN_FILES = {".DS_Store", ".coverage"}
FORBIDDEN_SUFFIXES = {".pyc", ".pyo", ".swp", ".swo"}


class VerificationFailure(RuntimeError):
    pass


def fail(message: str) -> None:
    raise VerificationFailure(message)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def relative(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def require_file(path: Path) -> None:
    if not path.is_file():
        fail(f"missing file: {relative(path)}")


def read_json(path: Path) -> dict:
    require_file(path)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"invalid JSON in {relative(path)}: {exc}")
    if not isinstance(value, dict):
        fail(f"expected JSON object in {relative(path)}")
    return value


def parse_python(path: Path) -> tuple[bytes, ast.Module]:
    require_file(path)
    data = path.read_bytes()
    try:
        tree = ast.parse(data.decode("utf-8"), filename=str(path))
    except (UnicodeDecodeError, SyntaxError) as exc:
        fail(f"invalid Python in {relative(path)}: {exc}")
    return data, tree


def literal_assignments(tree: ast.Module) -> dict[str, object]:
    values: dict[str, object] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                try:
                    values[target.id] = ast.literal_eval(node.value)
                except (ValueError, TypeError):
                    pass
    return values


def forbidden_reason(parts: tuple[str, ...], name: str) -> str | None:
    if any(part in FORBIDDEN_DIRS or part.casefold() in PROTECTED_DIRS for part in parts):
        return "forbidden directory"
    if name in FORBIDDEN_FILES or name.startswith("._"):
        return "forbidden metadata"
    if Path(name).suffix.lower() in FORBIDDEN_SUFFIXES:
        return "compiled or temporary file"
    lower = name.lower()
    if lower.startswith(("memory.sqlite", "continuity.sqlite")):
        return "runtime database state"
    if lower.endswith(("-wal", "-shm", "-journal", ".lock", ".probe.json")):
        return "runtime database state"
    return None


def verify_disk_clean() -> None:
    findings: list[str] = []
    for current, directories, files in os.walk(ROOT, topdown=True, followlinks=False):
        current_path = Path(current)
        kept: list[str] = []
        for name in sorted(directories):
            path = current_path / name
            rel = path.relative_to(ROOT)
            if name == ".git":
                continue
            reason = forbidden_reason(rel.parts, name)
            if reason:
                findings.append(f"{rel.as_posix()} ({reason})")
                continue
            kept.append(name)
        directories[:] = kept
        for name in sorted(files):
            path = current_path / name
            rel = path.relative_to(ROOT)
            if rel == Path(".git"):
                continue
            reason = forbidden_reason(rel.parts, name)
            if reason:
                findings.append(f"{rel.as_posix()} ({reason})")
    if findings:
        fail("forbidden source content: " + ", ".join(sorted(findings)[:20]))


def verify_identical(paths: list[Path], canonical: bytes, label: str) -> None:
    for path in paths:
        require_file(path)
        if path.read_bytes() != canonical:
            fail(f"{label} is not byte-identical: {relative(path)}")


def archive_bytes(archive: zipfile.ZipFile, member: str, archive_path: Path) -> bytes:
    try:
        return archive.read(member)
    except KeyError:
        fail(f"{archive_path.name} is missing {member}")


def safe_archive_name(name: str) -> tuple[str, ...]:
    if not name or "\\" in name or name.startswith(("/", "\\")):
        fail(f"unsafe archive path: {name!r}")
    if re.match(r"^[A-Za-z]:", name):
        fail(f"absolute archive path: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        fail(f"archive traversal path: {name!r}")
    return path.parts


def verify_archive_clean(path: Path, outer: bool = False) -> set[str]:
    require_file(path)
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
    except (OSError, zipfile.BadZipFile) as exc:
        fail(f"invalid archive {path.name}: {exc}")
    names: set[str] = set()
    roots: set[str] = set()
    for info in infos:
        parts = safe_archive_name(info.filename)
        if info.filename in names:
            fail(f"duplicate member in {path.name}: {info.filename}")
        names.add(info.filename)
        if parts:
            roots.add(parts[0])
        name = parts[-1] if parts else ""
        reason = forbidden_reason(parts, name)
        if reason:
            fail(f"{path.name}:{info.filename} contains {reason}")
        if info.date_time != FIXED_ZIP_TIME:
            fail(f"{path.name}:{info.filename} has non-deterministic timestamp")
        mode = (info.external_attr >> 16) & 0xFFFF
        if not info.is_dir() and Path(name).suffix in {".sh", ".command"}:
            if not mode & 0o111:
                fail(f"{path.name}:{info.filename} lost executable permission")
    if outer:
        if roots != {ROOT.name}:
            fail(f"outer archive must contain exactly the root folder {ROOT.name!r}")
    return names


def verify_checksum_file(expected: list[Path]) -> None:
    path = ROOT / "SHA256SUMS.txt"
    require_file(path)
    entries: dict[str, str] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        fields = line.split()
        if len(fields) != 2 or not re.fullmatch(r"[0-9a-f]{64}", fields[0]):
            fail(f"invalid SHA256SUMS.txt line {number}")
        if fields[1] in entries:
            fail(f"duplicate checksum entry: {fields[1]}")
        entries[fields[1]] = fields[0]
    required = {item.name for item in expected}
    if set(entries) != required:
        fail(f"checksum entries differ: expected {sorted(required)}, got {sorted(entries)}")
    for item in expected:
        if entries[item.name] != sha256_file(item):
            fail(f"checksum mismatch: {item.name}")


def verify_outer_checksum(outer: Path) -> None:
    sidecar = Path(str(outer) + ".sha256")
    require_file(sidecar)
    fields = sidecar.read_text(encoding="utf-8").strip().split()
    if len(fields) != 2 or fields[1] != outer.name:
        fail(f"invalid detached outer checksum: {sidecar}")
    if fields[0] != sha256_file(outer):
        fail(f"outer checksum mismatch: {outer.name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--platform", choices=PLATFORMS, required=True,
        help="Package platform; never inferred from the folder name.",
    )
    parser.add_argument(
        "--outer", default=os.environ.get("PROJECT_MEMORY_OUTER_ARCHIVE"),
        help="Optional final outer release ZIP and detached checksum to verify.",
    )
    parser.add_argument("--review", action="store_true", help="Verify a review candidate; report actual host without certifying a different platform.")
    args = parser.parse_args(argv)
    platform_name = args.platform

    missing_platform_files = [
        relative for relative in PLATFORM_REQUIRED_PATHS[platform_name]
        if not (ROOT / relative).is_file()
    ]
    if missing_platform_files:
        fail(
            f"{platform_name} source is missing required platform file(s): "
            + ", ".join(missing_platform_files)
        )

    helper, helper_tree = parse_python(CANONICAL_HELPER)
    hook, hook_tree = parse_python(CANONICAL_HOOK)
    helper_values = literal_assignments(helper_tree)
    hook_values = literal_assignments(hook_tree)
    if helper_values.get("SKILL_VERSION") != RELEASE_VERSION:
        fail("canonical SKILL_VERSION is not 6.0.4")
    if str(helper_values.get("SCHEMA_VERSION")) != "6":
        fail("durable schema is not 6")
    if str(helper_values.get("CONTINUITY_SCHEMA_VERSION")) != "1":
        fail("continuity schema is not 1")
    if helper_values.get("INDEX_FORMAT_VERSION") != 2:
        fail("INDEX format version is not 2")
    if re.search(r"SKILL_VERSION\s*=\s*(['\"])6\.0\1", hook.decode("utf-8")):
        fail("hook discovery still depends on exact SKILL_VERSION 6.0 source text")
    helper_text = helper.decode("utf-8")
    for token in (
        "CREATE TABLE IF NOT EXISTS index_snapshot",
        "CREATE TABLE IF NOT EXISTS index_item_policy",
        "CREATE TABLE IF NOT EXISTS index_projection_state",
        "def _index_trigger_names():",
        "for table in INDEX_SOURCE_TABLES",
        "def render_index_projection(",
        "def refresh_index_projection(",
        "subparsers.add_parser('refresh_index')",
        "subparsers.add_parser('set_index_snapshot')",
        "subparsers.add_parser('set_index_policy')",
        "class IdentityResolutionError",
        "def _resolve_continuity_identity(",
        "PROJECT_MEMORY_HOST_SESSION_ID",
        "identity_required",
        "identity_ambiguous",
        "subparsers.add_parser('rebind_checkpoint')",
    ):
        if token not in helper_text:
            fail(f"canonical helper is missing v6.0.4 contract token: {token}")

    helper_copies = [
        ROOT / "codex-plugin-folder/project-memory/skills/project-memory/scripts/memory_db.py",
        ROOT / "codex-plugin-folder/project-memory/mcp-server/memory_db.py",
        ROOT / "claude-plugin-folder/project-memory/skills/project-memory/scripts/memory_db.py",
        ROOT / "claude-plugin-folder/project-memory/mcp-server/memory_db.py",
    ]
    hook_copies = [
        ROOT / "codex-plugin-folder/project-memory/hooks/continuity_hook.py",
        ROOT / "codex-plugin-folder/project-memory/skills/project-memory/scripts/continuity_hook.py",
        ROOT / "claude-plugin-folder/project-memory/hooks/continuity_hook.py",
        ROOT / "claude-plugin-folder/project-memory/skills/project-memory/scripts/continuity_hook.py",
    ]
    verify_identical(helper_copies, helper, "helper copy")
    verify_identical(hook_copies, hook, "hook copy")

    require_file(CANONICAL_CHECKPOINT_SH)
    require_file(CANONICAL_CHECKPOINT_PS1)
    if not CANONICAL_CHECKPOINT_SH.stat().st_mode & 0o111:
        fail("canonical checkpoint.sh is not executable")
    checkpoint_sh = CANONICAL_CHECKPOINT_SH.read_bytes()
    checkpoint_ps1 = CANONICAL_CHECKPOINT_PS1.read_bytes()
    for label, wrapper in (("checkpoint.sh", checkpoint_sh),
                           ("checkpoint.ps1", checkpoint_ps1)):
        for token in (b"memory_db.py", b"checkpoint", b"--from-json", b"--trigger"):
            if token not in wrapper:
                fail(f"{label} is missing required forwarding token: {token!r}")
    if re.search(rb"(?m)^\s*eval\b", checkpoint_sh):
        fail("checkpoint.sh must not use eval")
    if re.search(rb"(?i)invoke-expression|\biex\b", checkpoint_ps1):
        fail("checkpoint.ps1 must not use Invoke-Expression")
    verify_identical([
        ROOT / "codex-plugin-folder/project-memory/skills/project-memory/scripts/checkpoint.sh",
        ROOT / "claude-plugin-folder/project-memory/skills/project-memory/scripts/checkpoint.sh",
    ], checkpoint_sh, "checkpoint.sh copy")
    verify_identical([
        ROOT / "codex-plugin-folder/project-memory/skills/project-memory/scripts/checkpoint.ps1",
        ROOT / "claude-plugin-folder/project-memory/skills/project-memory/scripts/checkpoint.ps1",
    ], checkpoint_ps1, "checkpoint.ps1 copy")
    canonical_setup = (
        ROOT / "codex-skills-folder/project-memory/scripts/setup_embeddings.ps1"
        if platform_name == "windows" else
        ROOT / "codex-skills-folder/project-memory/scripts/setup_embeddings.sh"
    )
    require_file(canonical_setup)
    setup_bytes = canonical_setup.read_bytes()
    setup_name = canonical_setup.name
    verify_identical([
        ROOT / f"codex-plugin-folder/project-memory/skills/project-memory/scripts/{setup_name}",
        ROOT / f"claude-plugin-folder/project-memory/skills/project-memory/scripts/{setup_name}",
    ], setup_bytes, f"{setup_name} copy")

    common_documents = {
        "codex-skills-folder/project-memory/SKILL.md": (
            "codex-plugin-folder/project-memory/skills/project-memory/SKILL.md",
            "claude-plugin-folder/project-memory/skills/project-memory/SKILL.md",
        ),
        "codex-skills-folder/project-memory/references/CONTINUITY.md": (
            "codex-plugin-folder/project-memory/skills/project-memory/references/CONTINUITY.md",
            "claude-plugin-folder/project-memory/skills/project-memory/references/CONTINUITY.md",
        ),
        "codex-skills-folder/project-memory/references/HOST-COMPATIBILITY.md": (
            "codex-plugin-folder/project-memory/skills/project-memory/references/HOST-COMPATIBILITY.md",
            "claude-plugin-folder/project-memory/skills/project-memory/references/HOST-COMPATIBILITY.md",
            "codex-plugin-folder/project-memory/COMPATIBILITY.md",
            "claude-plugin-folder/project-memory/COMPATIBILITY.md",
        ),
        "codex-skills-folder/project-memory/references/UPGRADE.md": (
            "codex-plugin-folder/project-memory/skills/project-memory/references/UPGRADE.md",
            "claude-plugin-folder/project-memory/skills/project-memory/references/UPGRADE.md",
        ),
        "codex-skills-folder/project-memory/references/init_guide.md": (
            "codex-plugin-folder/project-memory/skills/project-memory/references/init_guide.md",
            "claude-plugin-folder/project-memory/skills/project-memory/references/init_guide.md",
        ),
    }
    for source_rel, destination_rels in common_documents.items():
        source = ROOT / source_rel
        require_file(source)
        verify_identical(
            [ROOT / relative for relative in destination_rels],
            source.read_bytes(), "common documentation copy",
        )

    codex_mcp = ROOT / "codex-plugin-folder/project-memory/mcp-server"
    claude_mcp = ROOT / "claude-plugin-folder/project-memory/mcp-server"
    for name in ("memory_db.py", "project_memory_server.py", "README.md", "pyproject.toml"):
        source = codex_mcp / name
        destination = claude_mcp / name
        require_file(source)
        require_file(destination)
        if destination.read_bytes() != source.read_bytes():
            fail(f"Codex and Claude MCP files differ: {name}")

    codex_manifest_path = ROOT / "codex-plugin-folder/project-memory/.codex-plugin/plugin.json"
    claude_manifest_path = ROOT / "claude-plugin-folder/project-memory/.claude-plugin/plugin.json"
    codex_hooks_path = ROOT / "codex-plugin-folder/project-memory/hooks/hooks.json"
    claude_hooks_path = ROOT / "claude-plugin-folder/project-memory/hooks/hooks.json"
    codex_manifest = read_json(codex_manifest_path)
    claude_manifest = read_json(claude_manifest_path)
    codex_hooks = read_json(codex_hooks_path)
    claude_hooks = read_json(claude_hooks_path)
    for label, manifest in (("Codex", codex_manifest), ("Claude", claude_manifest)):
        if manifest.get("name") != "project-memory" or manifest.get("version") != RELEASE_VERSION:
            fail(f"{label} manifest is not Project Memory v{RELEASE_VERSION}")

    codex_events = set((codex_hooks.get("hooks") or {}).keys())
    claude_events = set((claude_hooks.get("hooks") or {}).keys())
    required = {"SessionStart", "SubagentStart", "UserPromptSubmit", "PostToolUse",
                "PreCompact", "PostCompact"}
    if not required <= codex_events or "PostToolBatch" in codex_events:
        fail("Codex hook lifecycle is incomplete or falsely includes PostToolBatch")
    if not required | {"PostToolBatch"} <= claude_events:
        fail("Claude hook lifecycle is incomplete")
    capabilities = hook_values.get("HOOK_CAPABILITIES_BY_HOST")
    if not isinstance(capabilities, dict):
        fail("hook capability map is not a static dictionary")
    if set(capabilities.get("codex", ())) != codex_events:
        fail("Codex advertised capabilities differ from hooks.json")
    if set(capabilities.get("claude-code", ())) != claude_events:
        fail("Claude advertised capabilities differ from hooks.json")

    for package in ("codex-plugin-folder", "claude-plugin-folder"):
        pyproject = ROOT / package / "project-memory/mcp-server/pyproject.toml"
        runtime = ROOT / package / "project-memory/mcp-server/project_memory_server.py"
        require_file(pyproject)
        runtime_bytes, runtime_tree = parse_python(runtime)
        if not re.search(r'^version\s*=\s*["\']6\.0\.4["\']\s*$',
                         pyproject.read_text(encoding="utf-8"), re.MULTILINE):
            fail(f"MCP package version mismatch: {relative(pyproject)}")
        if literal_assignments(runtime_tree).get("__version__") != RELEASE_VERSION:
            fail(f"MCP runtime version mismatch: {relative(runtime)}")
        if not runtime_bytes:
            fail(f"empty MCP runtime: {relative(runtime)}")

    for marketplace in (
        ROOT / "codex-plugin-folder/.agents/plugins/marketplace.json",
        ROOT / "claude-plugin-folder/.claude-plugin/marketplace.json",
    ):
        if read_json(marketplace).get("name") != "project-memory-local":
            fail(f"local marketplace name mismatch: {relative(marketplace)}")

    builder, builder_tree = parse_python(ROOT / "release/build_release.py")
    builder_values = literal_assignments(builder_tree)
    if tuple(builder_values.get("FIXED_ZIP_TIME", ())) != FIXED_ZIP_TIME:
        fail("release builder timestamp is not the v6.0.4 fixed timestamp")
    if b'"--platform"' not in builder or b"required=True" not in builder:
        fail("release builder does not require explicit --platform selection")

    skill = ROOT / f"project-memory-{platform_name}.skill"
    plugin = ROOT / "project-memory.plugin"
    claude_zip = ROOT / "project-memory-claude-code.zip"
    inner = [skill, plugin, claude_zip]
    skill_names = verify_archive_clean(skill)
    plugin_names = verify_archive_clean(plugin)
    claude_names = verify_archive_clean(claude_zip)
    expected_skill = {
        "SKILL.md", "scripts/memory_db.py", "scripts/continuity_hook.py",
        "references/CONTINUITY.md", "references/HOST-COMPATIBILITY.md",
        "references/SETUP-EMBEDDINGS.md", "references/UPGRADE.md",
        "references/init_guide.md",
    }
    platform_setup = (
        "scripts/setup_embeddings.ps1" if platform_name == "windows"
        else "scripts/setup_embeddings.sh"
    )
    platform_checkpoint = (
        "scripts/checkpoint.ps1" if platform_name == "windows"
        else "scripts/checkpoint.sh"
    )
    wrong_checkpoint = (
        "scripts/checkpoint.sh" if platform_name == "windows"
        else "scripts/checkpoint.ps1"
    )
    wrong_setup = (
        "scripts/setup_embeddings.sh" if platform_name == "windows"
        else "scripts/setup_embeddings.ps1"
    )
    expected_skill.add(platform_setup)
    expected_skill.add(platform_checkpoint)
    expected_plugin = {
        ".mcp.json", ".claude-plugin/plugin.json", "hooks/hooks.json",
        "hooks/continuity_hook.py", "skills/project-memory/SKILL.md",
        "skills/project-memory/scripts/memory_db.py",
        "skills/project-memory/scripts/continuity_hook.py",
        "skills/project-memory/scripts/checkpoint.sh",
        "skills/project-memory/scripts/checkpoint.ps1",
        "skills/project-memory/references/CONTINUITY.md",
        "mcp-server/memory_db.py", "mcp-server/project_memory_server.py",
        "mcp-server/pyproject.toml",
    }
    for label, names, expected in (
        (skill.name, skill_names, expected_skill),
        (plugin.name, plugin_names, expected_plugin),
        (claude_zip.name, claude_names, expected_plugin),
    ):
        missing = expected - names
        if missing:
            fail(f"{label} missing expected members: {sorted(missing)}")
    if wrong_setup in skill_names:
        fail(f"{skill.name} contains wrong-platform setup helper: {wrong_setup}")
    if wrong_checkpoint in skill_names:
        fail(f"{skill.name} contains wrong-platform checkpoint helper: {wrong_checkpoint}")

    with zipfile.ZipFile(skill) as archive:
        if archive_bytes(archive, "scripts/memory_db.py", skill) != helper:
            fail(".skill canonical helper bytes differ")
        if archive_bytes(archive, "scripts/continuity_hook.py", skill) != hook:
            fail(".skill canonical hook bytes differ")
        expected_checkpoint_bytes = (
            checkpoint_ps1 if platform_name == "windows" else checkpoint_sh
        )
        if archive_bytes(archive, platform_checkpoint, skill) != expected_checkpoint_bytes:
            fail(f".skill {platform_checkpoint} bytes differ")
    for path in (plugin, claude_zip):
        with zipfile.ZipFile(path) as archive:
            for member in (
                "skills/project-memory/scripts/memory_db.py", "mcp-server/memory_db.py"
            ):
                if archive_bytes(archive, member, path) != helper:
                    fail(f"{path.name}:{member} helper bytes differ")
            for member in (
                "hooks/continuity_hook.py",
                "skills/project-memory/scripts/continuity_hook.py",
            ):
                if archive_bytes(archive, member, path) != hook:
                    fail(f"{path.name}:{member} hook bytes differ")
            if archive_bytes(
                    archive, "skills/project-memory/scripts/checkpoint.sh", path
            ) != checkpoint_sh:
                fail(f"{path.name}:checkpoint.sh bytes differ")
            if archive_bytes(
                    archive, "skills/project-memory/scripts/checkpoint.ps1", path
            ) != checkpoint_ps1:
                fail(f"{path.name}:checkpoint.ps1 bytes differ")
            if archive_bytes(archive, ".claude-plugin/plugin.json", path) != \
                    claude_manifest_path.read_bytes():
                fail(f"{path.name} Claude manifest bytes differ")
            if archive_bytes(archive, "hooks/hooks.json", path) != claude_hooks_path.read_bytes():
                fail(f"{path.name} Claude hooks.json bytes differ")
    if plugin.read_bytes() != claude_zip.read_bytes():
        fail("declared-identical Cowork .plugin and Claude Code .zip differ")

    required_tests = [
        ROOT / "release-tests/run_acceptance_tests.py",
        ROOT / "release-tests/test_continuity_core.py",
        ROOT / "release-tests/test_patch_regressions.py",
        ROOT / "release-tests/test_index_projection.py",
        ROOT / "release-tests/test_session_binding.py",
        ROOT / "release-tests/test_safety_patch.py",
        ROOT / "release-tests/test_candidate_corrections.py",
        ROOT / "release-tests/fixtures/legacy_v55_helper.py",
        ROOT / "release-tests/fixtures/legacy_v60_helper.py",
        ROOT / "release-tests/fixtures/legacy_v601_helper.py",
        ROOT / "release-tests/fixtures/legacy_v602_helper.py",
    ]
    for path in required_tests:
        require_file(path)
    for name, expected_hash in LEGACY_FIXTURE_HASHES.items():
        path = ROOT / "release-tests/fixtures" / name
        if sha256_file(path) != expected_hash:
            fail(f"frozen fixture bytes changed: {name}")
    legacy601, legacy601_tree = parse_python(
        ROOT / "release-tests/fixtures/legacy_v601_helper.py"
    )
    legacy601_values = literal_assignments(legacy601_tree)
    if (legacy601_values.get("SKILL_VERSION") != "6.0.1" or
            str(legacy601_values.get("SCHEMA_VERSION")) != "5"):
        fail("legacy_v601_helper.py is not frozen at helper 6.0.1/schema 5")
    if not legacy601:
        fail("legacy_v601_helper.py is empty")
    legacy602, legacy602_tree = parse_python(
        ROOT / "release-tests/fixtures/legacy_v602_helper.py"
    )
    legacy602_values = literal_assignments(legacy602_tree)
    if (legacy602_values.get("SKILL_VERSION") != "6.0.2" or
            str(legacy602_values.get("SCHEMA_VERSION")) != "6"):
        fail("legacy_v602_helper.py is not frozen at helper 6.0.2/schema 6")
    if not legacy602:
        fail("legacy_v602_helper.py is empty")
    report = read_json(ROOT / "TEST-REPORT.json")
    if not (
        report.get("release_version") == RELEASE_VERSION and
        report.get("expected_total") == 97 and report.get("tests_run") == 97 and
        report.get("passed") == 97 and report.get("failed") == 0 and
        report.get("errors") == 0 and report.get("skipped") == 0 and
        report.get("successful") is True
    ):
        fail("TEST-REPORT.json is not an unskipped 97/97 v6.0.4 pass")
    reported_platform = str(report.get("platform") or "").casefold()
    if not args.review and platform_name == "windows" and "windows" not in reported_platform:
        fail("Windows TEST-REPORT.json was not generated on physical Windows")
    if not args.review and platform_name == "mac-linux" and not any(
            marker in reported_platform for marker in ("macos", "linux")):
        fail("Mac/Linux TEST-REPORT.json was not generated on macOS or Linux")

    if report.get("helper_sha256") != sha256_bytes(helper):
        fail("acceptance report does not match the current helper bytes")

    if report.get("candidate_revision") != 2:
        fail("acceptance report is not for candidate revision 2")
    if report.get("facade_sha256") != sha256_file(ROOT / "codex-plugin-folder/project-memory/mcp-server/project_memory_server.py"):
        fail("acceptance report does not match the current MCP facade bytes")
    if report.get("hook_sha256") != sha256_bytes(hook):
        fail("acceptance report does not match the current hook bytes")
    expected_test_hashes = {p.relative_to(ROOT).as_posix(): sha256_file(p)
                            for p in sorted((ROOT / 'release-tests').rglob('*.py'))}
    if report.get("test_sources_sha256") != expected_test_hashes:
        fail("acceptance report does not match the current test source bytes")

    verify_disk_clean()
    verify_checksum_file(inner)
    outer_path = Path(args.outer).resolve() if args.outer else None
    if outer_path:
        verify_archive_clean(outer_path, outer=True)
        verify_outer_checksum(outer_path)

    print(f"Project Memory v{RELEASE_VERSION} package verification: PASS")
    print(f"package platform: {platform_name}")
    print(f"acceptance host: {report.get('platform')}")
    if args.review:
        print("REVIEW CANDIDATE: native platform certification is not implied")
    print(f"canonical helper SHA-256: {sha256_bytes(helper)}")
    print(f"canonical hook SHA-256: {sha256_bytes(hook)}")
    print("schemas: durable 6, continuity 1; INDEX format 2")
    print("manifests and MCP runtime/package versions: 6.0.4")
    print("canonical disk and nested archive copies: byte-identical")
    print("host capability maps: exact match to Codex and Claude hooks.json")
    print("acceptance evidence: 97/97 passed, 0 skipped")
    print("archive hygiene, stable timestamps, safe paths and setup permissions: PASS")
    if outer_path:
        print(f"outer archive SHA-256: {sha256_file(outer_path)}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except VerificationFailure as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
