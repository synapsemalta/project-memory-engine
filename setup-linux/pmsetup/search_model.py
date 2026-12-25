# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The search model picker (6.6.7: F28 safe switch, F31, F34 keep-alive by memory, W18).

Setup offers the search models it knows, says what each costs on this computer (download,
memory while loaded, how long it stays loaded, measured speed) and what it gains (benchmark
retrieval scores), recommends one for this computer, and switches projects safely: vectors
for the new model are made first, and a project's settings name the new model only once its
saved notes are ready (search keeps working with the old model until then).

Counts, sizes, timings and model names only: no note text is read here. The project worker
(pmsetup/search_vectors.py) runs inside each project's own engine.
"""
from __future__ import annotations

import json
import os
import platform
import re
import statistics
import subprocess
import time

from .system import SetupError

DEFAULT_MODEL = 'qwen3-embedding:0.6b'
LIGHT_MODEL = 'embeddinggemma:300m-qat-q8_0'     # 8.3.0
# How much faster it is than 0.6B on a processor alone: 0.075 s a note against 0.160 on an M1 Pro, 0.217 against 1.04 on a
# Windows machine with two cores.
PROCESSOR_TIMES = 'two to five'
GB = 1024 ** 3
SETUP_MARK = '# set by Project Memory Setup'

# Download and memory figures: Ollama's library pages (exact tags pinned) and, for memory while
# loaded at a 4,096-token context (7.8.0 asks for 2,048, which holds less: the figures stay as an upper
# bound, matching the engine's keep-alive rule, until Measure gives this computer's own), measured on a
# 16 GB Apple Silicon Mac on 19 Oct 2026: 2.4 GB
# for 0.6B, 4.4 GB for 4B; 8B is an estimate (its download plus the ~1.8 GB both measured models
# add) until measured on this computer ("Measure" replaces any of them with this computer's figure).
# Scores: MTEB results repository (commit 3fa3484), recomputed one way on 19 Oct 2026: English
# retrieval (MTEB eng v2), multilingual retrieval (MMTEB) and Maltese (Belebele mlt), out of 100.
# real_project: the same Mac against a copy of a real project (1,356 notes, 104 questions whose
# right answers the project links): right notes in the top five of the whole search (keywords and
# meaning, with the question instruction), against the 0.6B model's.
# prepare_seconds: preparing 1,000 saved notes for search (6.6.8, F54), measured on that Mac (an M1
# Pro with 16 GB) with a copy of a real project, 19 Oct 2026: 1,356 notes took 0.6B 109 s (about 80 s
# per 1,000) and 4B 660 s (about 8 minutes per 1,000; Setup's own fill on 20 Oct: 668 s). 8B is an
# estimate (about twice 4B's work). The 6.6.7 picker timed one short sample note 16 times and said
# "about 1 minutes" for 4B; that short test is no guide to real notes, so it no longer gives this figure.
# 8.3.0: the light model. Its scores come from its maker's published tables (no Maltese score is known). Its memory was
# measured on that Mac at the context Setup asks for (0.4 GB on the graphics chip, 0.6 GB on the processor; 0.6B holds 1.0 GB
# there with Ollama 0.40 and up to 2.4 GB with the older one, so both cards name a range); the time to prepare notes is 0.6B's, halved, as both read the same
# 26,845 texts of four copied projects in 385 and 761 seconds. real_project: the same four projects, 177 questions asked in
# three wordings: the right text among the first five results.
MODELS = (
    {'id': 'embeddinggemma:300m-qat-q8_0', 'name': 'EmbeddingGemma 300M', 'tagline': 'Light: little memory, quick everywhere',
     'download_gb': 0.34, 'loaded_gb': 0.6, 'loaded_measured': True, 'loaded_text': '0.4 to 0.6 GB',
     'prepare_seconds': 40, 'prepare_measured': False,
     'scores': {'english': 55.7, 'multilingual': 62.5},
     'real_project': {'projects': 4, 'notes': 26845, 'top_five': 80, 'base_top_five': 71},
     'processor_times_faster': PROCESSOR_TIMES},
    {'id': 'qwen3-embedding:0.6b', 'name': 'Qwen3 Embedding 0.6B', 'tagline': 'The usual choice',
     'download_gb': 0.64, 'loaded_gb': 2.4, 'loaded_measured': True, 'loaded_text': '1.0 to 2.4 GB',
     'prepare_seconds': 80, 'prepare_measured': True,
     'scores': {'english': 61.8, 'multilingual': 64.6, 'maltese': 69.5}},
    {'id': 'qwen3-embedding:4b', 'name': 'Qwen3 Embedding 4B', 'tagline': 'Finds more, slower',
     'download_gb': 2.5, 'loaded_gb': 4.4, 'loaded_measured': True,
     'prepare_seconds': 487, 'prepare_measured': True,
     'scores': {'english': 68.5, 'multilingual': 69.6, 'maltese': 82.3},
     'real_project': {'notes': 1356, 'top_five': 66, 'base_top_five': 63}},
    {'id': 'qwen3-embedding:8b', 'name': 'Qwen3 Embedding 8B', 'tagline': 'Finds the most, heavy',
     'download_gb': 4.7, 'loaded_gb': 7.0, 'loaded_measured': False,
     'prepare_seconds': 970, 'prepare_measured': False,
     'scores': {'english': 69.4, 'multilingual': 70.9, 'maltese': 91.1}},
)
PREPARE_BASIS = 'measured on an M1 Pro Mac with 16 GB, Oct 2026'
BY_ID = {model['id']: model for model in MODELS}
SCORE_NAMES = (('english', 'English'), ('multilingual', 'many languages'), ('maltese', 'Maltese'))
SCORE_SOURCE = ('Benchmark retrieval scores out of 100 (MTEB English and multilingual retrieval; Belebele '
                'for Maltese). They compare the models; your own notes may differ.')
SAMPLE_QUERIES = ('when did we decide the rehearsal schedule',
                  'which files hold the invoice template',
                  'what is left to do before the launch',
                  'why was the old approach dropped',
                  'who approved the budget change')
SAMPLE_NOTE = ('Decided to move the weekly rehearsal to Thursday evenings so the brass section can attend. '
               'The venue confirmed the booking and the invoice template was updated with the new rate. '
               'Next: send the schedule to every player and update the shared calendar. ') * 4


def total_memory_bytes():
    """This computer's physical memory, or None (the engine's memory_db reads it the same way)."""
    try:
        if os.name == 'nt':
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong),
                            ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                            ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                            ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                            ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys) or None
            return None
        value = int(os.sysconf('SC_PHYS_PAGES')) * int(os.sysconf('SC_PAGE_SIZE'))
        return value if value > 0 else None
    except (AttributeError, OSError, ValueError, TypeError):
        return None


def keep_alive_for(model, memory=None):
    """How long a model stays loaded after its last use: the engine's rule (memory_db.keep_alive_for).
    Up to 15% of this computer's memory 30 minutes, up to 25% 15, more 5."""
    memory = total_memory_bytes() if memory is None else memory
    loaded = (BY_ID.get(model) or {}).get('loaded_gb')
    if not memory or not loaded:
        return '30m'
    share = loaded * GB / memory
    return '30m' if share <= 0.15 else '15m' if share <= 0.25 else '5m'


