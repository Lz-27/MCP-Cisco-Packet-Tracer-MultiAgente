from __future__ import annotations

import asyncio
import copy
from typing import Any

from pt_mcp.network_core.catalog import build_provisional_catalog
from pt_mcp.network_core.compiler import compile_plan
from pt_mcp.network_core.driver import (
    ConfigureHostStep,
    ConfigureIosStep,
    CreateDeviceStep,
    CreateLinkStep,
    DriverMode,
    HostConfig,
    Reachability,
    SaveLabStep,
)
from pt_mcp.network_core.errors import ErrorCode
from pt_mcp.network_core.ir import DeviceRole, TestCase, TopologyIR
from pt_mcp.pt_drivers.offline import OfflineDriver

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


def topology() -> TopologyIR:
    return TopologyIR.model_validate(copy.deepcopy(BASE))


def create_router_step(step_id: str = "s01-dev-r1") -> CreateDeviceStep:
    return CreateDeviceStep(
        id=step_id,
        device_name="R1",
        model="2911",
        role=DeviceRole.ROUTER,
        x=10,
        y=20,
    )


def create_pc_step() -> CreateDeviceStep:
    return CreateDeviceStep(
        id="s02-dev-pc1",
        device_name="PC1",
        model="PC-PT",
        role=DeviceRole.PC,
        x=30,
        y=40,
    )


def create_link_step(
    a_device: str = "R1",
    a_port: str = "GigabitEthernet0/0",
    b_device: str = "PC1",
    b_port: str = "FastEthernet0",
) -> CreateLinkStep:
    return CreateLinkStep(
        id="s03-link-l1",
        a_device=a_device,
        a_port=a_port,
        b_device=b_device,
        b_port=b_port,
        cable="straight_through",
    )


def ios_step(commands: list[str], device_name: str = "R1") -> ConfigureIosStep:
    return ConfigureIosStep(
        id="s04-ios-r1",
        device_name=device_name,
        commands=tuple(commands),
    )


def host_step(port: str = "FastEthernet0") -> ConfigureHostStep:
    return ConfigureHostStep(
        id="s05-host-pc1",
        device_name="PC1",
        host=HostConfig(
            port=port,
            ipv4="192.168.10.10/24",
            gateway="192.168.10.1",
        ),
    )


def test_status_catalog_and_empty_state() -> None:
    driver = OfflineDriver()

    async def exercise() -> None:
        status = await driver.get_status()
        assert status.mode is DriverMode.OFFLINE
        assert status.available is True
        assert status.pt_version is None
        catalog = await driver.get_catalog()
        assert catalog.catalog_version == build_provisional_catalog().catalog_version
        state = await driver.read_state()
        assert state.devices == ()
        assert state.links == ()
        assert state.fingerprint()

    asyncio.run(exercise())


def test_minimal_cut_end_to_end_compile_apply_and_read_back() -> None:
    driver = OfflineDriver()
    ir = topology()

    async def exercise() -> None:
        initial = await driver.read_state()
        plan = compile_plan(ir, initial)
        assert plan.steps
        for step in plan.steps:
            outcome = await driver.apply_step(step)
            assert outcome.ok, outcome.message
            assert outcome.error_code is None

        state = await driver.read_state()
        assert state.fingerprint() != initial.fingerprint()
        assert [device.name for device in state.devices] == ["PC1", "R1"]
        r1 = state.devices[1]
        assert r1.hostname == "R1"
        assert r1.ports[0].name == "GigabitEthernet0/0"
        assert str(r1.ports[0].ipv4) == "192.168.10.1/24"
        assert r1.ports[0].admin_up is True
        assert r1.ports[0].description == "Enlace a PC1"
        pc1 = state.devices[0]
        assert str(pc1.ports[0].ipv4) == "192.168.10.10/24"
        assert str(pc1.ports[0].gateway) == "192.168.10.1"
        assert pc1.ports[0].admin_up is True
        assert len(state.links) == 1
        assert state.links[0].endpoint_a.device == "R1"
        assert state.links[0].endpoint_b.device == "PC1"
        assert driver.saved_lab is True

        # La lectura de vuelta ya cumple el IR: no quedan pasos pendientes.
        replan = compile_plan(ir, state)
        assert replan.steps == ()
        assert replan.diff.is_empty
        assert replan.risks == ()

    asyncio.run(exercise())


