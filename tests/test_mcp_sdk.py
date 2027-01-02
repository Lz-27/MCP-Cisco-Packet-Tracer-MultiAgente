"""Confirma la versión mayor del SDK oficial fijada en uv.lock."""

from __future__ import annotations

import importlib.metadata

from mcp.server import MCPServer


def test_official_mcp_sdk_v2_is_installed() -> None:
    version = importlib.metadata.version("mcp")
    assert version.split(".")[0] == "2"
    assert isinstance(MCPServer, type)
