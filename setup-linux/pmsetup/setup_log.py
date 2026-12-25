# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2: the setup log: how long each step of a Setup run took, and the computer it ran on.

Someone testing or helping needs to see how long each step took and what computer it ran on, so
Diagnostics has a button for it. Each Install / update run keeps a
plain text log in Setup's data folder (the last ten); Diagnostics shows the newest with Copy and
Save, and the finish screen links to it. It names projects and apps, never memory content, paths
inside a project, passwords or account details, so it is safe to send to whoever helps.
"""
from __future__ import annotations
import os
import platform
import shutil
import subprocess
import time
from pathlib import Path

from . import VERSION, ENGINE_VERSION, build_label

KEEP = 10
FOLDER = 'setup-logs'
STEPS = {'access': 'Waiting for macOS to allow folder access', 'waiting': 'Waiting for your apps to close',
         'package': 'Prepare memory files', 'runtime': 'Prepare memory files', 'tests': 'Check the memory engine',
         'download': 'Set up local search', 'model': 'Set up local search', 'model_load': 'Set up local search',
         'search': 'Set up local search', 'integrations': 'Connect your apps',
         'projects': 'Back up and update the selected projects', 'vectors': 'Prepare notes for search by meaning'}
FIRST = 'Check the selected projects'


def duration(seconds):
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f'{seconds} s'
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f'{minutes} min {seconds} s'
    hours, minutes = divmod(minutes, 60)
    return f'{hours} h {minutes} min'


def _gb(value):
    return f'{round(value / 1024 ** 3)} GB' if value else 'unknown'


def _windows_processor():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'HARDWARE\DESCRIPTION\System\CentralProcessor\0') as key:
            return str(winreg.QueryValueEx(key, 'ProcessorNameString')[0]).strip()[:80]
    except (ImportError, OSError):
        return platform.processor()[:80] or None


def _windows_edition():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows NT\CurrentVersion') as key:
            name = str(winreg.QueryValueEx(key, 'ProductName')[0])
            build = int(platform.version().split('.')[-1]) if platform.version() else 0
            # Windows 11 still reports "Windows 10" in ProductName; the build number tells them apart.
            return name.replace('Windows 10', 'Windows 11') if build >= 22000 else name
    except (ImportError, OSError, ValueError):
        return None


def _linux_name(root='/'):
    """Linux: the system's own name for itself (PRETTY_NAME in os-release), or None."""
    for name in ('etc/os-release', 'usr/lib/os-release'):
        try:
            for line in Path(root, name).read_text(encoding='utf-8', errors='replace').splitlines():
                key, _, value = line.partition('=')
                if key == 'PRETTY_NAME' and value.strip():
                    return value.strip().strip('"').strip("'")[:80]
        except OSError:
            continue
    return None


def _linux_processor(root='/'):
    """Linux: the processor's model name from /proc/cpuinfo (Intel/AMD: model name; ARM boards: Model), or None."""
    try:
        text = Path(root, 'proc/cpuinfo').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    for key in ('model name', 'Model', 'Hardware', 'cpu model'):
        for line in text.splitlines():
            name, _, value = line.partition(':')
            if name.strip() == key and value.strip():
                return value.strip()[:80]
    return None


def computer(loc, hosts=(), *, runner=subprocess.run):
    """Plain facts about this computer, as lines of (label, value)."""
    from .search_model import apple_chip, total_memory_bytes, windows_native_machine
    lines = []
    if loc.system == 'Darwin':
        machine = platform.machine()
        lines.append(('System', f'macOS {platform.mac_ver()[0] or "unknown"} '
                                f'({"Apple silicon" if machine == "arm64" else "Intel"}, {machine})'))
        chip = apple_chip(runner) if machine == 'arm64' else None
        if chip is None:
            try:
                out = runner(['/usr/sbin/sysctl', '-n', 'machdep.cpu.brand_string'], capture_output=True, text=True, timeout=5)
                chip = (out.stdout or '').strip()[:80] or None
            except (OSError, subprocess.SubprocessError):
                chip = None
        lines.append(('Chip', f'{chip or "unknown"}, {os.cpu_count() or "?"} cores'))
    elif loc.system == 'Linux':
        lines.append(('System', f'{_linux_name() or "Linux"} (kernel {platform.release() or "unknown"}, '
                                f'{platform.machine() or "unknown"})'))
        lines.append(('Processor', f'{_linux_processor() or "unknown"}, {os.cpu_count() or "?"} logical processors'))
    else:
        native = windows_native_machine()
        lines.append(('System', f'{_windows_edition() or "Windows"} (version {platform.version() or "unknown"}, '
                                f'{native or platform.machine()})'))
        lines.append(('Processor', f'{_windows_processor() or "unknown"}, {os.cpu_count() or "?"} logical processors'))
    lines.append(('Memory', _gb(total_memory_bytes())))
    try:
        free = shutil.disk_usage(loc.data if loc.data.exists() else loc.home).free
    except OSError:
        free = None
    lines.append(('Free disk space', _gb(free)))
    label = build_label(loc.system)
    lines.append(('Project Memory Setup', VERSION + (f' ({label})' if label else '') + f', engine {ENGINE_VERSION}'))
    apps = [f'{h.name} {h.version}'.strip() for h in hosts if getattr(h, 'detected', False)]
    if apps:
        lines.append(('Apps found', ', '.join(apps)))
    return lines


