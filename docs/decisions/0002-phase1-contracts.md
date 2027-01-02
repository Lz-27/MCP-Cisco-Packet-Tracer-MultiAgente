# 0002 — Contratos de la Fase 1

- **Estado:** ACEPTADA (implementada)
- **Fecha:** 2027-01-01
- **Contexto:** la [Fase 0](0001-bridge.md) dejó la sonda en `probes/phase0/` y la propuesta del
  puente, pero la sonda todavía no se ha ejecutado en Packet Tracer. El usuario pidió desarrollar la
  fase siguiente; se asumió esa instrucción como aprobación para iniciar la Fase 1, que no depende de
  datos en vivo de PT. La puerta de la Fase 0 sigue pendiente en la parte de ejecución de la sonda y de
  la matriz de comandos IOS.

## Decisiones

### Proyecto y dependencias

- Distribución `pt-mcp`, código en `src/pt_mcp/`, Python `>=3.13`, build con `hatchling` y lock con
  `uv` (`uv.lock`).
- Dependencias fijadas en el lock: `mcp` 2.4.1 (`mcp>=2,<3`) y `pydantic` 2.14.4. Se confirmó que el
  SDK v2 exporta `MCPServer` desde `mcp.server` (prueba `tests/test_mcp_sdk.py`).
- Capas con dependencias en un solo sentido: `mcp_server` → `network_core` ← `pt_drivers`. Una prueba
  estática (`tests/test_architecture.py`) verifica que `network_core` no importa MCP, ni `pt_drivers`,
  ni `mcp_server`, ni módulos de red/procesos, y que en `src/` no hay `eval`, `exec`, `compile`,
  `__import__` ni `print`.

### IR (`network_core/ir.py`)

- Modelos Pydantic con `extra="forbid"` y `frozen=True`; `schema_version` cerrado a `"1.0"`.
- Se usan tuplas para las listas del IR (inmutabilidad y salida determinista). Los enums usan valores
  en inglés y en minúsculas; los campos y herramientas usan `snake_case`.
- Los identificadores (`id` de equipos, subredes, servicios y pruebas) son slugs en minúsculas. Los
  nombres visibles de equipos y puertos tienen patrones cerrados que rechazan caracteres de control.
- Secretos: solo `password_ref` y `enable_secret_ref` con forma `env:VARIABLE_MAYUSCULAS` o
  `keyring:nombre`. Cualquier campo `password`, `secret` o valor literal se rechaza por el patrón o
  por `extra="forbid"`.
- Semántica declarada en el propio modelo (no en validadores de la Fase 2): un `EndDevice` estático
  exige `ipv4` y `gateway`; uno DHCP no puede fijarlos; una ruta estática exige `next_hop` o
  `exit_interface`; `destination_port`/`port` solo aplican a TCP/UDP; los CIDR rechazan bits de host.
- El perfil de seguridad es `standard` (por defecto) o `strict`. La severidad de cada regla de
  auditoría se definirá al implementarla (Fase 4).
- `docs/examples/segmented_lan.ir.json` es el ejemplo del escenario MVP y se valida en cada ejecución
  de pruebas (`tests/network_core/test_ir.py`). Las referencias entre campos (que un `device` exista,
  etc.) se validarán en la Fase 2.

### Errores y respuestas (`errors.py`, `responses.py`)

- `ErrorCode` es un `StrEnum` estable: el valor coincide con el nombre. Incluye los códigos de
  validación, auditoría, estado/plan y ejecución previstos por el contrato.
- `Finding` lleva `code`, `severity` (`blocking`/`warning`), `message`, `location` (JSON Pointer sobre
  el IR) y `suggested_fix` opcional.
- `PtMcpError` transporta código, mensaje, ubicación y corrección; `ErrorDetail` es su forma
  serializable.
- `ToolResponse` tiene exactamente las seis claves del contrato: `ok`, `data`, `warnings`,
  `error_code`, `suggested_fix`, `revision`. Un éxito no puede llevar código de error y un fallo debe
  llevarlo. El mensaje legible del error irá en el texto del resultado MCP.

### Interfaz `PTDriver` (`driver.py`)

- Interfaz abstracta asíncrona con: `mode`, `get_status`, `get_catalog`, `read_state`, `apply_step` y
  `run_test`.
- Los pasos de plan son una unión cerrada y discriminada por `op`: `create_device`, `create_link`,
  `configure_ios`, `configure_host` y `save_lab`. No existe ningún paso de JavaScript, shell o CLI
  arbitraria; cada comando IOS es una sola línea sin caracteres de control.
- `ObservedState.fingerprint()` calcula un SHA-256 canónico insensible al orden de dispositivos,
  puertos, enlaces y extremos, para detectar drift en la Fase 4.
- `StepOutcome` exige `error_code` solo cuando falla. `TestOutcome` calcula `passed` a partir de
  `expected` y `observed`, y exige declarar el nivel de evidencia (`evidence`) para no confundir una
  simulación offline con una verificación real.

### Catálogo (`catalog.py`)

- `Catalog` contiene dispositivos, puertos, cables y una matriz de comandos por modelo, todo con
  `EvidenceLevel` (`unverified`, `modeled`, `applied`, `verified`).
- `build_provisional_catalog()` cubre 2911, 2960-24TT, PC-PT y Server-PT. **Todos** sus datos están
  marcados `unverified` con la nota de que proceden de supuestos y documentación instalada, no de una
  lectura de PT. La matriz de comandos está vacía hasta que se ejecute la sonda de la Fase 0.

### Logging (`network_core/logging.py`)

- Formato JSON por línea hacia `stderr` (o al flujo indicado), nunca a `stdout`. `configure_logging`
  es idempotente y `get_logger` devuelve hijos de `pt_mcp`.
- Redacción en mensajes, campos `extra` y trazas de excepción: cubre `enable secret`, `username ...
  secret|password`, `password`, `secret`, `snmp-server community`, `pre-shared-key`, `wpa-psk`,
  `token` y `api_key`, además de claves sensibles como `password`, `secret_ref`, etc.

## Verificación ejecutada

- `uv run pytest -q`: 94 pruebas en verde.
- `uv run ruff check .`: sin hallazgos.
- `uv run mypy`: sin errores en `src/`.

## Pendiente / supuestos abiertos

1. Ejecutar `probes/phase0/` en Packet Tracer 9.0.1 y completar la matriz de la Fase 0. Hasta
   entonces, puertos, tipos PT, compatibilidad de cables y comandos son **NO VERIFICADOS**.
2. La Fase 2 (corte mínimo: 2 equipos + 1 enlace + IP desde MCP hasta PT con lectura de vuelta)
   necesita el transporte real decidido en la Fase 0 y el `LiveDriver`. El siguiente paso recomendado
   es ejecutar la sonda y, en paralelo, implementar `OfflineDriver` y el adaptador MCP con `stdio`.
3. No se ha probado ningún cliente MCP ni se ha expuesto ninguna herramienta todavía (Fase 2/5).
