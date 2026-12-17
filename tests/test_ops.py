"""Tests de operación 24/7: healthcheck, backups en caliente sobre WAL y scheduler."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import structlog
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from typer.testing import CliRunner

from painradar.ai import AnthropicClient
from painradar.cli import app
from painradar.config import Profiles, Settings
from painradar.models import Base, Source
from painradar.models.enums import Track
from painradar.notify import TelegramNotifier
from painradar.ops import backup_sqlite, check_health, sqlite_file_path_from_url
from painradar.pipeline.rules import GithubRepoCache
from painradar.scheduler import build_scheduler

NOW = datetime(2026, 8, 21, 19, 0, tzinfo=UTC)


def test_sqlite_file_path_from_url() -> None:
    assert sqlite_file_path_from_url("sqlite://") is None
    assert sqlite_file_path_from_url("sqlite:///:memory:") is None
    parsed = sqlite_file_path_from_url("sqlite:///data/painradar.db")
    assert parsed is not None
    assert parsed.as_posix() == "data/painradar.db"
    parsed_drv = sqlite_file_path_from_url("sqlite+pysqlite:///data/painradar.db")
    assert parsed_drv is not None
    assert parsed_drv.as_posix() == "data/painradar.db"


def test_health_sano_arranque_inicial_y_fuente_estancada(
    session: Session, profiles: Profiles
) -> None:
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        github_token="ghp_ok",
        database_url="sqlite://",
    )

    # 1) Arranque inicial (tabla source vacía -> status starting, sano)
    rep_start = check_health(session, settings=cfg, profiles=profiles, now=NOW)
    assert rep_start.healthy is True
    gh_start = next(s for s in rep_start.sources if s.name == "github")
    assert gh_start.status == "starting"

    # 2) Fuente con éxito reciente -> ok
    src = Source(
        name="github",
        track=Track.CONTRIB,
        enabled=True,
        poll_interval_seconds=600,
        last_fetch_at=NOW - timedelta(minutes=2),
        last_success_at=NOW - timedelta(minutes=2),
        config_json={},
    )
    session.add(src)
    session.flush()
    rep_ok = check_health(session, settings=cfg, profiles=profiles, now=NOW)
    assert rep_ok.healthy is True
    gh_ok = next(s for s in rep_ok.sources if s.name == "github")
    assert gh_ok.status == "ok"

    # 3) Fuente estancada (> 3 * 600s = 1800s) -> degradado
    src.last_success_at = NOW - timedelta(minutes=45)
    session.flush()
    rep_stale = check_health(session, settings=cfg, profiles=profiles, now=NOW)
    assert rep_stale.healthy is False
    assert "github" in rep_stale.detail
    gh_stale = next(s for s in rep_stale.sources if s.name == "github")
    assert gh_stale.status == "stale"


def test_health_falla_si_faltan_tablas(profiles: Profiles) -> None:
    engine = create_engine("sqlite://", future=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        rep = check_health(
            s,
            settings=Settings(_env_file=None, database_url="sqlite://"),  # type: ignore[call-arg]
            profiles=profiles,
            now=NOW,
        )
    engine.dispose()
    assert rep.healthy is False
    assert rep.db_ok is True
    assert rep.schema_ok is False


def test_backup_sqlite_wal_integro_y_rotacion(tmp_path: Any) -> None:
    db_path = tmp_path / "live.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    engine = create_engine(db_url, future=True)
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
    Base.metadata.create_all(engine)

    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        s.add(
            Source(
                name="github",
                track=Track.CONTRIB,
                enabled=True,
                poll_interval_seconds=600,
                config_json={},
            )
        )
        s.commit()

    backup_dir = tmp_path / "backups"
    res1 = backup_sqlite(
        database_url=db_url,
        output_dir=backup_dir,
        retain=2,
        now=NOW,
    )
    res2 = backup_sqlite(
        database_url=db_url,
        output_dir=backup_dir,
        retain=2,
        now=NOW + timedelta(seconds=1),
    )
    res3 = backup_sqlite(
        database_url=db_url,
        output_dir=backup_dir,
        retain=2,
        now=NOW + timedelta(seconds=2),
    )
    engine.dispose()

    assert res1.pruned == 0
    assert res2.pruned == 0
    assert res3.pruned == 1
    files = sorted(backup_dir.glob("painradar-*.db"))
    assert len(files) == 2
    assert res3.path in files

    # Verificar que la copia respaldada es una BD SQLite íntegra con los datos.
    check_conn = sqlite3.connect(res3.path)
    try:
        integrity = check_conn.execute("PRAGMA integrity_check").fetchone()
        count = check_conn.execute("SELECT COUNT(*) FROM source").fetchone()
    finally:
        check_conn.close()

    assert integrity == ("ok",)
    assert count == (1,)


def test_health_detecta_fuente_que_fallo_repetidamente_desde_el_primer_intento(
    session: Session, profiles: Profiles
) -> None:
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        github_token="ghp_ok",
        database_url="sqlite://",
    )
    src = Source(
        name="github",
        track=Track.CONTRIB,
        enabled=True,
        poll_interval_seconds=600,
        last_fetch_at=NOW - timedelta(minutes=3),  # intentó hace poco y volvió a fallar
        last_success_at=None,
        config_json={},
    )
    src.created_at = NOW - timedelta(minutes=45)
    session.add(src)
    session.flush()

    rep = check_health(session, settings=cfg, profiles=profiles, now=NOW)
    assert rep.healthy is False
    gh = next(s for s in rep.sources if s.name == "github")
    assert gh.status == "stale"


def test_backup_rechaza_base_en_memoria(tmp_path: Any) -> None:
    with pytest.raises(ValueError, match="archivo local"):
        backup_sqlite(database_url="sqlite://", output_dir=tmp_path)


def test_scheduler_registra_backup_si_sqlite_en_archivo(
    profiles: Profiles, tmp_path: Any
) -> None:
    db_file = tmp_path / "sched.db"
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        github_token="ghp_ok",
        backup_enabled=True,
        database_url=f"sqlite:///{db_file.as_posix()}",
    )
    sched = build_scheduler(
        settings=cfg,
        profiles=profiles,
        repo_cache=GithubRepoCache(settings=cfg),
        ai_client=AnthropicClient(settings=cfg),
        notifier=TelegramNotifier(settings=cfg),
    )
    job_ids = {j.id for j in sched.get_jobs()}
    assert "ops:backup" in job_ids


def test_sqlite_uri_backup_reloj_atras_y_salud_sin_last_fetch(
    session: Session, profiles: Profiles, tmp_path: Any
) -> None:
    uri_path = sqlite_file_path_from_url("sqlite:///file:/tmp/my%20db.sqlite?uri=true&mode=rwc")
    assert uri_path is not None
    assert uri_path.as_posix().endswith("tmp/my db.sqlite")
    uri_y = sqlite_file_path_from_url("sqlite:///file:/tmp/my%20db.sqlite?uri=y")
    assert uri_y is not None
    assert uri_y.as_posix().endswith("tmp/my db.sqlite")
    uri_t = sqlite_file_path_from_url("sqlite:///file:/tmp/my%20db.sqlite?uri=t")
    assert uri_t is not None
    assert uri_t.as_posix().endswith("tmp/my db.sqlite")
    plain_file_prefix = sqlite_file_path_from_url("sqlite:///file:literal.db")
    assert plain_file_prefix is not None
    assert plain_file_prefix.name == "file:literal.db"

    db_file = tmp_path / "painradar-20990101-000000-000000.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = create_engine(db_url, future=True)
    Base.metadata.create_all(engine)
    engine.dispose()

    # Backup en el mismo directorio y con reloj hacia atrás (retain=1) no borra
    # ni la BD activa ni el nuevo backup.
    res = backup_sqlite(
        database_url=db_url,
        output_dir=tmp_path,
        retain=1,
        now=NOW - timedelta(days=365),
    )
    assert res.path.exists()
    assert db_file.exists()

    # Salud sin last_fetch_at expira la exención de arranque tras max_allowed.
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        github_token="ghp_ok",
        database_url="sqlite://",
    )
    src = Source(
        name="github",
        track=Track.CONTRIB,
        enabled=True,
        poll_interval_seconds=600,
        last_fetch_at=None,
        last_success_at=None,
        created_at=NOW - timedelta(hours=2),
        config_json={},
    )
    session.add(src)
    session.flush()
    rep = check_health(session, settings=cfg, profiles=profiles, now=NOW)
    assert rep.healthy is False
    gh = next(s for s in rep.sources if s.name == "github")
    assert gh.status == "stale"


def test_cli_health_y_backup(monkeypatch: Any, tmp_path: Any) -> None:
    db_file = tmp_path / "ops_cli.db"
    backup_dir = tmp_path / "cli_backups"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")

    import painradar.config as cfg_mod
    import painradar.db as db_mod

    cfg_mod.get_settings.cache_clear()
    db_mod._engine = None
    db_mod._SessionFactory = None

    runner = CliRunner()
    try:
        assert runner.invoke(app, ["init-db"]).exit_code == 0

        res_health = runner.invoke(app, ["health"])
        assert res_health.exit_code == 0
        assert "Sistema sano" in res_health.stdout

        res_bkp = runner.invoke(
            app, ["backup", "--output-dir", str(backup_dir), "--retain", "3"]
        )
        assert res_bkp.exit_code == 0
        assert "Respaldo creado" in res_bkp.stdout
        assert len(list(backup_dir.glob("painradar-*.db"))) == 1
    finally:
        if db_mod._engine is not None:
            db_mod._engine.dispose()
        db_mod._engine = None
        db_mod._SessionFactory = None
        cfg_mod.get_settings.cache_clear()
        structlog.reset_defaults()
