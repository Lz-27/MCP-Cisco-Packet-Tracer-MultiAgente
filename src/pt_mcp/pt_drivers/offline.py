"""Driver offline: simulación en memoria del comportamiento mínimo de Packet Tracer.

No toca Packet Tracer ni la red. Sirve para probar el corte vertical completo
(tools MCP → servicio → compilador → pasos → lectura de vuelta) sin depender
del puente vivo, que sigue pendiente de la sonda de la Fase 0.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Interface

from pt_mcp.network_core.catalog import Catalog, EvidenceLevel, build_provisional_catalog
from pt_mcp.network_core.cli import CliAction, validate_cli_session
from pt_mcp.network_core.driver import (
    ConfigureHostStep,
    ConfigureIosStep,
    CreateDeviceStep,
    CreateLinkStep,
    DriverMode,
    DriverStatus,
    ObservedDevice,
    ObservedEndpoint,
    ObservedLink,
    ObservedPort,
    ObservedState,
    PlanStep,
    PTDriver,
    Reachability,
    SaveLabStep,
    StepOutcome,
    TestOutcome,
)
from pt_mcp.network_core.errors import ErrorCode, PtMcpError
from pt_mcp.network_core.ir import CableType, DeviceRole, TestCase


@dataclass
class _SimPort:
    name: str
    ipv4: IPv4Interface | None = None
    admin_up: bool | None = None
    gateway: IPv4Address | None = None
    dns_servers: tuple[IPv4Address, ...] = ()
    description: str | None = None


@dataclass
class _SimDevice:
    name: str
    model: str
    role: DeviceRole
    hostname: str
    ports: dict[str, _SimPort] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _SimLink:
    a_device: str
    a_port: str
    b_device: str
    b_port: str
    cable: CableType


def _failure(
    step_id: str,
    code: ErrorCode,
    message: str,
    *,
    retryable: bool = False,
) -> StepOutcome:
    return StepOutcome(
        step_id=step_id,
        ok=False,
        error_code=code,
        message=message,
        retryable=retryable,
    )


class OfflineDriver(PTDriver):
    """Simulador en memoria que cumple el contrato ``PTDriver``."""

    def __init__(self, catalog: Catalog | None = None) -> None:
        self._catalog = catalog if catalog is not None else build_provisional_catalog()
        self._devices: dict[str, _SimDevice] = {}
        self._links: list[_SimLink] = []
        self.saved_lab = False

    @property
    def mode(self) -> DriverMode:
        return DriverMode.OFFLINE

    async def get_status(self) -> DriverStatus:
        return DriverStatus(
            mode=DriverMode.OFFLINE,
            available=True,
            pt_version=None,
            detail=(
                "Driver offline en memoria: simula el corte mínimo y no verifica "
                "Packet Tracer real."
            ),
        )

    async def get_catalog(self) -> Catalog:
        return self._catalog

    async def read_state(self) -> ObservedState:
        devices = tuple(
            ObservedDevice(
                name=device.name,
                model=device.model,
                hostname=device.hostname,
                ports=tuple(
                    ObservedPort(
                        name=port.name,
                        ipv4=port.ipv4,
                        admin_up=port.admin_up,
                        gateway=port.gateway,
                        dns_servers=port.dns_servers,
                        description=port.description,
                    )
                    for _, port in sorted(device.ports.items())
                ),
            )
            for _, device in sorted(self._devices.items())
        )
        links = tuple(
            ObservedLink(
                endpoint_a=ObservedEndpoint(device=link.a_device, port=link.a_port),
                endpoint_b=ObservedEndpoint(device=link.b_device, port=link.b_port),
            )
            for link in sorted(
                self._links,
                key=lambda item: (
                    item.a_device,
                    item.a_port,
                    item.b_device,
                    item.b_port,
                ),
            )
        )
        return ObservedState(pt_version=None, devices=devices, links=links)

    async def apply_step(self, step: PlanStep) -> StepOutcome:
        if isinstance(step, CreateDeviceStep):
            return self._create_device(step)
        if isinstance(step, CreateLinkStep):
            return self._create_link(step)
        if isinstance(step, ConfigureIosStep):
            return self._configure_ios(step)
        if isinstance(step, ConfigureHostStep):
            return self._configure_host(step)
        if isinstance(step, SaveLabStep):
            self.saved_lab = True
            return StepOutcome(
                step_id=step.id,
                ok=True,
                observed={"saved": True},
            )
        return _failure("unknown", ErrorCode.APPLY_FAILED, "Paso de plan no soportado")

    async def run_test(self, case: TestCase) -> TestOutcome:
        return TestOutcome(
            test_id=case.id,
            expected=case.expected,
            observed=Reachability.ERROR,
            detail="La simulación de conectividad offline se implementa en la Fase 4",
            evidence=EvidenceLevel.MODELED,
        )

    # --- Operaciones internas -------------------------------------------------

    def _create_device(self, step: CreateDeviceStep) -> StepOutcome:
        existing = self._devices.get(step.device_name)
        if existing is not None:
            if existing.model != step.model or existing.role is not step.role:
                return _failure(
                    step.id,
                    ErrorCode.INVALID_IR,
                    f"Ya existe {step.device_name} con modelo {existing.model}",
                )
            return StepOutcome(
                step_id=step.id,
                ok=True,
                observed={"device": step.device_name, "already_exists": True},
            )
        spec = self._catalog.get_device(step.model)
        if spec is None:
            return _failure(
                step.id,
                ErrorCode.MODEL_NOT_FOUND,
                f"El modelo {step.model!r} no está en el catálogo",
            )
        if spec.role is not step.role:
            return _failure(
                step.id,
                ErrorCode.INVALID_IR,
                f"El modelo {step.model!r} no tiene rol {step.role.value!r}",
            )
        default_up = step.role is not DeviceRole.ROUTER
        ports = {port.name: _SimPort(name=port.name, admin_up=default_up) for port in spec.ports}
        self._devices[step.device_name] = _SimDevice(
            name=step.device_name,
            model=step.model,
            role=step.role,
            hostname=step.device_name,
            ports=ports,
        )
        return StepOutcome(
            step_id=step.id,
            ok=True,
            observed={
                "device": step.device_name,
                "model": step.model,
                "ports": sorted(ports),
            },
        )

    def _create_link(self, step: CreateLinkStep) -> StepOutcome:
        existing = self._find_link(step)
        if existing is not None:
            return StepOutcome(
                step_id=step.id,
                ok=True,
                observed={
                    "a_device": existing.a_device,
                    "a_port": existing.a_port,
                    "b_device": existing.b_device,
                    "b_port": existing.b_port,
                    "already_exists": True,
                },
            )
        for device_name, port_name in (
            (step.a_device, step.a_port),
            (step.b_device, step.b_port),
        ):
            device = self._devices.get(device_name)
            if device is None:
                return _failure(
                    step.id,
                    ErrorCode.DEVICE_NOT_FOUND,
                    f"No existe el equipo {device_name} en el laboratorio",
                )
            if port_name not in device.ports:
                return _failure(
                    step.id,
                    ErrorCode.PORT_NOT_FOUND,
                    f"No existe el puerto {port_name} en {device_name}",
                )
        if (step.a_device, step.a_port) == (step.b_device, step.b_port):
            return _failure(
                step.id,
                ErrorCode.INVALID_IR,
                "Un enlace no puede conectar un puerto consigo mismo",
            )
        for link in self._links:
            used = {
                (link.a_device, link.a_port),
                (link.b_device, link.b_port),
            }
            if (step.a_device, step.a_port) in used or (step.b_device, step.b_port) in used:
                return _failure(
                    step.id,
                    ErrorCode.PORT_OCCUPIED,
                    "Uno de los puertos del enlace ya está ocupado",
                )
        if self._catalog.get_cable(step.cable) is None:
            return _failure(
                step.id,
                ErrorCode.CABLE_INCOMPATIBLE,
                f"El cable {step.cable.value!r} no está en el catálogo",
            )
        link = _SimLink(
            a_device=step.a_device,
            a_port=step.a_port,
            b_device=step.b_device,
            b_port=step.b_port,
            cable=step.cable,
        )
        self._links.append(link)
        return StepOutcome(
            step_id=step.id,
            ok=True,
            observed={
                "a_device": link.a_device,
                "a_port": link.a_port,
                "b_device": link.b_device,
                "b_port": link.b_port,
                "already_exists": False,
            },
        )

    def _find_link(self, step: CreateLinkStep) -> _SimLink | None:
        wanted = frozenset(
            {
                (step.a_device, step.a_port),
                (step.b_device, step.b_port),
            }
        )
        for link in self._links:
            if frozenset({(link.a_device, link.a_port), (link.b_device, link.b_port)}) == wanted:
                return link
        return None

    def _configure_ios(self, step: ConfigureIosStep) -> StepOutcome:
        device = self._devices.get(step.device_name)
        if device is None:
            return _failure(
                step.id,
                ErrorCode.DEVICE_NOT_FOUND,
                f"No existe el equipo {step.device_name} en el laboratorio",
            )
        if device.role not in (DeviceRole.ROUTER, DeviceRole.SWITCH):
            return _failure(
                step.id,
                ErrorCode.INVALID_IR,
                f"{step.device_name} no admite configuración IOS en esta fase",
            )
        try:
            parsed = validate_cli_session(step.commands)
        except PtMcpError as exc:
            return _failure(step.id, exc.code, exc.message)
        touched: list[str] = []
        for command in parsed:
            if command.action is CliAction.INTERFACE:
                if command.arg is None or command.arg not in device.ports:
                    return _failure(
                        step.id,
                        ErrorCode.PORT_NOT_FOUND,
                        f"No existe el puerto {command.arg} en {step.device_name}",
                    )
                touched.append(command.arg)

        current: _SimPort | None = None
        for command in parsed:
            if command.action is CliAction.HOSTNAME:
                if command.arg is not None:
                    device.hostname = command.arg
            elif command.action is CliAction.INTERFACE:
                current = device.ports[command.arg] if command.arg is not None else None
            elif command.action is CliAction.IP_ADDRESS:
                if current is None:
                    return _failure(step.id, ErrorCode.COMMAND_REJECTED, "ip address sin interfaz")
                current.ipv4 = command.ipv4
            elif command.action is CliAction.DESCRIPTION:
                if current is None:
                    return _failure(step.id, ErrorCode.COMMAND_REJECTED, "description sin interfaz")
                current.description = command.arg
            elif command.action is CliAction.NO_SHUTDOWN:
                if current is None:
                    return _failure(step.id, ErrorCode.COMMAND_REJECTED, "no shutdown sin interfaz")
                current.admin_up = True
            elif command.action is CliAction.SHUTDOWN:
                if current is None:
                    return _failure(step.id, ErrorCode.COMMAND_REJECTED, "shutdown sin interfaz")
                current.admin_up = False
        interfaces = {
            name: {
                "ipv4": str(device.ports[name].ipv4) if device.ports[name].ipv4 else None,
                "admin_up": device.ports[name].admin_up,
                "description": device.ports[name].description,
            }
            for name in sorted(set(touched))
        }
        return StepOutcome(
            step_id=step.id,
            ok=True,
            observed={
                "device": step.device_name,
                "hostname": device.hostname,
                "interfaces": interfaces,
            },
        )

    def _configure_host(self, step: ConfigureHostStep) -> StepOutcome:
        device = self._devices.get(step.device_name)
        if device is None:
            return _failure(
                step.id,
                ErrorCode.DEVICE_NOT_FOUND,
                f"No existe el equipo {step.device_name} en el laboratorio",
            )
        if device.role not in (DeviceRole.PC, DeviceRole.SERVER):
            return _failure(
                step.id,
                ErrorCode.INVALID_IR,
                f"{step.device_name} no es un equipo final",
            )
        port = device.ports.get(step.host.port)
        if port is None:
            return _failure(
                step.id,
                ErrorCode.PORT_NOT_FOUND,
                f"No existe el puerto {step.host.port} en {step.device_name}",
            )
        port.ipv4 = step.host.ipv4
        port.gateway = step.host.gateway
        port.dns_servers = step.host.dns_servers
        port.admin_up = True
        return StepOutcome(
            step_id=step.id,
            ok=True,
            observed={
                "device": step.device_name,
                "port": port.name,
                "ipv4": str(port.ipv4),
                "gateway": str(port.gateway) if port.gateway is not None else None,
                "dns_servers": [str(server) for server in port.dns_servers],
            },
        )
