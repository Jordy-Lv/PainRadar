# Fase 4 — Operación 24/7, backups en caliente y empaquetado Docker

## Why

PainRadar está pensado para ejecutarse 24/7 en un VPS o instancia ligera sin
supervisión manual. Sin un chequeo de salud real (`healthcheck`) que verifique la
base de datos y la frescura de las fuentes, un fallo silencioso en el scheduler
pasa inadvertido; y sin backups atómicos en caliente sobre SQLite WAL ni un
contenedor reproducible con usuario no-root, desplegar en producción arriesga
corrupción de datos o pérdida de histórico.

## What Changes

- **Módulo operativo `src/painradar/ops.py`**:
  - `check_health`: verifica conectividad a SQLite, existencia de esquema básico y
    frescura de `Source.last_success_at` para las fuentes habilitadas y
    configuradas (distinguiendo fuentes que aún nunca han corrido de fuentes
    estancadas que superan `max_stale_factor * poll_interval_seconds`).
  - `backup_sqlite`: realiza respaldo atómico en caliente usando
    `sqlite3.Connection.backup()` (seguro mientras el scheduler escribe en modo
    WAL), valida que la base sea SQLite local (rechaza `:memory:` o URLs no
    SQLite con error explícito), y aplica rotación conservando los últimos
    `backup_retain_count` archivos.
- **Comandos CLI (`src/painradar/cli.py`)**:
  - `painradar health [--max-stale-factor 3.0]`: imprime tabla de estado y
    devuelve código de salida `0` si sano o `1` si degradado (apto para
    `HEALTHCHECK` de Docker).
  - `painradar backup [--output-dir ...] [--retain ...]`: ejecuta backup en
    caliente y rotación bajo demanda.
- **Planificación diaria de backup (`src/painradar/scheduler.py`)**:
  - Registra la tarea diaria `ops:backup` en `AsyncIOScheduler` cuando
    `backup_enabled=True` y la URL de BD apunta a un archivo SQLite.
- **Empaquetado Docker multi-stage (`Dockerfile`, `.dockerignore`, `docker-compose.yml`)**:
  - Imagen Python 3.12-slim con `uv`, usuario no-root (`painradar`), volumen
    persistente para `data/`, migración `alembic upgrade head` al arrancar +
    `painradar run`, y `HEALTHCHECK` invocando `painradar health`.

## Capabilities

### New Capabilities

- `operacion-despliegue`: Verificación de salud del sistema y copias de seguridad atómicas en caliente con rotación de archivos para operación continua en contenedor.

### Modified Capabilities

- `cli-operacion`: Añade los comandos `health` y `backup` para inspección de salud y respaldo manual.
- `ejecucion-continua`: Incorpora la tarea diaria programada de respaldo de la base de datos.

## Impact

- Nuevo módulo: `src/painradar/ops.py`.
- Nuevos archivos de despliegue: `Dockerfile`, `.dockerignore`, `docker-compose.yml`.
- Módulos modificados: `src/painradar/config.py`, `src/painradar/scheduler.py`, `src/painradar/cli.py`, `.env.example`, `README.md`.
- Sin nuevas dependencias Python: `sqlite3` viene en la biblioteca estándar.
