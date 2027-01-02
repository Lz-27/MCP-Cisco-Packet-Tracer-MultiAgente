"""Códigos de error estables, hallazgos y error estructurado del servidor.

Los códigos son parte del contrato: no se renombran. Un mismo código puede
aparecer como ``error_code`` de una respuesta o como ``code`` de un hallazgo de
validación o auditoría.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class ErrorCode(StrEnum):
    """Códigos estables. El valor coincide con el nombre."""

    # Entrada y modelo
    INVALID_INPUT = "INVALID_INPUT"
    INVALID_IR = "INVALID_IR"
    MODEL_NOT_FOUND = "MODEL_NOT_FOUND"

    # Validación de topología
    IP_DUPLICATE = "IP_DUPLICATE"
    SUBNET_OVERLAP = "SUBNET_OVERLAP"
    NETWORK_OR_BROADCAST_ADDRESS = "NETWORK_OR_BROADCAST_ADDRESS"
    VLSM_INSUFFICIENT = "VLSM_INSUFFICIENT"
    GATEWAY_OUTSIDE_SUBNET = "GATEWAY_OUTSIDE_SUBNET"
    DHCP_POOL_WITHOUT_EXCLUSIONS = "DHCP_POOL_WITHOUT_EXCLUSIONS"
    PORT_NOT_FOUND = "PORT_NOT_FOUND"
    PORT_OCCUPIED = "PORT_OCCUPIED"
    CABLE_INCOMPATIBLE = "CABLE_INCOMPATIBLE"
    VLAN_UNDECLARED = "VLAN_UNDECLARED"
    VLAN_NOT_ALLOWED_ON_TRUNK = "VLAN_NOT_ALLOWED_ON_TRUNK"
    NATIVE_VLAN_MISMATCH = "NATIVE_VLAN_MISMATCH"
    COMMAND_NOT_SUPPORTED = "COMMAND_NOT_SUPPORTED"

    # Auditoría de seguridad
    SSH_NOT_HARDENED = "SSH_NOT_HARDENED"
    ENABLE_SECRET_MISSING = "ENABLE_SECRET_MISSING"
    PASSWORD_ENCRYPTION_DISABLED = "PASSWORD_ENCRYPTION_DISABLED"
    PORT_SECURITY_MISSING = "PORT_SECURITY_MISSING"
    UNUSED_PORT_ACTIVE = "UNUSED_PORT_ACTIVE"
    MGMT_VLAN_SHARED = "MGMT_VLAN_SHARED"
    PERMIT_ANY_UNJUSTIFIED = "PERMIT_ANY_UNJUSTIFIED"

    # Estado, planes y aprobación
    WORKSPACE_NOT_FOUND = "WORKSPACE_NOT_FOUND"
    WORKSPACE_EXISTS = "WORKSPACE_EXISTS"
    REVISION_CONFLICT = "REVISION_CONFLICT"
    PLAN_NOT_FOUND = "PLAN_NOT_FOUND"
    PLAN_STALE = "PLAN_STALE"
    PLAN_CONFLICT = "PLAN_CONFLICT"
    APPLY_IN_PROGRESS = "APPLY_IN_PROGRESS"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"

    # Ejecución y driver
    DRIVER_UNAVAILABLE = "DRIVER_UNAVAILABLE"
    DRIVER_TIMEOUT = "DRIVER_TIMEOUT"
    DEVICE_NOT_FOUND = "DEVICE_NOT_FOUND"
    COMMAND_REJECTED = "COMMAND_REJECTED"
    APPLY_FAILED = "APPLY_FAILED"
    PARTIALLY_APPLIED = "PARTIALLY_APPLIED"

    # Secretos y servidor
    SECRET_NOT_FOUND = "SECRET_NOT_FOUND"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class Severity(StrEnum):
    """Severidad de un hallazgo de validación o auditoría."""

    BLOCKING = "blocking"
    WARNING = "warning"


class ErrorDetail(BaseModel):
    """Error serializable con ubicación y corrección sugerida."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    error_code: ErrorCode
    message: str
    location: str | None = None
    suggested_fix: str | None = None


class Finding(BaseModel):
    """Hallazgo de un validador o de la auditoría de seguridad.

    ``location`` usa una ruta tipo JSON Pointer sobre el IR, por ejemplo
    ``/devices/2/interfaces/0``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: ErrorCode
    severity: Severity
    message: str
    location: str
    suggested_fix: str | None = None


class PtMcpError(Exception):
    """Error controlado del servidor con código estable.

    Se usa en todo el código interno; el adaptador MCP lo convierte en una
    respuesta uniforme con ``isError``.
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        location: str | None = None,
        suggested_fix: str | None = None,
    ) -> None:
        super().__init__(f"{code.value}: {message}")
        self.code = code
        self.message = message
        self.location = location
        self.suggested_fix = suggested_fix

    def to_detail(self) -> ErrorDetail:
        return ErrorDetail(
            error_code=self.code,
            message=self.message,
            location=self.location,
            suggested_fix=self.suggested_fix,
        )
