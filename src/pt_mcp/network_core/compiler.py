"""Compilador determinista del corte mínimo: IR + estado real → pasos del plan.

El compilador no ejecuta nada ni genera JavaScript: produce únicamente pasos
cerrados de :mod:`pt_mcp.network_core.driver` y comandos IOS que pasan por la
allowlist de :mod:`pt_mcp.network_core.cli`. En esta fase cubre un router y un
equipo final con una interfaz enrutada y direccionamiento estático; VLANs,
trunks, subinterfaces y DHCP pertenecen a la Fase 3.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from pt_mcp.network_core.catalog import (
    Catalog,
    DeviceSpec,
    EvidenceLevel,
    PortKind,
    build_provisional_catalog,
)
from pt_mcp.network_core.cli import validate_cli_session
from pt_mcp.network_core.driver import (
    ConfigureHostStep,
    ConfigureIosStep,
    CreateDeviceStep,
    CreateLinkStep,
    HostConfig,
    ObservedDevice,
    ObservedPort,
    ObservedState,
    PlanStep,
    SaveLabStep,
)
from pt_mcp.network_core.errors import ErrorCode, PtMcpError
from pt_mcp.network_core.ir import (
    AddressingMode,
    Device,
    DeviceRole,
    EndDevice,
    Interface,
    InterfaceMode,
    TopologyIR,
)

STRICT_MODEL = ConfigDict(extra="forbid", frozen=True)
_NETWORK_ROLES = (DeviceRole.ROUTER, DeviceRole.SWITCH)
_ETHERNET_KINDS = (PortKind.FAST_ETHERNET, PortKind.GIGABIT_ETHERNET)


class PlanDiff(BaseModel):
    """Resumen legible de lo que el plan crea o modifica."""

    model_config = STRICT_MODEL

    devices_to_create: tuple[str, ...] = ()
    links_to_create: tuple[str, ...] = ()
    ios_devices_to_configure: tuple[str, ...] = ()
    host_devices_to_configure: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not (
            self.devices_to_create
            or self.links_to_create
            or self.ios_devices_to_configure
            or self.host_devices_to_configure
        )


class CompiledPlan(BaseModel):
    """Pasos ordenados para llevar PT al estado deseado, con riesgos declarados."""

    model_config = STRICT_MODEL

    steps: tuple[PlanStep, ...] = ()
    diff: PlanDiff
    risks: tuple[str, ...] = ()

    @property
    def has_changes(self) -> bool:
        return any(step.op.value != "save_lab" for step in self.steps)


def _step_id(index: int, kind: str, suffix: str) -> str:
    return f"s{index:02d}-{kind}-{suffix}"


def _host_port(spec: DeviceSpec, device: Device) -> str:
    for port in spec.ports:
        if port.kind in _ETHERNET_KINDS:
            return port.name
    raise PtMcpError(
        ErrorCode.INVALID_IR,
        f"El modelo {device.model!r} no tiene ningún puerto ethernet para {device.name}",
        suggested_fix="Elige un modelo con puerto FastEthernet o GigabitEthernet.",
    )


def _desired_admin_up(interface: Interface) -> bool:
    return interface.state.value == "up"


def _compile_ios_device(
    device: Device,
    interfaces: list[Interface],
    observed_ports: dict[tuple[str, str], ObservedPort],
    *,
    is_new: bool,
) -> tuple[tuple[str, ...], list[Interface]] | None:
    blocks: list[str] = []
    touched: list[Interface] = []
    for interface in interfaces:
        if interface.mode is not InterfaceMode.ROUTED:
            raise PtMcpError(
                ErrorCode.NOT_IMPLEMENTED,
                f"El corte mínimo solo compila interfaces routed; {interface.name} de "
                f"{device.name} usa {interface.mode.value}",
                location="/interfaces",
                suggested_fix=(
                    "Usa una interfaz routed con IPv4; VLANs, trunks y subinterfaces "
                    "se implementan en la Fase 3."
                ),
            )
        observed = observed_ports.get((device.name, interface.name))
        need_ip = interface.ipv4 is not None and (
            observed is None or observed.ipv4 != interface.ipv4
        )
        desired_up = _desired_admin_up(interface)
        need_state = observed is None or observed.admin_up is not desired_up
        need_description = interface.description is not None and (
            observed is None or observed.description != interface.description
        )
        if not (need_ip or need_state or need_description):
            continue
        touched.append(interface)
        blocks.append(f"interface {interface.name}")
        if need_ip and interface.ipv4 is not None:
            blocks.append(f"ip address {interface.ipv4.ip} {interface.ipv4.netmask}")
        if need_description and interface.description is not None:
            blocks.append(f"description {interface.description}")
        if need_state:
            blocks.append("no shutdown" if desired_up else "shutdown")
        blocks.append("exit")

    if not blocks and not is_new:
        return None

    commands: list[str] = ["enable", "configure terminal"]
    if is_new:
        commands.append(f"hostname {device.name}")
    commands.extend(blocks)
    commands.append("end")
    validate_cli_session(commands)
    return tuple(commands), touched


def _compile_host(
    device: Device,
    spec: DeviceSpec,
    end_device: EndDevice,
    observed_ports: dict[tuple[str, str], ObservedPort],
) -> HostConfig | None:
    if device.role not in (DeviceRole.PC, DeviceRole.SERVER):
        raise PtMcpError(
            ErrorCode.INVALID_IR,
            f"{device.name} no es un equipo final (rol {device.role.value})",
            location="/end_devices",
            suggested_fix="Declara el direccionamiento de PC o Server en end_devices.",
        )
    if end_device.mode is AddressingMode.DHCP:
        raise PtMcpError(
            ErrorCode.NOT_IMPLEMENTED,
            f"El direccionamiento DHCP de {device.name} se implementa en la Fase 3",
            location="/end_devices",
            suggested_fix="Usa mode=static con ipv4 y gateway, o espera a la Fase 3.",
        )
    if end_device.ipv4 is None or end_device.gateway is None:
        raise PtMcpError(
            ErrorCode.INVALID_IR,
            f"El equipo final {device.name} no tiene ipv4 y gateway estáticos",
            location="/end_devices",
        )
    port = _host_port(spec, device)
    desired = HostConfig(
        port=port,
        ipv4=end_device.ipv4,
        gateway=end_device.gateway,
        dns_servers=end_device.dns_servers,
    )
    observed = observed_ports.get((device.name, port))
    if (
        observed is not None
        and observed.ipv4 == desired.ipv4
        and observed.gateway == desired.gateway
        and observed.dns_servers == desired.dns_servers
    ):
        return None
    return desired


def _observed_link_keys(observed: ObservedState) -> set[frozenset[tuple[str, str]]]:
    return {
        frozenset(
            (
                (link.endpoint_a.device, link.endpoint_a.port),
                (link.endpoint_b.device, link.endpoint_b.port),
            )
        )
        for link in observed.links
    }


def _unverified_catalog_risk(catalog: Catalog) -> tuple[str, ...]:
    if any(device.evidence is EvidenceLevel.UNVERIFIED for device in catalog.devices):
        return (
            "El catálogo de hardware, puertos y cables no está verificado en Packet Tracer: "
            "el plan se basa en datos provisionales de la Fase 0.",
        )
    return ()


def compile_plan(
    topology: TopologyIR,
    observed: ObservedState,
    catalog: Catalog | None = None,
    *,
    include_save: bool = True,
) -> CompiledPlan:
    """Compila los pasos para llevar el estado observado al IR indicado.

    Si el estado observado ya coincide con el IR, devuelve un plan sin pasos.
    El resultado es determinista para las mismas entradas.
    """
    active_catalog = catalog if catalog is not None else build_provisional_catalog()
    devices_by_id = {device.id: device for device in topology.devices}
    specs_by_id = {
        device.id: spec
        for device in topology.devices
        if (spec := active_catalog.get_device(device.model)) is not None
    }
    obs_devices: dict[str, ObservedDevice] = {device.name: device for device in observed.devices}
    obs_ports: dict[tuple[str, str], ObservedPort] = {
        (device.name, port.name): port for device in observed.devices for port in device.ports
    }
    obs_links = _observed_link_keys(observed)

    steps: list[PlanStep] = []
    devices_to_create: list[str] = []
    links_to_create: list[str] = []
    ios_configured: list[str] = []
    hosts_configured: list[str] = []

    # 1. Dispositivos
    for device in topology.devices:
        seen = obs_devices.get(device.name)
        if seen is not None:
            if seen.model != device.model:
                raise PtMcpError(
                    ErrorCode.INVALID_IR,
                    f"{device.name} ya existe en PT con modelo {seen.model!r} y el IR pide "
                    f"{device.model!r}",
                    location=f"/devices/{device.id}",
                    suggested_fix="Usa otro nombre de equipo o corrige el modelo en el IR.",
                )
            continue
        devices_to_create.append(device.name)
        steps.append(
            CreateDeviceStep(
                id=_step_id(len(steps) + 1, "dev", device.id),
                description=f"Crear {device.name} ({device.model})",
                device_name=device.name,
                model=device.model,
                role=device.role,
                x=device.position.x,
                y=device.position.y,
            )
        )

    # 2. Enlaces (en PT los extremos se identifican por nombre visible)
    for link in topology.links:
        device_a = devices_by_id[link.endpoint_a.device]
        device_b = devices_by_id[link.endpoint_b.device]
        key = frozenset(
            (
                (device_a.name, link.endpoint_a.port),
                (device_b.name, link.endpoint_b.port),
            )
        )
        if key in obs_links:
            continue
        links_to_create.append(link.id)
        steps.append(
            CreateLinkStep(
                id=_step_id(len(steps) + 1, "link", link.id),
                description=(
                    f"Conectar {device_a.name}:{link.endpoint_a.port} con "
                    f"{device_b.name}:{link.endpoint_b.port}"
                ),
                a_device=device_a.name,
                a_port=link.endpoint_a.port,
                b_device=device_b.name,
                b_port=link.endpoint_b.port,
                cable=link.cable,
            )
        )

    # 3. Configuración IOS de routers y switches
    interfaces_by_device: dict[str, list[Interface]] = {}
    for interface in topology.interfaces:
        interfaces_by_device.setdefault(interface.device, []).append(interface)
    for device in topology.devices:
        if device.role not in _NETWORK_ROLES:
            continue
        compiled = _compile_ios_device(
            device,
            interfaces_by_device.get(device.id, []),
            obs_ports,
            is_new=device.name not in obs_devices,
        )
        if compiled is None:
            continue
        commands, touched = compiled
        ios_configured.append(device.name)
        if touched:
            description = f"Configurar {device.name}: " + ", ".join(
                interface.name for interface in touched
            )
        else:
            description = f"Configurar {device.name}"
        steps.append(
            ConfigureIosStep(
                id=_step_id(len(steps) + 1, "ios", device.id),
                description=description,
                device_name=device.name,
                commands=commands,
            )
        )

    # 4. Equipos finales (IP estática)
    devices_by_id = {device.id: device for device in topology.devices}
    for end_device in topology.end_devices:
        device = devices_by_id[end_device.device]
        spec = specs_by_id.get(end_device.device)
        if spec is None:
            continue
        host = _compile_host(device, spec, end_device, obs_ports)
        if host is None:
            continue
        hosts_configured.append(device.name)
        steps.append(
            ConfigureHostStep(
                id=_step_id(len(steps) + 1, "host", device.id),
                description=f"Configurar {device.name}: {host.ipv4} gateway {host.gateway}",
                device_name=device.name,
                host=host,
            )
        )

    # 5. Guardar el laboratorio si hubo cambios
    if steps and include_save:
        steps.append(
            SaveLabStep(
                id=_step_id(len(steps) + 1, "save", "lab"),
                description="Guardar el laboratorio en Packet Tracer",
            )
        )

    diff = PlanDiff(
        devices_to_create=tuple(devices_to_create),
        links_to_create=tuple(links_to_create),
        ios_devices_to_configure=tuple(ios_configured),
        host_devices_to_configure=tuple(hosts_configured),
    )
    risks = _unverified_catalog_risk(active_catalog) if steps else ()
    return CompiledPlan(steps=tuple(steps), diff=diff, risks=risks)


def summarize_observed(observed: ObservedState) -> dict[str, object]:
    """Resumen compacto y determinista del estado leído de vuelta."""
    return {
        "fingerprint": observed.fingerprint(),
        "pt_version": observed.pt_version,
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
            for device in sorted(observed.devices, key=lambda item: item.name)
        ],
        "links": [
            {
                "endpoint_a": [link.endpoint_a.device, link.endpoint_a.port],
                "endpoint_b": [link.endpoint_b.device, link.endpoint_b.port],
            }
            for link in observed.links
        ],
    }
