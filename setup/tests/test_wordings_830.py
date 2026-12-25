# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: a question in up to three wordings, through the family search and through search for other apps.

The projects read may have an older engine: it refuses the field it does not know, and is asked again with the question
alone. Fake disposable projects only (the shared transport runs on a native Mac or Windows host).
"""
import asyncio
import json
import sys

import pytest

from pmsetup import families as fam
from pmsetup.system import read_json, write_json

from fixture_paths import APPLICATION_ROOT
for folder in (APPLICATION_ROOT / 'cowork-server', APPLICATION_ROOT / 'search-server'):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
import project_memory_family as family  # noqa: E402
import project_memory_search_server as server  # noqa: E402
import test_cowork_dispatch_650 as cowork_cases  # noqa: E402

native = __import__('test_search_server_720').native

ENGINE = '''import json, os
KNOWS = %r
def execute_v61(db, operation, request, **kwargs):
    root = os.path.dirname(os.path.dirname(db))
    if operation == "search_memory":
        with open(os.path.join(root, "project_memory", "ASKED"), "a") as out:
            out.write(json.dumps(request.get("also")) + "\\n")
        if "also" in request and not KNOWS:
            return {"ok": False, "request_id": request["request_id"], "data": {}, "error": {"code": "VALIDATION_ERROR",
                    "message": "Unknown API-2 request fields.", "details": {"fields": ["also"]}}}
    stores = {key: {"pm_project_id": "P-1", "pm_store_epoch": "E-1"} for key in ("durable", "continuity")}
    return {"ok": True, "request_id": request["request_id"], "data": {"stores": stores, "query": request.get("query"),
            "registered_worktrees": [{"worktree_id": "WT-main", "canonical_root": root, "observation_sha256": "a" * 64}]}}
'''


def project(loc, name, *, knows, host='codex'):
    root = cowork_cases.fake_project(loc, name, ENGINE % knows)
    state = read_json(loc.state_file)
    state['projects'][str(root)]['hosts'] = [host]
    state.setdefault('search_access', {}).setdefault('other', []).append(str(root))
    write_json(loc.state_file, state)
    return root


def asked(root):
    return [json.loads(line) for line in (root / 'project_memory' / 'ASKED').read_text().splitlines()]


def ask(loc, reader, operation, **extra):
    request = {'format': 1, 'reader': str(reader), 'operation': operation, 'chat': 'claude-code:chat-830', **extra}
    return asyncio.run(family.run(request, registry_file=loc.state_file))


@native
def test_the_family_gets_every_wording_and_an_older_engine_the_question_alone(loc):
    parent = project(loc, 'Codex', knows=False)
    child = project(loc, 'Codex/Projects', knows=True)
    out = ask(loc, child, 'family_search', query='which colour', also=['what paint', 'its hue'])
    assert out['ok'] and out['results'][0]['result']['ok'] is True, out
    assert asked(parent) == [['what paint', 'its hue'], None]           # refused once, asked again
    out = ask(loc, parent, 'family_search', query='which colour', also=['what paint', 'its hue', 'a third one'])
    assert out['ok'] and asked(child) == [['what paint', 'its hue']]
    ask(loc, parent, 'family_search', query='which colour')
    assert asked(child)[-1] is None


@native
def test_one_other_project_and_another_app_can_send_them_too(loc):
    reader = project(loc, 'Shop', knows=True)
    other = project(loc, 'Greenery', knows=True)
    state = read_json(loc.state_file); fam.allow(state, reader, other, 'always'); write_json(loc.state_file, state)
    assert ask(loc, reader, 'project_search', project='Greenery', query='invoices', also=['bills'])['ok']
    router = server.ReadOnlyDispatcher(loc.state_file)
    request = server.search_request('other', 'session', 'invoices', 'auto', 16000, ['bills'])
    assert asyncio.run(server.search_once(router, str(other), request))['ok']
    assert asked(other) == [['bills'], ['bills']]


def test_what_is_sent_is_checked():
    build = lambda also: server.search_request('other', 's', 'invoices', 'auto', 16000, also)      # noqa: E731
    assert 'also' not in build(None) and 'also' not in build([]) and 'also' not in build(['  '])
    assert build('bills')['also'] == ['bills'] and build(['a', 'b', 'c'])['also'] == ['a', 'b']
    for wrong in (5, ['a', 3], {'a': 1}):
        with pytest.raises(ValueError):
            build(wrong)
    refused = asyncio.run(family.run({'format': 1, 'reader': '/nowhere', 'operation': 'family_search', 'query': 'x', 'also': 5}))
    assert refused['ok'] is False