WORST_FIRST = (('needs_attention', 'Needs attention'), ('paused', 'Paused'), ('pending', 'Not finished'))


def overall(outcome, projects):
    """7.6.0: a run is never reported better than its worst project ("Result: Completed" once sat beside a
    project that needed attention). Returns (outcome, detail or None)."""
    states = [p.get('state') for p in projects if isinstance(p, dict)]
    if outcome != 'Completed' or not states:
        return outcome, None
    for state, said in WORST_FIRST:
        # A state Setup does not know reads as needing attention, as on the results page.
        count = sum(1 for s in states if (s == state if state != 'needs_attention' else
                                          s not in ('installed', 'paused', 'pending')))
        if count:
            return said, f'{count} of {len(states)} project{"s" if len(states) != 1 else ""}'
    return outcome, None


class RunLog:
    """Times the steps of one Setup run from its progress messages."""

    def __init__(self, loc, mode='install', *, clock=time.monotonic, wall=time.time):
        self.loc, self.mode, self.clock, self.wall = loc, mode, clock, wall
        self.started_wall, self.started = wall(), clock()
        self.steps = []                       # [title, seconds]
        self.current = [FIRST, self.started]
        self.ended = None; self.outcome = None; self.detail = None; self.projects = []

    def progress(self, stage, message=None):
        title = STEPS.get(stage)
        if title is None or self.ended is not None or title == self.current[0]:
            return
        self._close()
        self.current = [title, self.clock()]

    def _close(self):
        if self.current is not None:
            title, began = self.current
            seconds = self.clock() - began
            same = next((step for step in self.steps if step[0] == title), None)
            if same is not None:
                same[1] += seconds            # a step that comes back (waiting twice) adds up
            else:
                self.steps.append([title, seconds])
            self.current = None

    def finish(self, outcome, detail=None, projects=()):
        if self.ended is not None:
            return
        self._close()
        projects = list(projects or ())
        if detail is None:
            outcome, detail = overall(outcome, projects)
        self.ended = self.clock(); self.outcome = outcome; self.detail = detail
        # 7.3: with how far checkpoint search reached (counts and codes only).
        from .checkpoint_search import log_text
        self.projects = [(str(p.get('name') or Path(str(p.get('project', ''))).name), p.get('state'), p.get('version'),
                          log_text(p.get('checkpoint_search')))
                         for p in projects if isinstance(p, dict)]

    def text(self, hosts=()):
        end = self.ended if self.ended is not None else self.clock()
        total = end - self.started
        stamp = time.strftime('%d %b %Y %H:%M:%S', time.localtime(self.started_wall))
        title = 'Project Memory Setup log'
        out = [title, '=' * len(title), '',
               f'Run: {"Install / update" if self.mode == "install" else self.mode.title()}, started {stamp}',
               f'Result: {self.outcome or "still running"}' + (f' ({self.detail})' if self.detail else ''),
               f'Total time: {duration(total)}', '', 'Steps']
        width = max([len(name) for name, _ in self.steps] + [10])
        for name, seconds in self.steps:
            out.append(f'  {name.ljust(width)}  {duration(seconds)}')
        if self.current is not None and self.ended is None:
            out.append(f'  {self.current[0].ljust(width)}  {duration(self.clock() - self.current[1])} so far')
        if self.projects:
            out += ['', 'Projects']
            for name, state, version, searched in self.projects:
                said = {'installed': 'done', 'needs_attention': 'needs attention', 'paused': 'paused',
                        'pending': 'not finished'}.get(state, state or 'unknown')
                out.append(f'  {name}: {said}' + (f' ({version})' if version else '') + (f'; {searched}' if searched else ''))
        out += ['', 'Computer']
        for name, value in computer(self.loc, hosts):
            out.append(f'  {name}: {value}')
        return '\n'.join(out) + '\n'

    def save(self, hosts=()):
        """Keep it in Setup's data folder (the newest ten). Never raises: a log is a convenience."""
        try:
            folder = self.loc.data / FOLDER
            folder.mkdir(parents=True, exist_ok=True)
            name = time.strftime('setup-%Y%m%d-%H%M%S', time.localtime(self.started_wall)) + '.txt'
            (folder / name).write_text(self.text(hosts), encoding='utf-8')
            for old in sorted(folder.glob('setup-*.txt'))[:-KEEP]:
                old.unlink()
            return folder / name
        except OSError:
            return None


def last_log(loc):
    """The newest saved setup log's text, or None."""
    try:
        logs = sorted((loc.data / FOLDER).glob('setup-*.txt'))
        return logs[-1].read_text(encoding='utf-8') if logs else None
    except OSError:
        return None


def suggested_name(loc):
    return time.strftime('Project Memory Setup log %d %b %Y %H-%M.txt')
