"""Adaptador MCP del servidor: herramientas, esquemas planos y sobre uniforme.

Las funciones de herramienta solo traducen entre el protocolo y
``PtMcpService``. Cualquier error controlado se convierte en un
``CallToolResult`` con el sobre uniforme (``ok``, ``data``, ``warnings``,
``error_code``, ``suggested_fix``, ``revision``), texto legible y ``is_error``.
Los esquemas de entrada se publican planos: sin ``$ref``, ``$defs``, ``oneOf``
ni ``anyOf``.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import (
    CallToolResult,
    InputRequiredResult,
    TextContent,
    ToolAnnotations,
)
from pydantic import Field

from pt_mcp.mcp_server.schemas import (
    DeviceInput,
    EndDeviceInput,
    InterfaceInput,
    LinkInput,
    SubnetInput,
    VlanInput,
)
from pt_mcp.mcp_server.service import PtMcpService
from pt_mcp.network_core.errors import ErrorCode, PtMcpError, Severity
from pt_mcp.network_core.logging import get_logger
from pt_mcp.network_core.responses import ToolResponse

logger = get_logger("mcp")

SERVER_NAME = "pt-mcp"
SERVER_VERSION = "0.1.0"
SERVER_INSTRUCTIONS = (
    "Servidor MCP para construir y aplicar topologías de laboratorio en Cisco "
    "Packet Tracer. Flujo mínimo: create_workspace → upsert_* → validate_topology → "
    "plan_changes → apply_plan. Conserva workspace_id, revision y plan_id entre "
    "llamadas; el corte mínimo de la Fase 2 usa el driver offline en memoria."
)

EXPOSED_TOOLS = (
    "get_status",
    "get_catalog",
    "create_workspace",
    "get_topology",
    "upsert_devices",
    "upsert_links",
    "upsert_vlans_and_interfaces",
    "validate_topology",
    "plan_changes",
    "apply_plan",
)

FORBIDDEN_SCHEMA_KEYWORDS = ("$ref", "$defs", "oneOf", "anyOf")

_READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_VALIDATE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

_WorkspaceId = Annotated[
    str,
    Field(
        description="Identificador del workspace (slug en minúsculas)",
        examples=["lab1"],
    ),
]
_WorkspaceName = Annotated[
    str,
    Field(
        description="Nombre legible del workspace",
        examples=["Laboratorio de usuarios"],
    ),
]
_ExpectedRevision = Annotated[
    int,
    Field(
        description=(
            "Revisión que el cliente cree vigente; si no coincide se devuelve REVISION_CONFLICT"
        ),
        examples=[0],
        ge=0,
    ),
]
_ModelFilter = Annotated[
    str,
    Field(
        description="Filtro exacto por modelo del catálogo; cadena vacía devuelve todos",
        examples=["2911"],
    ),
]
_PlanId = Annotated[
    str,
    Field(
        description="Identificador del plan devuelto por plan_changes",
        examples=["plan-0123456789abcdef"],
    ),
]
_Devices = Annotated[
    list[DeviceInput],
    Field(
        description="Equipos a crear o actualizar por id (lista plana de objetos)",
        examples=[
            [
                {
                    "id": "r1",
                    "name": "R1",
                    "model": "2911",
                    "role": "router",
                    "x": 100,
                    "y": 100,
                }
            ]
        ],
    ),
]
_Links = Annotated[
    list[LinkInput],
    Field(
        description="Enlaces físicos a crear o actualizar por id",
        examples=[
            [
                {
                    "id": "l1",
                    "a_device": "r1",
                    "a_port": "GigabitEthernet0/0",
                    "b_device": "pc1",
                    "b_port": "FastEthernet0",
                    "cable": "straight_through",
                }
            ]
        ],
    ),
]
_Vlans = Annotated[
    list[VlanInput],
    Field(
        description="VLANs a crear o actualizar por vlan_id; usa [] si no aplica",
        examples=[[{"vlan_id": 10, "name": "USUARIOS", "purpose": "Equipos de usuarios"}]],
    ),
]
_Subnets = Annotated[
    list[SubnetInput],
    Field(
        description="Subredes IPv4 a crear o actualizar por id; usa [] si no aplica",
        examples=[
            [
                {
                    "id": "lan",
                    "vlan_id": 0,
                    "purpose": "LAN de usuarios",
                    "cidr": "192.168.10.0/24",
                    "gateway": "192.168.10.1",
                    "required_hosts": 10,
                }
            ]
        ],
    ),
]
_Interfaces = Annotated[
    list[InterfaceInput],
    Field(
        description="Interfaces de router o switch a crear o actualizar; usa [] si no aplica",
        examples=[
            [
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
        ],
    ),
]
_EndDevices = Annotated[
    list[EndDeviceInput],
    Field(
        description="Direccionamiento de equipos finales a crear o actualizar; usa [] si no aplica",
        examples=[
            [
                {
                    "device": "pc1",
                    "mode": "static",
                    "ipv4": "192.168.10.10/24",
                    "gateway": "192.168.10.1",
                    "dns_servers": [],
                }
            ]
        ],
    ),
]


def inline_schema_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Inlina ``$defs``/``$ref`` para publicar un esquema plano y autocontenido."""
    defs = schema.get("$defs", {})
    if not isinstance(defs, dict):
        return schema

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                name = ref.removeprefix("#/$defs/")
                if name not in defs:
                    raise ValueError(f"Referencia de esquema desconocida: {name!r}")
                resolved = resolve(defs[name])
                siblings = {key: resolve(value) for key, value in node.items() if key != "$ref"}
                if isinstance(resolved, dict):
                    return {**resolved, **siblings}
                return resolved
            return {key: resolve(value) for key, value in node.items() if key != "$defs"}
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    result = resolve(schema)
    if not isinstance(result, dict):
        raise ValueError("El esquema raíz de la herramienta debe ser un objeto")
    return result


