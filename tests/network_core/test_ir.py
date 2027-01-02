from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pt_mcp.network_core.ir import (
    AclRule,
    AddressingMode,
    Device,
    EndDevice,
    Meta,
    Route,
    SshService,
    Subnet,
    TopologyIR,
)

EXAMPLE_PATH = Path(__file__).resolve().parents[2] / "docs" / "examples" / "segmented_lan.ir.json"


def load_example() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
    return data


def test_documented_example_is_valid_and_round_trips() -> None:
    data = load_example()
    topology = TopologyIR.model_validate(data)
    assert topology.schema_version == "1.0"
    assert topology.meta.name == "Laboratorio segmentado MVP"
    assert len(topology.devices) == 7
    assert len(topology.links) == 6
    assert [vlan.vlan_id for vlan in topology.vlans] == [10, 20, 30, 99]
    assert len(topology.end_devices) == 5
    assert len(topology.services.ssh) == 2
    assert len(topology.test_cases) == 4
    dumped = json.loads(topology.model_dump_json())
    assert TopologyIR.model_validate(dumped) == topology
    assert dumped["schema_version"] == data["schema_version"]


def test_dump_is_deterministic() -> None:
    topology = TopologyIR.model_validate(load_example())
    assert topology.model_dump_json() == topology.model_dump_json()
    assert topology.model_dump_json() == TopologyIR.model_validate(load_example()).model_dump_json()


def add_extra_field(data: dict[str, Any], path: list[str | int]) -> None:
    target: Any = data
    for step in path:
        target = target[step]
    target["campo_desconocido"] = True


@pytest.mark.parametrize(
    "path",
    [
        [],
        ["meta"],
        ["devices", 0],
        ["devices", 0, "position"],
        ["interfaces", 0],
        ["links", 0],
        ["links", 0, "endpoint_a"],
        ["vlans", 0],
        ["subnets", 0],
        ["acls", 0],
        ["acls", 0, "rules", 0],
        ["acls", 0, "attachments", 0],
        ["services"],
        ["services", "ssh", 0],
        ["end_devices", 0],
        ["test_cases", 0],
    ],
)
def test_unknown_fields_are_rejected_at_every_level(path: list[str | int]) -> None:
    data = load_example()
    add_extra_field(data, path)
    with pytest.raises(ValidationError):
        TopologyIR.model_validate(data)


def test_schema_version_is_closed() -> None:
    data = load_example()
    data["schema_version"] = "1.1"
    with pytest.raises(ValidationError):
        TopologyIR.model_validate(data)


def test_models_are_frozen() -> None:
    meta = Meta(name="Lab")
    with pytest.raises(ValidationError):
        meta.name = "Otro"  # type: ignore[misc]
    device = Device.model_validate(
        {"id": "r1", "name": "R1", "model": "2911", "role": "router", "position": {"x": 1, "y": 2}}
    )
    with pytest.raises(ValidationError):
        device.name = "R2"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "R1"),
        ("id", "1router"),
        ("name", "R1\nenable"),
        ("name", "R1;reload"),
        ("model", "2911  extra"),
    ],
)
def test_device_identifiers_reject_injection(field: str, value: str) -> None:
    device = {
        "id": "r1",
        "name": "R1",
        "model": "2911",
        "role": "router",
        "position": {"x": 1, "y": 2},
    }
    device[field] = value
    with pytest.raises(ValidationError):
        Device.model_validate(device)


def test_vlan_range_is_enforced() -> None:
    vlan = {"vlan_id": 10, "name": "USUARIOS", "purpose": "Usuarios"}
    TopologyIR.model_validate({**load_example(), "vlans": [vlan]})
    for invalid in (0, 4095, True):
        with pytest.raises(ValidationError):
            TopologyIR.model_validate({**load_example(), "vlans": [{**vlan, "vlan_id": invalid}]})


