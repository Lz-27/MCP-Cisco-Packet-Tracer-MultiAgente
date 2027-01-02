from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from pt_mcp.mcp_server.server import (
    EXPOSED_TOOLS,
    FORBIDDEN_SCHEMA_KEYWORDS,
    create_server,
    inline_schema_refs,
)
from pt_mcp.mcp_server.service import PtMcpService
from pt_mcp.mcp_server.store import WorkspaceStore
from pt_mcp.pt_drivers.offline import OfflineDriver

SNAKE_CASE = re.compile(r"^[a-z][a-z0-9_]*$")
READ_ONLY_TOOLS = {"get_status", "get_catalog", "get_topology"}


def build_server(tmp_path: Path) -> Any:
    return create_server(PtMcpService(OfflineDriver(), WorkspaceStore(tmp_path / "home")))


def walk(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            found.extend(walk(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(walk(item))
    return found


def test_tool_names_descriptions_and_annotations(tmp_path: Path) -> None:
    server = build_server(tmp_path)
    tools = asyncio.run(server.list_tools())
    assert [tool.name for tool in tools] == list(EXPOSED_TOOLS)
    assert len(tools) == 10

    for tool in tools:
        assert SNAKE_CASE.match(tool.name), tool.name
        assert len(tool.name) < 64
        assert tool.description and tool.description.strip()
        annotations = tool.annotations
        assert annotations is not None
        assert annotations.read_only_hint is (tool.name in READ_ONLY_TOOLS), tool.name
        assert annotations.destructive_hint is False, tool.name
        assert annotations.idempotent_hint is True, tool.name
        assert annotations.open_world_hint is False, tool.name


def test_tool_schemas_are_flat_closed_and_documented(tmp_path: Path) -> None:
    server = build_server(tmp_path)
    tools = asyncio.run(server.list_tools())

    for tool in tools:
        schema = tool.input_schema
        serialized = json.dumps(schema)
        for keyword in FORBIDDEN_SCHEMA_KEYWORDS:
            assert keyword not in serialized, (tool.name, keyword)

        assert schema["type"] == "object", tool.name
        properties = schema.get("properties", {})
        assert isinstance(properties, dict)
        assert isinstance(schema.get("required", []), list)
        for name, prop in properties.items():
            assert SNAKE_CASE.match(name), (tool.name, name)
            assert prop.get("description"), (tool.name, name)
            assert isinstance(prop.get("examples"), list) and prop["examples"], (
                tool.name,
                name,
            )

        for node in walk(schema):
            if "enum" in node:
                assert isinstance(node["enum"], list) and node["enum"], tool.name
                assert len(set(node["enum"])) == len(node["enum"]), tool.name
                assert node.get("type") == "string", tool.name
            if "properties" in node and isinstance(node["properties"], dict):
                for child_name, child in node["properties"].items():
                    assert child.get("description"), (tool.name, child_name)
                    assert isinstance(child.get("examples"), list) and child["examples"], (
                        tool.name,
                        child_name,
                    )
            if node.get("type") == "array":
                assert isinstance(node.get("items"), dict), tool.name
                assert node["items"].get("type") != "array", tool.name


def test_expected_parameters_and_closed_enums(tmp_path: Path) -> None:
    server = build_server(tmp_path)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}

    assert set(tools["get_status"].input_schema.get("properties", {})) == set()
    assert tools["get_status"].input_schema.get("required", []) == []
    assert set(tools["get_catalog"].input_schema["properties"]) == {"model"}
    assert tools["get_catalog"].input_schema.get("required", []) == []

    upsert_devices = tools["upsert_devices"].input_schema
    assert set(upsert_devices["properties"]) == {
        "workspace_id",
        "expected_revision",
        "devices",
    }
    assert set(upsert_devices["required"]) == {
        "workspace_id",
        "expected_revision",
        "devices",
    }
    device = upsert_devices["properties"]["devices"]["items"]
    assert device["additionalProperties"] is False
    assert device["properties"]["role"]["enum"] == ["router", "switch", "server", "pc"]

    upsert_links = tools["upsert_links"].input_schema
    link = upsert_links["properties"]["links"]["items"]
    assert link["properties"]["cable"]["enum"] == [
        "straight_through",
        "cross_over",
        "auto",
    ]

    upsert_vlans = tools["upsert_vlans_and_interfaces"].input_schema
    assert set(upsert_vlans["required"]) == {
        "workspace_id",
        "expected_revision",
        "vlans",
        "subnets",
        "interfaces",
        "end_devices",
    }
    interface = upsert_vlans["properties"]["interfaces"]["items"]
    assert interface["properties"]["mode"]["enum"] == [
        "routed",
        "access",
        "trunk",
        "subinterface",
    ]
    assert interface["properties"]["state"]["enum"] == ["up", "down"]
    end_device = upsert_vlans["properties"]["end_devices"]["items"]
    assert end_device["properties"]["mode"]["enum"] == ["static", "dhcp"]

    assert set(tools["apply_plan"].input_schema["required"]) == {
        "workspace_id",
        "expected_revision",
        "plan_id",
    }


def test_inline_schema_refs_resolves_nested_references() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "item": {"$ref": "#/$defs/Item", "description": "Uno"},
            "many": {
                "type": "array",
                "items": {"$ref": "#/$defs/Item"},
            },
        },
        "$defs": {
            "Item": {
                "type": "object",
                "properties": {
                    "value": {"type": "string", "enum": ["a", "b"]},
                    "child": {"$ref": "#/$defs/Child"},
                },
            },
            "Child": {"type": "integer"},
        },
    }
    flattened = inline_schema_refs(schema)
    serialized = json.dumps(flattened)
    assert "$ref" not in serialized
    assert "$defs" not in serialized
    item = flattened["properties"]["item"]
    assert item["description"] == "Uno"
    assert item["type"] == "object"
    assert item["properties"]["value"]["enum"] == ["a", "b"]
    assert item["properties"]["child"]["type"] == "integer"
    assert flattened["properties"]["many"]["items"]["properties"]["child"]["type"] == "integer"
