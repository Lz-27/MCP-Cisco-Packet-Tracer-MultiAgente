from __future__ import annotations

import copy
from ipaddress import IPv4Address, IPv4Interface
from typing import Any

import pytest

from pt_mcp.network_core.cli import validate_cli_session
from pt_mcp.network_core.compiler import CompiledPlan, compile_plan, summarize_observed
from pt_mcp.network_core.driver import (
    ConfigureHostStep,
    ConfigureIosStep,
    CreateDeviceStep,
    CreateLinkStep,
    HostConfig,
    ObservedDevice,
    ObservedEndpoint,
    ObservedLink,
    ObservedPort,
    ObservedState,
    SaveLabStep,
)
from pt_mcp.network_core.errors import ErrorCode, PtMcpError
from pt_mcp.network_core.ir import TopologyIR

BASE: dict[str, Any] = {
    "meta": {"name": "Corte mínimo"},
    "devices": [
        {
            "id": "r1",
            "name": "R1",
            "model": "2911",
            "role": "router",
            "position": {"x": 100, "y": 100},
        },
        {
            "id": "pc1",
            "name": "PC1",
            "model": "PC-PT",
            "role": "pc",
            "position": {"x": 300, "y": 100},
        },
    ],
    "interfaces": [
        {
            "device": "r1",
            "name": "GigabitEthernet0/0",
            "mode": "routed",
            "ipv4": "192.168.10.1/24",
            "description": "Enlace a PC1",
        }
    ],
    "links": [
        {
            "id": "l1",
            "endpoint_a": {"device": "r1", "port": "GigabitEthernet0/0"},
            "endpoint_b": {"device": "pc1", "port": "FastEthernet0"},
            "cable": "straight_through",
        }
    ],
    "subnets": [
        {
            "id": "lan",
            "purpose": "LAN de usuarios",
            "cidr": "192.168.10.0/24",
            "gateway": "192.168.10.1",
            "required_hosts": 10,
        }
    ],
    "end_devices": [
        {
            "device": "pc1",
            "mode": "static",
            "ipv4": "192.168.10.10/24",
            "gateway": "192.168.10.1",
        }
    ],
}


def make(**overrides: Any) -> TopologyIR:
    data = copy.deepcopy(BASE)
    data.update(overrides)
    return TopologyIR.model_validate(data)


def fully_observed() -> ObservedState:
    return ObservedState(
        pt_version="9.0.1",
        devices=(
            ObservedDevice(
                name="R1",
                model="2911",
                ports=(
                    ObservedPort(
                        name="GigabitEthernet0/0",
                        ipv4=IPv4Interface("192.168.10.1/24"),
                        admin_up=True,
                        description="Enlace a PC1",
                    ),
                ),
            ),
            ObservedDevice(
                name="PC1",
                model="PC-PT",
                ports=(
                    ObservedPort(
                        name="FastEthernet0",
                        ipv4=IPv4Interface("192.168.10.10/24"),
                        gateway=IPv4Address("192.168.10.1"),
                        admin_up=True,
                    ),
                ),
            ),
        ),
        links=(
            ObservedLink(
                endpoint_a=ObservedEndpoint(device="PC1", port="FastEthernet0"),
                endpoint_b=ObservedEndpoint(device="R1", port="GigabitEthernet0/0"),
            ),
        ),
    )


def by_type(plan: CompiledPlan, expected: type[Any]) -> list[Any]:
    return [step for step in plan.steps if isinstance(step, expected)]


def test_minimal_cut_compiles_exact_closed_steps() -> None:
    plan = compile_plan(make(), ObservedState())
    assert [type(step) for step in plan.steps] == [
        CreateDeviceStep,
        CreateDeviceStep,
        CreateLinkStep,
        ConfigureIosStep,
        ConfigureHostStep,
        SaveLabStep,
    ]
    assert [step.id for step in plan.steps] == [
        "s01-dev-r1",
        "s02-dev-pc1",
        "s03-link-l1",
        "s04-ios-r1",
        "s05-host-pc1",
        "s06-save-lab",
    ]
    assert len({step.id for step in plan.steps}) == len(plan.steps)

    creates = by_type(plan, CreateDeviceStep)
    assert (creates[0].device_name, creates[0].model, creates[0].role.value) == (
        "R1",
        "2911",
        "router",
    )
    assert (creates[0].x, creates[0].y) == (100, 100)

    link = by_type(plan, CreateLinkStep)[0]
    assert (link.a_device, link.a_port, link.b_device, link.b_port) == (
        "R1",
        "GigabitEthernet0/0",
        "PC1",
        "FastEthernet0",
    )
    assert link.cable.value == "straight_through"

    ios = by_type(plan, ConfigureIosStep)[0]
    assert ios.device_name == "R1"
    assert ios.commands == (
        "enable",
        "configure terminal",
        "hostname R1",
        "interface GigabitEthernet0/0",
        "ip address 192.168.10.1 255.255.255.0",
        "description Enlace a PC1",
        "no shutdown",
        "exit",
        "end",
    )
    validate_cli_session(list(ios.commands))

    host = by_type(plan, ConfigureHostStep)[0]
    assert host.device_name == "PC1"
    assert host.host == HostConfig(
        port="FastEthernet0",
        ipv4=IPv4Interface("192.168.10.10/24"),
        gateway=IPv4Address("192.168.10.1"),
    )

    assert plan.diff.devices_to_create == ("R1", "PC1")
    assert plan.diff.links_to_create == ("l1",)
    assert plan.diff.ios_devices_to_configure == ("R1",)
    assert plan.diff.host_devices_to_configure == ("PC1",)
    assert plan.has_changes
    assert len(plan.risks) == 1
    assert "no está verificado" in plan.risks[0]


