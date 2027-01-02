from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from pt_mcp.mcp_server.schemas import (
    DeviceInput,
    EndDeviceInput,
    InterfaceInput,
    LinkInput,
    SubnetInput,
)
from pt_mcp.mcp_server.service import PtMcpService
from pt_mcp.mcp_server.store import WorkspaceStore
from pt_mcp.network_core.driver import (
    ConfigureIosStep,
    CreateDeviceStep,
    DriverMode,
    PlanStep,
    StepOutcome,
)
from pt_mcp.network_core.errors import ErrorCode, PtMcpError
from pt_mcp.network_core.ir import CableType, DeviceRole, InterfaceMode
from pt_mcp.network_core.workspace import PlanStatus, WorkspaceStage
from pt_mcp.pt_drivers.offline import OfflineDriver

ROUTER = DeviceInput(
    id="r1",
    name="R1",
    model="2911",
    role=DeviceRole.ROUTER,
    x=100,
    y=100,
)
PC = DeviceInput(
    id="pc1",
    name="PC1",
    model="PC-PT",
    role=DeviceRole.PC,
    x=300,
    y=100,
)
LINK = LinkInput(
    id="l1",
    a_device="r1",
    a_port="GigabitEthernet0/0",
    b_device="pc1",
    b_port="FastEthernet0",
    cable=CableType.STRAIGHT_THROUGH,
)
ROUTER_INTERFACE = InterfaceInput(
    device="r1",
    name="GigabitEthernet0/0",
    mode=InterfaceMode.ROUTED,
    ipv4="192.168.10.1/24",
    description="Enlace a PC1",
)
SUBNET = SubnetInput(
    id="lan",
    purpose="LAN de usuarios",
    cidr="192.168.10.0/24",
    gateway="192.168.10.1",
    required_hosts=10,
)
END_DEVICE = EndDeviceInput(
    device="pc1",
    ipv4="192.168.10.10/24",
    gateway="192.168.10.1",
)


def make_service(
    tmp_path: Path, driver: OfflineDriver | None = None
) -> tuple[PtMcpService, OfflineDriver]:
    offline = driver if driver is not None else OfflineDriver()
    return PtMcpService(offline, WorkspaceStore(tmp_path / "home")), offline


def setup_minimal_topology(service: PtMcpService) -> int:
    """Crea workspace y carga el corte mínimo; devuelve la revisión vigente."""
    asyncio.run(service.create_workspace("lab1", "Laboratorio 1"))
    asyncio.run(service.upsert_devices("lab1", 0, [ROUTER, PC]))
    asyncio.run(service.upsert_links("lab1", 1, [LINK]))
    response = asyncio.run(
        service.upsert_vlans_and_interfaces(
            "lab1",
            2,
            vlans=[],
            subnets=[SUBNET],
            interfaces=[ROUTER_INTERFACE],
            end_devices=[END_DEVICE],
        )
    )
    assert response.ok
    assert response.revision == 3
    return 3


def test_status_and_catalog_tools(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path)
    status = asyncio.run(service.get_status())
    assert status.ok
    assert status.data is not None
    assert status.data["mode"] == DriverMode.OFFLINE.value
    assert status.data["workspaces"] == []

    asyncio.run(service.create_workspace("lab1", "Uno"))
    status = asyncio.run(service.get_status())
    assert status.data is not None
    assert status.data["workspaces"] == ["lab1"]

    catalog = asyncio.run(service.get_catalog(""))
    assert catalog.ok
    assert catalog.data is not None
    assert {device["model"] for device in catalog.data["devices"]} >= {
        "2911",
        "2960-24TT",
        "PC-PT",
    }
    assert catalog.data["filter"] is None

    filtered = asyncio.run(service.get_catalog("2911"))
    assert filtered.data is not None
    assert [device["model"] for device in filtered.data["devices"]] == ["2911"]
    assert filtered.data["filter"] == "2911"


def test_create_workspace_and_get_topology(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path)
    created = asyncio.run(service.create_workspace("lab1", "Laboratorio 1"))
    assert created.ok
    assert created.revision == 0
    assert created.data is not None
    assert created.data["stage"] == WorkspaceStage.DRAFT.value

    fetched = asyncio.run(service.get_topology("lab1"))
    assert fetched.ok
    assert fetched.data is not None
    assert fetched.data["workspace_id"] == "lab1"
    assert fetched.data["plan"] is None
    assert fetched.data["journal"] == []
    assert fetched.data["topology"]["meta"]["name"] == "Laboratorio 1"

    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.create_workspace("lab1", "Otro"))
    assert excinfo.value.code is ErrorCode.WORKSPACE_EXISTS

    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.get_topology("missing"))
    assert excinfo.value.code is ErrorCode.WORKSPACE_NOT_FOUND


