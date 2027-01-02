"""Parser de comandos IOS con allowlist por modo para el corte mínimo.

No interpreta IOS completo: acepta solo las formas exactas que el compilador
del MVP puede generar. Cualquier otro comando, incluidas formas destructivas o
saltos de línea inyectados, se rechaza con ``COMMAND_REJECTED``.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Interface

from pt_mcp.network_core.errors import ErrorCode, PtMcpError

MAX_COMMAND_LENGTH = 200
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_INTERFACE_RE = re.compile(r"^interface (?P<name>[A-Za-z][A-Za-z0-9/._-]{0,47})$")
_IP_ADDRESS_RE = re.compile(
    r"^ip address (?P<ip>\d{1,3}(?:\.\d{1,3}){3}) (?P<mask>\d{1,3}(?:\.\d{1,3}){3})$"
)
_HOSTNAME_RE = re.compile(r"^hostname (?P<name>[A-Za-z0-9][A-Za-z0-9-]{0,62})$")
_DESCRIPTION_RE = re.compile(r"^description (?P<text>\S(?:.{0,198}\S)?)$")

_ALLOWLIST_HINT = (
    "Usa solo comandos de la allowlist del corte mínimo; no se permiten saltos de línea, "
    "comandos destructivos ni modos no soportados."
)


class CliMode(StrEnum):
    USER_EXEC = "user_exec"
    PRIVILEGED_EXEC = "privileged_exec"
    GLOBAL_CONFIG = "global_config"
    INTERFACE_CONFIG = "interface_config"


class CliAction(StrEnum):
    ENABLE = "enable"
    CONFIGURE_TERMINAL = "configure_terminal"
    HOSTNAME = "hostname"
    INTERFACE = "interface"
    IP_ADDRESS = "ip_address"
    DESCRIPTION = "description"
    NO_SHUTDOWN = "no_shutdown"
    SHUTDOWN = "shutdown"
    END = "end"
    EXIT = "exit"


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    raw: str
    action: CliAction
    mode: CliMode
    arg: str | None = None
    ipv4: IPv4Interface | None = None


def reject_command(index: int, message: str, *, prefix: str = "commands") -> PtMcpError:
    return PtMcpError(
        ErrorCode.COMMAND_REJECTED,
        message,
        location=f"{prefix}[{index}]",
        suggested_fix=_ALLOWLIST_HINT,
    )


def _check_shape(raw: str, index: int, prefix: str) -> None:
    if not isinstance(raw, str) or not 1 <= len(raw) <= MAX_COMMAND_LENGTH:
        raise reject_command(
            index,
            f"El comando debe ser texto de 1 a {MAX_COMMAND_LENGTH} caracteres",
            prefix=prefix,
        )
    if _CONTROL_RE.search(raw):
        raise reject_command(
            index,
            "El comando contiene caracteres de control o saltos de línea",
            prefix=prefix,
        )
    if raw != raw.strip():
        raise reject_command(
            index,
            "El comando no puede tener espacios al inicio ni al final",
            prefix=prefix,
        )


def _parse_ip_address(raw: str, index: int, prefix: str) -> IPv4Interface:
    match = _IP_ADDRESS_RE.match(raw)
    if match is None:
        raise reject_command(index, "Forma de ip address no permitida", prefix=prefix)
    try:
        address = ipaddress.IPv4Address(match.group("ip"))
        mask = ipaddress.IPv4Network(f"0.0.0.0/{match.group('mask')}", strict=False)
    except ValueError as exc:
        raise reject_command(index, f"IP o máscara inválida: {exc}", prefix=prefix) from exc
    return IPv4Interface(f"{address}/{mask.prefixlen}")


def validate_cli_session(
    commands: Sequence[str], *, location_prefix: str = "commands"
) -> tuple[ParsedCommand, ...]:
    """Valida una sesión completa y devuelve los comandos tipados.

    La sesión empieza en modo usuario; ``enable`` no se asume implícito.
    """
    mode = CliMode.USER_EXEC
    parsed: list[ParsedCommand] = []

    for index, raw in enumerate(commands):
        _check_shape(raw, index, location_prefix)
        executed_in = mode

        if mode is CliMode.USER_EXEC:
            if raw != "enable":
                raise reject_command(
                    index,
                    f"Comando no permitido en modo {mode.value}: {raw!r}",
                    prefix=location_prefix,
                )
            parsed.append(ParsedCommand(raw=raw, action=CliAction.ENABLE, mode=executed_in))
            mode = CliMode.PRIVILEGED_EXEC
            continue

        if mode is CliMode.PRIVILEGED_EXEC:
            if raw == "configure terminal":
                parsed.append(
                    ParsedCommand(
                        raw=raw, action=CliAction.CONFIGURE_TERMINAL, mode=executed_in
                    )
                )
                mode = CliMode.GLOBAL_CONFIG
                continue
            raise reject_command(
                index,
                f"Comando no permitido en modo {mode.value}: {raw!r}",
                prefix=location_prefix,
            )

        if mode is CliMode.GLOBAL_CONFIG:
            if raw == "end":
                parsed.append(ParsedCommand(raw=raw, action=CliAction.END, mode=executed_in))
                mode = CliMode.PRIVILEGED_EXEC
                continue
            if raw == "exit":
                parsed.append(ParsedCommand(raw=raw, action=CliAction.EXIT, mode=executed_in))
                mode = CliMode.PRIVILEGED_EXEC
                continue
            hostname = _HOSTNAME_RE.match(raw)
            if hostname is not None:
                parsed.append(
                    ParsedCommand(
                        raw=raw,
                        action=CliAction.HOSTNAME,
                        mode=executed_in,
                        arg=hostname.group("name"),
                    )
                )
                continue
            interface = _INTERFACE_RE.match(raw)
            if interface is not None:
                parsed.append(
                    ParsedCommand(
                        raw=raw,
                        action=CliAction.INTERFACE,
                        mode=executed_in,
                        arg=interface.group("name"),
                    )
                )
                mode = CliMode.INTERFACE_CONFIG
                continue
            raise reject_command(
                index,
                f"Comando no permitido en modo {mode.value}: {raw!r}",
                prefix=location_prefix,
            )

        # Interfaz
        if raw == "end":
            parsed.append(ParsedCommand(raw=raw, action=CliAction.END, mode=executed_in))
            mode = CliMode.PRIVILEGED_EXEC
        elif raw == "exit":
            parsed.append(ParsedCommand(raw=raw, action=CliAction.EXIT, mode=executed_in))
            mode = CliMode.GLOBAL_CONFIG
        elif raw == "no shutdown":
            parsed.append(ParsedCommand(raw=raw, action=CliAction.NO_SHUTDOWN, mode=executed_in))
        elif raw == "shutdown":
            parsed.append(ParsedCommand(raw=raw, action=CliAction.SHUTDOWN, mode=executed_in))
        elif raw.startswith("ip address "):
            parsed.append(
                ParsedCommand(
                    raw=raw,
                    action=CliAction.IP_ADDRESS,
                    mode=executed_in,
                    ipv4=_parse_ip_address(raw, index, location_prefix),
                )
            )
        elif raw.startswith("description "):
            description = _DESCRIPTION_RE.match(raw)
            if description is None:
                raise reject_command(
                    index, "Descripción con formato no permitido", prefix=location_prefix
                )
            parsed.append(
                ParsedCommand(
                    raw=raw,
                    action=CliAction.DESCRIPTION,
                    mode=executed_in,
                    arg=description.group("text"),
                )
            )
        else:
            raise reject_command(
                index,
                f"Comando no permitido en modo {mode.value}: {raw!r}",
                prefix=location_prefix,
            )

    return tuple(parsed)
