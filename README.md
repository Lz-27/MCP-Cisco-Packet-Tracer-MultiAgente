# pt-mcp

Servidor MCP para construir, auditar y verificar topologías de laboratorio en Cisco Packet Tracer.

El alcance es exclusivamente simulación: el servidor nunca se conecta a equipos reales. El estado
actual del proyecto y la hoja de ruta están en
[`MCP IA CISCO PACKET TRACER.md`](MCP%20IA%20CISCO%20PACKET%20TRACER.md).

## Estructura

- `src/pt_mcp/network_core`: contratos deterministas y lógica pura (IR, errores, catálogo, compilador
  de planes, validación, parser CLI con allowlist, estado de workspace, interfaz `PTDriver`, logging).
  Sin E/S y sin dependencias de MCP.
- `src/pt_mcp/pt_drivers`: implementaciones de `PTDriver` (`OfflineDriver` en memoria; `LiveDriver`
  pendiente de la sonda de la Fase 0).
- `src/pt_mcp/mcp_server`: adaptador MCP con `MCPServer` (herramientas, esquemas planos, sobre
  uniforme y persistencia atómica de workspaces).
- `src/pt_mcp/cli.py`: punto de composición que inyecta el driver y arranca el servidor por `stdio`.

## Desarrollo

```powershell
uv sync
uv run pytest
uv run ruff check .
uv run mypy
```

Para arrancar el servidor MCP por `stdio` (normalmente lo lanza un cliente MCP, no una terminal):

```powershell
uv run pt-mcp
# o bien
uv run python -m pt_mcp
```

Con `stdio`, `stdout` es exclusivo del protocolo MCP: los logs JSON se escriben en `stderr`.
Variables de entorno en [`.env.example`](.env.example): `PT_DRIVER_MODE` (solo `offline` en la
Fase 2), `PT_MCP_HOME` (por defecto `~/.pt-mcp`) y `LOG_LEVEL`.

## Estado actual: Fase 2 (corte mínimo)

Flujo vertical completo desde una tool MCP hasta el driver offline y lectura de vuelta:

`create_workspace` → `upsert_devices` / `upsert_links` / `upsert_vlans_and_interfaces` →
`validate_topology` → `plan_changes` → `apply_plan`, más `get_status`, `get_catalog` y
`get_topology`.

- Cada escritura exige `expected_revision`; una revisión obsoleta devuelve `REVISION_CONFLICT`.
- `plan_changes` valida contra el catálogo, lee el estado del driver y compila pasos cerrados
  (`create_device`, `create_link`, `configure_ios`, `configure_host`, `save_lab`) con un `plan_id`
  determinista. Cualquier edición posterior invalida el plan.
- `apply_plan` solo acepta el plan vigente, comprueba que no haya drift entre plan y lectura actual,
  serializa aplicaciones con un lock, registra journal y lectura de vuelta; repetir un plan ya
  aplicado no duplica pasos.
- Los workspaces se guardan como JSON con escritura atómica bajo `$PT_MCP_HOME/workspaces`.
- Las respuestas usan el sobre uniforme (`ok`, `data`, `warnings`, `error_code`, `suggested_fix`,
  `revision`) y los errores se marcan con `isError`.
- Los esquemas de entrada publicados son planos: sin `$ref`, `$defs`, `oneOf` ni `anyOf`.

**Sin verificar todavía:** la sonda de la Fase 0 no se ejecutó en Packet Tracer y el `LiveDriver` no
existe, por lo que el catálogo sigue siendo provisional (`UNVERIFIED`), la matriz de comandos está
vacía y todas las pruebas del flujo usan `OfflineDriver` (evidencia `modeled`). Decisiones en
[`docs/decisions/`](docs/decisions/) y modelo de amenazas en
[`docs/threat-model.md`](docs/threat-model.md).
