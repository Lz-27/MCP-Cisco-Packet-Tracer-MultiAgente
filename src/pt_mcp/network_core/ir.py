"""Modelo de intención (IR) de una topología de laboratorio.

Todos los modelos son Pydantic estrictos en el sentido de que rechazan campos
desconocidos (``extra="forbid"``), son inmutables y validan rangos y formatos.
Las reglas semánticas entre campos (referencias, solapamientos, VLANs, etc.)
viven en los validadores de la Fase 2, que devuelven hallazgos con código,
ubicación y corrección sugerida.

Los secretos nunca forman parte del IR: solo se admiten referencias
``env:VARIABLE`` o ``keyring:nombre`` en campos ``*_ref``.
"""

from __future__ import annotations

import ipaddress
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

STRICT_MODEL = ConfigDict(extra="forbid", frozen=True)

# --- Tipos reutilizables -----------------------------------------------------

IdPattern = r"^[a-z][a-z0-9_-]{0,31}$"
DeviceId = Annotated[str, StringConstraints(pattern=IdPattern)]
SubnetId = Annotated[str, StringConstraints(pattern=IdPattern)]
ServiceId = Annotated[str, StringConstraints(pattern=IdPattern)]
TestCaseId = Annotated[str, StringConstraints(pattern=IdPattern)]

DeviceName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,62}$")]
ModelName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")]
PortName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9/._-]{0,47}$")]
IosName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")]
Username = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,31}$")]
Hostname = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=253,
        pattern=(
            r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
            r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
        ),
    ),
]
SafeText = Annotated[
    str,
    StringConstraints(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f\x7f]+$"),
]
ShortText = Annotated[
    str,
    StringConstraints(min_length=1, max_length=32, pattern=r"^[^\x00-\x1f\x7f]+$"),
]
SecretRef = Annotated[
    str,
    StringConstraints(
        pattern=r"^(?:env:[A-Z_][A-Z0-9_]{0,63}|keyring:[A-Za-z_][A-Za-z0-9_.-]{0,63})$"
    ),
]
VlanId = Annotated[int, Field(ge=1, le=4094, strict=True)]
PortNumber = Annotated[int, Field(ge=1, le=65535, strict=True)]
Coordinate = Annotated[float, Field(ge=0, le=10000, allow_inf_nan=False)]


def _validate_ipv4_network(value: object) -> object:
    """Rechaza CIDR con bits de host activos, por ejemplo 192.168.10.1/24."""
    if isinstance(value, str):
        try:
            ipaddress.IPv4Network(value, strict=True)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
    return value


Cidr = Annotated[IPv4Network, BeforeValidator(_validate_ipv4_network)]


def _normalize_acl_address(value: str) -> str:
    if value == "any":
        return value
    try:
        return str(ipaddress.IPv4Network(value, strict=True))
    except ValueError as exc:
        raise ValueError("Usa 'any', una red CIDR o una IPv4 individual") from exc


AclAddress = Annotated[str, AfterValidator(_normalize_acl_address)]


# --- Enumerados --------------------------------------------------------------


class SecurityProfile(StrEnum):
    STANDARD = "standard"
    STRICT = "strict"


class DeviceRole(StrEnum):
    ROUTER = "router"
    SWITCH = "switch"
    SERVER = "server"
    PC = "pc"


class InterfaceMode(StrEnum):
    ROUTED = "routed"
    ACCESS = "access"
    TRUNK = "trunk"
    SUBINTERFACE = "subinterface"


class InterfaceState(StrEnum):
    UP = "up"
    DOWN = "down"


class CableType(StrEnum):
    STRAIGHT_THROUGH = "straight_through"
    CROSS_OVER = "cross_over"
    AUTO = "auto"


class AddressingMode(StrEnum):
    STATIC = "static"
    DHCP = "dhcp"


class AclAction(StrEnum):
    PERMIT = "permit"
    DENY = "deny"


class AclProtocol(StrEnum):
    IP = "ip"
    TCP = "tcp"
    UDP = "udp"
    ICMP = "icmp"


class AclDirection(StrEnum):
    IN = "in"
    OUT = "out"