def windows_native_machine():
    """'arm64', 'x64' or None. Setup itself is an x64 program, so under Windows on Arm's
    emulation platform.machine() says AMD64; IsWow64Process2 names the real processor (W18)."""
    if os.name != 'nt':
        return None
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        check = getattr(kernel32, 'IsWow64Process2', None)
        if check is not None:
            check.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort)]
            check.restype = wintypes.BOOL
            process, native = ctypes.c_ushort(), ctypes.c_ushort()
            if check(kernel32.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native)):
                return {0xAA64: 'arm64', 0x8664: 'x64'}.get(native.value)
    except (AttributeError, OSError, ValueError):
        pass
    value = (os.environ.get('PROCESSOR_ARCHITEW6432') or os.environ.get('PROCESSOR_ARCHITECTURE') or '').upper()
    return 'arm64' if value == 'ARM64' else 'x64' if value in ('AMD64', 'X86_64') else None


def ollama_platform(loc, *, native=None):
    """The Ollama download for this computer: Windows on Arm gets Ollama's own arm64 build
    (no x64 emulation, a much smaller download); every other computer its platform's."""
    if loc.system == 'Windows' and (native if native is not None else windows_native_machine()) == 'arm64':
        return 'windows-arm64'
    if loc.system == 'Linux':
        # Linux: Ollama's own build for the chip (aarch64 on ARM computers such as a Raspberry Pi 5).
        machine = (native or platform.machine() or '').lower()
        return 'linux-arm64' if machine in ('aarch64', 'arm64') else 'linux-amd64'
    return loc.platform_key


