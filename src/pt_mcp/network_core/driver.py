"""Interfaz ``PTDriver`` y contratos de datos que cruzan hacia Packet Tracer.

``network_core`` define esta interfaz; ``pt_drivers`` la implementa y
``mcp_server`` nunca habla con PT directamente. Todos los pasos de un plan son
operaciones cerradas: no existe un paso de "ejecutar JavaScript" ni de shell.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from enum import StrEnum
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Interface
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    computed_field,
    model_validator,
)

from pt_mcp.network_core.catalog import Catalog, EvidenceLevel
from pt_mcp.network_core.errors import ErrorCode
from pt_mcp.network_core.ir import (
    CableType,
    Coordinate,
    DeviceName,
    DeviceRole,
    ExpectedOutcome,
    ModelName,
    PortName,
    SafeText,
    TestCase,
    TestCaseId,
)

STRICT_MODEL = ConfigDict(extra="forbid", frozen=True)

StepId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,47}$")]
CliCommand = Annotated[
    str, StringConstraints(min_length=1, max_length=200, pattern=r"^\S(?:[^\r\n\x00\t]*\S)?$")
]
ObservedName = Annotated[
    str, StringConstraints(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")
]


class DriverMode(StrEnum):
    OFFLINE = "offline"
    LIVE = "live"


class DriverStatus(BaseModel):
    model_config = STRICT_MODEL

    mode: DriverMode
    available: bool
    pt_version: str | None = None
    detail: str | None = Field(default=None, max_length=1000)


# --- Estado observado en PT --------------------------------------------------


class ObservedPort(BaseModel):
    model_config = STRICT_MODEL

    name: ObservedName
    ipv4: IPv4Interface | None = None
    admin_up: bool | None = None
    gateway: IPv4Address | None = None
    dns_servers: tuple[IPv4Address, ...] = ()
    description: str | None = Field(default=None, max_length=500)


class ObservedDevice(BaseModel):
    model_config = STRICT_MODEL

    name: ObservedName
    model: ObservedName
    hostname: ObservedName | None = None
    ports: tuple[ObservedPort, ...] = ()


class ObservedEndpoint(BaseModel):
    model_config = STRICT_MODEL

    device: ObservedName
    port: ObservedName


class ObservedLink(BaseModel):
    model_config = STRICT_MODEL

    endpoint_a: ObservedEndpoint
    endpoint_b: ObservedEndpoint


class ObservedState(BaseModel):
    """Foto de solo lectura del laboratorio real en Packet Tracer."""

    model_config = STRICT_MODEL

    pt_version: str | None = None
    devices: tuple[ObservedDevice, ...] = ()
    links: tuple[ObservedLink, ...] = ()

    def fingerprint(self) -> str:
        """Hash estable de la foto, insensible al orden de listas y extremos."""
        link_pairs = sorted(_sorted_endpoints(link) for link in self.links)
        canonical = {
            "pt_version": self.pt_version,
            "devices": [
                {
                    "name": device.name,
                    "model": device.model,
                    "hostname": device.hostname,
                    "ports": [
                        {
                            "name": port.name,
                            "ipv4": str(port.ipv4) if port.ipv4 is not None else None,
                            "admin_up": port.admin_up,
                            "gateway": str(port.gateway) if port.gateway is not None else None,
                            "dns_servers": [str(server) for server in port.dns_servers],
                            "description": port.description,
                        }
                        for port in sorted(device.ports, key=lambda item: item.name)
                    ],
                }
                for device in sorted(self.devices, key=lambda item: item.name)
            ],
            "links": [
                {"endpoint_a": list(pair[0]), "endpoint_b": list(pair[1])} for pair in link_pairs
            ],
        }
        blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return sha256(blob.encode("utf-8")).hexdigest()


def _sorted_endpoints(
    link: ObservedLink,
) -> tuple[tuple[str, str], tuple[str, str]]:
    first = (link.endpoint_a.device, link.endpoint_a.port)
    second = (link.endpoint_b.device, link.endpoint_b.port)
    return (first, second) if first <= second else (second, first)


# --- Pasos del plan (unión cerrada y discriminada) ---------------------------


class StepOp(StrEnum):
    CREATE_DEVICE = "create_device"
    CREATE_LINK = "create_link"
    CONFIGURE_IOS = "configure_ios"
    CONFIGURE_HOST = "configure_host"
    SAVE_LAB = "save_lab"


class StepBase(BaseModel):
    model_config = STRICT_MODEL

    id: StepId
    description: SafeText | None = None


class CreateDeviceStep(StepBase):
    op: Literal[StepOp.CREATE_DEVICE] = StepOp.CREATE_DEVICE
    device_name: DeviceName
    model: ModelName
    role: DeviceRole
    x: Coordinate
    y: Coordinate


class CreateLinkStep(StepBase):
    op: Literal[StepOp.CREATE_LINK] = StepOp.CREATE_LINK
    a_device: DeviceName
    a_port: PortName
    b_device: DeviceName
    b_port: PortName
    cable: CableType


class HostConfig(BaseModel):
    model_config = STRICT_MODEL

    port: PortName
    ipv4: IPv4Interface
    gateway: IPv4Address | None = None
    dns_servers: tuple[IPv4Address, ...] = ()


class ConfigureHostStep(StepBase):
    op: Literal[StepOp.CONFIGURE_HOST] = StepOp.CONFIGURE_HOST
    device_name: DeviceName
    host: HostConfig


class ConfigureIosStep(StepBase):
    op: Literal[StepOp.CONFIGURE_IOS] = StepOp.CONFIGURE_IOS
    device_name: DeviceName
    commands: tuple[CliCommand, ...] = Field(min_length=1)


class SaveLabStep(StepBase):
    op: Literal[StepOp.SAVE_LAB] = StepOp.SAVE_LAB


PlanStep = Annotated[
    CreateDeviceStep | CreateLinkStep | ConfigureIosStep | ConfigureHostStep | SaveLabStep,
    Field(discriminator="op"),
]

PLAN_STEP_ADAPTER: TypeAdapter[PlanStep] = TypeAdapter(PlanStep)


def dump_plan_step(step: PlanStep) -> str:
    return PLAN_STEP_ADAPTER.dump_json(step).decode("utf-8")


def load_plan_step(raw: str | bytes) -> PlanStep:
    return PLAN_STEP_ADAPTER.validate_json(raw)


# --- Resultados ---------------------------------------------------------------


class StepOutcome(BaseModel):
    """Resultado de aplicar un paso. Un fallo siempre trae código estable."""

    model_config = STRICT_MODEL

    step_id: StepId
    ok: bool
    error_code: ErrorCode | None = None
    message: str | None = Field(default=None, max_length=2000)
    observed: dict[str, Any] = Field(default_factory=dict)
    retryable: bool = False

    @model_validator(mode="after")
    def _check_consistency(self) -> StepOutcome:
        if self.ok and self.error_code is not None:
            raise ValueError("Un paso correcto no puede incluir error_code")
        if not self.ok and self.error_code is None:
            raise ValueError("Un paso fallido debe incluir error_code")
        return self


class Reachability(StrEnum):
    REACHABLE = "reachable"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    ERROR = "error"


class TestOutcome(BaseModel):
    """Resultado medido de un caso de prueba de conectividad."""

    model_config = STRICT_MODEL

    test_id: TestCaseId
    expected: ExpectedOutcome
    observed: Reachability
    detail: str | None = Field(default=None, max_length=2000)
    evidence: EvidenceLevel

    @computed_field  # type: ignore[prop-decorator]
    @property
    def passed(self) -> bool | None:
        if self.observed is Reachability.REACHABLE:
            return self.expected is ExpectedOutcome.ALLOW
        if self.observed is Reachability.UNREACHABLE:
            return self.expected is ExpectedOutcome.BLOCK
        return None


# --- Interfaz -----------------------------------------------------------------


class PTDriver(ABC):
    """Contrato único que cumplen ``OfflineDriver`` y ``LiveDriver``."""

    @property
    @abstractmethod
    def mode(self) -> DriverMode:
        """Modo del driver (``offline`` o ``live``)."""

    @abstractmethod
    async def get_status(self) -> DriverStatus:
        """Disponibilidad del driver y versión de PT si se conoce."""

    @abstractmethod
    async def get_catalog(self) -> Catalog:
        """Catálogo real de PT (o el provisional en modo offline)."""

    @abstractmethod
    async def read_state(self) -> ObservedState:
        """Lee la foto actual del laboratorio para detectar drift."""

    @abstractmethod
    async def apply_step(self, step: PlanStep) -> StepOutcome:
        """Aplica un único paso cerrado y devuelve lo leído de vuelta."""

    @abstractmethod
    async def run_test(self, case: TestCase) -> TestOutcome:
        """Ejecuta un caso de conectividad y devuelve lo observado."""