def _validate_no_forbidden_keywords(node: Any) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in FORBIDDEN_SCHEMA_KEYWORDS:
                raise ValueError(f"El esquema contiene la palabra clave prohibida {key}")
            _validate_no_forbidden_keywords(value)
    elif isinstance(node, list):
        for item in node:
            _validate_no_forbidden_keywords(item)


def flatten_tool_schemas(server: MCPServer[Any]) -> None:
    """Sustituye los esquemas de las herramientas por versiones sin ``$ref``."""
    for tool in server._tool_manager.list_tools():
        flattened = inline_schema_refs(tool.parameters)
        _validate_no_forbidden_keywords(flattened)
        tool.parameters = flattened


def _failure_message(response: ToolResponse) -> str:
    data = response.data or {}
    failed = data.get("failed_step")
    if isinstance(failed, dict):
        message = failed.get("message")
        if isinstance(message, str) and message:
            return message
    findings = data.get("findings")
    if isinstance(findings, list):
        for finding in findings:
            if isinstance(finding, dict) and finding.get("severity") == Severity.BLOCKING.value:
                message = finding.get("message")
                if isinstance(message, str) and message:
                    return message
    return response.suggested_fix or "La operación no se pudo completar"


def _result_from_response(response: ToolResponse, *, message: str | None = None) -> CallToolResult:
    envelope = response.model_dump(mode="json")
    if response.ok:
        text = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    else:
        summary = message or _failure_message(response)
        code = response.error_code.value if response.error_code is not None else "ERROR"
        lines = [f"{code}: {summary}"]
        if response.suggested_fix:
            lines.append(f"Sugerencia: {response.suggested_fix}")
        lines.append(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")))
        text = "\n".join(lines)
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=envelope,
        is_error=not response.ok,
    )


async def _guarded(operation: Callable[[], Awaitable[ToolResponse]]) -> CallToolResult:
    try:
        response = await operation()
    except PtMcpError as exc:
        logger.info(
            "tool_error",
            extra={
                "error_code": exc.code.value,
                "location": exc.location,
            },
        )
        return _result_from_response(
            ToolResponse.from_error(exc),
            message=exc.message,
        )
    except Exception:
        logger.exception("tool_unexpected_error")
        error = PtMcpError(
            ErrorCode.INTERNAL_ERROR,
            "Error interno inesperado del servidor MCP",
        )
        return _result_from_response(
            ToolResponse.from_error(error),
            message=error.message,
        )
    if not response.ok:
        logger.info(
            "tool_failed",
            extra={
                "error_code": (
                    response.error_code.value if response.error_code is not None else None
                )
            },
        )
    return _result_from_response(response)