def apple_chip(runner=subprocess.run):
    """'Apple M2 Pro' and the like on an Apple Silicon Mac, else None."""
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        return None
    try:
        out = runner(['/usr/sbin/sysctl', '-n', 'machdep.cpu.brand_string'], capture_output=True, text=True, timeout=5)
        name = (out.stdout or '').strip()
        return name[:80] if name.startswith('Apple') else 'Apple Silicon'
    except (OSError, subprocess.SubprocessError):
        return 'Apple Silicon'


def this_computer():
    memory = total_memory_bytes()
    chip, processor = apple_chip(), windows_native_machine()
    # 8.3.0: False only where it is certain without asking the system (an Intel Mac, Windows on Arm); True on Apple's chips;
    # None elsewhere: a PC's graphics card shows in Diagnostics, where the search model really runs.
    graphics = True if chip else False if platform.system() == 'Darwin' or processor == 'arm64' else None
    return {'system': platform.system(), 'memory_gb': round(memory / GB) if memory else None,
            'chip': chip, 'windows_processor': processor, 'graphics': graphics}


def recommendation(computer):
    """Which models this computer can run well, the one Setup suggests, and whether to tick it
    for a first installation. 0.6B suits every computer; 4B is suggested on Apple Pro, Max and
    Ultra chips with 32 GB or more and offered from 12 GB; 8B is offered on Apple Max and Ultra
    chips and from 48 GB, and never ticked for you. (Graphics cards are not measured: a PC
    with a large one can still choose 4B.) Existing projects keep their model until changed.
    8.3.0: the light model is suggested by itself under 8 GB of memory and on a computer known to have
    no graphics chip the search service can use ('graphics' is False); everybody else can choose it."""
    memory = computer.get('memory_gb') or 0
    chip = computer.get('chip') or ''
    big_apple = bool(re.search(r'\b(Pro|Max|Ultra)\b', chip)) and memory >= 32
    top_apple = bool(re.search(r'\b(Max|Ultra)\b', chip)) and memory >= 32
    offered = {LIGHT_MODEL: None, 'qwen3-embedding:0.6b': None,
               'qwen3-embedding:4b': None if memory >= 12 else 'needs at least 12 GB of memory',
               'qwen3-embedding:8b': None if top_apple or memory >= 48 else
               'needs an Apple Max or Ultra chip, or at least 48 GB of memory'}
    little, no_graphics = 0 < memory < 8, computer.get('graphics') is False
    suggested = LIGHT_MODEL if little or no_graphics else 'qwen3-embedding:4b' if big_apple else DEFAULT_MODEL
    reason = ('The light model leaves more of the memory for your other programs.' if little else
              'It has no graphics chip the search model can use, so the light model is much quicker here.' if no_graphics else
              'This Mac has a Pro, Max or Ultra chip and plenty of memory: the 4B model runs well here.' if big_apple else
              'The 0.6B model runs well on most computers; the light one is quicker and needs less memory.')
    return {'suggested': suggested, 'preselect': suggested != DEFAULT_MODEL,
            'unavailable': {k: v for k, v in offered.items() if v}, 'reason': reason}


def gains(model, base=DEFAULT_MODEL):
    """Benchmark points gained over `base`, per score."""
    have, ref = BY_ID[model]['scores'], BY_ID[base]['scores']
    return {key: round(have[key] - ref[key], 1) for key in have}