class TestProtocol(StrEnum):
    ICMP = "icmp"
    TCP = "tcp"
    UDP = "udp"
    DNS = "dns"
    HTTP = "http"


class ExpectedOutcome(StrEnum):
    ALLOW = "allow"
    BLOCK = "block"


# --- Metadatos y dispositivos ------------------------------------------------


class Meta(BaseModel):
    model_config = STRICT_MODEL

    name: SafeText
    security_profile: SecurityProfile = SecurityProfile.STANDARD
    pt_version: Annotated[str, StringConstraints(pattern=r"^\d+\.\d+(?:\.\d+)?$")] | None = None


class Position(BaseModel):
    model_config = STRICT_MODEL

    x: Coordinate
    y: Coordinate


class Device(BaseModel):
    model_config = STRICT_MODEL

    id: DeviceId
    name: DeviceName
    model: ModelName
    role: DeviceRole
    position: Position


# --- Interfaces y enlaces ----------------------------------------------------


class Interface(BaseModel):
    """Configuración L2/L3 de una interfaz.

    ``vlan`` es la VLAN de acceso o la etiqueta 802.1Q de una subinterfaz.
    ``native_vlan`` es la VLAN nativa de un trunk o, en una subinterfaz, indica
    encapsulación ``dot1Q nativa``. ``allowed_vlans`` solo aplica a trunks.
    """

    model_config = STRICT_MODEL

    device: DeviceId
    name: PortName
    mode: InterfaceMode
    ipv4: IPv4Interface | None = None
    vlan: VlanId | None = None
    allowed_vlans: tuple[VlanId, ...] = ()
    native_vlan: VlanId | None = None
    state: InterfaceState = InterfaceState.UP
    description: SafeText | None = None


class LinkEnd(BaseModel):
    model_config = STRICT_MODEL

    device: DeviceId
    port: PortName


class Link(BaseModel):
    model_config = STRICT_MODEL

    id: Annotated[str, StringConstraints(pattern=IdPattern)]
    endpoint_a: LinkEnd
    endpoint_b: LinkEnd
    cable: CableType


# --- Direccionamiento --------------------------------------------------------


class Vlan(BaseModel):
    model_config = STRICT_MODEL

    vlan_id: VlanId
    name: ShortText
    purpose: SafeText


class Subnet(BaseModel):
    model_config = STRICT_MODEL

    id: SubnetId
    vlan_id: VlanId | None = None
    purpose: SafeText
    cidr: Cidr
    gateway: IPv4Address
    required_hosts: Annotated[int, Field(ge=1, le=65534, strict=True)]


class EndDevice(BaseModel):
    """Direccionamiento de un equipo final (PC o servidor)."""

    model_config = STRICT_MODEL

    device: DeviceId
    mode: AddressingMode
    ipv4: IPv4Interface | None = None
    gateway: IPv4Address | None = None
    dns_servers: tuple[IPv4Address, ...] = ()

    @model_validator(mode="after")
    def _check_addressing(self) -> Self:
        if self.mode is AddressingMode.STATIC:
            if self.ipv4 is None or self.gateway is None:
                raise ValueError("Un equipo con IP estática requiere ipv4 y gateway")
        elif self.ipv4 is not None or self.gateway is not None or self.dns_servers:
            raise ValueError(
                "Un equipo con DHCP no puede fijar ipv4, gateway ni dns_servers en el IR"
            )
        return self


# --- Enrutamiento, ACLs y servicios ------------------------------------------


class Route(BaseModel):
    model_config = STRICT_MODEL

    device: DeviceId
    destination: Cidr
    next_hop: IPv4Address | None = None
    exit_interface: PortName | None = None
    metric: Annotated[int, Field(ge=1, le=255, strict=True)] = 1
    description: SafeText | None = None

    @model_validator(mode="after")
    def _check_path(self) -> Self:
        if self.next_hop is None and self.exit_interface is None:
            raise ValueError("Una ruta estática requiere next_hop o exit_interface")
        return self


