# Sonda de la Fase 0

Script Module desechable que prueba la API de Packet Tracer y deja un informe. No es parte del producto.

## Ejecutarla (unos 5 minutos)

Los nombres de menú salen de la ayuda instalada de PT; los pasos no se han probado en vivo.

1. Abre Packet Tracer 9.0.1 con un archivo **nuevo y vacío**. La sonda no hace nada si ya hay equipos.
2. `Extensions > Scripting > New PT Script Module`.
3. Pestaña **General**: ID `local.ptmcp.probe`. En los privilegios marca los de obtener y cambiar información
   de red, archivos y aplicación.
4. Pestaña **Script Engine**: sustituye el contenido de `main.js` por el de [`main.js`](main.js).
5. Guarda el módulo (`.pts`) donde quieras.
6. `Extensions > Scripting > Configure PT Script Modules`: añade el `.pts` y pulsa **Start**.
7. Espera sin tocar el área de trabajo (2 a 4 minutos). En la salida de depuración del módulo aparece
   `Sonda terminada`.

## Resultado

En `%USERPROFILE%\Cisco Packet Tracer 9.0.1\pt-mcp-probe\`:

- `report.json`: el informe. Es lo que hace falta.
- `probe.pkt`: el laboratorio desechable, guardado por el propio PT.

Si el informe no se completa (`"finished": false`), entrégalo igual: el último paso registrado indica dónde
falló. Al terminar, detén y elimina el módulo.

## Pruebas

Validan el flujo de la sonda contra un IPC simulado, no el comportamiento de Packet Tracer:

```powershell
node --test probes/phase0/probe.test.js
```
