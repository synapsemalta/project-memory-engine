# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import uuid

from . import VERSION, ENGINE_VERSION, APPLICATION_FILES, RUNTIME_PROBE, build_label
from .downloads import download, extract_archive, ollama_request, pull_model
from .embedding_probe import verify_with_warmup
from .integrations import HOST_NAMES, install_integration, activation_prompt, integration_current
from .readiness import check_installer_version, acceptance_identity, acceptance_reusable
from . import long_paths
from .ownership import Ownership
from .system import (Locations, SetupError, Cancelled, atomic_write, plain, digest,
                     read_json, write_json, run, setup_lock, detect_hosts, safe_report,
                     replace_with_retry, BUSY_WINERRORS)

MODEL = "qwen3-embedding:0.6b"          # the default search model (search_model.DEFAULT_MODEL)
ENDPOINT = "http://127.0.0.1:11434"
# CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW, spelled out so the value is the same
# when Windows behaviour is checked from another system.
OLLAMA_CREATION_FLAGS = 0x00000200 | 0x08000000


def took_text(seconds):
    """'41 seconds', '1 minute' or '12 minutes': how long a check took, in words that fit the number."""
    if seconds < 90:
        count = max(1, int(round(seconds)))
        return f'{count} second{"s" if count != 1 else ""}'
    minutes = int(round(seconds / 60))
    return f'{minutes} minute{"s" if minutes != 1 else ""}'


def acceptance_failure(report, *, recheck_before=1500):
    """6.6.7 (F37): say plainly how the install check failed and what to do.

    7.8.0: a slow or busy computer is blamed only when the check shows it: a test that ran out of time, or a check
    that took longer than the re-check window (the failed tests then get no second, quieter try). Any other
    failure names what did not pass, in the quick check's own plain words (the report's failed_checks). The
    selected integrations are never changed."""
    report = report if isinstance(report, dict) else {}
    count = sum(x for x in (report.get('failure_reports'), report.get('error_reports')) if type(x) is int)
    total = report.get('methods') if type(report.get('methods')) is int else None
    elapsed = report.get('elapsed_seconds') if type(report.get('elapsed_seconds')) in (int, float) else None
    what = (f'{count} of {total} engine tests did not pass' if count and total else
            'The required engine tests did not pass')
    if elapsed is not None:
        what += f' (the check took {took_text(elapsed)})'
    checks = [check for check in report.get('failed_checks') or [] if isinstance(check, dict)]
    named = []
    for check in checks:
        if isinstance(check.get('area'), str) and isinstance(check.get('what'), str):
            words = f'{check["area"]} ({check["what"]})'
            if words not in named:
                named.append(words)
    what += '.'
    if named:
        what += ' What did not pass: ' + '; '.join(named[:4]) + ('; and more' if len(named) > 4 else '') + '.'
    late = elapsed is not None and elapsed > recheck_before
    if late or any(check.get('timed_out') is True for check in checks):
        remedy = (('That was too long for the automatic re-check of failed tests. ' if late else
                   'A test ran out of time. ') +
                  'This usually means the computer was slow or busy: close other apps (in a virtual machine, keep its '
                  'window in front) and click Retry. If it fails again, open diagnostics and keep the test report. '
                  'The selected integrations have not been changed.')
    else:
        remedy = ('Click Retry once. If the same check fails again, it is not about a busy moment: open diagnostics, '
                  'save the report and send it. The selected integrations have not been changed.')
    return what, remedy


def copy_application(bundle, app):
    """The application files a release carries: Setup's pmsetup package and APPLICATION_FILES.

    Install / update copies them into each release; the frozen self-test (6.6.7, F48) copies
    them the same way and checks that the private Python can load them."""
    app.mkdir()
    shutil.copytree(bundle / "pmsetup", app / "pmsetup", ignore=shutil.ignore_patterns("__pycache__"))
    for name in APPLICATION_FILES:
        (app/name).parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(bundle / name, app / name)


def recheck_message(count):
    """6.6.5 Windows build 2: shown while core_acceptance re-runs first-pass failures alone."""
    if count == 1:
        return "One test didn't pass the first time. Checking it again on its own"
    return f"{count} tests didn't pass the first time. Checking them again on their own"


CHECK_LIMIT_SECONDS = 1830     # core_acceptance stops itself at 1800 s; this is Setup's own outer limit
FULL_CHECK_PREFIX = 'full-check-'
# What the quick install check covers, in the words shown while it runs: the areas of core_acceptance.QUICK_CHECKS
# (core_acceptance.QUICK_AREAS; a test keeps the two the same, so the line never names what is not checked).
QUICK_CHECK_AREAS = ('storage', 'folder permissions', 'two programs using the memory at once', 'hooks',
                     'starting its own programs', 'local search')


def run_check(loc, package, evidence, *, quick, total, emit, cancel, stage='tests', popen=None):
    """Run the installed release's core_acceptance.py in Setup's private Python, the quick check or the full one,
    with its progress as `stage` events. Returns (report, exit code). Cancelling asks every group to stop after the
    test in hand. Shared by the install check (quick) and Diagnostics' Run the full check."""
    env = dict(os.environ, MEMORY_DIRECT_IO="1", PYTHONDONTWRITEBYTECODE="1")
    # pip splits environment-option values on whitespace. A file URI keeps
    # Application Support, Project Memory and spaced Windows usernames intact.
    env.update(PIP_NO_INDEX="1", PIP_FIND_LINKS=(loc.release / "python/wheels").as_uri())
    evidence.mkdir(parents=True,exist_ok=True)
    cancel_file=evidence/'cancel-requested'
    args=[str(loc.interpreter),str(loc.release/'app/core_acceptance.py'),'--candidate',str(package),
          '--evidence',str(evidence),'--cancel-file',str(cancel_file)]+(['--quick'] if quick else [])
    with (evidence/'runner.log').open('w',encoding='utf-8') as log:
        process=(popen or subprocess.Popen)(args,stdout=log,stderr=subprocess.STDOUT,env=env,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0) if os.name=='nt' else 0)
        started=time.monotonic();last=-1
        while process.poll() is None:
            if cancel.is_set():cancel_file.touch(exist_ok=True)
            try:
                progress=read_json(evidence/'progress.json');done=progress.get('completed',0);count=progress.get('total',total) or total
                recheck=progress.get('recheck')
                if recheck and last!=('recheck',recheck):
                    emit(stage,recheck_message(recheck),int(100*done/count));last=('recheck',recheck)
                elif not recheck and done!=last:
                    emit(stage,f'Completed {done} of {count} engine tests',int(100*done/count));last=done
            except (SetupError,OSError,TypeError,ValueError,ZeroDivisionError):pass
            if time.monotonic()-started>CHECK_LIMIT_SECONDS:
                process.terminate();process.wait(timeout=30)
                raise SetupError('TEST_TIMEOUT','The required tests exceeded their time limit.','Keep the test report and run diagnostics before retrying.')
            time.sleep(.3)
    if cancel.is_set():raise Cancelled()
    return read_json(evidence / "RESULT.json"), process.returncode


