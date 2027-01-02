"""Estado de trabajo y transiciones puras del ciclo ``draft → … → verified``.

Este módulo no hace E/S: define el modelo persistible de un workspace, el
registro de planes y las funciones deterministas que aplican el ciclo de vida.
La persistencia atómica en disco y el lock de aplicación viven en el servidor.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from enum import StrEnum
from hashlib import sha256
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from pt_mcp.network_core.compiler import CompiledPlan, PlanDiff
from pt_mcp.network_core.driver import (
    PlanStep,
    StepId,
    StepOp,
    StepOutcome,
    dump_plan_step,
)
from pt_mcp.network_core.errors import ErrorCode, PtMcpError
from pt_mcp.network_core.ir import IdPattern, Meta, SafeText, TopologyIR

STRICT_MODEL = ConfigDict(extra="forbid", frozen=True)

WorkspaceId = Annotated[str, StringConstraints(pattern=IdPattern)]
PlanId = Annotated[str, StringConstraints(pattern=r"^plan-[a-f0-9]{16}$")]


class WorkspaceStage(StrEnum):
    DRAFT = "draft"
    VALIDATED = "validated"
    PLANNED = "planned"
    APPLYING = "applying"
    APPLIED = "applied"
    VERIFIED = "verified"
    FAILED = "failed"
    PARTIALLY_APPLIED = "partially_applied"


class PlanStatus(StrEnum):
    PENDING = "pending"
    APPLIED = "applied"
    FAILED = "failed"
    STALE = "stale"


class PlanRecord(BaseModel):
    """Plan emitido para un estado concreto del IR y de Packet Tracer."""

    model_config = STRICT_MODEL

    plan_id: PlanId
    base_revision: int = Field(ge=0)
    topology_fingerprint: str = Field(min_length=64, max_length=64)
    pt_fingerprint: str = Field(min_length=64, max_length=64)
    steps: tuple[PlanStep, ...] = ()
    diff: PlanDiff = Field(default_factory=PlanDiff)
    risks: tuple[str, ...] = ()
    status: PlanStatus = PlanStatus.PENDING

    @property
    def has_state_changes(self) -> bool:
        return any(step.op is not StepOp.SAVE_LAB for step in self.steps)


class JournalEntry(BaseModel):
    """Resultado registrado de un paso del plan."""

    model_config = STRICT_MODEL

    step_id: StepId
    op: StepOp
    ok: bool
    error_code: ErrorCode | None = None
    message: str | None = Field(default=None, max_length=2000)

    @classmethod
    def from_outcome(cls, step: PlanStep, outcome: StepOutcome) -> JournalEntry:
        return cls(
            step_id=outcome.step_id,
            op=step.op,
            ok=outcome.ok,
            error_code=outcome.error_code,
            message=outcome.message,
        )


class Workspace(BaseModel):
    """Unidad de trabajo persistida por el servidor."""

    model_config = STRICT_MODEL

    workspace_id: WorkspaceId
    name: SafeText
    revision: int = Field(default=0, ge=0)
    stage: WorkspaceStage = WorkspaceStage.DRAFT
    topology: TopologyIR
    plan: PlanRecord | None = None
    journal: tuple[JournalEntry, ...] = ()


def topology_fingerprint(topology: TopologyIR) -> str:
    """SHA-256 canónico del IR (independiente del orden de claves)."""
    canonical = json.dumps(
        topology.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def compute_plan_id(
    *,
    base_revision: int,
    topology_fingerprint: str,
    pt_fingerprint: str,
    steps: Iterable[PlanStep],
) -> str:
    """ID determinista del plan a partir de sus entradas y pasos."""
    canonical = {
        "base_revision": base_revision,
        "topology_fingerprint": topology_fingerprint,
        "pt_fingerprint": pt_fingerprint,
        "steps": [json.loads(dump_plan_step(step)) for step in steps],
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"plan-{sha256(blob.encode('utf-8')).hexdigest()[:16]}"


def create_workspace(workspace_id: str, name: str, topology: TopologyIR | None = None) -> Workspace:
    """Crea un workspace en ``draft`` con revisión 0."""
    initial = topology if topology is not None else TopologyIR(meta=Meta(name=name))
    return Workspace(
        workspace_id=workspace_id,
        name=name,
        revision=0,
        stage=WorkspaceStage.DRAFT,
        topology=initial,
    )


def replace_topology(workspace: Workspace, topology: TopologyIR) -> Workspace:
    """Sustituye el IR: incrementa la revisión e invalida cualquier plan."""
    return workspace.model_copy(
        update={
            "topology": topology,
            "revision": workspace.revision + 1,
            "stage": WorkspaceStage.DRAFT,
            "plan": None,
            "journal": (),
        }
    )


def mark_validated(workspace: Workspace) -> Workspace:
    """Avanza a ``validated`` si el ciclo aún no había planificado o aplicado."""
    if workspace.stage in (
        WorkspaceStage.DRAFT,
        WorkspaceStage.VALIDATED,
        WorkspaceStage.FAILED,
        WorkspaceStage.PARTIALLY_APPLIED,
    ):
        return workspace.model_copy(update={"stage": WorkspaceStage.VALIDATED})
    return workspace


def attach_plan(
    workspace: Workspace,
    compiled: CompiledPlan,
    *,
    pt_fingerprint: str,
) -> Workspace:
    """Registra un plan nuevo en estado ``planned`` y reinicia el journal."""
    ir_fingerprint = topology_fingerprint(workspace.topology)
    plan_id = compute_plan_id(
        base_revision=workspace.revision,
        topology_fingerprint=ir_fingerprint,
        pt_fingerprint=pt_fingerprint,
        steps=compiled.steps,
    )
    record = PlanRecord(
        plan_id=plan_id,
        base_revision=workspace.revision,
        topology_fingerprint=ir_fingerprint,
        pt_fingerprint=pt_fingerprint,
        steps=compiled.steps,
        diff=compiled.diff,
        risks=compiled.risks,
    )
    return workspace.model_copy(
        update={
            "stage": WorkspaceStage.PLANNED,
            "plan": record,
            "journal": (),
        }
    )


def mark_plan_stale(workspace: Workspace) -> Workspace:
    if workspace.plan is None:
        return workspace
    return workspace.model_copy(
        update={"plan": workspace.plan.model_copy(update={"status": PlanStatus.STALE})}
    )


def mark_applying(workspace: Workspace) -> Workspace:
    if workspace.plan is None:
        raise PtMcpError(ErrorCode.PLAN_NOT_FOUND, "No hay plan que aplicar")
    return workspace.model_copy(
        update={
            "stage": WorkspaceStage.APPLYING,
            "journal": (),
        }
    )


def record_outcome(workspace: Workspace, step: PlanStep, outcome: StepOutcome) -> Workspace:
    """Añade un resultado al journal y actualiza el estado si el paso falla."""
    entry = JournalEntry.from_outcome(step, outcome)
    journal = (*workspace.journal, entry)
    plan = workspace.plan
    if outcome.ok:
        return workspace.model_copy(update={"journal": journal})
    any_applied = any(previous.ok for previous in journal)
    stage = WorkspaceStage.PARTIALLY_APPLIED if any_applied else WorkspaceStage.FAILED
    updates: dict[str, object] = {"journal": journal, "stage": stage}
    if plan is not None:
        updates["plan"] = plan.model_copy(update={"status": PlanStatus.FAILED})
    return workspace.model_copy(update=updates)


def mark_applied(workspace: Workspace) -> Workspace:
    """Cierra la aplicación: ``applied`` y revisión +1 si hubo cambios reales."""
    plan = workspace.plan
    if plan is None:
        raise PtMcpError(ErrorCode.PLAN_NOT_FOUND, "No hay plan que aplicar")
    bumped = workspace.revision + 1 if plan.has_state_changes else workspace.revision
    return workspace.model_copy(
        update={
            "stage": WorkspaceStage.APPLIED,
            "revision": bumped,
            "plan": plan.model_copy(update={"status": PlanStatus.APPLIED}),
        }
    )


def require_plan(workspace: Workspace, plan_id: str) -> PlanRecord:
    """Comprueba que ``plan_id`` es el plan vigente del workspace."""
    plan = workspace.plan
    if plan is None:
        raise PtMcpError(
            ErrorCode.PLAN_NOT_FOUND,
            "El workspace no tiene un plan vigente",
            suggested_fix="Ejecuta plan_changes para generar uno nuevo.",
        )
    if plan.plan_id != plan_id:
        raise PtMcpError(
            ErrorCode.PLAN_CONFLICT,
            f"El plan {plan_id} no es el plan vigente del workspace",
            suggested_fix=f"Usa el plan vigente {plan.plan_id} o ejecuta plan_changes.",
        )
    return plan


def require_plan_current(
    workspace: Workspace,
    plan: PlanRecord,
    *,
    current_pt_fingerprint: str,
) -> None:
    """Verifica que el IR y el estado real de PT siguen siendo los del plan."""
    if plan.topology_fingerprint != topology_fingerprint(workspace.topology):
        raise PtMcpError(
            ErrorCode.PLAN_STALE,
            "El IR cambió después de planificar",
            suggested_fix="Ejecuta plan_changes de nuevo.",
        )
    if plan.pt_fingerprint != current_pt_fingerprint:
        raise PtMcpError(
            ErrorCode.PLAN_STALE,
            "El estado de Packet Tracer cambió después de planificar (drift)",
            suggested_fix="Ejecuta plan_changes de nuevo para recalcular el plan.",
        )
