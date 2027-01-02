# pt-mcp

Servidor MCP para construir, auditar y verificar topologías de laboratorio en Cisco Packet Tracer.

El alcance es exclusivamente simulación: el servidor nunca se conecta a equipos reales. El estado
actual del proyecto y la hoja de ruta están en [`MCP IA CISCO PACKET TRACER.md`](MCP%20IA%20CISCO%20PACKET%20TRACER.md).

## Estructura

- `src/pt_mcp/network_core`: contratos deterministas (IR, errores, catálogo, interfaz `PTDriver`,
  logging). Sin E/S y sin dependencias de MCP.
- `src/pt_mcp/pt_drivers`: implementaciones de `PTDriver` (`OfflineDriver` y, más adelante, `LiveDriver`).
- `src/pt_mcp/mcp_server`: adaptador MCP.

## Desarrollo

```powershell
uv sync
uv run pytest
uv run ruff check .
uv run mypy
```

Estado: Fase 1 (contratos) completada. La sonda de la Fase 0 sigue pendiente de ejecutarse en Packet
Tracer y el servidor MCP aún no expone herramientas. Decisiones en
[`docs/decisions/`](docs/decisions/).
