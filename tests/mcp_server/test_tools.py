from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from mcp.types import CallToolResult

from pt_mcp.mcp_server.server import create_server
from pt_mcp.mcp_server.service import PtMcpService
from pt_mcp.mcp_server.store import WorkspaceStore
from pt_mcp.network_core.errors import ErrorCode
from pt_mcp.pt_drivers.offline import OfflineDriver

ENVELOPE_KEYS = {
    "ok",
    "data",
    "warnings",
    "error_code",
    "suggested_fix",
    "revision",
}

DEVICES: list[dict[str, Any]] = [
    {
        "id": "r1",
        "name": "R1",
        "model": "2911",
        "role": "router",
        "x": 100,
        "y": 100,
    },
    {
        "id": "pc1",
        "name": "PC1",
        "model": "PC-PT",
        "role": "pc",
        "x": 300,
        "y": 100,
    },
]
LINKS: list[dict[str, Any]] = [
    {
        "id": "l1",
        "a_device": "r1",
        "a_port": "GigabitEthernet0/0",
        "b_device": "pc1",
        "b_port": "FastEthernet0",
        "cable": "straight_through",
    }
]
SUBNETS = [
    {
        "id": "lan",
        "vlan_id": 0,
        "purpose": "LAN de usuarios",
        "cidr": "192.168.10.0/24",
        "gateway": "192.168.10.1",
        "required_hosts": 10,
    }
]
INTERFACES = [
    {
        "device": "r1",
        "name": "GigabitEthernet0/0",
        "mode": "routed",
        "ipv4": "192.168.10.1/24",
        "vlan": 0,
        "allowed_vlans": [],
        "native_vlan": 0,
        "state": "up",
        "description": "Enlace a PC1",
    }
]
END_DEVICES = [
    {
        "device": "pc1",
        "mode": "static",
        "ipv4": "192.168.10.10/24",
        "gateway": "192.168.10.1",
        "dns_servers": [],
    }
]


def make_server(
    tmp_path: Path,
) -> tuple[Any, OfflineDriver]:
    driver = OfflineDriver()
    service = PtMcpService(driver, WorkspaceStore(tmp_path / "home"))
    return create_server(service), driver


def call(server: Any, name: str, arguments: dict[str, Any]) -> CallToolResult:
    result = asyncio.run(server.call_tool(name, arguments))
    assert isinstance(result, CallToolResult)
    assert result.structured_content is not None
    assert set(result.structured_content) == ENVELOPE_KEYS
    assert result.content
    assert isinstance(result.content[0].text, str) and result.content[0].text
    return result


