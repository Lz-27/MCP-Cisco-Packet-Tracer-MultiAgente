from __future__ import annotations

import io
import json
import logging
import re

import pytest

from pt_mcp.network_core.logging import (
    REDACTED,
    JsonFormatter,
    configure_logging,
    get_logger,
    redact_data,
    redact_text,
)

ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def events(buffer: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]


def test_logs_go_to_stderr_and_never_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    get_logger("prueba").info("topología lista", extra={"device": "R1"})

    captured = capsys.readouterr()
    assert captured.out == ""
    lines = [line for line in captured.err.splitlines() if line.strip()]
    assert len(lines) == 1
    event = json.loads(lines[0])
    assert event["message"] == "topología lista"
    assert event["level"] == "INFO"
    assert event["logger"] == "pt_mcp.prueba"
    assert event["device"] == "R1"
    assert ISO_UTC.match(str(event["ts"]))
    assert isinstance(logging.getLogger("pt_mcp").handlers[0], logging.StreamHandler)


def test_reconfigure_replaces_handlers_and_respects_level() -> None:
    buffer = io.StringIO()
    logger = configure_logging("DEBUG", stream=buffer)
    configure_logging("WARNING", stream=buffer)
    assert len(logger.handlers) == 1

    logger.info("no debe aparecer")
    logger.warning("sí aparece")
    recorded = events(buffer)
    assert [event["message"] for event in recorded] == ["sí aparece"]


def test_invalid_level_is_rejected() -> None:
    with pytest.raises(ValueError, match="Nivel de log desconocido"):
        configure_logging("VERBOSE")


def test_child_logger_propagates_to_pt_mcp() -> None:
    buffer = io.StringIO()
    configure_logging("INFO", stream=buffer)
    get_logger().debug("oculto")
    get_logger("planner").info("visible")
    recorded = events(buffer)
    assert len(recorded) == 1
    assert recorded[0]["logger"] == "pt_mcp.planner"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "enable secret 5 $1$abc$def",
            f"enable secret 5 {REDACTED}",
        ),
        (
            "enable secret Lab-Only-1",
            f"enable secret {REDACTED}",
        ),
        (
            "username netadmin secret 0 S3cret",
            f"username netadmin secret 0 {REDACTED}",
        ),
        ("password cisco", f"password {REDACTED}"),
        (
            "snmp-server community public RO",
            f"snmp-server community {REDACTED} RO",
        ),
        (" service password-encryption", " service password-encryption"),
        ("crypto key generate rsa", "crypto key generate rsa"),
        ("hostname R1", "hostname R1"),
        ("token abc", f"token {REDACTED}"),
        ("api_key=k-1", f"api_key={REDACTED}"),
    ],
)
def test_redact_text_masks_ios_secrets(raw: str, expected: str) -> None:
    assert redact_text(raw) == expected


def test_redact_text_masks_multiline_show_run() -> None:
    raw = (
        "hostname R1\n"
        "enable secret Lab-Only-1\n"
        "username netadmin secret 0 S3cret\n"
        "snmp-server community public RO\n"
        "service password-encryption\n"
        "line vty 0 4\n"
    )
    clean = redact_text(raw)
    for secret in ("Lab-Only-1", "S3cret", "public"):
        assert secret not in clean
    assert "hostname R1" in clean
    assert "service password-encryption" in clean
    assert "line vty 0 4" in clean


def test_redact_data_masks_sensitive_keys_recursively() -> None:
    payload = {
        "username": "netadmin",
        "password": "hunter2",
        "password_ref": "env:PT_SSH_PASSWORD",
        "enable_secret": "abc",
        "nested": {"token": "tok-123", "device": "R1"},
        "items": [{"api_key": "k-1"}, "enable secret hunter2"],
        "count": 2,
        "flag": True,
        "missing": None,
    }
    clean = redact_data(payload)
    assert clean["username"] == "netadmin"
    assert clean["password"] == REDACTED
    assert clean["password_ref"] == REDACTED
    assert clean["enable_secret"] == REDACTED
    assert clean["nested"] == {"token": REDACTED, "device": "R1"}
    assert clean["items"] == [{"api_key": REDACTED}, f"enable secret {REDACTED}"]
    assert clean["count"] == 2
    assert clean["flag"] is True
    assert clean["missing"] is None


def test_formatter_redacts_message_extras_and_exceptions() -> None:
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("pt_mcp.test.formatter")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)

    logger.info("enable secret hunter2", extra={"password": "hunter2", "device": "R1"})
    try:
        raise RuntimeError("fallo con password hunter2 y token abc")
    except RuntimeError:
        logger.exception("aplicando", extra={"safe": "ok"})

    recorded = events(buffer)
    assert recorded[0]["message"] == f"enable secret {REDACTED}"
    assert recorded[0]["password"] == REDACTED
    assert recorded[0]["device"] == "R1"
    assert recorded[1]["level"] == "ERROR"
    assert recorded[1]["safe"] == "ok"
    assert "hunter2" not in str(recorded[1]["exception"])
    assert "abc" not in str(recorded[1]["exception"])
    assert str(recorded[1]["exception"]).count(REDACTED) >= 2
    handler.close()
