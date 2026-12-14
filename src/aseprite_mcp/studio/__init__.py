"""Aseprite Studio (beta): a local app that puts Claude and a live preview side by side.

The MCP server is a toolbox another program borrows. The studio is the same toolbox with
its own conversation loop, its own screen and its own undo, so it runs without an MCP
client: `aseprite-studio` starts a page on this machine, and the page talks to Claude
with the caller's own API key.

Nothing here is imported by the MCP server, and the Claude SDK is an optional extra
(`uv sync --locked --extra studio`), so installing the server alone pulls in neither.
"""
