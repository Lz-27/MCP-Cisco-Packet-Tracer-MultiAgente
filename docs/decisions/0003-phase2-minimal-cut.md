# 0003 — Corte mínimo de la Fase 2

- **Estado:** ACEPTADA e implementada con `OfflineDriver`; la verificación en Packet Tracer real
  sigue pendiente.
- **Fecha:** 2027-01-02
- **Contexto:** la Fase 1 dejó contratos, catálogo provisional, parser CLI y `PTDriver`. La sonda de
  la Fase 0 sigue sin ejecutarse, por lo que no hay transporte vivo ni matriz de comandos real. Se
  pidió avanzar el corte mínimo: 2 equipos + 1 enlace + IP desde la tool MCP hasta Packet Tracer con
  lectura de vuelta, sin simular como verificado lo que depende del puente real.

## Decisiones

### Núcleo determinista (`network_core`)

- `validation.py`: `validate_topology(topology, catalog)` devuelve hallazgos con ubicación JSON
  Pointer. Comprueba modelos del catálogo, referencias entre dispositivos/enlaces/interfaces,
  puertos y ocupación, VLANs declaradas, subredes, gateways, direccionamiento de equipos finales,
  colisiones de IP e interfaces lógicas (`Padre.N` con VLAN coincidente y SVIs `VlanNN`). Todos los
  hallazgos son bloqueantes en esta fase.
- `cli.py`: `validate_cli_session` parte de `user_exec` (`enable` obligatorio), exige
  `configure terminal` y aplica una allowlist cerrada por modo (`hostname`, `interface`,
  `ip address`, `description`, `no shutdown`/`shutdown`, `exit`, `end`). Rechaza caracteres de
  control, espacios al inicio/fin, líneas de más de 200 caracteres y comandos destructivos.
- `compiler.py`: `compile_plan(topology, observed, catalog)` produce pasos cerrados y ordenados:
  crear equipos, crear enlaces ausentes, configurar interfaces IOS en modo `routed`, configurar
  hosts estáticos y guardar. Los modos no soportados en este corte (`access`, `trunk`,
  `subinterface`, DHCP) fallan con `NOT_IMPLEMENTED` en lugar de fingir soporte. Los riesgos
  incluyen un aviso mientras el catálogo sea `UNVERIFIED`; si el IR ya coincide con lo observado no
  emite pasos.
- `workspace.py`: modelo persistible del workspace (`workspace_id`, `revision`, etapa
  `draft → validated → planned → applying → applied/verified/failed/partially_applied`, plan y
  journal) con transiciones puras. `topology_fingerprint` y `compute_plan_id` son SHA-256
  deterministas; cambiar el IR incrementa la revisión e invalida el plan.
- `ObservedDevice` incluye `hostname` y el fingerprint observado lo tiene en cuenta para detectar
  drift.

### Driver offline (`pt_drivers/offline.py`)

- `OfflineDriver` implementa `PTDriver` en memoria: dispositivos, puertos del catálogo, enlaces,
  configuración IOS validada con el parser, direccionamiento de hosts y guardado simulado.
- Operaciones idempotentes: repetir la creación de un equipo o enlace existente no duplica nada;
  reutilizar un puerto ocupado por otro enlace devuelve `PORT_OCCUPIED`.
- `run_test` queda como marcador con evidencia `modeled` hasta la Fase 4; no afirma conectividad
  real.
- Su propósito es probar el corte vertical completo sin Packet Tracer. No sustituye al
  `LiveDriver` ni valida el catálogo.

### Persistencia y servicio (`mcp_server/store.py`, `service.py`)

- Cada workspace es un JSON independiente bajo `$PT_MCP_HOME/workspaces/<id>.json` (por defecto
  `~/.pt-mcp`). La escritura usa archivo temporal en el mismo directorio, `fsync` y `os.replace`;
  no quedan temporales ante un fallo. Los IDs se restringen a slug en minúsculas para evitar rutas
  arbitrarias.
