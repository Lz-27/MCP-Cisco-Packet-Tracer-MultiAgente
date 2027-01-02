"""Modelos de entrada planos para las herramientas MCP del corte mínimo.

Todos los campos usan primitivos, enums cerrados o listas de un solo nivel;
no hay uniones ``optional`` en los esquemas para evitar ``anyOf``/``oneOf``.
Los valores ausentes se representan con cadenas vacías o ``0`` y el servicio
los traduce al IR, donde se validan con las reglas estrictas de Pydantic.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from pt_mcp.network_core.ir import (
    AddressingMode,
    CableType,
    DeviceRole,
    InterfaceMode,
    InterfaceState,
)


class DeviceInput(BaseModel):
    """Equipo que se crea o sustituye en el IR."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        description="Identificador interno en minúsculas (slug)",
        examples=["r1"],
    )
    name: str = Field(
        description="Nombre visible del equipo en Packet Tracer",
        examples=["R1"],
    )
    model: str = Field(
        description="Modelo del catálogo de dispositivos",
        examples=["2911"],
    )
    role: DeviceRole = Field(
        description="Rol del equipo",
        examples=[DeviceRole.ROUTER],
    )
    x: float = Field(
        default=100,
        ge=0,
        le=10000,
        description="Coordenada X en la cuadrícula de PT",
        examples=[300],
    )
    y: float = Field(
        default=100,
        ge=0,
        le=10000,
        description="Coordenada Y en la cuadrícula de PT",
        examples=[120],
    )


class LinkInput(BaseModel):
    """Enlace físico entre dos puertos."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        description="Identificador del enlace en minúsculas",
        examples=["l-r1-pc1"],
    )
    a_device: str = Field(
        description="Id del equipo del extremo A",
        examples=["r1"],
    )
    a_port: str = Field(
        description="Puerto del extremo A",
        examples=["GigabitEthernet0/0"],
    )
    b_device: str = Field(
        description="Id del equipo del extremo B",
        examples=["pc1"],
    )
    b_port: str = Field(
        description="Puerto del extremo B",
        examples=["FastEthernet0"],
    )
    cable: CableType = Field(
        default=CableType.STRAIGHT_THROUGH,
        description="Tipo de cable",
        examples=[CableType.STRAIGHT_THROUGH],
    )


class VlanInput(BaseModel):
    """VLAN declarada en el IR."""

    model_config = ConfigDict(extra="forbid")

    vlan_id: int = Field(
        ge=1,
        le=4094,
        description="Identificador de VLAN (1-4094)",
        examples=[10],
    )
    name: str = Field(
        description="Nombre corto de la VLAN",
        examples=["USUARIOS"],
    )
    purpose: str = Field(
        description="Propósito de la VLAN",
        examples=["Equipos de usuarios"],
    )


class SubnetInput(BaseModel):
    """Subred IPv4 con gateway y hosts requeridos."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        description="Identificador de la subred",
        examples=["usuarios"],
    )
    vlan_id: int = Field(
        default=0,
        ge=0,
        le=4094,
        description="VLAN asociada; 0 si no aplica",
        examples=[10],
    )
    purpose: str = Field(
        description="Propósito de la subred",
        examples=["Usuarios con direccionamiento dinámico"],
    )
    cidr: str = Field(
        description="Red IPv4 en notación CIDR (sin bits de host)",
        examples=["192.168.10.0/24"],
    )
    gateway: str = Field(
        description="Dirección IPv4 de la gateway dentro de la subred",
        examples=["192.168.10.1"],
    )
    required_hosts: int = Field(
        default=1,
        ge=1,
        le=65534,
        description="Cantidad de hosts que debe admitir la subred",
        examples=[50],
    )


class InterfaceInput(BaseModel):
    """Interfaz lógica o física de un router o switch."""

    model_config = ConfigDict(extra="forbid")

    device: str = Field(
        description="Id del equipo dueño de la interfaz",
        examples=["r1"],
    )
    name: str = Field(
        description="Nombre del puerto o interfaz lógica",
        examples=["GigabitEthernet0/0"],
    )
    mode: InterfaceMode = Field(
        description="Modo de la interfaz",
        examples=[InterfaceMode.ROUTED],
    )
    ipv4: str = Field(
        default="",
        description="Dirección IPv4 con prefijo, o vacío si no aplica",
        examples=["192.168.10.1/24"],
    )
    vlan: int = Field(
        default=0,
        ge=0,
        le=4094,
        description="VLAN de acceso o etiqueta 802.1Q; 0 si no aplica",
        examples=[10],
    )
    allowed_vlans: list[int] = Field(
        default_factory=list,
        description="VLANs permitidas en un trunk (lista vacía si no aplica)",
        examples=[[10, 20]],
    )
    native_vlan: int = Field(
        default=0,
        ge=0,
        le=4094,
        description="VLAN nativa de un trunk; 0 si no aplica",
        examples=[99],
    )
    state: InterfaceState = Field(
        default=InterfaceState.UP,
        description="Estado administrativo deseado",
        examples=[InterfaceState.UP],
    )
    description: str = Field(
        default="",
        description="Descripción opcional del puerto",
        examples=["Enlace a PC1"],
    )


class EndDeviceInput(BaseModel):
    """Direccionamiento de una PC o servidor."""

    model_config = ConfigDict(extra="forbid")

    device: str = Field(
        description="Id del equipo final",
        examples=["pc1"],
    )
    mode: AddressingMode = Field(
        default=AddressingMode.STATIC,
        description="Modo de direccionamiento del equipo final",
        examples=[AddressingMode.STATIC],
    )
    ipv4: str = Field(
        default="",
        description="IPv4 con prefijo para modo static; vacío para dhcp",
        examples=["192.168.10.10/24"],
    )
    gateway: str = Field(
        default="",
        description="Gateway IPv4 para modo static; vacía para dhcp",
        examples=["192.168.10.1"],
    )
    dns_servers: list[str] = Field(
        default_factory=list,
        description="Servidores DNS para modo static (lista vacía si no hay)",
        examples=[["192.168.30.10"]],
    )
