# Tareas — Fase 3

## 1. Contrato de fuentes y configuración

- [x] 1.1 Generalizar `SourceAdapter` (incluyendo `aclose`) en `sources/base.py`, `sources/__init__.py` e `ingest.py`, y añadir ajustes opcionales de IMAP/Upwork/reporte semanal en `config.py` y `.env.example`, verificando `mypy --strict`

## 2. Fuente Workana (IMAP)

- [x] 2.1 Implementar `WorkanaAdapter` en `sources/workana.py` con lectura IMAP SSL en modo solo lectura vía `asyncio.to_thread` y parser MIME/HTML de alertas individuales y múltiples, verificando con fixtures `.eml` que extrae URLs canónicas, presupuestos y habilidades sin red

## 3. Fuente Upwork (GraphQL)

- [x] 3.1 Implementar `UpworkAdapter` en `sources/upwork.py` con autenticación OAuth2 (token directo y obtención/refresco con credenciales de cliente), consulta GraphQL y normalización de proyectos fijos/horarios y datos de cliente, verificando con `respx`
- [x] 3.2 Registrar `workana` y `upwork` en `sources/__init__.py` con sus intervalos por defecto, verificando que `painradar sources` lista las 6 fuentes

## 4. Reportes semanales y gestión de outcomes

- [x] 4.1 Implementar `reports.py` con métricas de embudo, presupuestos, tasas de respuesta/aceptación, coste de IA y desglose por vertical (con respaldo por keywords para Fase 0) más formateo HTML para Telegram, verificando con tests sobre datos sembrados en SQLite
- [x] 4.2 Añadir envío de texto arbitrario por carril en `TelegramNotifier`, tarea semanal cron en `scheduler.py`, y comandos `painradar report` y `painradar outcome` en `cli.py`, verificando con `respx` y `CliRunner`

## 5. Especificaciones y validación final

- [x] 5.1 Sincronizar los deltas de especificaciones en `openspec/specs/` y actualizar `README.md`, verificando `openspec validate --all --strict` sin advertencias
- [x] 5.2 Ejecutar verificación completa (`uv run ruff check`, `uv run mypy`, `uv run pytest`, `openspec validate --all --strict`) confirmando 100% en verde y sin acceso a red
