# Modelo de amenazas (Fase 2)

Alcance: servidor MCP `pt-mcp` ejecutado en local por `stdio`, driver `OfflineDriver` en memoria y
persistencia JSON de workspaces en `$PT_MCP_HOME`. El puente con Packet Tracer real y el
`LiveDriver` todavía no existen; sus riesgos se listan como pendientes.

## Activos y límites de confianza

| Activo | Dónde vive | Límite |
|---|---|---|
| Instrucciones y argumentos de tools | Cliente MCP → `stdin`/`stdout` (JSON-RPC) | Entrada no confiable del modelo/cliente |
| Workspaces (IR, plan, journal) | `$PT_MCP_HOME/workspaces/*.json` | Archivos del usuario en disco |
| Configuración IOS generada | Pasos `configure_ios` en el plan | Solo allowlist cerrada del parser |
| Secretos (fase posterior) | Referencias `env:` o `keyring:` | Nunca en argumentos, IR ni logs |
| Packet Tracer real | Fuera de alcance en Fase 2 | Se abrirá con el `LiveDriver` |

## Amenazas y mitigaciones actuales

- **Inyección de comandos IOS desde el LLM:** los comandos pasan por
  `validate_cli_session` con allowlist por modo, sin `\r`, `\n` ni caracteres de control, longitud
  máxima de 200 caracteres y rechazo de comandos destructivos (`reload`, `erase`, `delete`,
  `write erase`, etc.). El compilador solo genera comandos desde el IR, no texto libre.
- **Inyección de rutas o IDs:** `workspace_id` se valida con `^[a-z][a-z0-9_-]{0,31}$` antes de
  construir cualquier ruta; los IDs del IR tienen su propio patrón y el JSON persistido se valida
  con Pydantic (`extra="forbid"`).
- **Plan manipulado o desactualizado:** el cliente debe enviar `expected_revision` y `plan_id`; un
  plan viejo, editado o con drift se rechaza con `REVISION_CONFLICT`, `PLAN_CONFLICT`,
  `PLAN_NOT_FOUND` o `PLAN_STALE`. El `plan_id` es un hash determinista de sus entradas y pasos, y
  los pasos persistidos se validan como unión cerrada.
- **Doble aplicación o duplicados:** las escrituras son idempotentes por clave, `apply_plan` está
  serializado con un lock y repetir un plan ya aplicado devuelve `already_applied` sin efectos
  nuevos.
- **Corte a mitad de escritura:** la persistencia usa archivo temporal en el mismo directorio,
  `fsync` y `os.replace`; se restringe el permiso a usuario en POSIX. Un JSON corrupto se rechaza
  con `INTERNAL_ERROR` en lugar de aplicarse a medias.
- **Contaminación de `stdout`:** con `stdio`, `stdout` es solo del protocolo. Los logs van a
  `stderr` en JSON redactado; una prueba de subproceso verifica que cada línea de `stdout` es
  JSON-RPC y que los arranques fallidos no escriben en `stdout`.
- **Fuga de secretos en logs:** el formateador redacta claves y valores sensibles (`secret`,
  `password`, `token`, `api_key`, `snmp-server community`, etc.) antes de emitir mensajes, campos
  `extra` y trazas. En esta fase no se aceptan contraseñas literales en el IR.
- **Código dinámico:** una prueba estática prohíbe `eval`, `exec`, `compile`, `__import__` y
  `print` en `src/`; no hay JavaScript ni shell en el driver offline.

## Riesgos aceptados y pendientes

- **Riesgo aceptado (Fase 2):** cualquier proceso del mismo usuario puede leer o modificar los JSON
  de `$PT_MCP_HOME`; el aislamiento de archivos depende de los permisos del perfil de usuario.
- **Riesgo aceptado (Fase 2):** `validate_topology` persiste la etapa `validated`, por lo que no se
  anuncia como solo lectura. No altera Packet Tracer.
- **Pendiente (Fase 0/2):** el puente real con Packet Tracer (IPC/buzón/WebSocket) necesita token
  aleatorio, comparación en tiempo constante, `Origin`/`Host` si es red, solo `127.0.0.1`, carpeta
  con permisos de usuario, escritura atómica e IDs de trabajo de un solo uso. Hasta que la sonda
  elija transporte, no se implementa ni se asume seguro.
- **Pendiente (Fase 4):** aprobación explícita para tools destructivas (`confirm: true`), auditoría
  de hardening y manejo de fallos del puente vivo.
- **Fuera de alcance:** conexión a equipos Cisco reales; el proyecto es solo simulación.
