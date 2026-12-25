#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""
project-memory-bridge — a deliberately tiny MCP server that does exactly one thing:
turn text into embedding vectors using a local Ollama-compatible endpoint.

Why it exists
-------------
Some agents run their shell inside a sandboxed VM that cannot reach the host's
`localhost:11434`. Local MCP servers, by contrast, run ON the host. This bridge is
therefore the sanctioned way to restore tier-2 (vector) retrieval for Project Memory
inside such a sandbox: the agent calls `embed_texts` here, writes the result to
`project_memory/.embed_ferry.json` in its mounted folder, and hands it to
`memory_db.py store_vectors --from-json` (or `search --query-vector`).

Least privilege — on purpose
----------------------------
Two tools, no more. This server has NO filesystem access, NO database access, and
never opens the project folder. It cannot read your memory, only embed strings you
hand it. The only network traffic it makes is to the configured embedding endpoint,
which defaults to localhost.

Usage
-----
    uvx --from /path/to/mcp-bridge project-memory-bridge
    python3 project_memory_bridge.py [--endpoint URL] [--model NAME] [--timeout SECS]

Environment (flags win over env, env wins over defaults):
    MEMORY_EMBED_ENDPOINT   default http://localhost:11434
    MEMORY_EMBED_MODEL      default qwen3-embedding:0.6b

Everything is logged to stderr; stdout belongs to the MCP protocol.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

__version__ = '0.1.0'

DEFAULT_ENDPOINT = 'http://localhost:11434'
DEFAULT_MODEL = 'qwen3-embedding:0.6b'
DEFAULT_TIMEOUT = 30.0
PROBE_TIMEOUT = 3.0
# Project Memory 6.6.6: the same runner options and keep-alive as the engine
# (memory_db.EMBED_OPTIONS / EMBED_KEEP_ALIVE) and Setup's check. Ollama reloads a model
# whenever a request names different options.
EMBED_OPTIONS = {'num_ctx': 2048}
EMBED_KEEP_ALIVE = '30m'

# Guard rails: this bridge exists to ferry a project's memory rows, not to be a
# general-purpose inference endpoint.
MAX_TEXTS = 256
MAX_CHARS_PER_TEXT = 8000

CONFIG = {
    'endpoint': DEFAULT_ENDPOINT,
    'model': DEFAULT_MODEL,
    'timeout': DEFAULT_TIMEOUT,
}


def log(msg: str) -> None:
    print(f'[project-memory-bridge] {msg}', file=sys.stderr, flush=True)


# ── Ollama HTTP (stdlib only — no extra dependencies beyond the MCP SDK) ────

def _post_json(url: str, payload: dict, timeout: float) -> dict:
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        url, data=data, headers={'Content-Type': 'application/json'}, method='POST'
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def _get_json(url: str, timeout: float) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def embed(texts: list[str], endpoint: str, model: str, timeout: float) -> list[list[float]]:
    """POST /api/embed, falling back to the legacy /api/embeddings on 404.

    Raises RuntimeError with a message the agent can act on.
    """
    base = endpoint.rstrip('/')
    try:
        out = _post_json(f'{base}/api/embed', {'model': model, 'input': texts, 'options': dict(EMBED_OPTIONS),
                                               'keep_alive': EMBED_KEEP_ALIVE}, timeout)
        vecs = out.get('embeddings')
        if vecs and len(vecs) == len(texts):
            return [[float(x) for x in v] for v in vecs]
        if vecs is not None:
            raise RuntimeError(
                f'endpoint returned {len(vecs)} vectors for {len(texts)} inputs')
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise RuntimeError(
                f'{base}/api/embed returned HTTP {e.code}. Is "{model}" pulled? '
                f'Try: ollama pull {model}') from e
        log('/api/embed returned 404 — falling back to legacy /api/embeddings')
    except urllib.error.URLError as e:
        raise RuntimeError(
            f'cannot reach the embedding endpoint at {base} ({e.reason}). '
            f'Is Ollama running on the host? Try: curl {base}/api/tags') from e

    vecs = []
    for t in texts:
        try:
            out = _post_json(f'{base}/api/embeddings', {'model': model, 'prompt': t, 'options': dict(EMBED_OPTIONS),
                                                         'keep_alive': EMBED_KEEP_ALIVE}, timeout)
        except urllib.error.HTTPError as e:
            raise RuntimeError(
                f'{base}/api/embeddings returned HTTP {e.code}. Is "{model}" pulled?') from e
        except urllib.error.URLError as e:
            raise RuntimeError(
                f'cannot reach the embedding endpoint at {base} ({e.reason}).') from e
        v = out.get('embedding')
        if not v:
            raise RuntimeError('endpoint returned an empty embedding')
        vecs.append([float(x) for x in v])
    return vecs