def assert_ok(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error is False
    assert result.structured_content is not None
    assert result.structured_content["ok"] is True
    assert result.structured_content["error_code"] is None
    assert result.structured_content["suggested_fix"] is None
    assert result.structured_content["warnings"] == []
    return result.structured_content


def assert_error(result: CallToolResult, code: ErrorCode) -> dict[str, Any]:
    assert result.is_error is True
    assert result.structured_content is not None
    assert result.structured_content["ok"] is False
    assert result.structured_content["error_code"] == code.value
    text = result.content[0].text
    assert code.value in text
    return result.structured_content


def test_minimal_cut_through_tools(tmp_path: Path) -> None:
    server, _ = make_server(tmp_path)

    status = assert_ok(call(server, "get_status", {}))
    assert status["data"]["mode"] == "offline"
    assert status["data"]["workspaces"] == []

    catalog = assert_ok(call(server, "get_catalog", {}))
    assert {device["model"] for device in catalog["data"]["devices"]} >= {
        "2911",
        "PC-PT",
    }
    filtered = assert_ok(call(server, "get_catalog", {"model": "2911"}))
    assert [device["model"] for device in filtered["data"]["devices"]] == ["2911"]

    created = assert_ok(
        call(
            server,
            "create_workspace",
            {"workspace_id": "lab1", "name": "Laboratorio 1"},
        )
    )
    assert created["revision"] == 0
    assert created["data"]["stage"] == "draft"

    devices = assert_ok(
        call(
            server,
            "upsert_devices",
            {
                "workspace_id": "lab1",
                "expected_revision": 0,
                "devices": DEVICES,
            },
        )
    )
    assert devices["revision"] == 1
    assert devices["data"]["changed"] is True

    links = assert_ok(
        call(
            server,
            "upsert_links",
            {
                "workspace_id": "lab1",
                "expected_revision": 1,
                "links": LINKS,
            },
        )
    )
    assert links["revision"] == 2

    addressing = assert_ok(
        call(
            server,
            "upsert_vlans_and_interfaces",
            {
                "workspace_id": "lab1",
                "expected_revision": 2,
                "vlans": [],
                "subnets": SUBNETS,
                "interfaces": INTERFACES,
                "end_devices": END_DEVICES,
            },
        )
    )
    assert addressing["revision"] == 3

    validated = assert_ok(call(server, "validate_topology", {"workspace_id": "lab1"}))
    assert validated["data"]["valid"] is True
    assert validated["data"]["blocking"] == 0
    assert validated["revision"] == 3

    planned = assert_ok(
        call(
            server,
            "plan_changes",
            {"workspace_id": "lab1", "expected_revision": 3},
        )
    )
    assert planned["revision"] == 3
    assert planned["data"]["no_changes"] is False
    assert planned["data"]["base_revision"] == 3
    assert planned["data"]["diff"]["devices_to_create"] == ["R1", "PC1"]
    assert planned["data"]["diff"]["links_to_create"] == ["l1"]
    assert any("verificado" in risk.lower() for risk in planned["data"]["risks"])
    steps = planned["data"]["steps"]
    assert [step["op"] for step in steps] == [
        "create_device",
        "create_device",
        "create_link",
        "configure_ios",
        "configure_host",
        "save_lab",
    ]
    plan_id = planned["data"]["plan_id"]

    applied = assert_ok(
        call(
            server,
            "apply_plan",
            {"workspace_id": "lab1", "expected_revision": 3, "plan_id": plan_id},
        )
    )
    assert applied["revision"] == 4
    assert applied["data"]["already_applied"] is False
    assert applied["data"]["stage"] == "applied"
    assert applied["data"]["applied_steps"] == [step["id"] for step in steps]
    observed = applied["data"]["observed"]
    assert [device["name"] for device in observed["devices"]] == ["PC1", "R1"]
    assert len(observed["links"]) == 1
    router = observed["devices"][1]
    assert router["hostname"] == "R1"
    interface = next(port for port in router["ports"] if port["name"] == "GigabitEthernet0/0")
    assert interface["ipv4"] == "192.168.10.1/24"
    assert interface["admin_up"] is True

    topology = assert_ok(call(server, "get_topology", {"workspace_id": "lab1"}))
    assert topology["revision"] == 4
    assert topology["data"]["stage"] == "applied"
    assert topology["data"]["plan"]["plan_id"] == plan_id
    assert topology["data"]["plan"]["status"] == "applied"
    assert len(topology["data"]["journal"]) == len(steps)

    replay = assert_ok(
        call(
            server,
            "apply_plan",
            {"workspace_id": "lab1", "expected_revision": 4, "plan_id": plan_id},
        )
    )
    assert replay["revision"] == 4
    assert replay["data"]["already_applied"] is True
    assert replay["data"]["applied_steps"] == applied["data"]["applied_steps"]

    replan = assert_ok(
        call(
            server,
            "plan_changes",
            {"workspace_id": "lab1", "expected_revision": 4},
        )
    )
    assert replan["data"]["no_changes"] is True
    assert replan["data"]["steps"] == []


def test_service_errors_are_returned_with_envelope(tmp_path: Path) -> None:
    server, _ = make_server(tmp_path)
    assert_ok(
        call(
            server,
            "create_workspace",
            {"workspace_id": "lab1", "name": "Laboratorio 1"},
        )
    )

    duplicate = call(
        server,
        "create_workspace",
        {"workspace_id": "lab1", "name": "Otro"},
    )
    assert_error(duplicate, ErrorCode.WORKSPACE_EXISTS)
    assert duplicate.content[0].text.startswith("WORKSPACE_EXISTS: ")

    missing = call(server, "get_topology", {"workspace_id": "missing"})
    assert_error(missing, ErrorCode.WORKSPACE_NOT_FOUND)

    assert_ok(
        call(
            server,
            "upsert_devices",
            {
                "workspace_id": "lab1",
                "expected_revision": 0,
                "devices": DEVICES,
            },
        )
    )

    conflict = call(
        server,
        "upsert_devices",
        {
            "workspace_id": "lab1",
            "expected_revision": 0,
            "devices": DEVICES,
        },
    )
    envelope = assert_error(conflict, ErrorCode.REVISION_CONFLICT)
    assert "expected_revision=1" in envelope["suggested_fix"]
    assert "Sugerencia:" in conflict.content[0].text

    bad_ir = call(
        server,
        "upsert_devices",
        {
            "workspace_id": "lab1",
            "expected_revision": 1,
            "devices": [
                {
                    "id": "INVALID ID",
                    "name": "X",
                    "model": "2911",
                    "role": "router",
                }
            ],
        },
    )
    assert_error(bad_ir, ErrorCode.INVALID_INPUT)

    link_missing_device = call(
        server,
        "upsert_links",
        {
            "workspace_id": "lab1",
            "expected_revision": 1,
            "links": LINKS,
        },
    )
    assert_ok(link_missing_device)


def test_validation_failure_blocks_plan_with_findings(tmp_path: Path) -> None:
    server, _ = make_server(tmp_path)
    assert_ok(
        call(
            server,
            "create_workspace",
            {"workspace_id": "bad", "name": "Inválido"},
        )
    )
    assert_ok(
        call(
            server,
            "upsert_devices",
            {
                "workspace_id": "bad",
                "expected_revision": 0,
                "devices": [
                    {
                        "id": "r1",
                        "name": "R1",
                        "model": "NO-EXISTE",
                        "role": "router",
                    }
                ],
            },
        )
    )

    invalid = call(server, "validate_topology", {"workspace_id": "bad"})
    envelope = assert_error(invalid, ErrorCode.INVALID_IR)
    assert envelope["data"]["valid"] is False
    assert envelope["data"]["blocking"] >= 1
    assert any(
        finding["code"] == ErrorCode.MODEL_NOT_FOUND.value
        for finding in envelope["data"]["findings"]
    )
    assert envelope["revision"] == 1

    plan = call(
        server,
        "plan_changes",
        {"workspace_id": "bad", "expected_revision": 1},
    )
    assert_error(plan, ErrorCode.INVALID_IR)
    topology = assert_ok(call(server, "get_topology", {"workspace_id": "bad"}))
    assert topology["data"]["plan"] is None
    assert topology["data"]["stage"] == "draft"


def test_drift_marks_plan_stale_when_applying(tmp_path: Path) -> None:
    server, driver = make_server(tmp_path)
    assert_ok(
        call(
            server,
            "create_workspace",
            {"workspace_id": "lab1", "name": "Laboratorio 1"},
        )
    )
    assert_ok(
        call(
            server,
            "upsert_devices",
            {
                "workspace_id": "lab1",
                "expected_revision": 0,
                "devices": [DEVICES[0]],
            },
        )
    )
    planned = assert_ok(
        call(
            server,
            "plan_changes",
            {"workspace_id": "lab1", "expected_revision": 1},
        )
    )
    plan_id = planned["data"]["plan_id"]

    from pt_mcp.network_core.driver import CreateDeviceStep
    from pt_mcp.network_core.ir import DeviceRole

    outcome = asyncio.run(
        driver.apply_step(
            CreateDeviceStep(
                id="s99-dev-extra",
                device_name="EXTRA",
                model="2911",
                role=DeviceRole.ROUTER,
                x=0,
                y=0,
            )
        )
    )
    assert outcome.ok

    stale = call(
        server,
        "apply_plan",
        {"workspace_id": "lab1", "expected_revision": 1, "plan_id": plan_id},
    )
    assert_error(stale, ErrorCode.PLAN_STALE)
    topology = assert_ok(call(server, "get_topology", {"workspace_id": "lab1"}))
    assert topology["data"]["plan"]["status"] == "stale"
    assert topology["data"]["stage"] == "planned"


def test_invalid_arguments_and_unknown_tools_return_invalid_input(
    tmp_path: Path,
) -> None:
    server, _ = make_server(tmp_path)

    missing_args = call(server, "upsert_devices", {})
    assert_error(missing_args, ErrorCode.INVALID_INPUT)

    wrong_type = call(
        server,
        "plan_changes",
        {"workspace_id": "lab1", "expected_revision": "abc"},
    )
    assert_error(wrong_type, ErrorCode.INVALID_INPUT)

    missing_name = call(
        server,
        "create_workspace",
        {"workspace_id": "lab1"},
    )
    assert_error(missing_name, ErrorCode.INVALID_INPUT)

    unknown = call(server, "no_existe", {})
    assert_error(unknown, ErrorCode.INVALID_INPUT)
