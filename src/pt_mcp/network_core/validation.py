"""Validadores deterministas del IR contra el catálogo.

Cada hallazgo lleva un código estable de :class:`ErrorCode`, una ubicación
JSON Pointer sobre el IR y una corrección sugerida. La validación no toca
Packet Tracer ni el sistema de archivos: solo el IR y el catálogo recibidos.
"""

from __future__ import annotations

import re
from ipaddress import IPv4Address, IPv4Interface, IPv4Network

from pt_mcp.network_core.catalog import Catalog, DeviceSpec, PortKind
from pt_mcp.network_core.errors import ErrorCode, Finding, Severity
from pt_mcp.network_core.ir import (
    AclProtocol,
    Device,
    DeviceRole,
    Interface,
    InterfaceMode,
    Link,
    Subnet,
    TopologyIR,
)

_IOS_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
_SVI_RE = re.compile(r"^Vlan\d{1,4}$")


def _finding(
    code: ErrorCode,
    message: str,
    location: str,
    suggested_fix: str | None = None,
) -> Finding:
    return Finding(
        code=code,
        severity=Severity.BLOCKING,
        message=message,
        location=location,
        suggested_fix=suggested_fix,
    )


def _is_network_or_broadcast(interface: IPv4Interface) -> bool:
    network = interface.network
    if network.prefixlen >= 31:
        return False
    return interface.ip in (network.network_address, network.broadcast_address)


def _usable_hosts(network: IPv4Network) -> int:
    if network.prefixlen >= 31:
        return network.num_addresses
    return network.num_addresses - 2


def _validate_devices(
    topology: TopologyIR, catalog: Catalog
) -> tuple[list[Finding], dict[str, Device], dict[str, DeviceSpec]]:
    findings: list[Finding] = []
    devices_by_id: dict[str, Device] = {}
    specs_by_id: dict[str, DeviceSpec] = {}
    seen_names: dict[str, int] = {}

    for index, device in enumerate(topology.devices):
        devices_by_id[device.id] = device
        if device.name in seen_names:
            findings.append(
                _finding(
                    ErrorCode.INVALID_IR,
                    f"El nombre {device.name!r} ya lo usa otro equipo",
                    f"/devices/{index}/name",
                    "Usa un nombre único por equipo en el laboratorio.",
                )
            )
        else:
            seen_names[device.name] = index

        spec = catalog.get_device(device.model)
        if spec is None:
            findings.append(
                _finding(
                    ErrorCode.MODEL_NOT_FOUND,
                    f"El modelo {device.model!r} no está en el catálogo",
                    f"/devices/{index}/model",
                    "Consulta get_catalog y elige un modelo disponible.",
                )
            )
            continue
        specs_by_id[device.id] = spec
        if spec.role is not device.role:
            findings.append(
                _finding(
                    ErrorCode.INVALID_IR,
                    f"El modelo {device.model!r} tiene rol {spec.role.value!r}, no "
                    f"{device.role.value!r}",
                    f"/devices/{index}/role",
                    f"Cambia el rol a {spec.role.value!r} o elige otro modelo.",
                )
            )
        if device.role in (DeviceRole.ROUTER, DeviceRole.SWITCH) and not _IOS_HOSTNAME_RE.match(
            device.name
        ):
            findings.append(
                _finding(
                    ErrorCode.INVALID_IR,
                    f"El nombre {device.name!r} no es un hostname IOS válido",
                    f"/devices/{index}/name",
                    "Usa letras, números y guiones, empezando por letra o número (máx. 63).",
                )
            )
    return findings, devices_by_id, specs_by_id


