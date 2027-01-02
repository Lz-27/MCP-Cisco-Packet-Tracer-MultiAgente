# 0001 — Puente entre el servidor MCP y Packet Tracer

- **Estado:** PROPUESTA. Falta la prueba en vivo (ver [Pendiente](#pendiente)). La Fase 1 (contratos) se
  desarrolló el 2027-01-01 por instrucción del usuario, sin depender de datos en vivo; ver
  [0002](0002-phase1-contracts.md).
- **Fecha:** 2027-01-01

## A. Entorno detectado

| Dato | Valor | Evidencia |
|---|---|---|
| Packet Tracer | 9.0.1, build 9.0.1.858, 64 bits | registro de Windows |
| Otra instalación | carpeta `Cisco Packet Tracer 9.0.0` presente | sistema de archivos |
| Sistema | Windows 11 (10.0.26300) | sistema |
| Python | 3.14.2 (también 3.13) | `py -0p` |
| SDK `mcp` | 2.4.1 publicado en PyPI | `pip index versions mcp` |

La instalación incluye documentación oficial: referencia IPC (`help/default/IpcAPI`), guía de Script Modules
(`help/default/scriptModules*.htm`) y framework Java PTMP (`help/default/ipc`).

## B. ¿Reutilizar o construir?

Revisión estática del código clonado el 2027-01-01. No se ejecutó ninguno: sus afirmaciones de compatibilidad
son las de sus autores. No es una auditoría de seguridad completa.

| | [Mats2208](https://github.com/Mats2208/MCP-Packet-Tracer) | [psampir](https://github.com/psampir/packet-tracer-mcp) | [kiskander](https://github.com/kiskander/pt-mcp-server) | [ZiYyyun](https://github.com/ZiYyyun/packet-tracer-mcp) |
|---|---|---|---|---|
| Commit revisado | `bd3bc03` | `855640f` | `6435c85` | `24d2109` |
| Transporte | Script Module: HTTP en `127.0.0.1:54321` y buzón de archivos | Script Module: buzón de archivos | ExApp IPC/PTMP | Script Module: WebSocket en loopback y buzón |
| Licencia | MIT | MIT | BSD-2 (código); datos derivados de PT bajo licencia de Cisco | MIT, pero incluye un cifrado derivado de un proyecto sin licencia |
| PT declarado | 8.2+, probado en 9.0.1 | 9.0.1 | 9.0.1 | 8.2+/9.0.1 (la integración del `.pts` figura sin completar) |
| SDK | `mcp<2` | `mcp>=2.3` | `fastmcp` 3 | `mcp>=2.3,<3` |
| Herramientas (aprox.) | 113 | 25 | 46 | 37 |
| Pruebas | amplias | unitarias Python y JS | unitarias y en vivo | unitarias |
| Mantenimiento | 294 commits, último 2026-11-11 | 40, 2026-11-26 | 1, 2026-10-24 | 7, 2026-12-09 |
| JavaScript arbitrario | Sí (`pt_send_raw`, `new Function`) | Sí (`raw`, y `eval` es su mecanismo interno) | No; llamada IPC genérica desactivada por defecto | No |
| Autenticación | token | ninguna: la protege el permiso de la carpeta | clave de ExApp (MD5), sin cifrado | token |

En ninguno encontré una allowlist de comandos IOS por modo CLI (búsqueda por patrones, no lectura completa).

### Recomendación: construir, sin fork

Los requisitos chocan con la base de cada proyecto:

- **Mats2208** es el más completo, pero usa SDK v1 y expone ejecución de JavaScript. Migrarlo y recortarlo
  cuesta más que construir el MVP. Si solo se quisiera automatizar PT cuanto antes, usarlo tal cual es la
  alternativa razonable.
- **psampir** es pequeño y claro, pero toda la lógica viaja como `eval`; quitarlo es rehacer el puente.
- **kiskander** usa `fastmcp` y arrastra datos propietarios de Cisco que este repositorio no debe redistribuir.
- **ZiYyyun** escribe archivos `.pkt` fuera de PT, lo que la restricción 1 prohíbe.

Lo que este proyecto aportaría: núcleo determinista con IR, validadores y auditoría; `revision`, `plan_id` y
journal; operaciones cerradas sin JavaScript arbitrario; y CLI filtrada por modo. Se pueden tomar **ideas**
(protocolo de buzón de psampir, lista de métodos que cuelgan PT de kiskander) sin copiar código.

## C. Transporte

### Lo que confirma la documentación instalada

| Necesidad | API |
|---|---|
| Crear equipo | `LogicalWorkspace.addDevice(DeviceType, model, x, y)` |
| Cablear | `LogicalWorkspace.createLink(dev1, port1, dev2, port2, CONNECT_TYPES)` |
| CLI | `Device.getCommandLine()` → `enterCommand`; `CiscoDevice.enterCommand(cmd, mode)` → (`CommandStatus`, salida) |
| Leer salida | `ConsoleLine.getOutput()` |
| IP de hosts | `HostPort.setIpSubnetMask / getIpAddress`, `setDefaultGateway`, `setDnsServerIp` |
| Catálogo | `HardwareFactory.devices()` → `DeviceFactory.getAvailableDeviceAt` |
| Guardar | `AppWindow.fileSaveAsNoPrompt(path, bool)` |
| Buzón | `SystemFileManager` y `SystemFileWatcher.addPath` / `directoryChanged` |
| IPC externo | TCP 39000 por defecto (configurable), ExApps `.pta` |

Enumerados leídos del framework Java instalado: `ROUTER=0`, `SWITCH=1`, `PC=8`, `SERVER=9`;
`ETHERNET_STRAIGHT=8100`, `ETHERNET_CROSS=8101`, `AUTO=8107`; `CommandStatus`: `STATUS_OK=0`,
`ERROR_AMBIGUOUS=1`, `ERROR_INVALID=2`, `ERROR_INCOMPLETE=3`, `ERROR_NOT_IMPLEMENTED=4`.

Que un método esté documentado no prueba que se comporte así: todo lo anterior está **NO VERIFICADO en vivo**.

### Opciones

| Opción | A favor | En contra |
|---|---|---|
| 1. Script Module + buzón | sin puertos; API documentada dentro de PT | crear el módulo a mano; proteger la carpeta |
| 2. WebView + WebSocket | baja latencia | más piezas, puerto abierto, token, webview activa |
| 3. ExApp IPC/PTMP | todo en Python, sin JavaScript | PTMP sin cifrar, cliente propio que escribir, instalar `.pta` |

**Propuesta provisional: opción 1**, con un módulo que solo acepte un conjunto cerrado de operaciones (sin
`eval`), carpeta con permisos solo para el usuario, escritura atómica e identificadores de trabajo de un solo
uso. Reserva: opción 3, si el vigilante de archivos no resulta fiable.

Riesgo aceptado a documentar en `docs/threat-model.md`: cualquier proceso del mismo usuario podría dejar
trabajos en el buzón.

## D. Catálogo y matriz de comandos

PENDIENTE. La sonda [`probes/phase0`](../../probes/phase0/README.md) extrae el catálogo de modelos, los puertos
de 2911, 2960-24TT, PC y servidor, y registra la respuesta a cada comando IOS del MVP. El informe en bruto
contiene datos de PT y no se versiona; aquí se resumirá la matriz.

No cubre todavía: tipos de cable disponibles por puerto, configuración de DNS/HTTP/DHCP del servidor (solo
comprueba qué procesos existen) ni la matriz de otros modelos.

## Pendiente

1. Ejecutar la sonda en PT y entregar `report.json`.
2. Completar C (confirmar o cambiar el transporte) y D.
3. Aprobación para la Fase 1. El usuario pidió iniciar la fase siguiente el 2027-01-01; se asumió como
   aprobación para los contratos (ver [0002](0002-phase1-contracts.md)). Los puntos 1 y 2 siguen
   abiertos.