def status(endpoint: str, model: str) -> dict:
    base = endpoint.rstrip('/')
    try:
        data = _get_json(f'{base}/api/tags', PROBE_TIMEOUT)
    except Exception as e:  # noqa: BLE001 — status must never raise
        return {'reachable': False, 'models': [], 'default_model': model,
                'endpoint': base, 'error': f'{type(e).__name__}: {e}'}
    names = [m.get('name', '') for m in (data.get('models') or [])]
    base_name = model.split(':')[0]
    return {
        'reachable': True,
        'models': names,
        'default_model': model,
        'endpoint': base,
        'default_model_present': any(
            n == model or n.split(':')[0] == base_name for n in names),
    }


# ── Tool implementations (transport-independent, so they are unit-testable) ─

def tool_embed_texts(texts: list[str], model: str | None = None) -> dict:
    if not isinstance(texts, list) or not texts:
        raise ValueError('texts must be a non-empty list of strings')
    if len(texts) > MAX_TEXTS:
        raise ValueError(f'too many texts: {len(texts)} (max {MAX_TEXTS} per call — '
                         f'ferry in batches)')
    clean = []
    for i, t in enumerate(texts):
        if not isinstance(t, str):
            raise ValueError(f'texts[{i}] is {type(t).__name__}, expected str')
        clean.append(t[:MAX_CHARS_PER_TEXT])

    use_model = (model or CONFIG['model']).strip()
    vectors = embed(clean, CONFIG['endpoint'], use_model, CONFIG['timeout'])
    dims = {len(v) for v in vectors}
    if len(dims) != 1:
        raise RuntimeError(f'endpoint returned mixed vector dimensions: {sorted(dims)}')
    return {'model': use_model, 'dim': dims.pop(), 'vectors': vectors}


def tool_embed_status() -> dict:
    return status(CONFIG['endpoint'], CONFIG['model'])


# ── MCP server (works with the 1.x FastMCP API and the 2.x MCPServer API) ───

def build_server():
    try:                                        # mcp >= 2.0
        from mcp.server import MCPServer as ServerClass
        api = '2'
    except ImportError:                         # mcp 1.x
        from mcp.server.fastmcp import FastMCP as ServerClass  # type: ignore
        api = '1'

    kwargs = {'name': 'project-memory-bridge'}
    if api == '2':
        kwargs['version'] = __version__
        kwargs['instructions'] = (
            'Embedding bridge for Project Memory. Call embed_status first to check the '
            'local endpoint, then embed_texts to turn memory rows (or a search query) '
            'into vectors. Write the result to project_memory/.embed_ferry.json and hand '
            'it to memory_db.py store_vectors --from-json (or search --query-vector). '
            'This server has no file or database access.'
        )
    server = ServerClass(**kwargs)

    @server.tool(
        name='embed_texts',
        description=(
            'Embed one or more texts with the local embedding model and return the raw '
            'vectors. Use for Project Memory ferry batches (from `memory_db.py '
            'pending_vectors`) and for search queries. Returns {model, dim, vectors}.'
        ),
    )
    def embed_texts(texts: list[str], model: str | None = None) -> dict:
        return tool_embed_texts(texts, model)

    @server.tool(
        name='embed_status',
        description=(
            'Report whether the local embedding endpoint is reachable, which models it '
            'has, and which model this bridge uses by default. Never raises.'
        ),
    )
    def embed_status() -> dict:
        return tool_embed_status()

    log(f'using mcp SDK API v{api}.x')
    return server


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog='project-memory-bridge',
        description='Minimal MCP server exposing local text embedding to sandboxed agents.')
    p.add_argument('--endpoint', default=os.environ.get('MEMORY_EMBED_ENDPOINT',
                                                        DEFAULT_ENDPOINT),
                   help=f'Ollama-compatible endpoint (default {DEFAULT_ENDPOINT})')
    p.add_argument('--model', default=os.environ.get('MEMORY_EMBED_MODEL', DEFAULT_MODEL),
                   help=f'Default embedding model (default {DEFAULT_MODEL})')
    p.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT,
                   help=f'Embed request timeout in seconds (default {DEFAULT_TIMEOUT})')
    p.add_argument('--selftest', action='store_true',
                   help='Print endpoint status as JSON and exit (no MCP, no stdio)')
    p.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    a = p.parse_args(argv)

    CONFIG['endpoint'] = a.endpoint.rstrip('/')
    CONFIG['model'] = a.model
    CONFIG['timeout'] = a.timeout

    if a.selftest:
        print(json.dumps(tool_embed_status(), indent=2))
        return 0

    log(f'v{__version__} · endpoint {CONFIG["endpoint"]} · model {CONFIG["model"]}')
    build_server().run('stdio')
    return 0


if __name__ == '__main__':
    sys.exit(main())