def test_create_device_is_idempotent_and_rejects_conflicts() -> None:
    driver = OfflineDriver()

    async def exercise() -> None:
        first = await driver.apply_step(create_router_step())
        assert first.ok
        second = await driver.apply_step(create_router_step("s02-dev-r1"))
        assert second.ok
        assert second.observed["already_exists"] is True

        conflict = await driver.apply_step(
            CreateDeviceStep(
                id="s03-dev-r1",
                device_name="R1",
                model="2960-24TT",
                role=DeviceRole.SWITCH,
                x=0,
                y=0,
            )
        )
        assert not conflict.ok
        assert conflict.error_code is ErrorCode.INVALID_IR

        unknown_model = await driver.apply_step(
            CreateDeviceStep(
                id="s04-dev-x",
                device_name="X1",
                model="NOPE",
                role=DeviceRole.ROUTER,
                x=0,
                y=0,
            )
        )
        assert unknown_model.error_code is ErrorCode.MODEL_NOT_FOUND

        wrong_role = await driver.apply_step(
            CreateDeviceStep(
                id="s05-dev-x",
                device_name="X2",
                model="2911",
                role=DeviceRole.SWITCH,
                x=0,
                y=0,
            )
        )
        assert wrong_role.error_code is ErrorCode.INVALID_IR

    asyncio.run(exercise())


def test_create_link_errors_and_idempotence() -> None:
    driver = OfflineDriver()

    async def exercise() -> None:
        assert not (await driver.apply_step(create_link_step())).ok
        await driver.apply_step(create_router_step())
        await driver.apply_step(create_pc_step())

        ok = await driver.apply_step(create_link_step())
        assert ok.ok
        assert ok.observed["already_exists"] is False

        reversed_link = await driver.apply_step(
            create_link_step(
                a_device="PC1",
                a_port="FastEthernet0",
                b_device="R1",
                b_port="GigabitEthernet0/0",
            )
        )
        assert reversed_link.ok
        assert reversed_link.observed["already_exists"] is True
        assert len((await driver.read_state()).links) == 1

        bad_port = await driver.apply_step(create_link_step(b_port="FastEthernet9"))
        assert bad_port.error_code is ErrorCode.PORT_NOT_FOUND

        bad_device = await driver.apply_step(create_link_step(a_device="GHOST"))
        assert bad_device.error_code is ErrorCode.DEVICE_NOT_FOUND

        self_loop = await driver.apply_step(
            create_link_step(
                a_device="R1",
                a_port="GigabitEthernet0/0",
                b_device="R1",
                b_port="GigabitEthernet0/0",
            )
        )
        assert self_loop.error_code is ErrorCode.INVALID_IR

        # Repetir el mismo enlace es idempotente, no ocupa nada nuevo.
        repeated = await driver.apply_step(create_link_step())
        assert repeated.ok
        assert repeated.observed["already_exists"] is True

        # Un enlace distinto que reutiliza un puerto ocupado debe fallar.
        await driver.apply_step(
            CreateDeviceStep(
                id="s06-dev-sw1",
                device_name="SW1",
                model="2960-24TT",
                role=DeviceRole.SWITCH,
                x=0,
                y=0,
            )
        )
        busy = await driver.apply_step(
            create_link_step(
                a_device="SW1",
                a_port="GigabitEthernet0/1",
                b_device="PC1",
                b_port="FastEthernet0",
            )
        )
        assert busy.error_code is ErrorCode.PORT_OCCUPIED

    asyncio.run(exercise())


def test_cable_must_exist_in_catalog() -> None:
    catalog = build_provisional_catalog().model_copy(update={"cables": ()})
    driver = OfflineDriver(catalog)

    async def exercise() -> None:
        await driver.apply_step(create_router_step())
        await driver.apply_step(create_pc_step())
        outcome = await driver.apply_step(create_link_step())
        assert outcome.error_code is ErrorCode.CABLE_INCOMPATIBLE
        assert (await driver.read_state()).links == ()

    asyncio.run(exercise())


