from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from pt_mcp.network_core.compiler import CompiledPlan, PlanDiff
from pt_mcp.network_core.driver import (
    CreateDeviceStep,
    SaveLabStep,
    StepOutcome,
)
from pt_mcp.network_core.errors import ErrorCode, PtMcpError
from pt_mcp.network_core.ir import DeviceRole, Meta, TopologyIR
from pt_mcp.network_core.workspace import (
    PlanStatus,
    Workspace,
    WorkspaceStage,
    attach_plan,
    compute_plan_id,
    create_workspace,
    mark_applied,
    mark_applying,
    mark_plan_stale,
    mark_validated,
    record_outcome,
    replace_topology,
    require_plan,
    require_plan_current,
    topology_fingerprint,
)

BASE_IR: dict[str, object] = {
    "meta": {"name": "Corte mínimo"},
    "devices": [
        {
            "id": "r1",
            "name": "R1",
            "model": "2911",
            "role": "router",
            "position": {"x": 100, "y": 100},
        }
    ],
}

DEVICE_STEP = CreateDeviceStep(
    id="s01-dev-r1",
    description="Crear R1",
    device_name="R1",
    model="2911",
    role=DeviceRole.ROUTER,
    x=100,
    y=100,
)
SAVE_STEP = SaveLabStep(id="s02-save-lab")


def topology() -> TopologyIR:
    return TopologyIR.model_validate(copy.deepcopy(BASE_IR))


def compiled() -> CompiledPlan:
    return CompiledPlan(
        steps=(DEVICE_STEP, SAVE_STEP),
        diff=PlanDiff(devices_to_create=("R1",)),
        risks=("Catálogo sin verificar",),
    )


def workspace() -> Workspace:
    return create_workspace("lab1", "Laboratorio 1", topology())


def test_create_workspace_defaults() -> None:
    ws = workspace()
    assert ws.workspace_id == "lab1"
    assert ws.name == "Laboratorio 1"
    assert ws.revision == 0
    assert ws.stage is WorkspaceStage.DRAFT
    assert ws.plan is None
    assert ws.journal == ()
    assert ws.topology.meta.name == "Corte mínimo"

    empty = create_workspace("lab2", "Vacío")
    assert empty.topology.meta.name == "Vacío"
    assert empty.topology.devices == ()
    assert empty.revision == 0


def test_workspace_id_is_a_slug() -> None:
    with pytest.raises(ValidationError):
        create_workspace("Lab 1", "Nombre")


def test_fingerprint_is_stable_and_sensitive_to_changes() -> None:
    first = topology_fingerprint(topology())
    reordered = TopologyIR.model_validate(
        {"devices": copy.deepcopy(BASE_IR["devices"]), "meta": {"name": "Corte mínimo"}}
    )
    assert topology_fingerprint(reordered) == first
    changed = topology().model_copy(
        update={"meta": Meta(name="Otro nombre")},
    )
    assert topology_fingerprint(changed) != first
    assert len(first) == 64


def test_attach_plan_and_deterministic_plan_id() -> None:
    ws = workspace()
    attached = attach_plan(ws, compiled(), pt_fingerprint="a" * 64)
    assert attached.stage is WorkspaceStage.PLANNED
    assert attached.plan is not None
    plan = attached.plan
    assert plan.plan_id.startswith("plan-")
    assert plan.base_revision == 0
    assert plan.pt_fingerprint == "a" * 64
    assert plan.topology_fingerprint == topology_fingerprint(ws.topology)
    assert plan.steps == (DEVICE_STEP, SAVE_STEP)
    assert plan.diff.devices_to_create == ("R1",)
    assert plan.risks == ("Catálogo sin verificar",)
    assert plan.status is PlanStatus.PENDING
    assert plan.has_state_changes

    again = attach_plan(ws, compiled(), pt_fingerprint="a" * 64)
    assert again.plan is not None
    assert again.plan.plan_id == plan.plan_id

    other_pt = attach_plan(ws, compiled(), pt_fingerprint="b" * 64)
    assert other_pt.plan is not None
    assert other_pt.plan.plan_id != plan.plan_id

    save_only = CompiledPlan(steps=(SAVE_STEP,), diff=PlanDiff())
    save_plan = attach_plan(ws, save_only, pt_fingerprint="a" * 64)
    assert save_plan.plan is not None
    assert not save_plan.plan.has_state_changes
    assert (
        compute_plan_id(
            base_revision=0,
            topology_fingerprint=topology_fingerprint(ws.topology),
            pt_fingerprint="a" * 64,
            steps=(DEVICE_STEP, SAVE_STEP),
        )
        == plan.plan_id
    )


def test_replace_topology_invalidates_plan_and_bumps_revision() -> None:
    ws = attach_plan(workspace(), compiled(), pt_fingerprint="a" * 64)
    assert ws.revision == 0
    updated = replace_topology(ws, topology().model_copy(update={"meta": Meta(name="Nuevo")}))
    assert updated.revision == 1
    assert updated.stage is WorkspaceStage.DRAFT
    assert updated.plan is None
    assert updated.journal == ()


