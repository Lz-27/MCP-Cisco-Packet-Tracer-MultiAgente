"""Servicio de aplicación: orquesta driver, validación, compilación y estado.

El adaptador MCP llama a estos métodos; aquí no se conoce el protocolo MCP.
Todas las respuestas usan el sobre uniforme ``ToolResponse``. Las escrituras
exigen ``expected_revision`` y la aplicación de planes está serializada por un
lock por proceso.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from pt_mcp.mcp_server.schemas import (
    DeviceInput,
    EndDeviceInput,
    InterfaceInput,
    LinkInput,
    SubnetInput,
    VlanInput,
)
from pt_mcp.mcp_server.store import WorkspaceStore
from pt_mcp.network_core.compiler import compile_plan, summarize_observed
from pt_mcp.network_core.driver import PTDriver, StepOutcome, dump_plan_step
from pt_mcp.network_core.errors import ErrorCode, Finding, PtMcpError, Severity
from pt_mcp.network_core.ir import (
    Device,
    EndDevice,
    Interface,
    Link,
    Subnet,
    TopologyIR,
    Vlan,
)
from pt_mcp.network_core.responses import ToolResponse
from pt_mcp.network_core.validation import blocking_findings
from pt_mcp.network_core.validation import validate_topology as validate_ir
from pt_mcp.network_core.workspace import (
    PlanRecord,
    PlanStatus,
    Workspace,
    WorkspaceStage,
    attach_plan,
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

_WARNINGS_NOTE = "Los hallazgos bloqueantes impiden planificar hasta corregir el IR."


def _parse_ir[T](validator: Callable[[Any], T], payload: dict[str, Any], location: str) -> T:
    try:
        return validator(payload)
    except ValidationError as exc:
        first = exc.errors()[0]
        parts = [str(part) for part in first.get("loc", ())]
        field = ".".join(parts)
        where = f"{location}.{field}" if field else location
        raise PtMcpError(
            ErrorCode.INVALID_INPUT,
            f"Valor inválido en {where}: {first.get('msg', 'error de validación')}",
            location=where,
            suggested_fix="Corrige el campo indicado y vuelve a intentar.",
        ) from exc


def _to_device(item: DeviceInput, index: int) -> Device:
    return _parse_ir(
        Device.model_validate,
        {
            "id": item.id,
            "name": item.name,
            "model": item.model,
            "role": item.role,
            "position": {"x": item.x, "y": item.y},
        },
        f"devices[{index}]",
    )


def _to_link(item: LinkInput, index: int) -> Link:
    return _parse_ir(
        Link.model_validate,
        {
            "id": item.id,
            "endpoint_a": {"device": item.a_device, "port": item.a_port},
            "endpoint_b": {"device": item.b_device, "port": item.b_port},
            "cable": item.cable,
        },
        f"links[{index}]",
    )


def _to_vlan(item: VlanInput, index: int) -> Vlan:
    return _parse_ir(
        Vlan.model_validate,
        {"vlan_id": item.vlan_id, "name": item.name, "purpose": item.purpose},
        f"vlans[{index}]",
    )


def _to_subnet(item: SubnetInput, index: int) -> Subnet:
    return _parse_ir(
        Subnet.model_validate,
        {
            "id": item.id,
            "vlan_id": item.vlan_id or None,
            "purpose": item.purpose,
            "cidr": item.cidr,
            "gateway": item.gateway,
            "required_hosts": item.required_hosts,
        },
        f"subnets[{index}]",
    )


def _to_interface(item: InterfaceInput, index: int) -> Interface:
    return _parse_ir(
        Interface.model_validate,
        {
            "device": item.device,
            "name": item.name,
            "mode": item.mode,
            "ipv4": item.ipv4 or None,
            "vlan": item.vlan or None,
            "allowed_vlans": tuple(item.allowed_vlans),
            "native_vlan": item.native_vlan or None,
            "state": item.state,
            "description": item.description or None,
        },
        f"interfaces[{index}]",
    )


def _to_end_device(item: EndDeviceInput, index: int) -> EndDevice:
    return _parse_ir(
        EndDevice.model_validate,
        {
            "device": item.device,
            "mode": item.mode,
            "ipv4": item.ipv4 or None,
            "gateway": item.gateway or None,
            "dns_servers": tuple(item.dns_servers),
        },
        f"end_devices[{index}]",
    )


def _merge[T](
    existing: tuple[T, ...],
    incoming: list[T],
    key: Callable[[T], Any],
    location: str,
) -> tuple[T, ...]:
    """Upsert por clave que conserva el orden existente y añade lo nuevo al final."""
    seen_incoming: set[Any] = set()
    for item in incoming:
        item_key = key(item)
        if item_key in seen_incoming:
            raise PtMcpError(
                ErrorCode.INVALID_INPUT,
                f"Identificador duplicado en la misma petición de {location}: {item_key!r}",
                location=location,
                suggested_fix="Envía una sola entrada por identificador.",
            )
        seen_incoming.add(item_key)
    by_key = {key(item): item for item in existing}
    for item in incoming:
        by_key[key(item)] = item
    existing_keys = [key(item) for item in existing]
    existing_key_set = set(existing_keys)
    added_keys = [key(item) for item in incoming if key(item) not in existing_key_set]
    return tuple(by_key[item_key] for item_key in (*existing_keys, *added_keys))


class PtMcpService:
    """Operaciones de negocio usadas por las herramientas MCP."""

    def __init__(self, driver: PTDriver, store: WorkspaceStore) -> None:
        self._driver = driver
        self._store = store
        self._apply_lock = asyncio.Lock()

    @property
    def driver(self) -> PTDriver:
        return self._driver

    @property
    def store(self) -> WorkspaceStore:
        return self._store

    # --- Lecturas ------------------------------------------------------------

    async def get_status(self) -> ToolResponse:
        status = await self._driver.get_status()
        data = status.model_dump(mode="json")
        data["workspaces"] = list(self._store.list_ids())
        return ToolResponse.success(data)

    async def get_catalog(self, model: str) -> ToolResponse:
        catalog = await self._driver.get_catalog()
        devices = catalog.filter_devices(model or None)
        data = {
            "filter": model or None,
            "catalog_version": catalog.catalog_version,
            "pt_version": catalog.pt_version,
            "notes": catalog.notes,
            "devices": [device.model_dump(mode="json") for device in devices],
            "cables": [cable.model_dump(mode="json") for cable in catalog.cables],
            "commands": [matrix.model_dump(mode="json") for matrix in catalog.commands],
        }
        return ToolResponse.success(data)

    async def get_topology(self, workspace_id: str) -> ToolResponse:
        workspace = self._store.load(workspace_id)
        plan_summary: dict[str, Any] | None = None
        if workspace.plan is not None:
            plan_summary = {
                "plan_id": workspace.plan.plan_id,
                "status": workspace.plan.status.value,
                "base_revision": workspace.plan.base_revision,
                "step_count": len(workspace.plan.steps),
                "risks": list(workspace.plan.risks),
            }
        data = {
            "workspace_id": workspace.workspace_id,
            "name": workspace.name,
            "revision": workspace.revision,
            "stage": workspace.stage.value,
            "topology": workspace.topology.model_dump(mode="json"),
            "plan": plan_summary,
            "journal": [entry.model_dump(mode="json") for entry in workspace.journal],
        }
        return ToolResponse.success(data, revision=workspace.revision)

    # --- Workspace y edición -------------------------------------------------

    async def create_workspace(self, workspace_id: str, name: str) -> ToolResponse:
        workspace = self._store.create(workspace_id, name)
        data = {
            "workspace_id": workspace.workspace_id,
            "name": workspace.name,
            "revision": workspace.revision,
            "stage": workspace.stage.value,
        }
        return ToolResponse.success(data, revision=workspace.revision)

    async def upsert_devices(
        self,
        workspace_id: str,
        expected_revision: int,
        devices: list[DeviceInput],
    ) -> ToolResponse:
        workspace = self._store.load(workspace_id)
        self._ensure_not_applying(workspace)
        self._require_revision(workspace, expected_revision)
        if not devices:
            raise PtMcpError(
                ErrorCode.INVALID_INPUT,
                "La lista devices está vacía",
                location="devices",
                suggested_fix="Envía al menos un equipo para crear o actualizar.",
            )
        incoming = [_to_device(item, index) for index, item in enumerate(devices)]
        merged = _merge(workspace.topology.devices, incoming, lambda item: item.id, "devices")
        new_topology = workspace.topology.model_copy(update={"devices": merged})
        return self._commit_topology(
            workspace, new_topology, section="devices", upserted=len(incoming)
        )

    async def upsert_links(
        self,
        workspace_id: str,
        expected_revision: int,
        links: list[LinkInput],
    ) -> ToolResponse:
        workspace = self._store.load(workspace_id)
        self._ensure_not_applying(workspace)
        self._require_revision(workspace, expected_revision)
        if not links:
            raise PtMcpError(
                ErrorCode.INVALID_INPUT,
                "La lista links está vacía",
                location="links",
                suggested_fix="Envía al menos un enlace para crear o actualizar.",
            )
        incoming = [_to_link(item, index) for index, item in enumerate(links)]
        merged = _merge(workspace.topology.links, incoming, lambda item: item.id, "links")
        new_topology = workspace.topology.model_copy(update={"links": merged})
        return self._commit_topology(
            workspace, new_topology, section="links", upserted=len(incoming)
        )

    async def upsert_vlans_and_interfaces(
        self,
        workspace_id: str,
        expected_revision: int,
        vlans: list[VlanInput],
        subnets: list[SubnetInput],
        interfaces: list[InterfaceInput],
        end_devices: list[EndDeviceInput],
    ) -> ToolResponse:
        workspace = self._store.load(workspace_id)
        self._ensure_not_applying(workspace)
        self._require_revision(workspace, expected_revision)
        if not (vlans or subnets or interfaces or end_devices):
            raise PtMcpError(
                ErrorCode.INVALID_INPUT,
                "No hay VLANs, subredes, interfaces ni equipos finales que actualizar",
                location="vlans",
                suggested_fix=(
                    "Envía al menos un elemento en vlans, subnets, interfaces o end_devices; "
                    "las listas vacías se admiten como []."
                ),
            )
        updates: dict[str, Any] = {}
        if vlans:
            updates["vlans"] = _merge(
                workspace.topology.vlans,
                [_to_vlan(item, index) for index, item in enumerate(vlans)],
                lambda item: item.vlan_id,
                "vlans",
            )
        if subnets:
            updates["subnets"] = _merge(
                workspace.topology.subnets,
                [_to_subnet(item, index) for index, item in enumerate(subnets)],
                lambda item: item.id,
                "subnets",
            )
        if interfaces:
            updates["interfaces"] = _merge(
                workspace.topology.interfaces,
                [_to_interface(item, index) for index, item in enumerate(interfaces)],
                lambda item: (item.device, item.name),
                "interfaces",
            )
        if end_devices:
            updates["end_devices"] = _merge(
                workspace.topology.end_devices,
                [_to_end_device(item, index) for index, item in enumerate(end_devices)],
                lambda item: item.device,
                "end_devices",
            )
        new_topology = workspace.topology.model_copy(update=updates)
        total = len(vlans) + len(subnets) + len(interfaces) + len(end_devices)
        return self._commit_topology(
            workspace, new_topology, section="vlans_and_interfaces", upserted=total
        )

    # --- Validación, planificación y aplicación ------------------------------

    async def validate_topology(self, workspace_id: str) -> ToolResponse:
        workspace = self._store.load(workspace_id)
        catalog = await self._driver.get_catalog()
        findings = validate_ir(workspace.topology, catalog)
        blocking = blocking_findings(findings)
        if blocking:
            return self._validation_failure(findings, blocking, workspace.revision)
        updated = mark_validated(workspace)
        if updated != workspace:
            self._store.save(updated)
        data = {
            "valid": True,
            "blocking": 0,
            "findings": [finding.model_dump(mode="json") for finding in findings],
        }
        return ToolResponse.success(
            data,
            warnings=self._warnings(findings),
            revision=updated.revision,
        )

    async def plan_changes(self, workspace_id: str, expected_revision: int) -> ToolResponse:
        workspace = self._store.load(workspace_id)
        self._ensure_not_applying(workspace)
        self._require_revision(workspace, expected_revision)
        catalog = await self._driver.get_catalog()
        findings = validate_ir(workspace.topology, catalog)
        blocking = blocking_findings(findings)
        if blocking:
            return self._validation_failure(findings, blocking, workspace.revision)
        observed = await self._driver.read_state()
        compiled = compile_plan(workspace.topology, observed, catalog)
        planned = attach_plan(
            mark_validated(workspace),
            compiled,
            pt_fingerprint=observed.fingerprint(),
        )
        assert planned.plan is not None
        self._store.save(planned)
        data = {
            "plan_id": planned.plan.plan_id,
            "base_revision": planned.plan.base_revision,
            "no_changes": not compiled.steps,
            "diff": compiled.diff.model_dump(mode="json"),
            "risks": list(compiled.risks),
            "steps": [json.loads(dump_plan_step(step)) for step in compiled.steps],
            "stage": planned.stage.value,
            "pt_fingerprint": planned.plan.pt_fingerprint,
        }
        return ToolResponse.success(
            data,
            warnings=self._warnings(findings),
            revision=planned.revision,
        )

    async def apply_plan(
        self,
        workspace_id: str,
        expected_revision: int,
        plan_id: str,
    ) -> ToolResponse:
        workspace = self._store.load(workspace_id)
        plan = workspace.plan
        if plan is not None and plan.plan_id == plan_id and plan.status is PlanStatus.APPLIED:
            if expected_revision not in (workspace.revision, plan.base_revision):
                raise self._revision_conflict(workspace, expected_revision)
            return ToolResponse.success(
                {
                    "plan_id": plan_id,
                    "already_applied": True,
                    "applied_steps": [entry.step_id for entry in workspace.journal if entry.ok],
                    "stage": workspace.stage.value,
                },
                revision=workspace.revision,
            )
        self._ensure_not_applying(workspace)
        self._require_revision(workspace, expected_revision)
        current_plan = require_plan(workspace, plan_id)
        if current_plan.status in (PlanStatus.FAILED, PlanStatus.STALE):
            raise PtMcpError(
                ErrorCode.PLAN_STALE,
                f"El plan {plan_id} no está vigente (estado {current_plan.status.value})",
                suggested_fix="Ejecuta plan_changes para recalcular el plan con el estado actual.",
            )
        if self._apply_lock.locked():
            raise PtMcpError(
                ErrorCode.APPLY_IN_PROGRESS,
                "Ya hay una aplicación en curso en esta instancia",
                suggested_fix="Espera a que termine la aplicación actual y reintenta.",
            )
        async with self._apply_lock:
            return await self._apply_locked(workspace, current_plan)

    async def _apply_locked(self, workspace: Workspace, plan: PlanRecord) -> ToolResponse:
        observed = await self._driver.read_state()
        try:
            require_plan_current(workspace, plan, current_pt_fingerprint=observed.fingerprint())
        except PtMcpError as exc:
            if exc.code is ErrorCode.PLAN_STALE:
                self._store.save(mark_plan_stale(workspace))
            raise
        current = mark_applying(workspace)
        self._store.save(current)
        for step in plan.steps:
            try:
                outcome = await self._driver.apply_step(step)
            except PtMcpError as exc:
                outcome = StepOutcome(
                    step_id=step.id,
                    ok=False,
                    error_code=exc.code,
                    message=exc.message,
                )
            except Exception as exc:
                outcome = StepOutcome(
                    step_id=step.id,
                    ok=False,
                    error_code=ErrorCode.APPLY_FAILED,
                    message=f"Error inesperado del driver: {exc}",
                )
            current = record_outcome(current, step, outcome)
            if not outcome.ok:
                self._store.save(current)
                applied = [entry.step_id for entry in current.journal if entry.ok]
                return ToolResponse(
                    ok=False,
                    data={
                        "plan_id": plan.plan_id,
                        "stage": current.stage.value,
                        "applied_steps": applied,
                        "failed_step": {
                            "step_id": step.id,
                            "op": step.op.value,
                            "error_code": (
                                outcome.error_code.value if outcome.error_code else None
                            ),
                            "message": outcome.message,
                        },
                        "journal": [entry.model_dump(mode="json") for entry in current.journal],
                    },
                    error_code=(ErrorCode.PARTIALLY_APPLIED if applied else ErrorCode.APPLY_FAILED),
                    suggested_fix=(
                        "Corrige la causa y ejecuta plan_changes de nuevo: los pasos ya "
                        "aplicados no se repiten porque el plan se recalcula contra el "
                        "estado leído de vuelta."
                    ),
                    revision=current.revision,
                )
        observed_after = await self._driver.read_state()
        updated = mark_applied(current)
        self._store.save(updated)
        data = {
            "plan_id": plan.plan_id,
            "already_applied": False,
            "applied_steps": [entry.step_id for entry in updated.journal if entry.ok],
            "stage": updated.stage.value,
            "observed": summarize_observed(observed_after),
        }
        return ToolResponse.success(data, revision=updated.revision)

    # --- Auxiliares ----------------------------------------------------------

    def _commit_topology(
        self,
        workspace: Workspace,
        candidate: TopologyIR,
        *,
        section: str,
        upserted: int,
    ) -> ToolResponse:
        try:
            new_topology = TopologyIR.model_validate(candidate.model_dump(mode="json"))
        except ValidationError as exc:
            raise PtMcpError(
                ErrorCode.INVALID_IR,
                f"El IR resultante no es válido: {exc.errors()[0].get('msg', exc)}",
                suggested_fix="Revisa los identificadores duplicados o los campos enviados.",
            ) from exc
        if topology_fingerprint(new_topology) == topology_fingerprint(workspace.topology):
            data = {
                "workspace_id": workspace.workspace_id,
                "revision": workspace.revision,
                "stage": workspace.stage.value,
                "changed": False,
                "section": section,
                "upserted": upserted,
            }
            return ToolResponse.success(data, revision=workspace.revision)
        updated = replace_topology(workspace, new_topology)
        self._store.save(updated)
        data = {
            "workspace_id": updated.workspace_id,
            "revision": updated.revision,
            "stage": updated.stage.value,
            "changed": True,
            "section": section,
            "upserted": upserted,
        }
        return ToolResponse.success(data, revision=updated.revision)

    def _ensure_not_applying(self, workspace: Workspace) -> None:
        if workspace.stage is WorkspaceStage.APPLYING:
            raise PtMcpError(
                ErrorCode.APPLY_IN_PROGRESS,
                f"El workspace {workspace.workspace_id} tiene una aplicación en curso",
                suggested_fix="Espera a que termine apply_plan y repite la operación.",
            )

    def _require_revision(self, workspace: Workspace, expected_revision: int) -> None:
        if workspace.revision != expected_revision:
            raise self._revision_conflict(workspace, expected_revision)

    @staticmethod
    def _revision_conflict(
        workspace: Workspace,
        expected_revision: int,
    ) -> PtMcpError:
        return PtMcpError(
            ErrorCode.REVISION_CONFLICT,
            f"Revisión esperada {expected_revision}, pero la actual es {workspace.revision}",
            suggested_fix=f"Repite la operación con expected_revision={workspace.revision}.",
        )

    @staticmethod
    def _warnings(findings: tuple[Finding, ...]) -> tuple[Finding, ...]:
        return tuple(finding for finding in findings if finding.severity is Severity.WARNING)

    @classmethod
    def _validation_failure(
        cls,
        findings: tuple[Finding, ...],
        blocking: tuple[Finding, ...],
        revision: int,
    ) -> ToolResponse:
        return ToolResponse(
            ok=False,
            data={
                "valid": False,
                "blocking": len(blocking),
                "findings": [finding.model_dump(mode="json") for finding in findings],
            },
            warnings=cls._warnings(findings),
            error_code=ErrorCode.INVALID_IR,
            suggested_fix=blocking[0].suggested_fix or _WARNINGS_NOTE,
            revision=revision,
        )