def test_configure_ios_is_validated_and_atomic_on_rejection() -> None:
    driver = OfflineDriver()

    async def exercise() -> None:
        await driver.apply_step(create_router_step())
        rejected = await driver.apply_step(ios_step(["reload"]))
        assert not rejected.ok
        assert rejected.error_code is ErrorCode.COMMAND_REJECTED

        unknown_iface = await driver.apply_step(
            ios_step(
                [
                    "enable",
                    "configure terminal",
                    "hostname HACKED",
                    "interface GigabitEthernet9/9",
                    "no shutdown",
                    "end",
                ]
            )
        )
        assert unknown_iface.error_code is ErrorCode.PORT_NOT_FOUND
        state = await driver.read_state()
        assert state.devices[0].hostname == "R1"
        assert state.devices[0].ports[0].ipv4 is None

        unknown_device = await driver.apply_step(ios_step(["enable", "end"], device_name="GHOST"))
        assert unknown_device.error_code is ErrorCode.DEVICE_NOT_FOUND

        await driver.apply_step(create_pc_step())
        host_ios = await driver.apply_step(
            ios_step(["enable", "configure terminal", "end"], device_name="PC1")
        )
        assert host_ios.error_code is ErrorCode.INVALID_IR

        good = await driver.apply_step(
            ios_step(
                [
                    "enable",
                    "configure terminal",
                    "hostname R1",
                    "interface GigabitEthernet0/0",
                    "ip address 192.168.10.1 255.255.255.0",
                    "description Enlace a PC1",
                    "no shutdown",
                    "exit",
                    "end",
                ]
            )
        )
        assert good.ok, good.message
        state = await driver.read_state()
        router = next(device for device in state.devices if device.name == "R1")
        assert router.ports[0].admin_up is True
        assert str(router.ports[0].ipv4) == "192.168.10.1/24"
        assert router.ports[0].description == "Enlace a PC1"

        shutdown = await driver.apply_step(
            ios_step(
                [
                    "enable",
                    "configure terminal",
                    "interface GigabitEthernet0/0",
                    "shutdown",
                    "exit",
                    "end",
                ]
            )
        )
        assert shutdown.ok
        after = await driver.read_state()
        router = next(device for device in after.devices if device.name == "R1")
        assert router.ports[0].admin_up is False

    asyncio.run(exercise())


def test_configure_host_fields_and_errors() -> None:
    driver = OfflineDriver()

    async def exercise() -> None:
        await driver.apply_step(create_pc_step())
        outcome = await driver.apply_step(
            ConfigureHostStep(
                id="s01-host-pc1",
                device_name="PC1",
                host=HostConfig(
                    port="FastEthernet0",
                    ipv4="192.168.10.10/24",
                    gateway="192.168.10.1",
                    dns_servers=("192.168.10.2",),
                ),
            )
        )
        assert outcome.ok
        state = await driver.read_state()
        port = state.devices[0].ports[0]
        assert str(port.ipv4) == "192.168.10.10/24"
        assert str(port.gateway) == "192.168.10.1"
        assert [str(server) for server in port.dns_servers] == ["192.168.10.2"]
        assert port.admin_up is True

        bad_port = await driver.apply_step(host_step(port="FastEthernet9"))
        assert bad_port.error_code is ErrorCode.PORT_NOT_FOUND

        await driver.apply_step(create_router_step())
        on_router = await driver.apply_step(
            ConfigureHostStep(
                id="s02-host-r1",
                device_name="R1",
                host=HostConfig(port="GigabitEthernet0/0", ipv4="192.168.10.1/24"),
            )
        )
        assert on_router.error_code is ErrorCode.INVALID_IR

        unknown = await driver.apply_step(
            ConfigureHostStep(
                id="s03-host-ghost",
                device_name="GHOST",
                host=HostConfig(port="FastEthernet0", ipv4="192.168.10.2/24"),
            )
        )
        assert unknown.error_code is ErrorCode.DEVICE_NOT_FOUND

    asyncio.run(exercise())


def test_save_lab_and_run_test_placeholder() -> None:
    driver = OfflineDriver()

    async def exercise() -> None:
        outcome = await driver.apply_step(SaveLabStep(id="s01-save-lab"))
        assert outcome.ok
        assert driver.saved_lab is True
        case = TestCase.model_validate(
            {
                "id": "ping",
                "source": "pc1",
                "destination": "r1",
                "expected": "allow",
            }
        )
        result = await driver.run_test(case)
        assert result.observed is Reachability.ERROR
        assert result.passed is None
        assert result.evidence.value == "modeled"
        assert result.detail is not None
        assert "Fase 4" in result.detail

    asyncio.run(exercise())
