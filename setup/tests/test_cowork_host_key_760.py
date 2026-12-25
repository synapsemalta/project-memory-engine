# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the Cowork connection serves Cowork chats only.

Once a server that Codex started itself took a codex: chat key on the Cowork connection. A Codex or Claude
Code chat uses its own app's Project Memory connection; Setup's read-only search connections keep their own keys.
"""
import asyncio

from test_cowork_dispatch_650 import Dispatcher, call, fake_project, request


def test_another_apps_chat_is_refused_before_any_engine_runs(loc):
    root = fake_project(loc, 'one')
    for key in ('codex:thread-1', 'claude-code:session-1'):
        out = call(loc, root, operation='discover', req=request(host_session_key=key))
        assert out['ok'] is False and out['error']['code'] == 'HOST_MISMATCH', key
        assert 'cowork:' in out['error']['message'] and out['commit_state'] == 'not_committed'
    assert not (loc.data / 'cowork-runtime').exists(), 'no worker was started'
    assert call(loc, root, operation='discover', req=request(host_session_key='cowork:chat-1'))['ok']
    assert call(loc, root, operation='discover')['ok'], 'a call naming no chat (discover) is unchanged'


def test_setups_search_connections_keep_their_own_keys():
    import sys
    from fixture_paths import APPLICATION_ROOT
    folder = str(APPLICATION_ROOT / 'search-server')
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import project_memory_search_server as search
    assert search.ReadOnlyDispatcher.cowork_chats_only is False and Dispatcher.cowork_chats_only is True
