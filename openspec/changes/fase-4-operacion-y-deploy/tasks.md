# Tareas — Fase 4

## 1. Configuración y módulo operativo

- [x] 1.1 Añadir parámetros operativos (`backup_enabled`, `backup_dir`, `backup_retain_count`, `backup_hour_utc`, `health_max_stale_factor`) en `config.py` y `.env.example`
- [x] 1.2 Implementar `src/painradar/ops.py` con `check_health` y `backup_sqlite` (usando `sqlite3.Connection.backup()`, escritura atómica y rotación), verificando `mypy --strict`

## 2. Integración en CLI y Scheduler

- [x] 2.1 Añadir comandos `painradar health` y `painradar backup` en `src/painradar/cli.py`
- [x] 2.2 Registrar tarea diaria `ops:backup` en `src/painradar/scheduler.py` cuando `backup_enabled=True` y la BD sea SQLite en archivo

## 3. Empaquetado Docker

- [x] 3.1 Crear `Dockerfile` multi-stage con `uv` y usuario no-root, `.dockerignore` y `docker-compose.yml` con volumen persistente y `HEALTHCHECK`

## 4. Tests, OpenSpec y validación

- [x] 4.1 Escribir `tests/test_ops.py` cubriendo `check_health` (sano, arranque inicial, fuente estancada, BD sin tablas), `backup_sqlite` (integridad WAL + rotación), scheduler y comandos CLI
- [x] 4.2 Sincronizar specs a `openspec/specs/`, actualizar `README.md` y pasar `ruff`, `mypy`, `pytest` y `openspec validate --all --strict`
