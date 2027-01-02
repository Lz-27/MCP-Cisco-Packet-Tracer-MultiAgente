"""Logging estructurado a stderr con redacción de secretos.

Con transporte stdio, ``stdout`` es exclusivo del protocolo MCP. Este módulo
nunca escribe en ``stdout`` y redacta cualquier texto o campo sensible antes de
emitirlo, incluidos ``show running-config`` y trazas de excepción.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, TextIO

LOGGER_NAME = "pt_mcp"
REDACTED = "<redacted>"

# Palabras cuyo valor asociado se considera sensible (claves de ``extra``).
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(secret|password|passwd|token|community|api[_-]?key|private[_-]?key|authorization)"
)

# Formas habituales en IOS y en la salida de Packet Tracer.
_SECRET_VALUE_RE = re.compile(
    r"(?i)(?P<prefix>"
    r"\benable\s+secret\s+(?:\d+\s+)?"
    r"|\busername\s+\S+\s+(?:secret|password)\s+(?:\d+\s+)?"
    r"|\bpassword\s+(?:\d+\s+)?"
    r"|\bsecret\s+(?:\d+\s+)?"
    r"|\bsnmp-server\s+community\s+"
    r"|\bpre-shared-key\s+"
    r"|\bwpa-psk\s+"
    r"|\b(?:token|api[_-]?key)(?:\s*[:=]\s*|\s+)"
    r")(?P<value>\S+)"
)

_RESERVED_RECORD_KEYS = frozenset(
    logging.LogRecord("", logging.INFO, "", 0, "", (), None).__dict__.keys()
) | {"message", "asctime"}


def redact_text(text: str) -> str:
    """Reemplaza valores de secretos en texto libre (IOS, ``show run``, etc.)."""
    return _SECRET_VALUE_RE.sub(lambda match: f"{match.group('prefix')}{REDACTED}", text)


def redact_data(value: Any) -> Any:
    """Redacta recursivamente textos y valores bajo claves sensibles."""
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if _SENSITIVE_KEY_RE.search(key_text):
                redacted[key_text] = REDACTED if item is not None else None
            else:
                redacted[key_text] = redact_data(item)
        return redacted
    if isinstance(value, list | tuple | set | frozenset):
        return [redact_data(item) for item in value]
    return redact_text(str(value))


class JsonFormatter(logging.Formatter):
    """Una línea JSON por registro, con ``extra`` aplanado y redactado."""

    def format(self, record: logging.LogRecord) -> str:
        extras = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _RESERVED_RECORD_KEYS and not key.startswith("_")
        }
        payload: dict[str, Any] = {
            **redact_data(extras),
            "ts": datetime.fromtimestamp(record.created, tz=UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        if record.stack_info:
            payload["stack"] = redact_text(self.formatStack(record.stack_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO", *, stream: TextIO | None = None) -> logging.Logger:
    """Configura el logger ``pt_mcp`` para escribir solo al flujo indicado.

    Por defecto el flujo es ``sys.stderr``. La llamada es idempotente: sustituye
    los handlers propios anteriores en lugar de acumularlos.
    """
    numeric_level = logging.getLevelNamesMapping().get(level.upper())
    if numeric_level is None:
        raise ValueError(f"Nivel de log desconocido: {level}")

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(numeric_level)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    handler = logging.StreamHandler(stream) if stream is not None else logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    return logger


def get_logger(name: str = "") -> logging.Logger:
    """Devuelve un logger hijo de ``pt_mcp``."""
    if not name:
        return logging.getLogger(LOGGER_NAME)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")