def failed_test_names(report, folder=None):
    """The tests that did not pass, from a check's report: its own list, else (a report from before the list was
    kept) what its re-run and first pass recorded, else each group's own result file in `folder`."""
    report = report if isinstance(report, dict) else {}
    names = report.get('failed_test_ids')
    if not isinstance(names, list):
        recheck = report.get('recheck') if isinstance(report.get('recheck'), dict) else {}
        first = report.get('first_pass') if isinstance(report.get('first_pass'), dict) else {}
        names = recheck.get('test_ids') if recheck and recheck.get('successful') is not True else first.get('failed_test_ids')
    if not isinstance(names, list):
        names = []
        try:
            groups = sorted(Path(folder).glob('group-*/RESULT.json')) if folder is not None else []
        except OSError:
            groups = []
        for path in groups[:8]:
            try:
                found = read_json(path).get('failed_test_ids')
            except (SetupError, OSError, AttributeError):
                continue
            names += found if isinstance(found, list) else []
    return sorted({name[:300] for name in names if isinstance(name, str)})[:50]


def full_check_summary(report, returncode, path, total, *, stopped=False):
    """What Diagnostics shows after Run the full check: one plain line, the numbers and the names of the tests that
    did not pass (failed_tests: the saved report carries them). `stopped`: the person stopped this check, which is
    said as that, never as a check that needs attention."""
    report = report if isinstance(report, dict) else {}
    methods = report.get('methods') if type(report.get('methods')) is int else 0
    passed = (returncode == 0 and report.get('successful') is True and methods == total and not report.get('skipped')
              and report.get('mode') is None)
    elapsed = report.get('elapsed_seconds') if type(report.get('elapsed_seconds')) in (int, float) else None
    took = (f' (it took {int(elapsed // 60)} min {int(round(elapsed % 60))} s)' if elapsed and elapsed >= 60 else
            f' (it took {int(round(elapsed))} s)' if elapsed else '')
    failed = sum(x for x in (report.get('failure_reports'), report.get('error_reports')) if type(x) is int)
    names = [] if passed else failed_test_names(report, Path(str(path)).parent if path else None)
    if passed:
        rechecked = len((report.get('recheck') or {}).get('test_ids') or [])
        line = f'Full check passed: {total} of {total} engine tests' + took + (
            f'; {rechecked} passed on a quieter second try' if rechecked else '') + '.'
    elif stopped:
        line = f'You stopped the full check after {methods} of {total} engine tests' + took + '. ' + (
            f'{failed} of those did not pass: Save report… names them.' if failed else
            'The ones that ran passed.' if methods else 'Nothing was changed.')
    else:
        line = (f'Full check: {failed} of {total} engine tests did not pass' + took +
                '. Keep the report: Save report… names them.' if failed else
                f'Full check did not finish: {methods} of {total} engine tests ran' + took +
                '. Keep the report: Save report… includes it.')
    return {'status': 'passed' if passed else 'stopped' if stopped else 'needs_attention', 'line': line,
            'methods': methods, 'expected': total, 'failed': failed, 'failed_tests': names,
            'elapsed_seconds': elapsed, 'report': str(path)}


def last_full_check(data, total=None):
    """The newest Run the full check result in Setup's diagnostics folder, or None (read only)."""
    folder = Path(data) / 'diagnostics'
    try:
        runs = sorted((p for p in folder.iterdir() if p.name.startswith(FULL_CHECK_PREFIX) and p.is_dir()
                       and not p.is_symlink()), key=lambda p: p.name, reverse=True)
    except OSError:
        return None
    for run_folder in runs:
        path = run_folder / 'RESULT.json'
        try:
            report = read_json(path) if path.is_file() else None
        except SetupError:
            report = None
        if isinstance(report, dict):
            expected = total or report.get('expected_methods') or 166
            # The stop file is in the check's own folder when the person stopped it (run_check puts it there).
            summary = full_check_summary(report, 0 if report.get('successful') else 1, path, expected,
                                         stopped=(run_folder / 'cancel-requested').is_file())
            summary['at'] = run_folder.name[len(FULL_CHECK_PREFIX):len(FULL_CHECK_PREFIX) + 15]
            return summary
    return None