def test_upserts_validate_revisions_and_merge(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path)
    asyncio.run(service.create_workspace("lab1", "Uno"))

    first = asyncio.run(service.upsert_devices("lab1", 0, [ROUTER]))
    assert first.ok
    assert first.revision == 1
    assert first.data is not None
    assert first.data["changed"] is True

    # La revisión obsoleta lanza error controlado sin modificar el workspace.
    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.upsert_devices("lab1", 0, [PC]))
    assert excinfo.value.code is ErrorCode.REVISION_CONFLICT
    assert asyncio.run(service.get_topology("lab1")).data["revision"] == 1

    same_again = asyncio.run(service.upsert_devices("lab1", 1, [ROUTER]))
    assert same_again.ok
    assert same_again.revision == 1
    assert same_again.data is not None
    assert same_again.data["changed"] is False

    added = asyncio.run(service.upsert_devices("lab1", 1, [PC]))
    assert added.revision == 2

    updated = asyncio.run(
        service.upsert_devices(
            "lab1",
            2,
            [ROUTER.model_copy(update={"x": 150})],
        )
    )
    assert updated.revision == 3

    topology = asyncio.run(service.get_topology("lab1")).data["topology"]
    assert [device["id"] for device in topology["devices"]] == ["r1", "pc1"]
    assert topology["devices"][0]["position"]["x"] == 150

    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.upsert_devices("lab1", 3, []))
    assert excinfo.value.code is ErrorCode.INVALID_INPUT

    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.upsert_devices("lab1", 3, [ROUTER, ROUTER]))
    assert excinfo.value.code is ErrorCode.INVALID_INPUT

    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(
            service.upsert_devices(
                "lab1",
                3,
                [ROUTER.model_copy(update={"id": "INVALID ID"})],
            )
        )
    assert excinfo.value.code is ErrorCode.INVALID_INPUT


def test_upsert_links_and_interfaces_sections(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path)
    asyncio.run(service.create_workspace("lab1", "Uno"))
    asyncio.run(service.upsert_devices("lab1", 0, [ROUTER, PC]))

    links = asyncio.run(service.upsert_links("lab1", 1, [LINK]))
    assert links.ok
    assert links.revision == 2

    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.upsert_links("lab1", 2, []))
    assert excinfo.value.code is ErrorCode.INVALID_INPUT

    updated_link = asyncio.run(
        service.upsert_links(
            "lab1",
            2,
            [LINK.model_copy(update={"cable": CableType.CROSS_OVER})],
        )
    )
    assert updated_link.revision == 3

    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(
            service.upsert_vlans_and_interfaces(
                "lab1",
                3,
                vlans=[],
                subnets=[],
                interfaces=[],
                end_devices=[],
            )
        )
    assert excinfo.value.code is ErrorCode.INVALID_INPUT

    configured = asyncio.run(
        service.upsert_vlans_and_interfaces(
            "lab1",
            3,
            vlans=[],
            subnets=[SUBNET],
            interfaces=[ROUTER_INTERFACE],
            end_devices=[END_DEVICE],
        )
    )
    assert configured.ok
    assert configured.revision == 4
    topology = asyncio.run(service.get_topology("lab1")).data["topology"]
    assert topology["links"][0]["cable"] == "cross_over"
    assert topology["subnets"][0]["id"] == "lan"
    assert topology["interfaces"][0]["description"] == "Enlace a PC1"
    assert topology["end_devices"][0]["mode"] == "static"

    # Repetir la misma configuración no cambia la revisión.
    repeated = asyncio.run(
        service.upsert_vlans_and_interfaces(
            "lab1",
            4,
            vlans=[],
            subnets=[SUBNET],
            interfaces=[ROUTER_INTERFACE],
            end_devices=[END_DEVICE],
        )
    )
    assert repeated.ok
    assert repeated.revision == 4
    assert repeated.data is not None
    assert repeated.data["changed"] is False


def test_validate_topology_reports_findings_and_marks_stage(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path)
    asyncio.run(service.create_workspace("lab1", "Uno"))
    asyncio.run(
        service.upsert_devices(
            "lab1",
            0,
            [ROUTER.model_copy(update={"model": "NO-EXISTE"})],
        )
    )

    invalid = asyncio.run(service.validate_topology("lab1"))
    assert not invalid.ok
    assert invalid.error_code is ErrorCode.INVALID_IR
    assert invalid.revision == 1
    assert invalid.data is not None
    assert invalid.data["valid"] is False
    assert invalid.data["blocking"] >= 1
    assert any(
        finding["code"] == ErrorCode.MODEL_NOT_FOUND.value for finding in invalid.data["findings"]
    )
    assert asyncio.run(service.get_topology("lab1")).data["stage"] == "draft"

    asyncio.run(service.upsert_devices("lab1", 1, [ROUTER]))
    valid = asyncio.run(service.validate_topology("lab1"))
    assert valid.ok
    assert valid.data is not None
    assert valid.data["valid"] is True
    assert valid.data["blocking"] == 0
    assert asyncio.run(service.get_topology("lab1")).data["stage"] == "validated"