def test_subnet_cidr_rejects_host_bits() -> None:
    subnet = {
        "id": "usuarios",
        "purpose": "Usuarios",
        "cidr": "192.168.10.1/24",
        "gateway": "192.168.10.1",
        "required_hosts": 10,
    }
    with pytest.raises(ValidationError):
        Subnet.model_validate(subnet)


def test_secrets_are_only_references() -> None:
    ssh = {
        "device": "r1",
        "username": "netadmin",
        "password_ref": "env:PT_SSH_PASSWORD",
        "enable_secret_ref": "keyring:enable_r1",
        "domain_name": "lab.local",
    }
    assert SshService.model_validate(ssh).rsa_bits == 1024
    for bad_ref in ("hunter2", "env:", "env:lower-case", "file:/etc/passwd"):
        with pytest.raises(ValidationError):
            SshService.model_validate({**ssh, "password_ref": bad_ref})
    with pytest.raises(ValidationError):
        SshService.model_validate({**ssh, "password": "hunter2"})


def test_end_device_addressing_rules() -> None:
    static = EndDevice.model_validate(
        {
            "device": "srv1",
            "mode": "static",
            "ipv4": "192.168.30.10/24",
            "gateway": "192.168.30.1",
        }
    )
    assert static.mode is AddressingMode.STATIC

    dhcp = EndDevice.model_validate({"device": "pc1", "mode": "dhcp"})
    assert dhcp.ipv4 is None

    invalid = (
        {"device": "srv1", "mode": "static", "gateway": "192.168.30.1"},
        {"device": "srv1", "mode": "static", "ipv4": "192.168.30.10/24"},
        {"device": "pc1", "mode": "dhcp", "ipv4": "192.168.10.20/24"},
        {"device": "pc1", "mode": "dhcp", "gateway": "192.168.10.1"},
        {"device": "pc1", "mode": "dhcp", "dns_servers": ["192.168.30.10"]},
    )
    for payload in invalid:
        with pytest.raises(ValidationError):
            EndDevice.model_validate(payload)


def test_acl_status_and_addresses() -> None:
    rule = AclRule.model_validate(
        {
            "action": "permit",
            "protocol": "tcp",
            "source": "192.168.10.5",
            "destination": "192.168.30.0/24",
            "destination_port": 443,
        }
    )
    assert rule.source == "192.168.10.5/32"
    assert rule.justification is None

    with pytest.raises(ValidationError):
        AclRule.model_validate(
            {
                "action": "deny",
                "protocol": "icmp",
                "source": "any",
                "destination": "any",
                "destination_port": 80,
            }
        )
    for bad_address in ("*", "192.168.10.1/24", "any any"):
        with pytest.raises(ValidationError):
            AclRule.model_validate(
                {
                    "action": "permit",
                    "source": bad_address,
                    "destination": "any",
                }
            )


def test_route_requires_next_hop_or_interface() -> None:
    route = Route.model_validate(
        {"device": "r1", "destination": "10.0.0.0/8", "next_hop": "192.168.99.254"}
    )
    assert route.metric == 1
    with pytest.raises(ValidationError):
        Route.model_validate({"device": "r1", "destination": "10.0.0.0/8"})
    with pytest.raises(ValidationError):
        Route.model_validate({"device": "r1", "destination": "10.0.0.1/8", "next_hop": "10.0.0.1"})


def test_duplicate_identifiers_are_rejected() -> None:
    data = load_example()
    duplicated = copy.deepcopy(data["devices"][0])
    data["devices"].append(duplicated)
    with pytest.raises(ValidationError):
        TopologyIR.model_validate(data)


def test_interface_vlan_fields_and_types() -> None:
    data = load_example()
    data["interfaces"][1]["vlan"] = 4095
    with pytest.raises(ValidationError):
        TopologyIR.model_validate(data)
    data = load_example()
    data["interfaces"][0]["mode"] = "dynamic"
    with pytest.raises(ValidationError):
        TopologyIR.model_validate(data)


def test_json_schema_generates() -> None:
    schema = TopologyIR.model_json_schema()
    assert schema["title"] == "TopologyIR"
    assert "properties" in schema
