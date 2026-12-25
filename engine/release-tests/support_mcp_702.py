# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0.2 test support for calling the MCP server's own tool functions directly.

Since the move to the current MCP SDK the server's tools are coroutines (async def) and build_server imports
mcp.types (ToolAnnotations; CallToolResult and TextContent for the compact transport). Older tests that
register the tools on a stub server called them like plain functions and stubbed only `mcp` and `mcp.server`,
so they got a coroutine back (a refusal was never raised) or failed to import mcp.types. `synchronous` runs a
tool call to completion, so a result is the dict and a refusal raises, exactly as before; `stub_types` is a
minimal mcp.types for the stubbed SDK. Neither changes what the server does.
"""
import asyncio
import functools
import inspect
import types


def synchronous(function):
    if not inspect.iscoroutinefunction(function):
        return function

    @functools.wraps(function)
    def run(*args, **kwargs):
        return asyncio.run(function(*args, **kwargs))
    return run


def stub_types():
    module = types.ModuleType('mcp.types')

    class _Fields:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

        def __repr__(self):
            return type(self).__name__ + repr(self.__dict__)

    class ToolAnnotations(_Fields):
        pass

    class TextContent(_Fields):
        pass

    class CallToolResult(_Fields):
        pass

    module.ToolAnnotations, module.TextContent, module.CallToolResult = ToolAnnotations, TextContent, CallToolResult
    return module