def _validate_subnets(topology: TopologyIR) -> list[Finding]:
    findings: list[Finding] = []
    for index, subnet in enumerate(topology.subnets):
        usable = _usable_hosts(subnet.cidr)
        if subnet.required_hosts > usable:
            findings.append(
                _finding(
                    ErrorCode.VLSM_INSUFFICIENT,
                    f"La subred {subnet.id} admite {usable} hosts y se piden "
                    f"{subnet.required_hosts}",
                    f"/subnets/{index}/required_hosts",
                    "Amplía el prefijo de la subred o reduce required_hosts.",
                )
            )
        location = f"/subnets/{index}/gateway"
        if subnet.gateway not in subnet.cidr:
            findings.append(
                _finding(
                    ErrorCode.GATEWAY_OUTSIDE_SUBNET,
                    f"La gateway {subnet.gateway} está fuera de {subnet.cidr}",
                    location,
                    f"Usa una dirección dentro de {subnet.cidr}.",
                )
            )
        elif subnet.cidr.prefixlen < 31 and subnet.gateway in (
            subnet.cidr.network_address,
            subnet.cidr.broadcast_address,
        ):
            findings.append(
                _finding(
                    ErrorCode.GATEWAY_OUTSIDE_SUBNET,
                    f"La gateway {subnet.gateway} es la dirección de red o broadcast",
                    location,
                    "Usa la primera dirección útil de la subred.",
                )
            )
        for other_index in range(index):
            other: Subnet = topology.subnets[other_index]
            if subnet.cidr.overlaps(other.cidr):
                findings.append(
                    _finding(
                        ErrorCode.SUBNET_OVERLAP,
                        f"La subred {subnet.id} ({subnet.cidr}) se solapa con {other.id} "
                        f"({other.cidr})",
                        f"/subnets/{index}/cidr",
                        "Divide el direccionamiento para que las subredes no se solapen.",
                    )
                )
    return findings


def _validate_vlans(topology: TopologyIR) -> list[Finding]:
    findings: list[Finding] = []
    declared = {vlan.vlan_id for vlan in topology.vlans}
    for index, interface in enumerate(topology.interfaces):
        base = f"/interfaces/{index}"
        if interface.vlan is not None and interface.vlan not in declared:
            findings.append(
                _finding(
                    ErrorCode.VLAN_UNDECLARED,
                    f"La VLAN {interface.vlan} no está declarada en vlans",
                    f"{base}/vlan",
                    "Declara la VLAN en vlans antes de usarla en una interfaz.",
                )
            )
        if interface.native_vlan is not None and interface.native_vlan not in declared:
            findings.append(
                _finding(
                    ErrorCode.VLAN_UNDECLARED,
                    f"La VLAN nativa {interface.native_vlan} no está declarada",
                    f"{base}/native_vlan",
                    "Declara la VLAN nativa en vlans o usa una existente.",
                )
            )
        for vlan_index, vlan_id in enumerate(interface.allowed_vlans):
            if vlan_id not in declared:
                findings.append(
                    _finding(
                        ErrorCode.VLAN_UNDECLARED,
                        f"La VLAN {vlan_id} de allowed_vlans no está declarada",
                        f"{base}/allowed_vlans/{vlan_index}",
                        "Declara todas las VLAN permitidas en vlans.",
                    )
                )
    return findings


def _validate_interfaces(
    topology: TopologyIR,
    devices: dict[str, Device],
    specs: dict[str, DeviceSpec],
) -> tuple[list[Finding], dict[IPv4Address, str]]:
    findings: list[Finding] = []
    seen_ports: dict[tuple[str, str], int] = {}
    ip_locations: dict[IPv4Address, str] = {}

    for index, interface in enumerate(topology.interfaces):
        base = f"/interfaces/{index}"
        device = devices.get(interface.device)
        if device is None:
            findings.append(
                _finding(
                    ErrorCode.DEVICE_NOT_FOUND,
                    f"La interfaz referencia un equipo inexistente: {interface.device}",
                    f"{base}/device",
                    "Usa el id de un equipo declarado en devices.",
                )
            )
            continue
        spec = specs.get(interface.device)
        if spec is not None and not _interface_port_exists(interface, spec):
            findings.append(
                _finding(
                    ErrorCode.PORT_NOT_FOUND,
                    f"El puerto {interface.name!r} no existe en {device.model}",
                    f"{base}/name",
                    "Consulta los puertos del modelo con get_catalog.",
                )
            )
        key = (interface.device, interface.name)
        if key in seen_ports:
            findings.append(
                _finding(
                    ErrorCode.PORT_OCCUPIED,
                    f"El puerto {interface.name} de {device.name} está configurado dos veces",
                    f"{base}/name",
                    "Deja una sola entrada por equipo y puerto.",
                )
            )
        else:
            seen_ports[key] = index

        if device.role in (DeviceRole.ROUTER, DeviceRole.SWITCH):
            _validate_ios_interface(interface, index, findings)

        if interface.ipv4 is None:
            continue
        if _is_network_or_broadcast(interface.ipv4):
            findings.append(
                _finding(
                    ErrorCode.NETWORK_OR_BROADCAST_ADDRESS,
                    f"{interface.ipv4} es dirección de red o broadcast",
                    f"{base}/ipv4",
                    "Asigna una dirección de host utilizable.",
                )
            )
        if interface.ipv4.ip in ip_locations:
            findings.append(
                _finding(
                    ErrorCode.IP_DUPLICATE,
                    f"La IP {interface.ipv4.ip} ya está asignada en otra interfaz",
                    f"{base}/ipv4",
                    "Usa una dirección IPv4 única.",
                )
            )
        else:
            ip_locations[interface.ipv4.ip] = f"{base}/ipv4"
    return findings, ip_locations