def test_full_flow_plan_apply_readback_and_idempotent_reapply(tmp_path: Path) -> None:
    service, driver = make_service(tmp_path)
    revision = setup_minimal_topology(service)
    plan = asyncio.run(service.plan_changes("lab1", revision))
    assert plan.ok
    assert plan.revision == 3
    assert plan.data is not None
    plan_id = plan.data["plan_id"]
    assert plan_id.startswith("plan-")
    assert plan.data["no_changes"] is False
    assert plan.data["diff"]["devices_to_create"] == ["R1", "PC1"]
    assert plan.data["base_revision"] == 3
    assert plan.data["steps"]
    assert plan.data["risks"]
    assert plan.data["stage"] == WorkspaceStage.PLANNED.value
    assert asyncio.run(service.get_topology("lab1")).data["plan"]["plan_id"] == plan_id

    applied = asyncio.run(service.apply_plan("lab1", 3, plan_id))
    assert applied.ok
    assert applied.revision == 4
    assert applied.data is not None
    assert applied.data["already_applied"] is False
    assert applied.data["stage"] == WorkspaceStage.APPLIED.value
    assert applied.data["applied_steps"] == [step["id"] for step in plan.data["steps"]]
    observed = applied.data["observed"]
    assert len(observed["devices"]) == 2
    assert len(observed["links"]) == 1

    # Repetir apply_plan sobre el plan completado no duplica pasos ni cambia la revisión.
    replay = asyncio.run(service.apply_plan("lab1", 4, plan_id))
    assert replay.ok
    assert replay.revision == 4
    assert replay.data["already_applied"] is True
    assert replay.data["applied_steps"] == applied.data["applied_steps"]

    replay_old_revision = asyncio.run(service.apply_plan("lab1", 3, plan_id))
    assert replay_old_revision.ok
    assert replay_old_revision.data["already_applied"] is True

    state = asyncio.run(driver.read_state())
    assert [device.name for device in state.devices] == ["PC1", "R1"]
    assert len(state.links) == 1
    assert len(state.devices) == 2

    # Replanificar contra el estado leído de vuelta no encuentra cambios.
    replan = asyncio.run(service.plan_changes("lab1", 4))
    assert replan.ok
    assert replan.data is not None
    assert replan.data["no_changes"] is True
    assert replan.data["steps"] == []
    assert replan.data["risks"] == []


def test_plan_requires_valid_topology_and_current_revision(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path)
    asyncio.run(service.create_workspace("lab1", "Uno"))
    asyncio.run(
        service.upsert_devices(
            "lab1",
            0,
            [ROUTER.model_copy(update={"model": "NO-EXISTE"})],
        )
    )
    invalid = asyncio.run(service.plan_changes("lab1", 1))
    assert not invalid.ok
    assert invalid.error_code is ErrorCode.INVALID_IR
    assert invalid.data is not None
    assert invalid.data["valid"] is False

    asyncio.run(service.upsert_devices("lab1", 1, [ROUTER]))
    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.plan_changes("lab1", 1))
    assert excinfo.value.code is ErrorCode.REVISION_CONFLICT
    assert asyncio.run(service.get_topology("lab1")).data["plan"] is None


def test_topology_edit_invalidates_plan(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path)
    revision = setup_minimal_topology(service)
    plan = asyncio.run(service.plan_changes("lab1", revision))
    plan_id = plan.data["plan_id"]

    edited = asyncio.run(
        service.upsert_devices(
            "lab1",
            revision,
            [ROUTER.model_copy(update={"x": 999})],
        )
    )
    assert edited.ok
    assert edited.revision == revision + 1
    assert edited.data is not None
    assert edited.data["stage"] == WorkspaceStage.DRAFT.value

    fetched = asyncio.run(service.get_topology("lab1"))
    assert fetched.data["plan"] is None

    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.apply_plan("lab1", revision + 1, plan_id))
    assert excinfo.value.code is ErrorCode.PLAN_NOT_FOUND


def test_wrong_plan_id_and_stale_plan_after_drift(tmp_path: Path) -> None:
    service, driver = make_service(tmp_path)
    revision = setup_minimal_topology(service)
    plan = asyncio.run(service.plan_changes("lab1", revision))
    plan_id = plan.data["plan_id"]

    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.apply_plan("lab1", revision, "plan-0000000000000000"))
    assert excinfo.value.code is ErrorCode.PLAN_CONFLICT

    # Simula drift: alguien crea un equipo directamente en PT tras planificar.
    drift = asyncio.run(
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
    assert drift.ok

    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.apply_plan("lab1", revision, plan_id))
    assert excinfo.value.code is ErrorCode.PLAN_STALE
    stored = asyncio.run(service.get_topology("lab1"))
    assert stored.data["plan"]["status"] == PlanStatus.STALE.value
    assert stored.data["stage"] == WorkspaceStage.PLANNED.value

    # El plan obsoleto sigue rechazándose y no hay efectos laterales.
    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.apply_plan("lab1", revision, plan_id))
    assert excinfo.value.code is ErrorCode.PLAN_STALE