class PtMcpServer(MCPServer[Any]):
    """``MCPServer`` que envuelve también los fallos de argumentos del SDK."""

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[Any, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError:
            logger.exception("tool_crash", extra={"tool": name})
            error = PtMcpError(
                ErrorCode.INTERNAL_ERROR,
                "Error interno inesperado del servidor MCP",
            )
            return _result_from_response(
                ToolResponse.from_error(error),
                message=f"{error.message} ({name})",
            )
        except ToolError as exc:
            logger.info(
                "tool_argument_error",
                extra={"tool": name, "detail": str(exc)},
            )
            response = ToolResponse.failure(
                ErrorCode.INVALID_INPUT,
                suggested_fix=(
                    "Revisa el nombre de la herramienta y sus argumentos contra el "
                    "esquema publicado."
                ),
            )
            return _result_from_response(
                response,
                message=f"Argumentos inválidos para {name}: {exc}",
            )


def create_server(service: PtMcpService) -> PtMcpServer:
    """Construye el servidor MCP con las herramientas del corte mínimo."""
    server = PtMcpServer(
        name=SERVER_NAME,
        version=SERVER_VERSION,
        instructions=SERVER_INSTRUCTIONS,
        log_level=None,
    )

    @server.tool(
        name="get_status",
        description=(
            "Devuelve el estado del driver (modo, disponibilidad) y los workspaces "
            "persistidos. No modifica nada."
        ),
        annotations=_READ_ONLY,
    )
    async def get_status() -> CallToolResult:
        return await _guarded(service.get_status)

    @server.tool(
        name="get_catalog",
        description=(
            "Devuelve el catálogo de modelos, cables y matriz de comandos, opcionalmente "
            "filtrado por modelo. No modifica nada."
        ),
        annotations=_READ_ONLY,
    )
    async def get_catalog(model: _ModelFilter = "") -> CallToolResult:
        return await _guarded(lambda: service.get_catalog(model))

    @server.tool(
        name="create_workspace",
        description=(
            "Crea un workspace vacío con revisión 0 y etapa draft. Falla si el "
            "workspace_id ya existe."
        ),
        annotations=_WRITE,
    )
    async def create_workspace(
        workspace_id: _WorkspaceId,
        name: _WorkspaceName,
    ) -> CallToolResult:
        return await _guarded(lambda: service.create_workspace(workspace_id, name))

    @server.tool(
        name="get_topology",
        description=(
            "Devuelve el IR actual, la revisión, la etapa, el plan vigente resumido y "
            "el journal de la última aplicación. No modifica nada."
        ),
        annotations=_READ_ONLY,
    )
    async def get_topology(workspace_id: _WorkspaceId) -> CallToolResult:
        return await _guarded(lambda: service.get_topology(workspace_id))

    @server.tool(
        name="upsert_devices",
        description=(
            "Crea o actualiza equipos en el IR por id. Exige expected_revision; si "
            "cambia el IR incrementa la revisión e invalida el plan vigente."
        ),
        annotations=_WRITE,
    )
    async def upsert_devices(
        workspace_id: _WorkspaceId,
        expected_revision: _ExpectedRevision,
        devices: _Devices,
    ) -> CallToolResult:
        return await _guarded(
            lambda: service.upsert_devices(workspace_id, expected_revision, devices)
        )

    @server.tool(
        name="upsert_links",
        description=(
            "Crea o actualiza enlaces físicos en el IR por id. Exige expected_revision; "
            "si cambia el IR incrementa la revisión e invalida el plan vigente."
        ),
        annotations=_WRITE,
    )
    async def upsert_links(
        workspace_id: _WorkspaceId,
        expected_revision: _ExpectedRevision,
        links: _Links,
    ) -> CallToolResult:
        return await _guarded(lambda: service.upsert_links(workspace_id, expected_revision, links))

    @server.tool(
        name="upsert_vlans_and_interfaces",
        description=(
            "Crea o actualiza VLANs, subredes, interfaces y direccionamiento de equipos "
            "finales en el IR. Exige expected_revision; las listas vacías se envían "
            "como []."
        ),
        annotations=_WRITE,
    )
    async def upsert_vlans_and_interfaces(
        workspace_id: _WorkspaceId,
        expected_revision: _ExpectedRevision,
        vlans: _Vlans,
        subnets: _Subnets,
        interfaces: _Interfaces,
        end_devices: _EndDevices,
    ) -> CallToolResult:
        return await _guarded(
            lambda: service.upsert_vlans_and_interfaces(
                workspace_id,
                expected_revision,
                vlans,
                subnets,
                interfaces,
                end_devices,
            )
        )

    @server.tool(
        name="validate_topology",
        description=(
            "Valida el IR contra el catálogo y devuelve hallazgos con ubicación JSON "
            "Pointer. Si no hay bloqueantes pasa la etapa a validated."
        ),
        annotations=_VALIDATE,
    )
    async def validate_topology(workspace_id: _WorkspaceId) -> CallToolResult:
        return await _guarded(lambda: service.validate_topology(workspace_id))

    @server.tool(
        name="plan_changes",
        description=(
            "Valida el IR, lee el estado actual del driver y compila un plan cerrado "
            "con plan_id determinista. Exige expected_revision; no aplica cambios."
        ),
        annotations=_WRITE,
    )
    async def plan_changes(
        workspace_id: _WorkspaceId,
        expected_revision: _ExpectedRevision,
    ) -> CallToolResult:
        return await _guarded(lambda: service.plan_changes(workspace_id, expected_revision))

    @server.tool(
        name="apply_plan",
        description=(
            "Aplica el plan vigente si coincide con el estado del IR y del driver. "
            "Exige expected_revision y plan_id; repetir un plan ya completado no "
            "duplica pasos."
        ),
        annotations=_WRITE,
    )
    async def apply_plan(
        workspace_id: _WorkspaceId,
        expected_revision: _ExpectedRevision,
        plan_id: _PlanId,
    ) -> CallToolResult:
        return await _guarded(lambda: service.apply_plan(workspace_id, expected_revision, plan_id))

    flatten_tool_schemas(server)
    return server