def _interface_port_exists(interface: Interface, spec: DeviceSpec) -> bool:
    """Acepta puertos físicos y las interfaces lógicas del MVP.

    Una subinterfaz ``Padre.N`` exige que ``Padre`` exista en el modelo y que
    ``N`` coincida con ``vlan``. Una SVI ``Vlan99`` se admite en switches.
    """
    physical = {port.name for port in spec.ports}
    if interface.name in physical:
        return True
    if interface.mode is InterfaceMode.SUBINTERFACE and "." in interface.name:
        parent, _, suffix = interface.name.rpartition(".")
        return (
            parent in physical
            and suffix.isdigit()
            and (interface.vlan is None or suffix == str(interface.vlan))
        )
    return bool(
        interface.mode is InterfaceMode.ROUTED
        and spec.role is DeviceRole.SWITCH
        and _SVI_RE.match(interface.name)
    )


def _validate_ios_interface(interface: Interface, index: int, findings: list[Finding]) -> None:
    if interface.description is None:
        return
    location = f"/interfaces/{index}/description"
    if interface.description != interface.description.strip():
        findings.append(
            _finding(
                ErrorCode.INVALID_IR,
                "La descripción no puede empezar ni terminar con espacios",
                location,
                "Recorta los espacios al inicio y al final.",
            )
        )
    if len("description ") + len(interface.description) > 200:
        findings.append(
            _finding(
                ErrorCode.INVALID_IR,
                "La descripción supera el máximo de 188 caracteres de un comando IOS",
                location,
                "Acorta la descripción.",
            )
        )


def _validate_links(
    topology: TopologyIR,
    catalog: Catalog,
    devices: dict[str, Device],
    specs: dict[str, DeviceSpec],
) -> list[Finding]:
    findings: list[Finding] = []
    occupied: dict[tuple[str, str], int] = {}

    for index, link in enumerate(topology.links):
        base = f"/links/{index}"
        endpoints = (
            ("endpoint_a", link.endpoint_a.device, link.endpoint_a.port),
            ("endpoint_b", link.endpoint_b.device, link.endpoint_b.port),
        )
        kinds: list[PortKind | None] = []
        for field, device_id, port_name in endpoints:
            location = f"{base}/{field}"
            device = devices.get(device_id)
            if device is None:
                findings.append(
                    _finding(
                        ErrorCode.DEVICE_NOT_FOUND,
                        f"El enlace referencia un equipo inexistente: {device_id}",
                        f"{location}/device",
                        "Usa el id de un equipo declarado en devices.",
                    )
                )
                kinds.append(None)
                continue
            spec = specs.get(device_id)
            port_kind = None
            if spec is not None:
                for port_spec in spec.ports:
                    if port_spec.name == port_name:
                        port_kind = port_spec.kind
                        break
                if port_kind is None:
                    findings.append(
                        _finding(
                            ErrorCode.PORT_NOT_FOUND,
                            f"El puerto {port_name!r} no existe en {device.model}",
                            f"{location}/port",
                            "Consulta los puertos del modelo con get_catalog.",
                        )
                    )
            kinds.append(port_kind)
            key = (device_id, port_name)
            if key in occupied:
                findings.append(
                    _finding(
                        ErrorCode.PORT_OCCUPIED,
                        f"El puerto {port_name} de {device.name} ya está usado por otro enlace",
                        f"{location}/port",
                        "Libera el puerto o usa otro extremo.",
                    )
                )
            else:
                occupied[key] = index

        _validate_cable(link, index, catalog, kinds, findings)
        if link.endpoint_a == link.endpoint_b or (
            link.endpoint_a.device == link.endpoint_b.device
            and link.endpoint_a.port == link.endpoint_b.port
        ):
            findings.append(
                _finding(
                    ErrorCode.INVALID_IR,
                    "Un enlace no puede conectar un puerto consigo mismo",
                    f"{base}/endpoint_b",
                    "Elige dos puertos distintos.",
                )
            )
    return findings


