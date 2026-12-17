# Diseño — Fase 4

## Context

Ver `proposal.md` — Why. En `db.py` PainRadar usa SQLite en modo `WAL` para
permitir lecturas concurrentes mientras `APScheduler` escribe. Copiar el archivo
`.db` con `cp` o `shutil.copy` durante una escritura puede dejar el respaldo
inconsistente si hay páginas pendientes en el `-wal`.

## Goals / Non-Goals

**Goals**

- Respaldo atómico en caliente usando `sqlite3.Connection.backup()` sin detener el scheduler.
- `HEALTHCHECK` nativo por CLI (`painradar health`) sin abrir un servidor HTTP ni exponer puertos innecesarios.
- Imagen Docker multi-stage ligera, reproducible con `uv.lock` y ejecutando como usuario no-root.

**Non-Goals**

- Subida remota a S3/Google Drive: el volumen local + rotación en `data/backups/` cubre un VPS personal; sincronizar fuera queda a criterio del host.
- Orquestación Kubernetes o multi-nodo: es una herramienta personal de un solo contenedor.

## Decisions

**`sqlite3.Connection.backup()` en `asyncio.to_thread` para backups en caliente.**
La API estándar `src.backup(dst)` realiza una copia consistente a nivel de
páginas SQLite respetando bloqueos WAL. Se escribe primero a un archivo temporal
`.tmp` y se renombra atómicamente al nombre final `painradar-YYYYMMDD-HHMMSS.db`
antes de aplicar la rotación de los últimos `N` archivos.

**Healthcheck por CLI (`painradar health`) en lugar de servidor HTTP.**
El proyecto no tiene frontend ni servidor web (`PainRadar-plan-v3.md`: "Sin
frontend"). Levantar FastAPI/uvicorn solo para `/health` añadiría una superficie
de red y dependencias innecesarias. Docker soporta `HEALTHCHECK CMD painradar health`
con código de salida `0`/`1` directamente.

**Criterio de frescura en `check_health` tolerante a arranque inicial.**
Si una fuente configurada y habilitada tiene `last_success_at is None` pero
`last_fetch_at is None`, se considera recién arrancada (`starting`) y no falla
el healthcheck. Solo falla si la BD no responde, faltan tablas clave o alguna
fuente configurada supera `max_stale_factor * poll_interval_seconds` sin éxito
(o falló su último fetch y superó la ventana).

**Docker multi-stage con `uv` y usuario no-root.**
Stage 1 (`builder`) instala dependencias con `uv sync --frozen --no-dev` desde
`pyproject.toml` y `uv.lock`. Stage 2 (`runtime`) copia únicamente `.venv`,
`src/`, `alembic/`, `alembic.ini` y `config/`, crea usuario `painradar` sin
privilegios y ejecuta `alembic upgrade head && painradar run`.

## Risks / Trade-offs

- **Base en memoria (`sqlite://`) al ejecutar `backup`** → se rechaza explícitamente
  con `ValueError` claro porque no existe archivo que respaldar.
- **Permisos en volumen montado de Docker** → `Dockerfile` asegura propiedad de
  `/app/data` para el usuario no-root y `docker-compose.yml` documenta el montaje.
