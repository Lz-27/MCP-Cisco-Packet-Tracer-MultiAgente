from __future__ import annotations

from ipaddress import IPv4Interface

import pytest

from pt_mcp.network_core.cli import CliAction, CliMode, validate_cli_session
from pt_mcp.network_core.errors import ErrorCode, PtMcpError


def rejected(commands: list[str], index: int | None = None) -> PtMcpError:
    with pytest.raises(PtMcpError) as excinfo:
        validate_cli_session(commands)
    error = excinfo.value
    assert error.code is ErrorCode.COMMAND_REJECTED
    assert error.suggested_fix
    if index is not None:
        assert error.location == f"commands[{index}]"
    return error


def test_full_minimal_session_is_parsed_with_modes() -> None:
    commands = [
        "enable",
        "configure terminal",
        "hostname R1",
        "interface GigabitEthernet0/0",
        "ip address 10.0.0.1 255.255.255.0",
        "description Enlace a PC1",
        "no shutdown",
        "end",
    ]
    parsed = validate_cli_session(commands)
    assert [command.action for command in parsed] == [
        CliAction.ENABLE,
        CliAction.CONFIGURE_TERMINAL,
        CliAction.HOSTNAME,
        CliAction.INTERFACE,
        CliAction.IP_ADDRESS,
        CliAction.DESCRIPTION,
        CliAction.NO_SHUTDOWN,
        CliAction.END,
    ]
    assert [command.mode for command in parsed] == [
        CliMode.USER_EXEC,
        CliMode.PRIVILEGED_EXEC,
        CliMode.GLOBAL_CONFIG,
        CliMode.GLOBAL_CONFIG,
        CliMode.INTERFACE_CONFIG,
        CliMode.INTERFACE_CONFIG,
        CliMode.INTERFACE_CONFIG,
        CliMode.INTERFACE_CONFIG,
    ]
    assert parsed[2].arg == "R1"
    assert parsed[3].arg == "GigabitEthernet0/0"
    assert parsed[4].ipv4 == IPv4Interface("10.0.0.1/24")
    assert parsed[5].arg == "Enlace a PC1"


def test_exit_returns_to_previous_mode_and_shutdown_is_allowed() -> None:
    parsed = validate_cli_session(
        [
            "enable",
            "configure terminal",
            "interface GigabitEthernet0/0",
            "shutdown",
            "exit",
            "interface GigabitEthernet0/1",
            "description backup",
            "exit",
            "end",
        ]
    )
    assert [command.action for command in parsed] == [
        CliAction.ENABLE,
        CliAction.CONFIGURE_TERMINAL,
        CliAction.INTERFACE,
        CliAction.SHUTDOWN,
        CliAction.EXIT,
        CliAction.INTERFACE,
        CliAction.DESCRIPTION,
        CliAction.EXIT,
        CliAction.END,
    ]
    assert parsed[4].mode is CliMode.INTERFACE_CONFIG
    assert parsed[7].mode is CliMode.INTERFACE_CONFIG
    assert parsed[8].mode is CliMode.GLOBAL_CONFIG


@pytest.mark.parametrize(
    "bad_command",
    [
        "reload",
        "erase startup-config",
        "write erase",
        "no vlan 10",
        "enable secret hunter2",
        "configure terminal\nreload",
        "enable\r",
        " enable",
        "enable ",
        "enable\t",
        "",
        "x" * 201,
    ],
)
def test_injection_and_non_allowlisted_commands_are_rejected(bad_command: str) -> None:
    rejected([bad_command], 0)


def test_commands_out_of_mode_are_rejected() -> None:
    rejected(["ip address 10.0.0.1 255.255.255.0"], 0)
    rejected(["enable", "interface GigabitEthernet0/0"], 1)
    rejected(["enable", "configure terminal", "configure terminal"], 2)
    rejected(["enable", "configure terminal", "ip address 10.0.0.1 255.255.255.0"], 2)


@pytest.mark.parametrize(
    "bad_command",
    [
        "ip address 999.1.1.1 255.255.255.0",
        "ip address 10.0.0.1 255.0.255.0",
        "ip address 10.0.0.1",
        "ip address 10.0.0.1 255.255.255.0 extra",
        "ip address 10.0.0 255.255.255.0",
        "ip address 10.0.0.256 255.255.255.0",
    ],
)
def test_invalid_ip_or_mask_is_rejected(bad_command: str) -> None:
    rejected(
        ["enable", "configure terminal", "interface GigabitEthernet0/0", bad_command],
        3,
    )


@pytest.mark.parametrize(
    ("commands", "index"),
    [
        (["enable", "configure terminal", "interface GigabitEthernet0/0\nreload"], 2),
        (["enable", "configure terminal", "interface 0/0"], 2),
        (["enable", "configure terminal", "hostname -malo"], 2),
        (["enable", "configure terminal", "hostname R1;reload"], 2),
        (["enable", "configure terminal", "hostname " + "A" * 64], 2),
        (["enable", "configure terminal", "description fuera de modo"], 2),
        (
            [
                "enable",
                "configure terminal",
                "interface GigabitEthernet0/0",
                "description con salto\nreload",
            ],
            3,
        ),
        (
            [
                "enable",
                "configure terminal",
                "interface GigabitEthernet0/0",
                "description termina en espacio ",
            ],
            3,
        ),
    ],
)
def test_interface_hostname_and_description_shapes(
    commands: list[str], index: int
) -> None:
    rejected(commands, index)


def test_error_location_uses_custom_prefix() -> None:
    with pytest.raises(PtMcpError) as excinfo:
        validate_cli_session(["reload"], location_prefix="steps[2].commands")
    assert excinfo.value.location == "steps[2].commands[0]"


def test_error_code_is_stable() -> None:
    assert {mode.value for mode in CliMode} == {
        "user_exec",
        "privileged_exec",
        "global_config",
        "interface_config",
    }