def describe(model, computer, measured=None, base=DEFAULT_MODEL):
    """Plain lines for the picker: what it gains, what it costs here."""
    info = BY_ID[model]
    memory = (computer.get('memory_gb') or 0) * GB or None
    keep = keep_alive_for(model, memory)
    lines = []
    if model == base:
        lines.append('Benchmark scores: ' + ', '.join(f'{label} {info["scores"][key]}' for key, label in SCORE_NAMES) + '.')
    else:
        plus = gains(model, base)
        points = ', '.join(f'{label} {plus[key]:+}' for key, label in SCORE_NAMES if key in plus) + ' points.'
        lines.append(('Finds the right note more often than 0.6B: ' if min(plus.values()) > 0 else
                      'On the public benchmarks it finds a little less than 0.6B: ') + points)
        real = info.get('real_project')
        if real:
            where = (f'On {real["projects"]} real projects ({real["notes"]:,} notes and checkpoint texts)' if real.get('projects') else
                     f'On a real project ({real["notes"]:,} notes)')
            lines.append(f'{where} it put {real["top_five"]}% of the right notes '
                         f'in the top five results, against {real["base_top_five"]}% with 0.6B.')
        faster = info.get('processor_times_faster')
        if faster:
            lines.append(f'On a computer without a graphics chip it is {faster} times faster than 0.6B.')
    loaded = (measured or {}).get('loaded_bytes')
    loaded_text = (f'{loaded / GB:.1f} GB (measured)' if loaded else
                   info.get('loaded_text') or f'about {info["loaded_gb"]} GB' + ('' if info['loaded_measured'] else ' (estimate)'))
    lines.append(f'Download {info["download_gb"]} GB. Uses {loaded_text} of memory while loaded; '
                 f'released {keep.replace("m", " minutes")} after the last search. '
                 f'Preparing notes takes {prepare_text(model)}.')
    if measured:
        # 6.6.8 (F54): searches only; the short note test said "1 minute" where real notes took 8.
        lines.append(f'On this computer: a search takes {measured["query_seconds"]:.2f} s, the first one after a pause '
                     f'{measured["cold_seconds"]:.1f} s.')
    return lines


def prepare_text(model):
    """'about 8 minutes per 1,000 notes (measured on ...)', 'about 80 seconds per 1,000 notes (...)'
    or '... (an estimate)' (6.6.8, F54)."""
    info = BY_ID.get(model) or {}
    seconds = info.get('prepare_seconds')
    if not seconds:
        return 'a while for every 1,000 notes'
    if seconds < 120:
        amount = f'about {max(10, int(round(seconds / 10.0)) * 10)} seconds'
    else:
        minutes = int(round(seconds / 60.0))
        amount = f'about {minutes} minute{"s" if minutes != 1 else ""}'
    return f'{amount} per 1,000 notes' + (f' ({PREPARE_BASIS})' if info.get('prepare_measured') else ' (an estimate)')


def ollama_json(endpoint, route, payload=None, timeout=10):
    from .downloads import ollama_request
    return ollama_request(endpoint, route, payload, timeout=timeout)


def installed_models(endpoint, timeout=3):
    """Exact model names Ollama has, or None when it does not answer."""
    try:
        data = ollama_json(endpoint, 'tags', timeout=timeout)
    except (OSError, ValueError):
        return None
    names = set()
    for item in data.get('models') or []:
        for key in ('name', 'model'):
            value = item.get(key)
            if isinstance(value, str):
                names.add(value[:-len(':latest')] if value.endswith(':latest') else value)
    return names