def test_compilation_is_deterministic_and_serializable() -> None:
    first = compile_plan(make(), ObservedState())
    second = compile_plan(make(), ObservedState())
    assert first == second
    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    reloaded = CompiledPlan.model_validate_json(first.model_dump_json())
    assert reloaded == first


def test_no_diff_when_observed_matches_desired() -> None:
    plan = compile_plan(make(), fully_observed())
    assert plan.steps == ()
    assert plan.diff.is_empty
    assert not plan.has_changes
    assert plan.risks == ()


def test_only_differences_generate_steps() -> None:
    observed = fully_observed()
    r1 = observed.devices[0]
    pc1 = observed.devices[1]
    stale_r1 = r1.model_copy(
        update={
            "ports": (
                ObservedPort(
                    name="GigabitEthernet0/0",
                    ipv4=None,
                    admin_up=False,
                    description="Enlace a PC1",
                ),
            )
        }
    )
    stale_pc1 = pc1.model_copy(
        update={
            "ports": (
                ObservedPort(
                    name="FastEthernet0",
                    ipv4=IPv4Interface("192.168.10.99/24"),
                    gateway=IPv4Address("192.168.10.1"),
                    admin_up=True,
                ),
            )
        }
    )
    stale = observed.model_copy(update={"devices": (stale_r1, stale_pc1)})

    plan = compile_plan(make(), stale)
    assert by_type(plan, CreateDeviceStep) == []
    assert by_type(plan, CreateLinkStep) == []
    ios = by_type(plan, ConfigureIosStep)[0]
    assert ios.commands == (
        "enable",
        "configure terminal",
        "interface GigabitEthernet0/0",
        "ip address 192.168.10.1 255.255.255.0",
        "no shutdown",
        "exit",
        "end",
    )
    host = by_type(plan, ConfigureHostStep)[0]
    assert str(host.host.ipv4) == "192.168.10.10/24"
    assert [type(step) for step in plan.steps] == [
        ConfigureIosStep,
        ConfigureHostStep,
        SaveLabStep,
    ]


def test_description_change_and_admin_down() -> None:
    data = copy.deepcopy(BASE)
    data["interfaces"][0]["state"] = "down"
    topology = TopologyIR.model_validate(data)
    observed = fully_observed()
    r1 = observed.devices[0]
    port = r1.ports[0].model_copy(update={"description": "vieja"})
    stale = observed.model_copy(
        update={"devices": (r1.model_copy(update={"ports": (port,)}), observed.devices[1])}
    )
    plan = compile_plan(topology, stale)
    ios = by_type(plan, ConfigureIosStep)[0]
    assert ios.commands == (
        "enable",
        "configure terminal",
        "interface GigabitEthernet0/0",
        "description Enlace a PC1",
        "shutdown",
        "exit",
        "end",
    )


def test_new_router_without_interfaces_only_sets_hostname() -> None:
    topology = make(interfaces=[], links=[], subnets=[], end_devices=[])
    topology = topology.model_copy(update={"devices": (topology.devices[0],)})
    plan = compile_plan(topology, ObservedState())
    ios = by_type(plan, ConfigureIosStep)[0]
    assert ios.commands == ("enable", "configure terminal", "hostname R1", "end")
    assert by_type(plan, ConfigureHostStep) == []


def test_include_save_false_omits_save_step() -> None:
    plan = compile_plan(make(), ObservedState(), include_save=False)
    assert by_type(plan, SaveLabStep) == []
    assert plan.has_changes


def test_dhcp_and_non_routed_interfaces_are_not_implemented_yet() -> None:
    dhcp = make(end_devices=[{"device": "pc1", "mode": "dhcp"}])
    with pytest.raises(PtMcpError) as excinfo:
        compile_plan(dhcp, ObservedState())
    assert excinfo.value.code is ErrorCode.NOT_IMPLEMENTED

    access = make(
        interfaces=[
            {
                "device": "r1",
                "name": "GigabitEthernet0/0",
                "mode": "access",
                "vlan": 10,
            }
        ]
    )
    with pytest.raises(PtMcpError) as excinfo:
        compile_plan(access, ObservedState())
    assert excinfo.value.code is ErrorCode.NOT_IMPLEMENTED


def test_observed_model_conflict_is_rejected() -> None:
    observed = ObservedState(
        devices=(ObservedDevice(name="R1", model="2960-24TT"),),
    )
    with pytest.raises(PtMcpError) as excinfo:
        compile_plan(make(), observed)
    assert excinfo.value.code is ErrorCode.INVALID_IR


def test_summarize_observed_is_compact_and_stable() -> None:
    summary = summarize_observed(fully_observed())
    assert summary["fingerprint"] == fully_observed().fingerprint()
    assert summary["pt_version"] == "9.0.1"
    devices = summary["devices"]
    assert isinstance(devices, list)
    assert [device["name"] for device in devices] == ["PC1", "R1"]
    assert devices[1]["ports"][0]["ipv4"] == "192.168.10.1/24"