def test_apply_requires_current_revision(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path)
    revision = setup_minimal_topology(service)
    plan = asyncio.run(service.plan_changes("lab1", revision))
    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.apply_plan("lab1", revision + 5, plan.data["plan_id"]))
    assert excinfo.value.code is ErrorCode.REVISION_CONFLICT


class _FailOnIosDriver(OfflineDriver):
    def __init__(self) -> None:
        super().__init__()
        self.fail_ios = True

    async def apply_step(self, step: PlanStep) -> StepOutcome:
        if isinstance(step, ConfigureIosStep) and self.fail_ios:
            return StepOutcome(
                step_id=step.id,
                ok=False,
                error_code=ErrorCode.COMMAND_REJECTED,
                message="IOS rechazó el comando",
            )
        return await super().apply_step(step)


def test_apply_failure_records_journal_and_allows_replan(tmp_path: Path) -> None:
    driver = _FailOnIosDriver()
    service, _ = make_service(tmp_path, driver)
    revision = setup_minimal_topology(service)
    plan = asyncio.run(service.plan_changes("lab1", revision))
    plan_id = plan.data["plan_id"]

    failed = asyncio.run(service.apply_plan("lab1", revision, plan_id))
    assert not failed.ok
    assert failed.error_code is ErrorCode.PARTIALLY_APPLIED
    assert failed.revision == revision
    assert failed.data is not None
    assert failed.data["stage"] == WorkspaceStage.PARTIALLY_APPLIED.value
    assert failed.data["failed_step"]["op"] == "configure_ios"
    assert failed.data["failed_step"]["error_code"] == ErrorCode.COMMAND_REJECTED.value
    applied_steps = failed.data["applied_steps"]
    assert applied_steps
    failed_step_id = failed.data["failed_step"]["step_id"]
    assert failed_step_id not in applied_steps

    stored = asyncio.run(service.get_topology("lab1"))
    assert stored.data["stage"] == WorkspaceStage.PARTIALLY_APPLIED.value
    assert stored.data["plan"]["status"] == PlanStatus.FAILED.value
    assert stored.data["journal"][-1]["ok"] is False
    assert stored.data["journal"][-1]["error_code"] == "COMMAND_REJECTED"

    # El mismo plan no se puede reaplicar.
    with pytest.raises(PtMcpError) as excinfo:
        asyncio.run(service.apply_plan("lab1", revision, plan_id))
    assert excinfo.value.code is ErrorCode.PLAN_STALE

    # Un plan nuevo contra el estado leído de vuelta no repite lo ya aplicado.
    replanned = asyncio.run(service.plan_changes("lab1", revision))
    assert replanned.ok
    new_plan_id = replanned.data["plan_id"]
    assert new_plan_id != plan_id
    new_ops = [step["op"] for step in replanned.data["steps"]]
    assert "create_device" not in new_ops
    assert "create_link" not in new_ops
    assert "configure_ios" in new_ops

    # Reparado el driver, el nuevo plan termina y sube la revisión.
    driver.fail_ios = False
    done = asyncio.run(service.apply_plan("lab1", revision, new_plan_id))
    assert done.ok
    assert done.revision == revision + 1
    assert asyncio.run(service.get_topology("lab1")).data["stage"] == "applied"


def test_apply_lock_rejects_concurrent_apply(tmp_path: Path) -> None:
    class _BlockingDriver(OfflineDriver):
        def __init__(self) -> None:
            super().__init__()
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def apply_step(self, step: PlanStep) -> StepOutcome:
            self.started.set()
            await self.release.wait()
            return await super().apply_step(step)

    async def exercise() -> None:
        driver = _BlockingDriver()
        service, _ = make_service(tmp_path, driver)
        await service.create_workspace("lab1", "Uno")
        await service.upsert_devices("lab1", 0, [ROUTER])
        plan = await service.plan_changes("lab1", 1)
        plan_id = plan.data["plan_id"]
        first = asyncio.create_task(service.apply_plan("lab1", 1, plan_id))
        await driver.started.wait()
        with pytest.raises(PtMcpError) as excinfo:
            await service.apply_plan("lab1", 1, plan_id)
        assert excinfo.value.code is ErrorCode.APPLY_IN_PROGRESS
        driver.release.set()
        result = await first
        assert result.ok
        assert result.revision == 2

    asyncio.run(exercise())
