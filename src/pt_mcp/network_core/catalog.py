"""Catálogo de hardware, cables y soporte de comandos IOS.

Cada dato lleva su nivel de evidencia. Mientras la sonda de la Fase 0 no se
ejecute en Packet Tracer, todo el catálogo provisional está marcado como
``UNVERIFIED``. El catálogo no es una verdad sobre PT hasta que se confirme en
vivo.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from pt_mcp.network_core.ir import CableType, DeviceRole, ModelName

STRICT_MODEL = ConfigDict(extra="forbid", frozen=True)

CatalogText = Annotated[
    str, StringConstraints(min_length=1, max_length=300, pattern=r"^[^\x00-\x1f\x7f]+$")
]
CommandLine = Annotated[
    str, StringConstraints(min_length=1, max_length=200, pattern=r"^\S(?:[^\r\n\x00\t]*\S)?$")
]


class EvidenceLevel(StrEnum):
    """Nivel de evidencia de un dato del catálogo.

    - ``UNVERIFIED``: supuesto aún no comprobado en Packet Tracer.
    - ``MODELED``: contrastado con la documentación/API instalada, sin ejecutar.
    - ``APPLIED``: leído de vuelta desde Packet Tracer tras aplicarlo.
    - ``VERIFIED``: confirmado con una prueba de comportamiento/conectividad.
    """

    UNVERIFIED = "unverified"
    MODELED = "modeled"
    APPLIED = "applied"
    VERIFIED = "verified"


class PortKind(StrEnum):
    FAST_ETHERNET = "fast_ethernet"
    GIGABIT_ETHERNET = "gigabit_ethernet"
    CONSOLE = "console"


class PortSpec(BaseModel):
    model_config = STRICT_MODEL

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9/._-]{0,47}$")]
    kind: PortKind


class DeviceSpec(BaseModel):
    model_config = STRICT_MODEL

    model: ModelName
    role: DeviceRole
    pt_type_id: Annotated[int, Field(ge=0, strict=True)]
    ports: tuple[PortSpec, ...] = Field(min_length=1)
    evidence: EvidenceLevel = EvidenceLevel.UNVERIFIED
    source: CatalogText


class CableSpec(BaseModel):
    model_config = STRICT_MODEL

    cable: CableType
    pt_connect_type_id: Annotated[int, Field(ge=0, strict=True)]
    compatible_port_kinds: tuple[tuple[PortKind, PortKind], ...]
    evidence: EvidenceLevel = EvidenceLevel.UNVERIFIED
    source: CatalogText


class CliMode(StrEnum):
    USER_EXEC = "user_exec"
    PRIVILEGED_EXEC = "privileged_exec"
    GLOBAL_CONFIG = "global_config"
    INTERFACE_CONFIG = "interface_config"
    VLAN_CONFIG = "vlan_config"
    ACL_CONFIG = "acl_config"
    DHCP_CONFIG = "dhcp_config"
    LINE_CONFIG = "line_config"


class CommandSupportState(StrEnum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class CommandSupport(BaseModel):
    model_config = STRICT_MODEL

    command: CommandLine
    mode: CliMode
    state: CommandSupportState = CommandSupportState.UNKNOWN
    evidence: EvidenceLevel = EvidenceLevel.UNVERIFIED


class CommandMatrix(BaseModel):
    model_config = STRICT_MODEL

    device_model: ModelName
    commands: tuple[CommandSupport, ...] = ()


class Catalog(BaseModel):
    model_config = STRICT_MODEL

    catalog_version: Annotated[
        str, StringConstraints(pattern=r"^[0-9]+\.[0-9]+(?:-[a-z0-9]+)?$")
    ]
    pt_version: Annotated[str, StringConstraints(pattern=r"^\d+\.\d+(?:\.\d+)?$")] | None = None
    devices: tuple[DeviceSpec, ...] = ()
    cables: tuple[CableSpec, ...] = ()
    commands: tuple[CommandMatrix, ...] = ()
    notes: CatalogText | None = None

    def get_device(self, model: str) -> DeviceSpec | None:
        for device in self.devices:
            if device.model == model:
                return device
        return None

    def filter_devices(self, model: str | None = None) -> tuple[DeviceSpec, ...]:
        if model is None:
            return self.devices
        return tuple(device for device in self.devices if device.model == model)

    def get_cable(self, cable: CableType) -> CableSpec | None:
        for spec in self.cables:
            if spec.cable is cable:
                return spec
        return None

    def get_command_matrix(self, model: str) -> CommandMatrix | None:
        for matrix in self.commands:
            if matrix.device_model == model:
                return matrix
        return None


PROVISIONAL_SOURCE = (
    "Supuesto provisional pendiente de la sonda de la Fase 0; NO VERIFICADO en Packet Tracer"
)

_ETHERNET_PAIRS: tuple[tuple[PortKind, PortKind], ...] = (
    (PortKind.FAST_ETHERNET, PortKind.FAST_ETHERNET),
    (PortKind.FAST_ETHERNET, PortKind.GIGABIT_ETHERNET),
    (PortKind.GIGABIT_ETHERNET, PortKind.FAST_ETHERNET),
    (PortKind.GIGABIT_ETHERNET, PortKind.GIGABIT_ETHERNET),
)


def _sequential_ports(prefix: str, first: int, count: int, kind: PortKind) -> tuple[PortSpec, ...]:
    return tuple(
        PortSpec(name=f"{prefix}{number}", kind=kind) for number in range(first, first + count)
    )


def build_provisional_catalog() -> Catalog:
    """Catálogo mínimo del MVP, con todo marcado como no verificado en PT."""
    devices = (
        DeviceSpec(
            model="2911",
            role=DeviceRole.ROUTER,
            pt_type_id=0,
            ports=_sequential_ports("GigabitEthernet0/", 0, 3, PortKind.GIGABIT_ETHERNET),
            source=PROVISIONAL_SOURCE,
        ),
        DeviceSpec(
            model="2960-24TT",
            role=DeviceRole.SWITCH,
            pt_type_id=1,
            ports=(
                *_sequential_ports("FastEthernet0/", 1, 24, PortKind.FAST_ETHERNET),
                *_sequential_ports("GigabitEthernet0/", 1, 2, PortKind.GIGABIT_ETHERNET),
            ),
            source=PROVISIONAL_SOURCE,
        ),
        DeviceSpec(
            model="PC-PT",
            role=DeviceRole.PC,
            pt_type_id=8,
            ports=(PortSpec(name="FastEthernet0", kind=PortKind.FAST_ETHERNET),),
            source=PROVISIONAL_SOURCE,
        ),
        DeviceSpec(
            model="Server-PT",
            role=DeviceRole.SERVER,
            pt_type_id=9,
            ports=(PortSpec(name="FastEthernet0", kind=PortKind.FAST_ETHERNET),),
            source=PROVISIONAL_SOURCE,
        ),
    )
    cables = (
        CableSpec(
            cable=CableType.STRAIGHT_THROUGH,
            pt_connect_type_id=8100,
            compatible_port_kinds=_ETHERNET_PAIRS,
            source=PROVISIONAL_SOURCE,
        ),
        CableSpec(
            cable=CableType.CROSS_OVER,
            pt_connect_type_id=8101,
            compatible_port_kinds=_ETHERNET_PAIRS,
            source=PROVISIONAL_SOURCE,
        ),
        CableSpec(
            cable=CableType.AUTO,
            pt_connect_type_id=8107,
            compatible_port_kinds=_ETHERNET_PAIRS,
            source=PROVISIONAL_SOURCE,
        ),
    )
    return Catalog(
        catalog_version="0.1-unverified",
        pt_version=None,
        devices=devices,
        cables=cables,
        commands=(),
        notes=(
            "Catálogo provisional del MVP. Puertos, tipos PT y compatibilidad de cables "
            "deben confirmarse con la sonda de la Fase 0; la matriz de comandos IOS "
            "queda vacía hasta entonces."
        ),
    )