def measure(endpoint, model, *, emit=None, request=None, clock=time.monotonic, unload_after=False):
    """Time this model on this computer: the first search after it was unloaded (cold), a usual
    search (median of five), and preparing notes (seconds per note over 16 notes); plus the memory
    Ollama reports for it while loaded. The model must already be installed."""
    from .downloads import embed_body, unload_body
    call = request or ollama_json
    emit = emit or (lambda *args: None)
    emit('measure', f'Measuring {BY_ID.get(model, {}).get("name", model)}: unloading it first', None)
    call(endpoint, 'embed', unload_body(model), timeout=60)
    emit('measure', 'Measuring the first search after a pause', None)
    started = clock()
    first = call(endpoint, 'embed', embed_body(model, [SAMPLE_QUERIES[0]]), timeout=300)
    cold = clock() - started
    if not first.get('embeddings'):
        raise SetupError('MEASURE_FAILED', 'The model did not answer the measurement.', 'Check Ollama, then try again.')
    times = []
    for query in SAMPLE_QUERIES:
        started = clock()
        call(endpoint, 'embed', embed_body(model, [query]), timeout=120)
        times.append(clock() - started)
    emit('measure', 'Measuring how long notes take to prepare', None)
    started = clock()
    for _ in range(2):
        call(endpoint, 'embed', embed_body(model, [SAMPLE_NOTE] * 8), timeout=300)
    per_note = (clock() - started) / 16
    loaded = vram = None
    try:
        for item in call(endpoint, 'ps', None, timeout=5).get('models') or []:
            name = item.get('name') or item.get('model') or ''
            if name == model or name == model + ':latest':
                loaded, vram = item.get('size'), item.get('size_vram')
    except (OSError, ValueError):
        pass
    if unload_after:
        try:
            call(endpoint, 'embed', unload_body(model), timeout=60)
        except (OSError, ValueError):
            pass
    load = first.get('load_duration')
    return {'model': model, 'cold_seconds': round(cold, 3), 'load_seconds': round(load / 1e9, 3) if isinstance(load, (int, float)) else None,
            'query_seconds': round(statistics.median(times), 4), 'seconds_per_note': round(per_note, 4),
            'loaded_bytes': loaded if isinstance(loaded, int) else None, 'loaded_vram_bytes': vram if isinstance(vram, int) else None,
            'measured_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}


# 7.8.0: where the search model runs, for Diagnostics. Ollama's list of loaded models (/api/ps) gives each model's
# size in memory and the part of it on the graphics card (size_vram). Read only: never loads, pulls or unloads.
NVIDIA_DRIVER_MIN = 531          # the oldest NVIDIA driver the local search service's graphics card support needs
CREATE_NO_WINDOW = 0x08000000
# Windows' card list (Win32_VideoController.AdapterRAM) is a 32-bit number: a card with 4 GB or more is listed at
# about 4 GB (4,293,918,720 bytes is usual). From this size up, the card's real memory is not known.
ADAPTER_RAM_CAP = 4 * GB - 64 * 1024 ** 2


def model_placement(endpoint, model, *, request=None):
    """{'where': 'graphics_card' | 'processor' | 'split' | 'not_loaded' | 'unknown', 'size', 'size_vram'}."""
    call = request or ollama_json
    try:
        loaded = call(endpoint, 'ps', None, timeout=5).get('models') or []
    except (OSError, ValueError, AttributeError, TypeError):
        return {'where': 'unknown', 'size': None, 'size_vram': None}
    for item in loaded if isinstance(loaded, list) else []:
        name = (item.get('name') or item.get('model') or '') if isinstance(item, dict) else ''
        if name not in (model, model + ':latest'):
            continue
        size, vram = item.get('size'), item.get('size_vram')
        if type(size) is not int or type(vram) is not int or size <= 0 or vram < 0:
            return {'where': 'unknown', 'size': None, 'size_vram': None}
        where = 'graphics_card' if vram >= size else 'processor' if vram == 0 else 'split'
        return {'where': where, 'size': size, 'size_vram': vram}
    return {'where': 'not_loaded', 'size': None, 'size_vram': None}


def nvidia_driver(version):
    """NVIDIA's own driver number from the version Windows lists for the card: the last digit of its third part,
    then its fourth part as four digits (Windows drops leading zeros there). 31.0.15.3623 is 536.23, 32.0.15.6094
    is 560.94 and 32.0.16.120 is 601.20. None when it does not look like one."""
    parts = str(version or '').strip().split('.')
    if len(parts) != 4 or not all(part.isascii() and part.isdigit() for part in parts) or len(parts[3]) > 4:
        return None
    digits = parts[2][-1] + parts[3].zfill(4)
    return f'{int(digits[:3])}.{digits[3:]}'


_SESSION_CARDS = {}


def session_graphics_cards(*, system=None, runner=None):
    """The graphics cards, read once per Setup session and reused: Diagnostics asks every time it opens while the
    search model runs on the processor, and the card list does not change while Setup is open (starting PowerShell
    takes a second or two). A list that could not be read is kept too, so a slow answer is waited for once."""
    key = system or platform.system()
    if key not in _SESSION_CARDS:
        _SESSION_CARDS[key] = graphics_cards(system=key, runner=runner)
    return [dict(card) for card in _SESSION_CARDS[key]]


def graphics_cards(*, system=None, runner=None):
    """The graphics cards Windows lists: [{'name', 'maker', 'driver_version', 'nvidia_driver', 'memory_bytes'}].
    Read with PowerShell's Get-CimInstance Win32_VideoController, which every supported Windows has (no new
    dependency). [] on other systems or when it cannot be read. (Windows reports at most 4 GB of a card's memory.)"""
    if (system or platform.system()) != 'Windows':
        return []
    root = os.environ.get('SystemRoot') or r'C:\Windows'
    shell = os.path.join(root, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
    command = [shell if os.path.isfile(shell) else 'powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
               'Get-CimInstance -ClassName Win32_VideoController | Select-Object Name,AdapterCompatibility,'
               'DriverVersion,AdapterRAM | ConvertTo-Json -Compress']
    try:
        # No input: PowerShell must never wait on (or read) whatever Setup was started with.
        done = (runner or subprocess.run)(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
                      creationflags=CREATE_NO_WINDOW if os.name == 'nt' else 0)
        text = (done.stdout or '').lstrip('\ufeff').strip()      # some consoles put a byte-order mark first
        value = json.loads(text or 'null') if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    rows = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
    cards = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('Name'), str):
            continue
        maker = row.get('AdapterCompatibility') if isinstance(row.get('AdapterCompatibility'), str) else ''
        version = row.get('DriverVersion') if isinstance(row.get('DriverVersion'), str) else None
        memory = row.get('AdapterRAM')
        nvidia = 'nvidia' in (row['Name'] + ' ' + maker).lower()
        cards.append({'name': row['Name'][:120], 'maker': maker[:80], 'driver_version': version,
                      'nvidia_driver': nvidia_driver(version) if nvidia else None,
                      'memory_bytes': memory if type(memory) is int and memory > 0 else None, 'nvidia': nvidia})
    return cards


def placement_check(endpoint, model, *, system=None, request=None, cards=None):
    """Diagnostics' row: where the search model runs, in plain words, and when an NVIDIA graphics card is present
    but the model runs on the processor, why and what to do."""
    system = system or platform.system()
    placed = model_placement(endpoint, model, request=request)
    where = placed['where']
    on_mac = system == 'Darwin'
    card_words = "the Mac's graphics chip" if on_mac else 'the graphics card'
    row = {'component': 'Where the search model runs', 'size_bytes': placed['size'], 'size_vram_bytes': placed['size_vram']}
    if where == 'graphics_card':
        return dict(row, status='graphics_card', detail=f'The search model runs on {card_words}, so notes get ready quickly.')
    if where == 'split':
        share = round(100 * placed['size_vram'] / placed['size'])
        return dict(row, status='partly_on_the_graphics_card',
                    detail=f'About {share}% of the search model runs on {card_words} and the rest on the processor: '
                           'the graphics memory is nearly full. Notes get ready, only more slowly.')
    if where == 'not_loaded':
        return dict(row, status='not_loaded', detail='The search model is not loaded right now; run these checks again '
                                                     'after a search to see where it runs.')
    if where == 'unknown':
        return dict(row, status='unknown', detail='The local search service did not say where the search model runs.')
    detail = ('The search model runs on the processor. Notes still get ready, only more slowly (about a second each '
              'on a computer without a capable graphics card).')
    if model != LIGHT_MODEL:
        detail += (f' The light search model (Search model, Change) is {BY_ID[LIGHT_MODEL]["processor_times_faster"]} '
                   'times faster there.')
    nvidia = [card for card in (session_graphics_cards(system=system) if cards is None else cards) if card.get('nvidia')]
    if nvidia:
        # With several NVIDIA cards, the one with the most memory is the one the search service would use.
        card = max(nvidia, key=lambda item: item.get('memory_bytes') or 0)
        driver = card.get('nvidia_driver')
        number = float(driver) if driver else None
        size = placed['size']
        # At the cap the card has 4 GB or more (Windows does not say how much): never called too small.
        memory = card.get('memory_bytes') if (card.get('memory_bytes') or 0) < ADAPTER_RAM_CAP else None
        if number is not None and number < NVIDIA_DRIVER_MIN:
            detail += (f' This PC has an NVIDIA graphics card ({card["name"]}), but its driver ({driver}) is older than the '
                       f'local search service needs ({NVIDIA_DRIVER_MIN} or newer), so the card is not used. Update the '
                       'graphics driver (from NVIDIA or Windows Update), restart the computer, then run these checks again.')
        elif memory and size and memory < size:
            # The card is smaller than the model itself: nothing the person closes would make it fit.
            detail += (f' This PC has an NVIDIA graphics card ({card["name"]}, {card["memory_bytes"] / GB:.1f} GB), but '
                       f'the search model needs more graphics memory than the card has ({size / GB:.1f} GB while '
                       'loaded), so the processor does the work.')
        elif memory and size and memory < size + 512 * 1024 ** 2:
            detail += (f' This PC has an NVIDIA graphics card ({card["name"]}, {card["memory_bytes"] / GB:.1f} GB), but '
                       f'the search model ({size / GB:.1f} GB loaded) does not fit beside what Windows already keeps on '
                       'it, so the processor does the work. Closing apps that use the graphics card (games, video) '
                       'before Finish now can help.')
        else:
            detail += (f' This PC has an NVIDIA graphics card ({card["name"]}' + (f', driver {driver}' if driver else '') +
                       '), but the local search service is not using it. Updating the graphics driver often fixes this; '
                       "the service's own log (ollama-runtime.log in Setup's logs folder) says why.")
        row['graphics_cards'] = [{k: c.get(k) for k in ('name', 'driver_version', 'nvidia_driver', 'memory_bytes')}
                                 for c in nvidia]
    return dict(row, status='processor', detail=detail)


def compare(measured, model, base=DEFAULT_MODEL):
    """'about 3.1 times slower per search' and the like, from two measurements on this computer."""
    a, b = measured.get(base), measured.get(model)
    if not a or not b or model == base:
        return None
    def ratio(key):
        return b[key] / a[key] if a.get(key) and b.get(key) else None
    out = {key: round(value, 1) for key in ('query_seconds', 'cold_seconds', 'seconds_per_note')
           for value in [ratio(key)] if value}
    words = []
    if 'query_seconds' in out:
        times = f'{b["query_seconds"]:.2f} s instead of {a["query_seconds"]:.2f} s'
        words.append(f'each search about {out["query_seconds"]} times as long ({times})' if out['query_seconds'] > 1 else
                     f'each search {times}')
    if 'cold_seconds' in out:
        words.append(f'the first search after a pause {b["cold_seconds"]:.1f} s instead of {a["cold_seconds"]:.1f} s')
    out['line'] = ('On this computer: ' + '; '.join(words) + '.') if words else None
    return out


def project_model(project_memory):
    """The search model a project's settings name (the engine's default when none)."""
    try:
        text = (project_memory / 'config.yaml').read_text(encoding='utf-8')
    except OSError:
        return DEFAULT_MODEL
    block = re.search(r'^embeddings:\s*\n((?:[ \t]+.*\n?)*)', text, re.M)
    if block:
        found = re.search(r'^[ \t]+model:\s*["\']?([^"\'\n#]+?)["\']?\s*(?:#.*)?$', block.group(1), re.M)
        if found:
            return found.group(1).strip()
    return DEFAULT_MODEL


def set_project_model(project_memory, model, cutoff=None, *, backup_dir=None, stamp=None):
    """Name `model` (and its cut-off, when given) in the project's settings. Everything else in
    the file is kept byte for byte; the previous file is copied to `backup_dir` first."""
    path = project_memory / 'config.yaml'
    old = path.read_text(encoding='utf-8') if path.exists() else ''
    lines = old.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if re.match(r'^embeddings:\s*(#.*)?$', line.rstrip('\n'))), None)
    if start is None:
        if lines and not lines[-1].endswith('\n'):
            lines[-1] += '\n'
        lines += ['embeddings:\n', '  mode: auto\n']
        start = len(lines) - 2
    end = start + 1
    while end < len(lines) and (lines[end].startswith((' ', '\t')) or not lines[end].strip()):
        end += 1
    block = lines[start + 1:end]
    def put(key, value):
        rendered = f'  {key}: {value}\n'
        for i, line in enumerate(block):
            if re.match(rf'^[ \t]+{key}:', line):
                block[i] = rendered
                return
        insert = len(block)
        while insert and not block[insert - 1].strip():
            insert -= 1
        block.insert(insert, rendered)
    put('model', json.dumps(model))
    if cutoff is not None:
        put('vector_min_cos', f'{float(cutoff):.3f}  {SETUP_MARK} for {model}')
    new = ''.join(lines[:start + 1] + block + lines[end:])
    if new == old:
        return None
    saved = None
    if backup_dir is not None and old:
        backup_dir.mkdir(parents=True, exist_ok=True)
        saved = backup_dir / f'config-{stamp or time.strftime("%Y%m%d-%H%M%S")}.yaml'
        saved.write_text(old, encoding='utf-8')
    from .system import atomic_write
    atomic_write(path, new.encode('utf-8'))
    return {'backup': str(saved) if saved else None, 'model': model, 'cutoff': cutoff}


