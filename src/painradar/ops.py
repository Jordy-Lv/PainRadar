"""Operación 24/7: verificación de salud y copias de seguridad en caliente.

- `check_health`: valida conectividad con la BD, existencia de esquema y
  frescura del último éxito de las fuentes habilitadas y configuradas.
- `backup_sqlite`: copia atómica en caliente compatible con SQLite WAL mediante
  `sqlite3.Connection.backup()`, escritura a archivo temporal y rotación.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from sqlalchemy import inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import Session

from painradar.config import Profiles, Settings, get_profiles, get_settings
from painradar.logging_setup import get_logger
from painradar.models import Source
from painradar.sources import ADAPTERS, DEFAULT_POLL_INTERVALS, SourceAdapter, build_adapter

log = get_logger(__name__)

REQUIRED_TABLES = ("source", "opportunity", "assessment", "draft", "outcome")
_BACKUP_LOCK = threading.Lock()
_STARTUP_ANCHORS: dict[tuple[int, str], datetime] = {}


@dataclass(frozen=True)
class SourceHealth:
    name: str
    configured: bool
    enabled: bool
    status: str  # "ok" | "starting" | "stale" | "unconfigured" | "disabled"
    last_success_at: datetime | None
    age_seconds: float | None
    max_allowed_seconds: float | None


@dataclass(frozen=True)
class HealthReport:
    healthy: bool
    db_ok: bool
    schema_ok: bool
    detail: str
    sources: list[SourceHealth] = field(default_factory=list)


@dataclass(frozen=True)
class BackupResult:
    path: Path
    size_bytes: int
    pruned: int


def sqlite_file_path_from_url(database_url: str) -> Path | None:
    """Devuelve la ruta de archivo si `database_url` es SQLite en disco, o `None`."""
    try:
        parsed = make_url(database_url)
    except ArgumentError:
        return None
    if parsed.get_backend_name() != "sqlite":
        return None
    db = (parsed.database or "").strip()
    if not db or db == ":memory:":
        return None
    uri_mode = str(parsed.query.get("uri", "")).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
        "y",
        "t",
    )
    if uri_mode and db.startswith("file:"):
        uri_parsed = urlparse(db)
        mode_q = str(parsed.query.get("mode", "")).strip().lower()
        if (
            uri_parsed.path in ("", ":memory:")
            or mode_q == "memory"
            or "mode=memory" in (uri_parsed.query or "")
        ):
            return None
        return Path(url2pathname(uri_parsed.path))
    return Path(db)


def check_health(
    session: Session,
    *,
    settings: Settings | None = None,
    profiles: Profiles | None = None,
    max_stale_factor: float | None = None,
    now: datetime | None = None,
) -> HealthReport:
    """Evalúa conectividad a BD, esquema y frescura de fuentes configuradas."""
    cfg = settings or get_settings()
    prof = profiles or get_profiles()
    factor = (
        max_stale_factor
        if max_stale_factor is not None
        else cfg.health_max_stale_factor
    )
    ref_now = now or datetime.now(tz=UTC)

    try:
        session.execute(text("SELECT 1"))
    except Exception as exc:
        log.error("ops.health_db_error", error=str(exc))
        return HealthReport(
            healthy=False,
            db_ok=False,
            schema_ok=False,
            detail=f"error de base de datos: {exc}",
        )

    existing_tables = set(inspect(session.connection()).get_table_names())
    missing = [t for t in REQUIRED_TABLES if t not in existing_tables]
    if missing:
        return HealthReport(
            healthy=False,
            db_ok=True,
            schema_ok=False,
            detail=f"faltan tablas en el esquema: {', '.join(missing)}",
        )

    db_sources = {
        s.name: s for s in session.execute(select(Source)).scalars().all()
    }
    source_states: list[SourceHealth] = []
    stale_names: list[str] = []

    for name in sorted(ADAPTERS):
        adapter = _instantiate_adapter(name, cfg, prof)
        configured = adapter.is_configured()
        row = db_sources.get(name)
        enabled = row.enabled if row is not None else True

        if not configured:
            source_states.append(
                SourceHealth(
                    name=name,
                    configured=False,
                    enabled=enabled,
                    status="unconfigured",
                    last_success_at=row.last_success_at if row else None,
                    age_seconds=None,
                    max_allowed_seconds=None,
                )
            )
            continue

        if not enabled:
            source_states.append(
                SourceHealth(
                    name=name,
                    configured=True,
                    enabled=False,
                    status="disabled",
                    last_success_at=row.last_success_at if row else None,
                    age_seconds=None,
                    max_allowed_seconds=None,
                )
            )
            continue

        poll_s = (
            row.poll_interval_seconds
            if row is not None
            else DEFAULT_POLL_INTERVALS.get(name, 300)
        )
        max_allowed = float(poll_s) * max(1.0, factor)

        bind_id = id(session.get_bind())
        if row is not None:
            _STARTUP_ANCHORS.pop((bind_id, name), None)

        if row is None or row.last_success_at is None:
            # Medimos la gracia desde `created_at` (o primer avistamiento en arranque)
            # para expirar la exención incluso si `last_fetch_at` aún no existe.
            anchor: datetime | None = None
            if row is not None:
                anchor = row.created_at or row.last_fetch_at
            else:
                anchor = _STARTUP_ANCHORS.setdefault((bind_id, name), ref_now)

            if anchor is not None:
                no_success_age = (ref_now - _as_utc(anchor)).total_seconds()
                if no_success_age > max_allowed:
                    stale_names.append(name)
                    source_states.append(
                        SourceHealth(
                            name=name,
                            configured=True,
                            enabled=True,
                            status="stale",
                            last_success_at=None,
                            age_seconds=round(no_success_age, 1),
                            max_allowed_seconds=max_allowed,
                        )
                    )
                    continue

            source_states.append(
                SourceHealth(
                    name=name,
                    configured=True,
                    enabled=True,
                    status="starting",
                    last_success_at=None,
                    age_seconds=None,
                    max_allowed_seconds=max_allowed,
                )
            )
            continue

        last_ok = _as_utc(row.last_success_at)
        age_s = max(0.0, (ref_now - last_ok).total_seconds())
        is_stale = age_s > max_allowed
        if is_stale:
            stale_names.append(name)

        source_states.append(
            SourceHealth(
                name=name,
                configured=True,
                enabled=True,
                status="stale" if is_stale else "ok",
                last_success_at=last_ok,
                age_seconds=round(age_s, 1),
                max_allowed_seconds=max_allowed,
            )
        )

    if stale_names:
        return HealthReport(
            healthy=False,
            db_ok=True,
            schema_ok=True,
            detail=f"fuentes estancadas: {', '.join(stale_names)}",
            sources=source_states,
        )

    return HealthReport(
        healthy=True,
        db_ok=True,
        schema_ok=True,
        detail="ok",
        sources=source_states,
    )


def backup_sqlite(
    *,
    database_url: str | None = None,
    output_dir: Path | None = None,
    retain: int | None = None,
    now: datetime | None = None,
) -> BackupResult:
    """Crea copia en caliente compatible con WAL y rota copias antiguas."""
    cfg = get_settings()
    url = database_url or cfg.database_url
    src_path = sqlite_file_path_from_url(url)
    if src_path is None:
        raise ValueError(
            "El respaldo automático solo aplica a bases SQLite en archivo local"
        )
    if not src_path.exists():
        raise FileNotFoundError(f"No existe la base de datos en {src_path}")

    dest_dir = output_dir or cfg.backup_dir
    dest_dir.mkdir(parents=True, exist_ok=True)
    keep = max(1, retain if retain is not None else cfg.backup_retain_count)

    with _BACKUP_LOCK:
        resolved_src = src_path.resolve()
        ref_now = now or datetime.now(tz=UTC)
        stamp = ref_now.strftime("%Y%m%d-%H%M%S-%f")
        final_path = dest_dir / f"painradar-{stamp}.db"
        if final_path.resolve() == resolved_src:
            raise ValueError(
                "El destino del respaldo no puede coincidir con la base de datos activa"
            )
        tmp_path = dest_dir / f".painradar-{stamp}.db.tmp"

        src_conn: sqlite3.Connection | None = None
        dst_conn: sqlite3.Connection | None = None
        try:
            src_uri = f"{src_path.resolve().as_uri()}?mode=ro"
            src_conn = sqlite3.connect(src_uri, uri=True, timeout=30.0)
            dst_conn = sqlite3.connect(tmp_path, timeout=30.0)
            src_conn.backup(dst_conn)
            dst_conn.commit()
            dst_conn.close()
            dst_conn = None
            src_conn.close()
            src_conn = None
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, 0o600)
            tmp_path.replace(final_path)
            with contextlib.suppress(OSError):
                os.chmod(final_path, 0o600)
            size_bytes = final_path.stat().st_size
        except Exception:
            if dst_conn is not None:
                dst_conn.close()
                dst_conn = None
            if src_conn is not None:
                src_conn.close()
                src_conn = None
            tmp_path.unlink(missing_ok=True)
            raise

        resolved_final = final_path.resolve()
        other_backups = sorted(
            (
                p
                for p in dest_dir.glob("painradar-*.db")
                if p.resolve() != resolved_src and p.resolve() != resolved_final
            ),
            key=lambda p: p.name,
            reverse=True,
        )
        pruned = 0
        for old_file in other_backups[max(0, keep - 1) :]:
            old_file.unlink(missing_ok=True)
            pruned += 1

    log.info(
        "ops.backup_ok",
        path=str(final_path),
        size_bytes=size_bytes,
        pruned=pruned,
    )
    return BackupResult(path=final_path, size_bytes=size_bytes, pruned=pruned)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _instantiate_adapter(name: str, cfg: Settings, prof: Profiles) -> SourceAdapter:
    import inspect

    cls = ADAPTERS[name]
    params = inspect.signature(cls).parameters
    kwargs: dict[str, object] = {"settings": cfg}
    if "profiles" in params:
        kwargs["profiles"] = prof
    return build_adapter(name, **kwargs)
