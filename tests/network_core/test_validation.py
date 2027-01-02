from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from pt_mcp.network_core.catalog import build_provisional_catalog
from pt_mcp.network_core.errors import ErrorCode
from pt_mcp.network_core.ir import TopologyIR
from pt_mcp.network_core.validation import blocking_findings, validate_topology

ROOT = Path(__file__).resolve().parents[2]
CATALOG = build_provisional_catalog()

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


def codes(findings: tuple[Any, ...]) -> list[ErrorCode]:
    return [finding.code for finding in findings]


def test_example_ir_is_valid() -> None:
    data = json.loads((ROOT / "docs/examples/segmented_lan.ir.json").read_text(encoding="utf-8"))
    topology = TopologyIR.model_validate(data)
    findings = validate_topology(topology, CATALOG)
    assert findings == ()


def test_minimal_cut_topology_is_valid() -> None:
    findings = validate_topology(make(), CATALOG)
    assert findings == ()
    assert blocking_findings(findings) == ()


def test_unknown_model_and_role_mismatch() -> None:
    topology = make(
        devices=[
            {
                "id": "r1",
                "name": "R1",
                "model": "9999",
                "role": "router",
                "position": {"x": 1, "y": 1},
            },
            {
                "id": "pc1",
                "name": "PC1",
                "model": "PC-PT",
                "role": "pc",
                "position": {"x": 2, "y": 2},
            },
            {
                "id": "x1",
                "name": "X1",
                "model": "2911",
                "role": "switch",
                "position": {"x": 3, "y": 3},
            },
        ]
    )
    findings = validate_topology(topology, CATALOG)
    assert (ErrorCode.MODEL_NOT_FOUND, "/devices/0/model") in {
        (finding.code, finding.location) for finding in findings
    }
    assert any(
        finding.code is ErrorCode.INVALID_IR and finding.location == "/devices/2/role"
        for finding in findings
    )


def test_duplicate_device_name_and_invalid_ios_hostname() -> None:
    topology = make(
        devices=[
            {
                "id": "r1",
                "name": "R1",
                "model": "2911",
                "role": "router",
                "position": {"x": 1, "y": 1},
            },
            {
                "id": "r2",
                "name": "R1",
                "model": "2911",
                "role": "router",
                "position": {"x": 2, "y": 2},
            },
            {
                "id": "r3",
                "name": "R_3",
                "model": "2911",
                "role": "router",
                "position": {"x": 3, "y": 3},
            },
        ],
        interfaces=[],
        links=[],
        subnets=[],
        end_devices=[],
    )
    findings = validate_topology(topology, CATALOG)
    assert any(
        finding.code is ErrorCode.INVALID_IR and finding.location == "/devices/1/name"
        for finding in findings
    )
    assert any(
        finding.code is ErrorCode.INVALID_IR and finding.location == "/devices/2/name"
        for finding in findings
    )


def test_subnet_rules() -> None:
    topology = make(
        subnets=[
            {
                "id": "small",
                "purpose": "Subred pequeña",
                "cidr": "10.0.0.0/30",
                "gateway": "10.0.0.5",
                "required_hosts": 5,
            },
            {
                "id": "overlap",
                "purpose": "Se solapa",
                "cidr": "10.0.0.0/29",
                "gateway": "10.0.0.0",
                "required_hosts": 2,
            },
        ]
    )
    findings = validate_topology(topology, CATALOG)
    assert (ErrorCode.VLSM_INSUFFICIENT, "/subnets/0/required_hosts") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.GATEWAY_OUTSIDE_SUBNET, "/subnets/0/gateway") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.GATEWAY_OUTSIDE_SUBNET, "/subnets/1/gateway") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.SUBNET_OVERLAP, "/subnets/1/cidr") in {
        (finding.code, finding.location) for finding in findings
    }