class AclRule(BaseModel):
    model_config = STRICT_MODEL

    action: AclAction
    protocol: AclProtocol = AclProtocol.IP
    source: AclAddress
    destination: AclAddress
    destination_port: PortNumber | None = None
    justification: SafeText | None = None

    @model_validator(mode="after")
    def _check_port(self) -> Self:
        if self.destination_port is not None and self.protocol not in (
            AclProtocol.TCP,
            AclProtocol.UDP,
        ):
            raise ValueError("destination_port solo aplica a tcp o udp")
        return self


class AclAttachment(BaseModel):
    model_config = STRICT_MODEL

    interface: PortName
    direction: AclDirection


class Acl(BaseModel):
    model_config = STRICT_MODEL

    name: IosName
    device: DeviceId
    rules: tuple[AclRule, ...] = ()
    attachments: tuple[AclAttachment, ...] = ()


class IpRange(BaseModel):
    model_config = STRICT_MODEL

    start: IPv4Address
    end: IPv4Address

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.start > self.end:
            raise ValueError("El rango debe tener start <= end")
        return self


class DhcpPool(BaseModel):
    model_config = STRICT_MODEL

    id: ServiceId
    device: DeviceId
    name: IosName
    subnet_id: SubnetId
    excluded: tuple[IpRange, ...] = ()


class DnsRecord(BaseModel):
    model_config = STRICT_MODEL

    name: Hostname
    address: IPv4Address


class DnsService(BaseModel):
    model_config = STRICT_MODEL

    device: DeviceId
    enabled: bool = True
    records: tuple[DnsRecord, ...] = ()


class HttpService(BaseModel):
    model_config = STRICT_MODEL

    device: DeviceId
    enabled: bool = True


class SshService(BaseModel):
    model_config = STRICT_MODEL

    device: DeviceId
    username: Username
    password_ref: SecretRef
    enable_secret_ref: SecretRef
    domain_name: Hostname
    rsa_bits: Literal[1024, 2048] = 1024
    enabled: bool = True


class Services(BaseModel):
    model_config = STRICT_MODEL

    dhcp_pools: tuple[DhcpPool, ...] = ()
    dns: tuple[DnsService, ...] = ()
    http: tuple[HttpService, ...] = ()
    ssh: tuple[SshService, ...] = ()


# --- Pruebas de conectividad -------------------------------------------------


class TestCase(BaseModel):
    model_config = STRICT_MODEL

    id: TestCaseId
    description: SafeText | None = None
    source: DeviceId
    destination: DeviceId
    protocol: TestProtocol = TestProtocol.ICMP
    port: PortNumber | None = None
    expected: ExpectedOutcome

    @model_validator(mode="after")
    def _check_port(self) -> Self:
        if self.port is not None and self.protocol not in (TestProtocol.TCP, TestProtocol.UDP):
            raise ValueError("port solo aplica a tcp o udp")
        return self


# --- Raíz --------------------------------------------------------------------


class TopologyIR(BaseModel):
    """Intención completa de la topología. Versión de esquema actual: ``1.0``."""

    model_config = STRICT_MODEL

    schema_version: Literal["1.0"] = "1.0"
    meta: Meta
    devices: tuple[Device, ...] = ()
    interfaces: tuple[Interface, ...] = ()
    links: tuple[Link, ...] = ()
    vlans: tuple[Vlan, ...] = ()
    subnets: tuple[Subnet, ...] = ()
    routing: tuple[Route, ...] = ()
    acls: tuple[Acl, ...] = ()
    services: Services = Field(default_factory=Services)
    end_devices: tuple[EndDevice, ...] = ()
    test_cases: tuple[TestCase, ...] = ()

    @model_validator(mode="after")
    def _reject_duplicate_ids(self) -> Self:
        groups = {
            "devices": [device.id for device in self.devices],
            "links": [link.id for link in self.links],
            "vlans": [str(vlan.vlan_id) for vlan in self.vlans],
            "subnets": [subnet.id for subnet in self.subnets],
            "test_cases": [case.id for case in self.test_cases],
        }
        for name, ids in groups.items():
            if len(ids) != len(set(ids)):
                raise ValueError(f"Identificadores duplicados en {name}")
        return self