def project_cutoff(project_memory, *, owner=False):
    """The cut-off a project's settings name, or None; with owner=True also who set it:
    'setup' (Setup's own line, marked so) or 'person' (anything else is the person's)."""
    try:
        text = (project_memory / 'config.yaml').read_text(encoding='utf-8')
    except OSError:
        text = ''
    block = re.search(r'^embeddings:\s*\n((?:[ \t]+.*\n?)*)', text, re.M)
    found = block and re.search(r'^[ \t]+vector_min_cos:\s*([0-9.]+)(.*)$', block.group(1), re.M)
    try:
        value = float(found.group(1)) if found else None
    except ValueError:
        value = None
    if not owner:
        return value
    return value, (None if value is None else 'setup' if SETUP_MARK in found.group(2) else 'person')


def chosen(state):
    """The model chosen in Setup (state['search_model']), else None."""
    model = ((state or {}).get('search_model') or {}).get('model')
    return model if model in BY_ID else None


def remember_choice(loc, model, measurements=None):
    """Record the person's choice (and any measurements) in Setup's state, under its lock."""
    from .system import read_json, setup_lock, write_json
    if model not in BY_ID:
        raise SetupError('MODEL_UNKNOWN', 'Choose one of the search models Setup offers.')
    with setup_lock(loc.data):
        # W30 (6.7.1): on a computer Setup never installed on, start the file in Setup's own format.
        # 6.6.7-6.7.0 wrote {"search_model": ...} alone, and the install that followed refused its
        # own file as STATE_VERSION "created by a different installer format".
        from . import VERSION
        state = read_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'integrations': {},
                                           'files': {}, 'hooks': {}})
        entry = dict(state.get('search_model') or {})
        if entry.get('model') != model:
            entry['chosen_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        entry['model'] = model
        if measurements:
            entry['measurements'] = {**(entry.get('measurements') or {}), **measurements}
        state['search_model'] = entry
        write_json(loc.state_file, state)
    return entry