def test_vlan_rules() -> None:
    topology = make(
        vlans=[{"vlan_id": 10, "name": "USUARIOS", "purpose": "Usuarios"}],
        interfaces=[
            {
                "device": "r1",
                "name": "GigabitEthernet0/0",
                "mode": "trunk",
                "vlan": 20,
                "native_vlan": 99,
                "allowed_vlans": [10, 30],
            }
        ],
    )
    findings = validate_topology(topology, CATALOG)
    assert codes(findings) == [
        ErrorCode.VLAN_UNDECLARED,
        ErrorCode.VLAN_UNDECLARED,
        ErrorCode.VLAN_UNDECLARED,
    ]
    assert {finding.location for finding in findings} == {
        "/interfaces/0/vlan",
        "/interfaces/0/native_vlan",
        "/interfaces/0/allowed_vlans/1",
    }


def test_interface_ports_and_duplicate_ips() -> None:
    topology = make(
        interfaces=[
            {"device": "nope", "name": "GigabitEthernet0/0", "mode": "routed"},
            {"device": "r1", "name": "GigabitEthernet9/9", "mode": "routed"},
            {
                "device": "r1",
                "name": "GigabitEthernet0/0",
                "mode": "routed",
                "ipv4": "192.168.10.1/24",
            },
            {
                "device": "r1",
                "name": "GigabitEthernet0/0",
                "mode": "routed",
                "ipv4": "192.168.10.0/24",
            },
            {
                "device": "pc1",
                "name": "FastEthernet0",
                "mode": "routed",
                "ipv4": "192.168.10.10/24",
            },
        ]
    )
    findings = validate_topology(topology, CATALOG)
    assert (ErrorCode.DEVICE_NOT_FOUND, "/interfaces/0/device") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.PORT_NOT_FOUND, "/interfaces/1/name") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.PORT_OCCUPIED, "/interfaces/3/name") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.NETWORK_OR_BROADCAST_ADDRESS, "/interfaces/3/ipv4") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.IP_DUPLICATE, "/end_devices/0/ipv4") in {
        (finding.code, finding.location) for finding in findings
    }


def test_subinterface_and_svi_names() -> None:
    topology = make(
        vlans=[
            {"vlan_id": 10, "name": "USUARIOS", "purpose": "Usuarios"},
            {"vlan_id": 99, "name": "GESTION", "purpose": "Gestión"},
        ],
        interfaces=[
            {
                "device": "r1",
                "name": "GigabitEthernet0/0.10",
                "mode": "subinterface",
                "ipv4": "192.168.10.1/24",
                "vlan": 10,
            },
            {
                "device": "r1",
                "name": "GigabitEthernet0/0.20",
                "mode": "subinterface",
                "vlan": 10,
            },
            {"device": "pc1", "name": "Vlan99", "mode": "routed"},
        ],
        links=[],
        subnets=[],
        end_devices=[],
    )
    findings = validate_topology(topology, CATALOG)
    # Una subinterfaz con VLAN coherente pasa; la incoherente y la SVI en PC no.
    assert (ErrorCode.PORT_NOT_FOUND, "/interfaces/1/name") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.PORT_NOT_FOUND, "/interfaces/2/name") in {
        (finding.code, finding.location) for finding in findings
    }
    assert all(finding.location != "/interfaces/0/name" for finding in findings)


def test_description_limits() -> None:
    topology = make(
        interfaces=[
            {
                "device": "r1",
                "name": "GigabitEthernet0/0",
                "mode": "routed",
                "description": " espacio",
            },
            {
                "device": "r1",
                "name": "GigabitEthernet0/1",
                "mode": "routed",
                "description": "A" * 189,
            },
        ],
        links=[],
    )
    findings = validate_topology(topology, CATALOG)
    assert codes(findings) == [ErrorCode.INVALID_IR, ErrorCode.INVALID_IR]