class Engine:
    def __init__(self, loc: Locations, emit=None, cancel=None):
        self.loc = loc
        self.emit = emit or (lambda stage, message, percent=None: None)
        self.cancel = cancel or threading.Event()
        self.reload_state()

    def reload_state(self):
        self.state = read_json(self.loc.state_file, {"format": 2, "product_version": VERSION, "integrations": {}, "files": {}, "hooks": {}})
        if self.state.get("format") is None and set(self.state) <= {"search_model"}:
            # W30 (6.7.1): only the search model chosen by a 6.6.7-6.7.0 Setup on a first
            # install, before anything was installed: Setup's own file, not another format.
            self.state = {"format": 2, "product_version": VERSION, "integrations": {}, "files": {}, "hooks": {},
                          **self.state}
        if self.state.get("format") not in (1,2):
            raise SetupError("STATE_VERSION", "This setup state was created by a different installer format.",
                             f"Setup has not changed it. Send the diagnostics report; the file is {self.loc.state_file}.")
        check_installer_version(self.state,VERSION)
        # Format 2 prevents a pre-guard 6.3.0 installer from mutating newer state.
        self.state['format']=2

    def check_cancel(self):
        if self.cancel.is_set():
            raise Cancelled()

    def save(self):
        write_json(self.loc.state_file, self.state)

    def manifest(self):
        manifest = read_json(self.loc.bundle / "release.json")
        if manifest.get("product_version") != VERSION or manifest.get("engine_version") != ENGINE_VERSION:
            raise SetupError("PACKAGE_VERSION", "The installer resources do not match this application.")
        return manifest

    def preflight(self, selected, *, semantic=True):
        if not selected or any(host not in HOST_NAMES for host in selected):
            raise SetupError("SELECT_HOST", "Select at least one supported tool.")
        if self.loc.system == "Windows":
            # 6.6.5 Windows build 2: stores keep safe-save files deeper than Windows' default 260-character
            # path limit. Stop before any change and offer the consented switch instead.
            long_paths.require()
        self.check_existing_integrations(selected)
        plain(self.loc.data)
        self.loc.data.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.loc.data):
            pass
        free = shutil.disk_usage(self.loc.data).free
        # Windows and Linux: Setup's own Ollama download is large (Linux: about 1.5 GB, unpacked several times that).
        required_gb = (8 if self.loc.system in ('Windows', 'Linux') else 3) if semantic else 1
        if free < required_gb * 1024**3:
            raise SetupError("DISK_SPACE", f"At least {required_gb} GB of free space is required for this setup.", "Free some disk space, then check again. You can defer semantic search if necessary.")
        if self.loc.system == "Darwin" and platform.system() == "Darwin":
            major = int(platform.mac_ver()[0].split(".")[0])
            if major < 14:
                raise SetupError("OS_VERSION", "The bundled local search runtime requires macOS 14 or newer.")
        self.emit("checks", "Computer and installation folder checked", 100)

    def check_existing_integrations(self, selected):
        from .legacy import inspect_legacy
        self.state['legacy_integrations']=inspect_legacy(self.loc,selected)
        for item in self.state['legacy_integrations']:
            if item['enabled']:
                self.emit('checks',f"Keeping {item['plugin']} available to existing projects. Activation will switch only your selected project.",None)
        return self.state['legacy_integrations']

    def prepare_release(self):
        manifest = self.manifest()
        item = manifest["payloads"][self.loc.platform_key]
        archive = self.loc.bundle / "payloads" / item["file"]
        self.emit("package", "Verifying the complete Project Memory package", None)
        if not archive.is_file() or digest(archive) != item["sha256"]:
            raise SetupError("PACKAGE_INTEGRITY", "The Project Memory archive failed verification.", "Download a fresh installer from the project publisher.")
        runtime = self.loc.bundle / "runtime/python"
        if not runtime.is_dir():
            # Development runs explicitly use a prepared standalone runtime too;
            # do not silently depend on a user's globally installed Python.
            runtime = self.loc.bundle / ".runtime/python"
        interpreter = runtime / ("python.exe" if self.loc.system == "Windows" else "bin/python3")
        if not interpreter.is_file():
            raise SetupError("RUNTIME_MISSING", "The private Python runtime is missing from this installer.", "Use the complete platform package, or rebuild the development bundle.")
        marker = self.loc.release / "installed-bundle.json"
        if self.loc.release.exists():
            from .adapter_inventory import release_marker
            try:current = release_marker(marker)
            except (OSError,ValueError) as error:
                raise SetupError('RELEASE_CONFLICT','The installed release marker is missing or invalid.',
                                 'Preserve the release and review its installation evidence.') from error
            if current.get("archive_sha256") != item["sha256"]:
                # 6.6.6 (W16): say it plainly when an earlier build of this same version is
                # installed (testers moving between builds); a new version never gets here.
                # 6.6.8 (F52): also name this copy and the one that installed the release.
                from .setup_copy import describe, installed_text, this_copy
                raise SetupError("RELEASE_CONFLICT",
                                 f"An earlier build of Project Memory {VERSION} is already installed, with different files.",
                                 "Your memories are safe. To install this build: uninstall the earlier one with its own Setup "
                                 "(Remove integrations), quit Codex and Claude (also from the menu bar or system tray), then move "
                                 f"the folder {self.loc.release} out of the way and run this Setup again. "
                                 f"This copy: {describe(this_copy(self.loc))}. On this computer: {installed_text(self.loc, self.state)}.")
            expected={p.relative_to(self.loc.bundle).as_posix():digest(p) for p in (self.loc.bundle/'pmsetup').glob('*.py')}
            expected.update({name:digest(self.loc.bundle/name) for name in APPLICATION_FILES})
            from .adapter_inventory import verify_application,InstalledCodeChanged,DifferentSetupCopy
            try:verify_application(self.loc,expected)
            except InstalledCodeChanged as error:
                raise SetupError('RELEASE_CHANGED','Installed setup code has changed.',
                                 'Review the changed installation before replacing it.') from error
            except DifferentSetupCopy as error:
                # 6.6.8 (F52): another copy of this version (often an older download) was opened.
                from .setup_copy import different_copy
                message, remedy = different_copy(self.loc, self.state)
                raise SetupError('OTHER_SETUP_COPY', message, remedy) from error
            except (OSError,ValueError) as error:
                raise SetupError('RELEASE_CONFLICT','The installed setup source does not match its release and recorded adapter repair.',
                                 'Keep its memory data and retained releases. Review or resume the original repair operation.') from error
            package=self.loc.release / "package" / item["root"]
            checked=run([self.loc.interpreter,package/'VERIFY-PACKAGE.py'],timeout=60)
            if checked.returncode:raise SetupError('ENGINE_PACKAGE_CHECK','The installed engine package changed or failed verification.')
            recorded=self.state.get("release_staging")
            if recorded and not Path(recorded).exists():
                self.state.pop("release_staging",None);self.save()
            return package
        stage = self.resumable_stage(item)
        if stage is not None:
            self.emit("runtime", "Continuing with the files prepared by the last attempt", None)
        else:
            stage = self.loc.data / "staging" / str(uuid.uuid4())
            stage.mkdir(parents=True)
            self.state["release_staging"] = str(stage); self.save()
            extract_archive(archive, stage / "package")
            self.check_cancel()
            self.emit("runtime", "Installing the private runtime", None)
            shutil.copytree(runtime, stage / "python", symlinks=True)
            app = stage / "app"; copy_application(self.loc.bundle, app)
            # POSIX names on every system: APPLICATION_FILES and every verifier use them (6.6.5).
            files = {p.relative_to(app).as_posix(): digest(p) for p in app.rglob("*") if p.is_file()}
            write_json(stage / "installed-bundle.json", {"product_version": VERSION, "engine_version": ENGINE_VERSION,
                       "archive_sha256": item["sha256"], "application_files": files})
        py = stage / "python" / ("python.exe" if self.loc.system == "Windows" else "bin/python3")
        # 6.6.7 (F48): the private Python must load the activation helper and everything it
        # loads later, before the release is put in place and before any project is touched.
        probe = run([py, "-I", "-B", "-c", RUNTIME_PROBE, stage / "app"], timeout=120)
        if probe.returncode:
            raise SetupError("RUNTIME_CHECK", "Project Memory's private Python did not pass its checks, so nothing was installed.",
                             "Your projects and memories are unchanged. Get a fresh copy of Project Memory Setup and run it "
                             "again; if this comes back, choose Check setup again and send the Diagnostics report. "
                             "Details: " + probe.stderr[-600:])
        self.loc.release.parent.mkdir(parents=True, exist_ok=True)
        try:
            replace_with_retry(stage, self.loc.release, seconds=300, on_wait=lambda: self.emit(
                "runtime", "Waiting for Windows to finish checking the new files", None))
        except OSError as error:
            if getattr(error, "winerror", None) in BUSY_WINERRORS and not self.loc.release.exists():
                raise SetupError("FILES_BUSY", "Windows is still checking the new Project Memory files.",
                                 "Wait a minute, then choose Retry. Setup keeps the prepared files and continues from them.") from error
            raise
        self.state.pop("release_staging", None); self.save()
        package = self.loc.release / "package" / item["root"]
        checked = run([self.loc.interpreter, package / "VERIFY-PACKAGE.py"], timeout=60)
        if checked.returncode:
            raise SetupError("ENGINE_PACKAGE_CHECK", "The original engine's package verification failed.", checked.stderr[-1000:])
        self.emit("package", "Package and private runtime verified", 100)
        return package

    def resumable_stage(self, item):
        """The staged release a refused move left behind, when it is exactly this one (6.6.5 Windows build 2).

        Anything else that was recorded is this setup's own unfinished staging folder:
        it is removed so a retry does not leave a second copy beside it.
        """
        recorded = self.state.get("release_staging")
        if not recorded:
            return None
        stage = Path(recorded)
        if stage.parent != self.loc.data / "staging" or stage.is_symlink() or not stage.is_dir():
            self.state.pop("release_staging", None); self.save()
            return None
        try:
            marker = read_json(stage / "installed-bundle.json")
            app = stage / "app"
            staged = {p.relative_to(app).as_posix(): digest(p) for p in app.rglob("*") if p.is_file()}
            bundle = self.loc.bundle / "pmsetup"
            expected = {"pmsetup/" + p.relative_to(bundle).as_posix(): digest(p) for p in bundle.rglob("*")
                        if p.is_file() and "__pycache__" not in p.parts}
            expected.update({name: digest(self.loc.bundle / name) for name in APPLICATION_FILES})
            complete = (marker.get("product_version") == VERSION and marker.get("engine_version") == ENGINE_VERSION
                        and marker.get("archive_sha256") == item["sha256"]
                        and marker.get("application_files") == staged == expected
                        and (stage / "package" / item["root"] / "VERIFY-PACKAGE.py").is_file())
        except (OSError, ValueError):
            complete = False
        if complete:
            return stage
        shutil.rmtree(stage, ignore_errors=True)
        self.state.pop("release_staging", None); self.save()
        return None

    def acceptance(self, package):
        # 6.6.5 Windows build 3 (W9): fingerprinting the private runtime takes a while on
        # a slow computer; say so instead of leaving the last stage at 100%.
        self.emit("tests", "Getting the engine check ready", None)
        # 7.8.0: the install check is the quick check of what can differ from one computer to another
        # (QUICK_CHECK_AREAS); the full 166 run on the test machines for every release, and from Diagnostics (Run the
        # full check) for anyone who wants them here.
        identity=acceptance_identity(self.loc,self.manifest(),quick=True)
        if acceptance_reusable(self.loc,self.state.get('last_acceptance'),identity):
            self.state['last_acceptance']['reused']=True;self.save()
            self.emit('tests',f"Reusing {identity['expected_methods']} passed tests for the same verified engine and runtime",100)
            return
        # 6.6.7 (F37): the check is timing-sensitive on slow or busy computers; say so up front.
        self.emit("tests", "Checking how Project Memory works on this computer (" + ", ".join(QUICK_CHECK_AREAS[:-1]) +
                  " and " + QUICK_CHECK_AREAS[-1] + ") in disposable projects. Keep this computer free until it "
                  "finishes (in a virtual machine, keep its window in front)", None)
        evidence = self.loc.data / "diagnostics" / ("acceptance-" + uuid.uuid4().hex)
        report, returncode = run_check(self.loc, package, evidence, quick=True, total=identity['expected_methods'],
                                       emit=self.emit, cancel=self.cancel)
        self.state["last_acceptance"] = {k: report.get(k) for k in ("methods", "successful", "failure_reports", "error_reports", "skipped", "platform")}
        self.state["last_acceptance"]["mode"] = "quick"
        rechecked = len((report.get("recheck") or {}).get("test_ids") or [])
        if rechecked:
            self.state["last_acceptance"]["rechecked"] = {"tests": rechecked, "passed": (report.get("recheck") or {}).get("successful") is True}
        self.state["last_acceptance"]["report"] = str(evidence / "RESULT.json"); self.save()
        if returncode or not report.get("successful") or report.get("skipped"):
            message, remedy = acceptance_failure(report)
            raise SetupError("ACCEPTANCE_FAILED", message, remedy)
        if report.get('methods')!=identity['expected_methods'] or report.get('mode')!='quick':
            raise SetupError('ACCEPTANCE_INVENTORY','The required acceptance inventory did not match this release.')
        self.state['last_acceptance'].update(identity=identity,report_sha256=digest(evidence/'RESULT.json'),reused=False)
        self.save()
        self.emit("tests", f"{report['methods']} acceptance tests passed" +
                  (f" ({rechecked} after a re-check on {'their' if rechecked > 1 else 'its'} own)" if rechecked else ""), 100)

    def full_check(self, emit=None, cancel=None):
        """7.8.0, Diagnostics' Run the full check: all 166 retained tests of the installed release, as the test machines
        run them, in disposable projects. It never changes Setup's state file (the window may be saving it): the
        result stays in its own diagnostics folder, which Diagnostics reads (last_full_check)."""
        emit = emit or self.emit
        cancel = cancel or self.cancel
        manifest = self.manifest()
        item = manifest["payloads"][self.loc.platform_key]
        package = self.loc.release / "package" / item["root"]
        runner = self.loc.release / "app" / "core_acceptance.py"
        if not self.loc.interpreter.is_file() or not runner.is_file() or not package.is_dir():
            raise SetupError("NOT_INSTALLED", "Project Memory is not installed on this computer yet, so there is nothing to check.",
                             "Run Install / update first.")
        total = manifest.get("engine_acceptance_methods", 166)
        evidence = self.loc.data / "diagnostics" / ("full-check-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
        emit("full_check", f"Starting the full check: {total} engine tests in disposable projects", 0)
        report, returncode = run_check(self.loc, package, evidence, quick=False, total=total, emit=emit, cancel=cancel,
                                       stage="full_check")
        return full_check_summary(report, returncode, evidence / "RESULT.json", total)

    def chosen_model(self):
        """6.6.7: the search model chosen in Setup (the picker), else the default."""
        from .search_model import BY_ID
        chosen = (self.state.get('search_model') or {}).get('model')
        return chosen if chosen in BY_ID else MODEL

    def semantic_search(self):
        self.emit("search", "Checking local semantic search", None)
        try:
            ollama_request(ENDPOINT, "version")
            available = True
        except (OSError, ValueError):
            available = False
        if not available:
            executable = shutil.which("ollama")
            if not executable and self.loc.system == "Darwin":
                app_cli = Path("/Applications/Ollama.app/Contents/Resources/ollama")
                executable = str(app_cli) if app_cli.exists() else None
            if not executable:
                # 6.6.7 (W18): Windows on Arm gets Ollama's arm64 build (no x64 emulation).
                from .search_model import ollama_platform
                downloads = self.manifest()["ollama"]
                entry = downloads.get(ollama_platform(self.loc)) or downloads[self.loc.platform_key]
                archive = self.loc.data / "downloads" / entry["file"]
                download(entry["url"], archive, entry["sha256"], self.emit, self.cancel)
                target = self.loc.data / "ollama" / entry["version"]
                if not target.exists():
                    # W9: unpacking about 1.5 GB takes minutes on a slow computer.
                    self.emit("search", "Unpacking the local search service. This can take a few minutes", None)
                    extract_archive(archive, target)
                candidates = list(target.rglob("ollama.exe" if self.loc.system == "Windows" else "ollama"))
                executable = str(next((p for p in candidates if p.is_file()), ""))
                if not executable:
                    raise SetupError("OLLAMA_PACKAGE", "The Ollama executable was not found in the verified download.")
                self.state["ollama_managed_executable"] = executable
                self.state["ollama_executable_sha256"] = digest(Path(executable)); self.save()
            self.emit("search", "Starting the local search service", None)
            self.start_ollama(executable)
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                self.check_cancel()
                try:
                    ollama_request(ENDPOINT, "version", timeout=2); available = True; break
                except (OSError, ValueError):
                    time.sleep(.3)
            if not available:
                raise SetupError("OLLAMA_START", "Ollama did not become available.", "Open Ollama or check its runtime log, then choose Retry.")
        self.check_cancel()
        models = ollama_request(ENDPOINT, 'tags').get('models', [])
        model = self.chosen_model()
        if not any(item.get('name') == model or item.get('model') == model for item in models):
            pull_model(ENDPOINT, model, self.emit, self.cancel)
        else:
            self.emit('model', 'Using the search model already installed on this computer', 100)
        self.state["semantic_search"] = self.verify_local_search()
        from .startup import configure_startup
        self.state['search_startup'] = configure_startup(self.loc,self.state); self.save()
        self.emit("search", "Local semantic search verified", 100)

    def verify_local_search(self):
        python = self.loc.interpreter
        application = self.loc.release / 'app'
        if not python.is_file():
            runtime = self.loc.bundle / 'runtime/python'
            if not runtime.is_dir():
                runtime = self.loc.bundle / '.runtime/python'
            python = runtime / ('python.exe' if self.loc.system == 'Windows' else 'bin/python3')
            application = self.loc.bundle
        return verify_with_warmup(python, application, ENDPOINT, self.chosen_model(), self.emit, self.cancel)

    def start_ollama(self, executable, *, remember=True):
        log_dir = self.loc.data / "logs"; log_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, OLLAMA_HOST="127.0.0.1:11434")
        kwargs = {"env": env, "stdin": subprocess.DEVNULL}
        if self.loc.system == "Windows":
            # 6.6.5 Windows build 3 (W10): a hidden console, not none. A detached Ollama
            # has no console, so every helper it starts (device checks, the model runner)
            # opened its own visible window. Its children now share the hidden one.
            kwargs["creationflags"] = OLLAMA_CREATION_FLAGS
        else:
            kwargs["start_new_session"] = True
        with (log_dir / "ollama-runtime.log").open("ab") as output:
            self.started_ollama = subprocess.Popen([executable, "serve"], stdout=output, stderr=output, **kwargs)
        if remember:   # 6.7.1 (W29): Finish now never rewrites Setup's state (the window may be saving it)
            self.state["ollama_executable"] = executable; self.save()

    def start_search_service(self, *, wait_seconds=45):
        """6.7.1 (W29, Finish now): make sure the local search service answers, starting the copy
        this computer already has. Never downloads or installs anything (Install / update does)."""
        def answers(timeout=10):
            try:
                ollama_request(ENDPOINT, "version", timeout=timeout); return True
            except (OSError, ValueError):
                return False
        if answers():
            return 'running'
        executable = shutil.which("ollama")
        if not executable and self.loc.system == "Darwin":
            app_cli = Path("/Applications/Ollama.app/Contents/Resources/ollama")
            executable = str(app_cli) if app_cli.exists() else None
        if not executable:
            managed = self.state.get("ollama_managed_executable")
            recorded = self.state.get("ollama_executable_sha256")
            # Setup's own copy, only when it is still the exact file Setup verified and unpacked.
            if managed and Path(managed).is_file() and recorded and digest(Path(managed)) == recorded:
                executable = managed
        if not executable:
            raise SetupError("SEARCH_NOT_INSTALLED", "The local search service is not installed on this computer.",
                             "Run Install / update with Local semantic search ticked; the notes wait until then.")
        self.emit("vectors", "Starting the local search service", None)
        self.start_ollama(executable, remember=False)
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            self.check_cancel()
            if answers(timeout=2):
                return 'started'
            time.sleep(.3)
        raise SetupError("OLLAMA_START", "The local search service did not start.",
                         "Open Ollama, or run Install / update, then click Finish now again. What was done is kept.")

    def install(self, selected, *, semantic=True):
        with setup_lock(self.loc.data / 'batch'), setup_lock(self.loc.data):
            # A setup window may have been open while another version completed.
            # Recheck the current state/version under the effect lock.
            self.reload_state()
            # An interrupted newer setup must not be resumed by an older app.
            # This is a state-format/version boundary, not an installed-status claim.
            self.state['product_version']=VERSION
            self.state["operation"] = {"mode": "install", "selected": selected, "state": "running", "started": time.time()}
            self.save()
            try:
                self.preflight(selected, semantic=semantic)
                package = self.prepare_release()
                # 6.6.8 (F52): which copy installed this release, named if another copy runs later.
                from .setup_copy import record_installer
                record_installer(self.loc, self.state); self.save()
                self.acceptance(package)
                self.check_cancel()
                if semantic:
                    self.semantic_search()
                else:
                    self.state.setdefault("semantic_search", {"status": "pending", "reason": "User deferred the download."})
                owner = Ownership(self.loc.data, self.state)
                self.state['changes_summary']={'integrations_reused':[],'integrations_updated':[]}
                for host in selected:
                    self.check_cancel()
                    if integration_current(self.loc,host,self.state):
                        self.emit('integrations',f'{HOST_NAMES[host]} is already current; keeping its existing setup',100)
                        self.state['integrations'][host]=install_integration(self.loc,host,owner)
                        self.state['changes_summary']['integrations_reused'].append(host)
                        self.save();continue
                    self.emit("integrations", f"Setting up {HOST_NAMES[host]}", None)
                    self.state['integrations'][host]={'status':'installing','hooks':'unverified',
                        'next':'Finish setup, or remove this partial integration from the Uninstall screen.'}
                    self.save()
                    self.state["integrations"][host] = install_integration(self.loc, host, owner)
                    self.state['changes_summary']['integrations_updated'].append(host)
                    self.save()
                # 7.8.0: a Stop clicked while the last app was being set up takes effect here, as it does between
                # two apps: nothing after that app is changed.
                self.check_cancel()
                if 'codex' in selected:
                    # 7.7.1: Codex reads the whole of each project's AGENTS.md (32 KiB unless set); never fails the run.
                    from . import codex_doc_limit
                    codex_doc_limit.ensure(self.loc, self.state)
                    self.save()
                if 'openclaw' not in selected:
                    # 7.7.0: OpenClaw set up before keeps working: its plugin's launcher names this release now.
                    from . import openclaw_setup
                    openclaw_setup.refresh(self.loc, self.state)
                # 7.6.0: the background watcher, started at login and now (never fails the run).
                from . import background_watch
                self.state['watch_service'] = background_watch.install(self.loc, self.state)
                # The Control panel icon, when the person has one on the desktop, now starts this release.
                from . import desktop_icon
                desktop_icon.refresh(self.loc, self.state)
                self.state["operation"]["state"] = "ready_for_host_activation"
                self.state["product_version"] = VERSION
                self.state.pop('last_error', None)
                self.save()
                self.emit("complete", "Installation complete. Activate your selected tools below.", 100)
                return self.state
            except Exception as error:
                self.state["operation"]["state"] = "paused" if isinstance(error, Cancelled) else "needs_attention"
                self.state["last_error"] = {"code": getattr(error, "code", "SETUP_FAILED"), "message": str(error), "remedy": getattr(error, "remedy", "Run diagnostics before retrying.")}
                self.save()
                raise

    def uninstall(self, selected):
        with setup_lock(self.loc.data / 'batch'), setup_lock(self.loc.data):
            self.reload_state()
            self.state['product_version']=VERSION
            self.state['operation']={'mode':'uninstall','state':'running','selected':selected};self.save()
            try:
                owner = Ownership(self.loc.data, self.state)
                from .project_links import remove_project_links
                listed = set(self.state.get('projects') or {})
                kept = remove_project_links(self.state,selected)
                # 7.8.0: a project removed from Setup's list takes its links made by hand with it
                from .families import drop_links
                drop_links(self.state, listed - set(self.state.get('projects') or {}))
                for host in selected:
                    self.emit("uninstall", f"Removing the {HOST_NAMES[host]} integration", None)
                    kept.extend(owner.remove(host))
                    if host == 'openclaw':
                        # 7.7.0: the plugin and the memory connection, only those Setup added (OpenClaw's command);
                        # removing OpenClaw ends its own grant too, as for Cowork and Claude Code (nothing saved goes)
                        from . import openclaw_setup
                        kept.extend(openclaw_setup.remove_locked(self.loc, self.state))
                        self.state.get('integrations', {}).pop('openclaw', None)
                        for entry in (self.state.get('projects') or {}).values():
                            if isinstance(entry, dict) and 'openclaw' not in (entry.get('hosts') or []):
                                entry.pop('openclaw_grant', None)
                if 'codex' in selected:
                    # 7.7.1: Codex's own setting for how much of AGENTS.md it reads, put back when Setup set it.
                    from . import codex_doc_limit
                    line = codex_doc_limit.restore(self.loc, self.state)
                    if line:
                        kept.append(line)
                if "claude-code" in selected:
                    # 7.1.1: the chat-log period chosen in Setup stays (its owner is not the integration):
                    # removing Project Memory must never make Claude Code delete older chats. Said here.
                    from .claude_logs import uninstall_note
                    note = uninstall_note(self.loc, self.state)
                    if note:
                        kept.append(note)
                if not self.state.get('projects'):
                    # 7.2: no project left to search: the search connector leaves the other AI apps too.
                    from . import search_connector
                    if search_connector.has_record(self.state):
                        warnings = search_connector.remove_locked(self.loc, self.state)
                        kept.append(search_connector.uninstall_note(warnings) or
                                    'Removed Project Memory search from the other AI apps Setup had added it to.')
                    # 7.6.0: and the search service no longer starts at login (it was never removed before).
                    from .startup import remove_startup
                    line = remove_startup(self.loc, self.state)
                    if line:
                        kept.append(line)
                    from . import background_watch
                    line = background_watch.remove(self.loc, self.state)
                    if line:
                        kept.append(line)
                    # With no project left the control panel has nothing to show: its desktop icon goes too.
                    from . import desktop_icon
                    line = desktop_icon.remove(self.loc, self.state)
                    if line:
                        kept.append(line)
                self.state["operation"] = {"mode": "uninstall", "state": "complete", "selected": selected}
                self.state["uninstall_preserved"] = kept; self.state.pop('last_error',None);self.save()
                self.emit("complete", "Selected integrations removed. Project memory and shared search resources were kept.", 100)
                return self.state
            except Exception as error:
                self.state['operation']['state']='needs_attention'
                self.state['last_error']={'code':getattr(error,'code','UNINSTALL_FAILED'),'message':str(error),
                                          'remedy':getattr(error,'remedy','Keep your project memory and review diagnostics before retrying.')}
                self.save();raise

    def hook_check(self, host, entry, now=None):
        """6.6.8 (F57): the Diagnostics row of an app with hooks, with one plain line per project Setup set up.

        Each line comes from the dispatcher's outcome record (hook_outcomes.prompt_line). A release whose
        dispatcher is older left only its latest run in hook-observations; that is read when a project
        has no outcome record yet. "Observed" counts only hook calls that ended ok in the last day."""
        from .hook_outcomes import OBSERVED_WITHIN_S, ago, last_ok, project_key, prompt_line
        from .project_links import project_name
        now = time.time() if now is None else now
        rows, observed = [], False
        for key, value in sorted((self.state.get("projects") or {}).items()):
            if not isinstance(value, dict) or host not in (value.get("hosts") or []):
                continue
            ring = project_key(key)
            line = prompt_line(self.loc.data, host, ring, now=now, app=HOST_NAMES[host])
            seen = last_ok(self.loc.data, host, ring, now=now)
            if line is None:
                older = self.older_observation(host, ring)
                if older is not None and seen is None:
                    line = (f"Hooks last ran {ago(now - older['at'])}. The hook program that ran is older and does not "
                            "report whether messages were recorded.")
                    if older.get("outcome") == "ran" and older.get("exit_code") == 0 and now - older["at"] <= OBSERVED_WITHIN_S:
                        seen = older["at"]
                elif seen is not None:
                    line = f"No message seen yet; its hooks last ran {ago(now - seen)}."
                else:
                    line = "No hook run seen yet. Start a new chat in this project."
            observed = observed or seen is not None
            # 6.7.4: the project's name as the setup log gives it, not only its folder's name.
            rows.append({"project": project_name(self.state, key), "line": line})
        if observed:
            check = {"component": HOST_NAMES[host] + " hooks", "status": "observed",
                     "detail": "Hooks ran in the last day. The line for each project says whether its messages were "
                               "recorded; the full lifecycle remains unqualified."}
        else:
            check = {"component": HOST_NAMES[host] + " hooks", "status": entry.get("hooks", "unverified"),
                     "detail": self.hook_next(host, entry)}
        if rows:
            check["projects"] = rows
        return check

    def older_observation(self, host, ring):
        """The latest-run note an older dispatcher kept per project (hook-observations), or None."""
        path = self.loc.data / "hook-observations" / host / (ring + ".json")
        try:
            value = read_json(path) if path.is_file() and not path.is_symlink() else None
        except (OSError, SetupError):
            return None
        return value if isinstance(value, dict) and type(value.get("at")) in (int, float) else None

    def hook_next(self, host, entry):
        """What is left for this app's hooks, from the same records What's left uses (6.6.8)."""
        text = entry.get("next", "Run setup and verify this host's hooks.")
        if host == "codex" and (entry.get("hook_trust") or {}).get("status") == "trusted":
            # Saved by Allow Project Memory; the stored "next" still asks for that click.
            return ("Codex allows Project Memory’s hooks, and none has run in the last day. Start a new Codex chat "
                    "in a project Setup set up.")
        if host == "claude-code":
            from .finish_steps import statusline_review_pending
            from .integrations import STATUSLINE_PENDING
            text = text.replace(STATUSLINE_PENDING, "").rstrip()
            if statusline_review_pending(self.state):
                text += STATUSLINE_PENDING
        return text

    def diagnostics(self, *, test_search=True):
        checks = []
        self.reload_state()
        build = build_label(self.loc.system)
        # 6.6.8 (F52): the report names the copy that runs (several copies can share one name).
        from .setup_copy import running_copy
        checks.append({"component": "Setup application", "status": "running", "version": VERSION, "engine": ENGINE_VERSION,
                       "location": running_copy(self.loc), **({"detail": build, "build": build} if build else {})})
        if self.loc.system == "Windows":
            on = long_paths.enabled()
            checks.append({"component": "Windows long paths", "status": "on" if on else "needs_attention",
                           "detail": "Long file paths are allowed." if on else
                           "Windows refuses file paths longer than 260 characters. Run setup and choose Turn on long paths."})
        operation=self.state.get('operation',{})
        integrations=self.state.get('integrations',{})
        progress=operation.get('state', 'not_started' if not integrations else 'activation_checks_pending')
        checks.append({'component':'Installation','status':progress,
                       'detail':'No integrations installed by setup yet.' if not integrations else 'Selected integrations: '+', '.join(HOST_NAMES[k] for k in integrations)})
        checks.extend({"component": h.name, "status": "detected" if h.detected else "not_detected", "detail": h.detail, "version": h.version, "location":h.location}
                      for h in detect_hosts(self.loc))
        from .legacy import inspect_legacy
        for item in inspect_legacy(self.loc,['codex','claude-code']):
            checks.append({'component':HOST_NAMES[item['host']]+' legacy plugin','status':'kept_for_existing_projects' if item['enabled'] else 'disabled',
                           'detail':item['plugin']+'. Project activation reviews the project override, backs up changes and preserves global settings.'})
        for host, entry in self.state.get("integrations", {}).items():
            if host == "cowork":
                # 6.6.8: Cowork has no hooks; say what What's left says about its plugin (same record).
                from .finish_steps import plugin_status
                plugin = plugin_status(self.loc, self.state)
                checks.append({"component": "Claude Cowork plugin",
                               "status": {"done": "done", "todo": "to_do"}.get(plugin["state"], "needs_attention"),
                               "detail": plugin["title"] + ". " + plugin["detail"]})
                continue
            checks.append(self.hook_check(host, entry))
            deferred = []
            for path in (self.loc.data / "hook-deferrals" / host).glob("*.json"):
                try:
                    if path.stat().st_mtime > time.time() - 86400: deferred.append(read_json(path))
                except (OSError, ValueError, SetupError):
                    continue
            if deferred:
                reasons = sorted({d.get("reason") for d in deferred if isinstance(d.get("reason"), str)})
                checks.append({"component": HOST_NAMES[host] + " hooks", "status": "deferred_for_some_projects",
                               "detail": f"{len(deferred)} activated project(s) did not run these hooks in the last day ({', '.join(reasons)}). "
                                         "Use Check setup for those projects; the project's memory health shows the exact reason."})
        # 6.6.7: the search model chosen in Setup and how long it stays loaded on this computer.
        from .search_model import BY_ID, keep_alive_for, ollama_platform
        model = self.chosen_model()
        checks.append({"component": "Search model", "status": model,
                       "detail": f"{BY_ID[model]['name']}; stays loaded {keep_alive_for(model)} after the last search; "
                                 f"local search service build: {ollama_platform(self.loc)}."})
        if test_search:
            try:
                search = self.verify_local_search()
                checks.append({"component": "Local semantic search", **search})
            except Exception as error:
                checks.append({"component": "Local semantic search", "status": "needs_attention", "message": str(error), "next": "Run setup to install/start Ollama and download the search model."})
            # 7.8.0: where the search model runs (graphics card or processor) and, when an NVIDIA card is there
            # but unused, why and what to do. Read only: Ollama's list of loaded models and Windows' card list.
            try:
                from .search_model import placement_check
                checks.append(placement_check(ENDPOINT, model, system=self.loc.system))
            except Exception as error:  # noqa: BLE001 - one row never stops the report
                checks.append({"component": "Where the search model runs", "status": "unknown",
                               "detail": "It could not be read (" + type(error).__name__ + ")."})
        # 6.6.8: the same answer as What's left (projects Setup set up need no activation prompt).
        from .finish_steps import activation_status
        checks.append({"component": "Project activation", **activation_status(self.state)})
        # 7.8.0: the latest Run the full check, when there is one (read from its own diagnostics folder)
        full = last_full_check(self.loc.data)
        if full:
            # The names of the tests that did not pass go into the report itself: the line promises them.
            checks.append({"component": "Full engine check", "status": full["status"], "detail": full["line"],
                           "at": full.get("at"), "report": full["report"],
                           **({"failed_tests": full["failed_tests"]} if full.get("failed_tests") else {})})
        report = {"format": 1, "product_version": VERSION, "engine_version": ENGINE_VERSION,
                  **({"build": build} if build else {}),
                  "platform": platform.platform(), "at": time.time(), "checks": checks,
                  "acceptance": self.state.get("last_acceptance"), "last_error": self.state.get("last_error"),
                  "qualification": {"full_native_lifecycle": False, "handoff_enabled": False},
                  "privacy": "No project memory content, model vectors, credentials or transcripts included."}
        if (report.get('last_error') or {}).get('code')=='EXISTING_PLUGIN':
            report['last_error']={**report['last_error'],
                'message':'An earlier setup stopped at a legacy plugin check.',
                'remedy':'This version supports migration during project activation. Review Install / update and retry; keep the global legacy plugin enabled for other projects.'}
        acceptance=self.state.get('last_acceptance') or {}
        if acceptance and not acceptance.get('successful'):
            report_path=Path(acceptance.get('report',''))
            if self.loc.data/'diagnostics' in report_path.parents:
                report['test_log_excerpts']=[]
                candidates=[report_path.parent/'runner.log',*sorted(report_path.parent.glob('group-*/tests.log'))]
                for candidate in candidates[:5]:
                    try:
                        text=plain(candidate).read_text(encoding='utf-8',errors='replace')
                        if candidate.name=='runner.log' or 'FAILED (' in text:
                            report['test_log_excerpts'].append({'file':candidate.name,'tail':text[-5000:]})
                    except (OSError,SetupError):pass
        if full and full.get('failed_tests'):
            # 7.8.0: and what those tests said, from the full check's own logs (disposable test projects only)
            folder=Path(full['report']).parent
            report['full_check_log_excerpts']=[]
            for candidate in [*sorted(folder.glob('group-*/tests.log')),folder/'recheck'/'tests.log'][:6]:
                try:
                    text=plain(candidate).read_text(encoding='utf-8',errors='replace')
                    if 'FAILED (' in text:
                        report['full_check_log_excerpts'].append({'file':candidate.parent.name+'/'+candidate.name,'tail':text[-5000:]})
                except (OSError,SetupError):pass
        return safe_report(report, self.loc.home)