def _validate_cable(
    link: Link,
    index: int,
    catalog: Catalog,
    kinds: list[PortKind | None],
    findings: list[Finding],
) -> None:
    spec = catalog.get_cable(link.cable)
    if spec is None:
        findings.append(
            _finding(
                ErrorCode.CABLE_INCOMPATIBLE,
                f"El cable {link.cable.value!r} no está en el catálogo",
                f"/links/{index}/cable",
                "Consulta los cables disponibles con get_catalog.",
            )
        )
        return
    kind_a, kind_b = kinds
    if kind_a is None or kind_b is None:
        return
    if (kind_a, kind_b) not in spec.compatible_port_kinds:
        findings.append(
            _finding(
                ErrorCode.CABLE_INCOMPATIBLE,
                f"El cable {link.cable.value!r} no es compatible con {kind_a.value} y "
                f"{kind_b.value}",
                f"/links/{index}/cable",
                "Elige un cable compatible con ambos puertos.",
            )
        )


def _validate_end_devices(
    topology: TopologyIR,
    devices: dict[str, Device],
    ip_locations: dict[IPv4Address, str],
) -> list[Finding]:
    findings: list[Finding] = []
    seen_devices: set[str] = set()
    for index, end_device in enumerate(topology.end_devices):
        base = f"/end_devices/{index}"
        device = devices.get(end_device.device)
        if device is None:
            findings.append(
                _finding(
                    ErrorCode.DEVICE_NOT_FOUND,
                    f"El equipo final referencia un equipo inexistente: {end_device.device}",
                    f"{base}/device",
                    "Usa el id de un equipo declarado en devices.",
                )
            )
            continue
        if device.role not in (DeviceRole.PC, DeviceRole.SERVER):
            findings.append(
                _finding(
                    ErrorCode.INVALID_IR,
                    f"{device.name} no es un equipo final (rol {device.role.value})",
                    f"{base}/device",
                    "Declara el direccionamiento de PC o Server en end_devices; los "
                    "routers y switches se configuran en interfaces.",
                )
            )
        if end_device.device in seen_devices:
            findings.append(
                _finding(
                    ErrorCode.INVALID_IR,
                    f"El equipo {device.name} tiene dos entradas en end_devices",
                    f"{base}/device",
                    "Deja una sola entrada por equipo final.",
                )
            )
        seen_devices.add(end_device.device)

        if end_device.ipv4 is None:
            continue
        if _is_network_or_broadcast(end_device.ipv4):
            findings.append(
                _finding(
                    ErrorCode.NETWORK_OR_BROADCAST_ADDRESS,
                    f"{end_device.ipv4} es dirección de red o broadcast",
                    f"{base}/ipv4",
                    "Asigna una dirección de host utilizable.",
                )
            )
        if end_device.ipv4.ip in ip_locations:
            findings.append(
                _finding(
                    ErrorCode.IP_DUPLICATE,
                    f"La IP {end_device.ipv4.ip} ya está asignada en otro equipo",
                    f"{base}/ipv4",
                    "Usa una dirección IPv4 única.",
                )
            )
        else:
            ip_locations[end_device.ipv4.ip] = f"{base}/ipv4"
        if end_device.gateway is not None and (
            end_device.gateway not in end_device.ipv4.network
            or end_device.gateway == end_device.ipv4.ip
        ):
            findings.append(
                _finding(
                    ErrorCode.GATEWAY_OUTSIDE_SUBNET,
                    f"La gateway {end_device.gateway} no es válida para {end_device.ipv4.network}",
                    f"{base}/gateway",
                    "Usa una gateway de la misma subred y distinta a la IP del equipo.",
                )
            )
    return findings