def test_link_rules() -> None:
    topology = make(
        links=[
            {
                "id": "l1",
                "endpoint_a": {"device": "r1", "port": "GigabitEthernet9/9"},
                "endpoint_b": {"device": "pc1", "port": "FastEthernet0"},
                "cable": "straight_through",
            },
            {
                "id": "l2",
                "endpoint_a": {"device": "r1", "port": "GigabitEthernet0/0"},
                "endpoint_b": {"device": "pc1", "port": "FastEthernet0"},
                "cable": "straight_through",
            },
            {
                "id": "l3",
                "endpoint_a": {"device": "ghost", "port": "FastEthernet0"},
                "endpoint_b": {"device": "pc1", "port": "FastEthernet0"},
                "cable": "straight_through",
            },
        ],
        interfaces=[],
    )
    findings = validate_topology(topology, CATALOG)
    assert (ErrorCode.PORT_NOT_FOUND, "/links/0/endpoint_a/port") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.PORT_OCCUPIED, "/links/1/endpoint_b/port") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.DEVICE_NOT_FOUND, "/links/2/endpoint_a/device") in {
        (finding.code, finding.location) for finding in findings
    }


def test_cable_not_in_catalog_and_self_loop() -> None:
    catalog = CATALOG.model_copy(update={"cables": ()})
    topology = make(
        links=[
            {
                "id": "l1",
                "endpoint_a": {"device": "pc1", "port": "FastEthernet0"},
                "endpoint_b": {"device": "pc1", "port": "FastEthernet0"},
                "cable": "straight_through",
            }
        ],
        interfaces=[],
    )
    findings = validate_topology(topology, catalog)
    assert (ErrorCode.CABLE_INCOMPATIBLE, "/links/0/cable") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.INVALID_IR, "/links/0/endpoint_b") in {
        (finding.code, finding.location) for finding in findings
    }


def test_end_device_rules() -> None:
    topology = make(
        end_devices=[
            {"device": "ghost", "mode": "dhcp"},
            {
                "device": "r1",
                "mode": "static",
                "ipv4": "192.168.10.2/24",
                "gateway": "192.168.10.1",
            },
            {
                "device": "pc1",
                "mode": "static",
                "ipv4": "192.168.10.0/24",
                "gateway": "192.168.20.1",
            },
            {
                "device": "pc1",
                "mode": "static",
                "ipv4": "192.168.10.10/24",
                "gateway": "192.168.10.1",
            },
        ]
    )
    findings = validate_topology(topology, CATALOG)
    assert (ErrorCode.DEVICE_NOT_FOUND, "/end_devices/0/device") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.INVALID_IR, "/end_devices/1/device") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.NETWORK_OR_BROADCAST_ADDRESS, "/end_devices/2/ipv4") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.GATEWAY_OUTSIDE_SUBNET, "/end_devices/2/gateway") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.INVALID_IR, "/end_devices/3/device") in {
        (finding.code, finding.location) for finding in findings
    }


def test_route_and_test_case_references() -> None:
    topology = make(
        routing=[
            {
                "device": "pc1",
                "destination": "10.0.0.0/8",
                "next_hop": "192.168.10.1",
            },
            {
                "device": "r1",
                "destination": "10.0.0.0/8",
                "exit_interface": "GigabitEthernet9/9",
            },
        ],
        test_cases=[
            {"id": "t1", "source": "pc1", "destination": "ghost", "expected": "allow"},
        ],
    )
    findings = validate_topology(topology, CATALOG)
    assert (ErrorCode.INVALID_IR, "/routing/0/device") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.PORT_NOT_FOUND, "/routing/1/exit_interface") in {
        (finding.code, finding.location) for finding in findings
    }
    assert (ErrorCode.DEVICE_NOT_FOUND, "/test_cases/0/destination") in {
        (finding.code, finding.location) for finding in findings
    }


def test_findings_are_deterministic() -> None:
    topology = make(subnets=[])
    first = validate_topology(topology, CATALOG)
    second = validate_topology(topology, CATALOG)
    assert first == second