- `PtMcpService` orquesta driver, validación, compilador y estado. Las escrituras (`upsert_*`,
  `plan_changes`, `apply_plan`) exigen `expected_revision`; un `upsert_*` idéntico no incrementa la
  revisión. `apply_plan` solo acepta el `plan_id` vigente (`PLAN_CONFLICT`/`PLAN_NOT_FOUND`),
  comprueba drift contra el fingerprint del driver (`PLAN_STALE`), aplica bajo un `asyncio.Lock`
  (`APPLY_IN_PROGRESS`), guarda journal por paso (`FAILED`/`PARTIALLY_APPLIED`) y devuelve un
  resumen del estado leído de vuelta. Repetir un plan ya aplicado devuelve `already_applied: true`
  sin duplicar pasos ni subir la revisión.
- Si `apply_step` lanza una excepción en lugar de devolver un fallo, se registra como paso fallido
  para no dejar el workspace atascado en `applying`.

### Superficie MCP (`mcp_server/server.py`, `schemas.py`, `cli.py`)

- Se usa `MCPServer` del SDK oficial `mcp` 2.4.1 (fijado en `uv.lock`) con transporte `stdio`.
- Corte de herramientas expuesto: `get_status`, `get_catalog`, `create_workspace`, `get_topology`,
  `upsert_devices`, `upsert_links`, `upsert_vlans_and_interfaces`, `validate_topology`,
  `plan_changes`, `apply_plan`. El resto del MVP (`upsert_services_and_acls`,
  `run_connectivity_tests`, `export_lab`), resources y prompts quedan para fases posteriores.
- Las entradas usan primitivos, enums cerrados y listas de un nivel de objetos planos; se evitan
  uniones opcionales para no generar `anyOf`. Se inlinan `$defs`/`$ref` sobre los esquemas de las
  herramientas y se rechaza cualquier `$ref`, `$defs`, `oneOf` o `anyOf` restante. Cada parámetro y
  cada campo anidado llevan descripción y ejemplo.
- Todas las respuestas son `CallToolResult` con el sobre uniforme en `structuredContent` y texto
  legible en `content`; los fallos de negocio y los errores de validación de argumentos del SDK se
  convierten en `isError: true` con el mismo sobre. Las anotaciones reflejan el comportamiento real:
  lecturas `readOnlyHint`, `validate_topology` no es de solo lectura porque persiste la etapa,
  todas son no destructivas, idempotentes y de mundo cerrado.
- `cli.py` es el punto de composición (`pt-mcp` y `python -m pt_mcp`), configura logging JSON a
  `stderr`, selecciona el driver por `PT_DRIVER_MODE` y falla en `stderr` con código 2 si se pide
  `live` o un modo desconocido. `mcp_server` no importa `pt_drivers`.
- No se implementa aprobación explícita ni tools destructivas en este corte: no hay borrado ni
  reinicio.

## Verificación ejecutada

- `uv run pytest -q`: 210 pruebas en verde.
- `uv run ruff check .`: sin hallazgos.
- `uv run mypy`: sin errores en `src/`.
- Prueba de contrato del servidor como subproceso `python -m pt_mcp`: `initialize`, `tools/list`,
  `tools/call` válidos e inválidos, persistencia del workspace en disco, logs JSON solo en `stderr`
  y `stdout` exclusivamente con mensajes JSON-RPC. El modo `live` falla con código 2 y `stdout`
  vacío.
- Pruebas de arquitectura ampliadas: `mcp_server` no importa `pt_drivers` y `pt_drivers` no importa
  MCP ni `mcp_server`.

## Pendiente / supuestos abiertos

1. Ejecutar `probes/phase0/` en Packet Tracer 9.0.1, completar el catálogo y la matriz de comandos
   y decidir el transporte real (sonda nunca ejecutada hasta la fecha).
2. Implementar el `LiveDriver` y compartir la misma suite de contrato con `OfflineDriver`.
3. Ampliar validadores y compilador para VLANs/trunks/subinterfaces/DHCP/DNS/HTTP (Fase 3) y
   auditoría/ACL/fallos parciales/drift (Fase 4).
4. Resources, prompts, tools restantes, `docs/clients.md` y pruebas con clientes reales (Fase 5).