def _validate_references(
    topology: TopologyIR, devices: dict[str, Device], specs: dict[str, DeviceSpec]
) -> list[Finding]:
    findings: list[Finding] = []
    for index, route in enumerate(topology.routing):
        base = f"/routing/{index}"
        if route.device not in devices:
            findings.append(
                _finding(
                    ErrorCode.DEVICE_NOT_FOUND,
                    f"La ruta referencia un equipo inexistente: {route.device}",
                    f"{base}/device",
                    "Usa el id de un router declarado en devices.",
                )
            )
        elif devices[route.device].role is not DeviceRole.ROUTER:
            findings.append(
                _finding(
                    ErrorCode.INVALID_IR,
                    f"La ruta está asignada a {devices[route.device].name}, que no es router",
                    f"{base}/device",
                    "Asigna rutas estáticas solo a routers.",
                )
            )
        if route.exit_interface is not None:
            spec = specs.get(route.device)
            if spec is not None and route.exit_interface not in {port.name for port in spec.ports}:
                findings.append(
                    _finding(
                        ErrorCode.PORT_NOT_FOUND,
                        f"El puerto {route.exit_interface!r} no existe en el router",
                        f"{base}/exit_interface",
                        "Consulta los puertos del router con get_catalog.",
                    )
                )

    for index, acl in enumerate(topology.acls):
        base = f"/acls/{index}"
        if acl.device not in devices:
            findings.append(
                _finding(
                    ErrorCode.DEVICE_NOT_FOUND,
                    f"La ACL referencia un equipo inexistente: {acl.device}",
                    f"{base}/device",
                    "Usa el id de un equipo declarado en devices.",
                )
            )
        for rule_index, rule in enumerate(acl.rules):
            if rule.destination_port is not None and rule.protocol not in (
                AclProtocol.TCP,
                AclProtocol.UDP,
            ):
                findings.append(
                    _finding(
                        ErrorCode.INVALID_IR,
                        "destination_port solo aplica a tcp o udp",
                        f"{base}/rules/{rule_index}/destination_port",
                        "Quita el puerto o usa protocolo tcp/udp.",
                    )
                )

    for index, test in enumerate(topology.test_cases):
        for field in ("source", "destination"):
            device_id = getattr(test, field)
            if device_id not in devices:
                findings.append(
                    _finding(
                        ErrorCode.DEVICE_NOT_FOUND,
                        f"El caso de prueba referencia un equipo inexistente: {device_id}",
                        f"/test_cases/{index}/{field}",
                        "Usa ids de equipos declarados en devices.",
                    )
                )

    return findings


def validate_topology(topology: TopologyIR, catalog: Catalog) -> tuple[Finding, ...]:
    """Valida el IR contra el catálogo y devuelve los hallazgos en orden estable."""
    findings, devices, specs = _validate_devices(topology, catalog)
    findings.extend(_validate_subnets(topology))
    findings.extend(_validate_vlans(topology))
    interface_findings, ip_locations = _validate_interfaces(topology, devices, specs)
    findings.extend(interface_findings)
    findings.extend(_validate_links(topology, catalog, devices, specs))
    findings.extend(_validate_end_devices(topology, devices, ip_locations))
    findings.extend(_validate_references(topology, devices, specs))
    return tuple(findings)


def blocking_findings(findings: tuple[Finding, ...]) -> tuple[Finding, ...]:
    return tuple(item for item in findings if item.severity is Severity.BLOCKING)
