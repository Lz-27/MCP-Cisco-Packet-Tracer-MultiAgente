import pytest
from pydantic import ValidationError

from pt_mcp.network_core.catalog import (
    Catalog,
    CliMode,
    CommandMatrix,
    CommandSupport,
    CommandSupportState,
    DeviceSpec,
    EvidenceLevel,
    PortKind,
    build_provisional_catalog,
)
from pt_mcp.network_core.ir import CableType, DeviceRole


def test_provisional_catalog_covers_the_mvp_models() -> None:
    catalog = build_provisional_catalog()
    assert catalog.pt_version is None
    assert [device.model for device in catalog.devices] == [
        "2911",
        "2960-24TT",
        "PC-PT",
        "Server-PT",
    ]
    assert {device.role for device in catalog.devices} == {
        DeviceRole.ROUTER,
        DeviceRole.SWITCH,
        DeviceRole.PC,
        DeviceRole.SERVER,
    }


def test_every_provisional_fact_is_marked_unverified() -> None:
    catalog = build_provisional_catalog()
    assert all(device.evidence is EvidenceLevel.UNVERIFIED for device in catalog.devices)
    assert all(cable.evidence is EvidenceLevel.UNVERIFIED for cable in catalog.cables)
    assert all("NO VERIFICADO" in device.source for device in catalog.devices)
    assert catalog.commands == ()


def test_router_and_switch_port_inventory() -> None:
    catalog = build_provisional_catalog()
    router = catalog.get_device("2911")
    switch = catalog.get_device("2960-24TT")
    assert router is not None and switch is not None

    assert [port.name for port in router.ports] == [
        "GigabitEthernet0/0",
        "GigabitEthernet0/1",
        "GigabitEthernet0/2",
    ]
    fast = [port for port in switch.ports if port.kind is PortKind.FAST_ETHERNET]
    gigabit = [port for port in switch.ports if port.kind is PortKind.GIGABIT_ETHERNET]
    assert len(fast) == 24
    assert fast[0].name == "FastEthernet0/1"
    assert fast[-1].name == "FastEthernet0/24"
    assert [port.name for port in gigabit] == ["GigabitEthernet0/1", "GigabitEthernet0/2"]


def test_host_and_server_catalog_ports() -> None:
    catalog = build_provisional_catalog()
    for model, type_id in (("PC-PT", 8), ("Server-PT", 9)):
        spec = catalog.get_device(model)
        assert spec is not None
        assert spec.pt_type_id == type_id
        assert [port.name for port in spec.ports] == ["FastEthernet0"]


def test_catalog_queries() -> None:
    catalog = build_provisional_catalog()
    assert catalog.get_device("no-existe") is None
    assert catalog.filter_devices() == catalog.devices
    assert [device.model for device in catalog.filter_devices("2911")] == ["2911"]
    assert catalog.filter_devices("pc-pt") == ()
    assert catalog.get_cable(CableType.STRAIGHT_THROUGH) is not None
    assert catalog.get_cable(CableType.STRAIGHT_THROUGH).pt_connect_type_id == 8100  # type: ignore[union-attr]
    assert catalog.get_cable(CableType.AUTO) is not None
    assert catalog.get_cable(CableType.AUTO).pt_connect_type_id == 8107  # type: ignore[union-attr]


def test_catalog_round_trips_and_rejects_unknown_fields() -> None:
    catalog = build_provisional_catalog()
    dumped = catalog.model_dump(mode="json")
    assert Catalog.model_validate(dumped) == catalog
    dumped["extra"] = True
    with pytest.raises(ValidationError):
        Catalog.model_validate(dumped)

    spec = catalog.get_device("2911")
    assert spec is not None
    with pytest.raises(ValidationError):
        DeviceSpec.model_validate({**spec.model_dump(), "campo_extra": 1})


def test_command_matrix_contract() -> None:
    matrix = CommandMatrix(
        device_model="2911",
        commands=(
            CommandSupport(
                command="ip ssh version 2",
                mode=CliMode.GLOBAL_CONFIG,
                state=CommandSupportState.UNKNOWN,
            ),
        ),
    )
    catalog = build_provisional_catalog().model_copy(update={"commands": (matrix,)})
    found = catalog.get_command_matrix("2911")
    assert found is not None
    assert found.commands[0].evidence is EvidenceLevel.UNVERIFIED
    assert catalog.get_command_matrix("2960-24TT") is None

    with pytest.raises(ValidationError):
        CommandSupport(command="enable\nreload", mode=CliMode.PRIVILEGED_EXEC)
    with pytest.raises(ValidationError):
        CommandSupport(command="ip ssh version 2", mode="modo-inventado")


def test_evidence_levels_are_closed() -> None:
    assert {level.value for level in EvidenceLevel} == {
        "unverified",
        "modeled",
        "applied",
        "verified",
    }
    assert {state.value for state in CommandSupportState} == {
        "supported",
        "unsupported",
        "unknown",
    }