def test_mark_validated_only_moves_from_unplanned_stages() -> None:
    ws = workspace()
    validated = mark_validated(ws)
    assert validated.stage is WorkspaceStage.VALIDATED
    planned = attach_plan(validated, compiled(), pt_fingerprint="a" * 64)
    assert mark_validated(planned).stage is WorkspaceStage.PLANNED
    applied = mark_applied(
        record_outcome(
            mark_applying(planned), DEVICE_STEP, StepOutcome(step_id=DEVICE_STEP.id, ok=True)
        )
    )
    assert mark_validated(applied).stage is WorkspaceStage.APPLIED


def test_successful_apply_lifecycle() -> None:
    planned = attach_plan(workspace(), compiled(), pt_fingerprint="a" * 64)
    applying = mark_applying(planned)
    assert applying.stage is WorkspaceStage.APPLYING
    assert applying.journal == ()

    after_first = record_outcome(
        applying, DEVICE_STEP, StepOutcome(step_id=DEVICE_STEP.id, ok=True)
    )
    assert after_first.stage is WorkspaceStage.APPLYING
    assert len(after_first.journal) == 1
    assert after_first.journal[0].op.value == "create_device"

    after_second = record_outcome(
        after_first, SAVE_STEP, StepOutcome(step_id=SAVE_STEP.id, ok=True)
    )
    applied = mark_applied(after_second)
    assert applied.stage is WorkspaceStage.APPLIED
    assert applied.revision == 1
    assert applied.plan is not None
    assert applied.plan.status is PlanStatus.APPLIED
    assert [entry.step_id for entry in applied.journal] == ["s01-dev-r1", "s02-save-lab"]


def test_save_only_plan_does_not_bump_revision() -> None:
    planned = attach_plan(
        workspace(),
        CompiledPlan(steps=(SAVE_STEP,), diff=PlanDiff()),
        pt_fingerprint="a" * 64,
    )
    outcome = StepOutcome(step_id=SAVE_STEP.id, ok=True)
    applied = mark_applied(record_outcome(mark_applying(planned), SAVE_STEP, outcome))
    assert applied.revision == 0
    assert applied.plan is not None
    assert applied.plan.status is PlanStatus.APPLIED


def test_failed_apply_marks_failed_or_partially_applied() -> None:
    planned = attach_plan(workspace(), compiled(), pt_fingerprint="a" * 64)
    applying = mark_applying(planned)
    failure = StepOutcome(
        step_id=DEVICE_STEP.id,
        ok=False,
        error_code=ErrorCode.APPLY_FAILED,
        message="PT rechazó el paso",
    )
    failed = record_outcome(applying, DEVICE_STEP, failure)
    assert failed.stage is WorkspaceStage.FAILED
    assert failed.revision == 0
    assert failed.plan is not None
    assert failed.plan.status is PlanStatus.FAILED
    assert failed.journal[0].error_code is ErrorCode.APPLY_FAILED

    success = StepOutcome(step_id=DEVICE_STEP.id, ok=True)
    after_success = record_outcome(applying, DEVICE_STEP, success)
    partial = record_outcome(
        after_success,
        SAVE_STEP,
        StepOutcome(
            step_id=SAVE_STEP.id,
            ok=False,
            error_code=ErrorCode.APPLY_FAILED,
        ),
    )
    assert partial.stage is WorkspaceStage.PARTIALLY_APPLIED
    assert partial.revision == 0
    assert partial.plan is not None
    assert partial.plan.status is PlanStatus.FAILED


def test_require_plan_errors() -> None:
    ws = workspace()
    with pytest.raises(PtMcpError) as excinfo:
        require_plan(ws, "plan-0000000000000000")
    assert excinfo.value.code is ErrorCode.PLAN_NOT_FOUND

    planned = attach_plan(ws, compiled(), pt_fingerprint="a" * 64)
    with pytest.raises(PtMcpError) as excinfo:
        require_plan(planned, "plan-0000000000000000")
    assert excinfo.value.code is ErrorCode.PLAN_CONFLICT
    assert planned.plan is not None
    assert require_plan(planned, planned.plan.plan_id) == planned.plan


def test_require_plan_current_detects_drift_and_ir_change() -> None:
    planned = attach_plan(workspace(), compiled(), pt_fingerprint="a" * 64)
    assert planned.plan is not None
    require_plan_current(planned, planned.plan, current_pt_fingerprint="a" * 64)

    with pytest.raises(PtMcpError) as excinfo:
        require_plan_current(planned, planned.plan, current_pt_fingerprint="b" * 64)
    assert excinfo.value.code is ErrorCode.PLAN_STALE

    changed_ir = replace_topology(planned, topology().model_copy(update={"meta": Meta(name="X")}))
    changed_ir = changed_ir.model_copy(update={"plan": planned.plan})
    with pytest.raises(PtMcpError) as excinfo:
        require_plan_current(changed_ir, planned.plan, current_pt_fingerprint="a" * 64)
    assert excinfo.value.code is ErrorCode.PLAN_STALE


def test_mark_plan_stale_and_roundtrip_json() -> None:
    planned = attach_plan(workspace(), compiled(), pt_fingerprint="a" * 64)
    stale = mark_plan_stale(planned)
    assert stale.plan is not None
    assert stale.plan.status is PlanStatus.STALE
    assert mark_plan_stale(workspace()).plan is None

    restored = Workspace.model_validate_json(planned.model_dump_json())
    assert restored == planned
    assert restored.plan is not None
    assert restored.plan.steps == planned.plan.steps
