"""Composición del servidor MCP y arranque por ``stdio``.

Este módulo es el punto de composición: conoce ``mcp_server`` y ``pt_drivers``
para inyectar el driver en el servicio, mientras que el adaptador MCP y los
drivers no se conocen entre sí.

Con ``stdio``, ``stdout`` es exclusivo del protocolo MCP: los logs se
configuran hacia ``stderr`` con el formateador JSON redactado de
``network_core``.
"""

from __future__ import annotations

import os
import sys

from pt_mcp.mcp_server.server import create_server
from pt_mcp.mcp_server.service import PtMcpService
from pt_mcp.mcp_server.store import WorkspaceStore, resolve_home
from pt_mcp.network_core.driver import PTDriver
from pt_mcp.network_core.errors import ErrorCode, PtMcpError
from pt_mcp.network_core.logging import configure_logging, get_logger
from pt_mcp.pt_drivers.offline import OfflineDriver


def build_driver() -> PTDriver:
    """Selecciona el driver según ``PT_DRIVER_MODE`` (solo ``offline`` en Fase 2)."""
    mode = os.environ.get("PT_DRIVER_MODE", "offline").strip().lower() or "offline"
    if mode == "offline":
        return OfflineDriver()
    if mode == "live":
        raise PtMcpError(
            ErrorCode.DRIVER_UNAVAILABLE,
            "El driver live no está disponible: falta completar la sonda de la Fase 0",
            suggested_fix=(
                "Usa PT_DRIVER_MODE=offline mientras el puente con Packet Tracer "
                "no esté verificado."
            ),
        )
    raise PtMcpError(
        ErrorCode.INVALID_INPUT,
        f"PT_DRIVER_MODE no soportado: {mode!r}",
        location="PT_DRIVER_MODE",
        suggested_fix="Valores admitidos en esta fase: offline.",
    )


def main() -> None:
    level = os.environ.get("LOG_LEVEL", "INFO").strip().upper() or "INFO"
    try:
        configure_logging(level)
    except ValueError:
        configure_logging("INFO")
    logger = get_logger()
    try:
        driver = build_driver()
    except PtMcpError as exc:
        logger.error(
            "server_start_failed",
            extra={"error_code": exc.code.value, "detail": exc.message},
        )
        sys.exit(2)
    store = WorkspaceStore(resolve_home())
    service = PtMcpService(driver, store)
    server = create_server(service)
    logger.info(
        "server_started",
        extra={
            "mode": driver.mode.value,
            "transport": "stdio",
            "home": str(store.home),
        },
    )
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
