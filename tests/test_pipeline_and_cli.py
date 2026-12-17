"""Tests end-to-end del modo discovery vs live, scheduler y comandos CLI."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
import respx
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from painradar.ai import AnthropicClient
from painradar.cli import app
from painradar.config import Profiles, Settings
from painradar.models import Assessment, Draft, Opportunity, Outcome
from painradar.models.enums import OutcomeStatus
from painradar.notify import TelegramNotifier
from painradar.pipeline.process import process_pending_opportunities
from painradar.pipeline.rules import GithubRepoCache
from painradar.scheduler import build_scheduler, run_once
from tests.conftest import load_fixture

ACTIVE_URL = "https://www.freelancer.com/api/projects/0.1/projects/active/"
MESSAGES_URL = "https://api.anthropic.com/v1/messages"


def _fresh_freelancer_payload(now_epoch: int) -> dict[str, Any]:
    payload = load_fixture("freelancer_active_projects")
    for proj in payload["result"]["projects"]:
        proj["time_submitted"] = now_epoch - 600
    return payload


@respx.mock
async def test_modo_discovery_no_filtra_ni_invoca_ia(
    session: Session, profiles: Profiles
) -> None:
    now_epoch = int(datetime.now(tz=UTC).timestamp())
    respx.get(ACTIVE_URL).mock(
        return_value=httpx.Response(200, json=_fresh_freelancer_payload(now_epoch))
    )
    ai_route = respx.post(MESSAGES_URL).mock(
        return_value=httpx.Response(200, json=load_fixture("anthropic_classify_sales"))
    )

    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        mode="discovery",
        freelancer_oauth_token="tok-fl",
        anthropic_api_key="sk-ant-test",
        database_url="sqlite://",
    )

    @contextmanager
    def _scope() -> Iterator[Session]:
        yield session
        session.commit()

    summary = await run_once(
        settings=cfg, profiles=profiles, session_scope_fn=_scope, limit=3
    )

    assert summary.mode == "discovery"
    assert summary.processed is None
    assert ai_route.call_count == 0
    assert session.execute(select(func.count()).select_from(Opportunity)).scalar() == 3
    assert session.execute(select(func.count()).select_from(Assessment)).scalar() == 0


@respx.mock
async def test_modo_live_ejecuta_pipeline_completo_y_reanuda_por_etapas(
    session: Session, profiles: Profiles
) -> None:
    now_epoch = int(datetime.now(tz=UTC).timestamp())
    respx.get(ACTIVE_URL).mock(
        return_value=httpx.Response(200, json=_fresh_freelancer_payload(now_epoch))
    )
    respx.post(MESSAGES_URL).mock(
        side_effect=[
            httpx.Response(200, json=load_fixture("anthropic_classify_sales")),
            httpx.Response(200, json=load_fixture("anthropic_draft_proposal")),
        ]
    )
    respx.post("https://api.telegram.org/bot111:sales/sendMessage").mock(
        return_value=httpx.Response(200, json=load_fixture("telegram_send_message"))
    )
    respx.post("https://api.telegram.org/bot111:sales/getUpdates").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": []})
    )

    @contextmanager
    def _scope() -> Iterator[Session]:
        yield session
        session.commit()

    # Corrida 1: live pero todavía SIN clave de IA ni Telegram -> solo aplica reglas.
    cfg_no_ai = Settings(
        _env_file=None,  # type: ignore[call-arg]
        mode="live",
        freelancer_oauth_token="tok-fl",
        database_url="sqlite://",
    )
    await run_once(settings=cfg_no_ai, profiles=profiles, session_scope_fn=_scope, limit=3)

    # En la fixture: #1 pasa (SQL, 4 bids), #2 cae por 31 > 25 bids y #3 por veto "Logo Design".
    assessments = list(session.execute(select(Assessment)).scalars().all())
    assert len(assessments) == 3
    assert sum(1 for a in assessments if a.passed_rules) == 1
    assert sum(1 for a in assessments if not a.passed_rules) == 2
    assert session.execute(select(func.count()).select_from(Draft)).scalar() == 0

    # Corrida 2: ahora sí llegan ANTHROPIC_API_KEY y el bot de ventas -> retoma la pendiente.
    cfg_full = Settings(
        _env_file=None,  # type: ignore[call-arg]
        mode="live",
        freelancer_oauth_token="tok-fl",
        anthropic_api_key="sk-ant-test",
        telegram_sales_bot_token="111:sales",
        telegram_sales_chat_id="9001",
        database_url="sqlite://",
    )
    stats = await process_pending_opportunities(
        session, settings=cfg_full, profiles=profiles, limit=10
    )
    session.commit()

    assert stats.evaluated == 1
    assert stats.classified == 1
    assert stats.drafted == 1
    assert stats.notified == 1
    notified_count = session.execute(
        select(func.count())
        .select_from(Outcome)
        .where(Outcome.status == OutcomeStatus.NOTIFIED)
    ).scalar()
    assert notified_count == 1


def test_scheduler_programa_solo_lo_configurado(profiles: Profiles) -> None:
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        mode="live",
        github_token="ghp_ok",
        telegram_contrib_bot_token="222:contrib",
        telegram_contrib_chat_id="9002",
        database_url="sqlite://",
    )
    cache = GithubRepoCache(settings=cfg)
    ai = AnthropicClient(settings=cfg)
    tg = TelegramNotifier(settings=cfg)

    sched = build_scheduler(
        settings=cfg,
        profiles=profiles,
        repo_cache=cache,
        ai_client=ai,
        notifier=tg,
    )
    job_ids = {job.id for job in sched.get_jobs()}

    assert job_ids == {"source:github", "telegram:callbacks", "reports:weekly"}


def test_cli_sources_profile_y_process_dry_run(monkeypatch: Any, tmp_path: Any) -> None:
    db_file = tmp_path / "cli_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")

    import structlog

    import painradar.config as cfg_mod
    import painradar.db as db_mod

    cfg_mod.get_settings.cache_clear()
    db_mod._engine = None
    db_mod._SessionFactory = None

    runner = CliRunner()
    try:
        assert runner.invoke(app, ["init-db"]).exit_code == 0
        res_sources = runner.invoke(app, ["sources"])
        assert res_sources.exit_code == 0
        assert "freelancer" in res_sources.stdout

        res_proc = runner.invoke(app, ["process", "--dry-run"])
        assert res_proc.exit_code == 0
        assert "Procesadas:" in res_proc.stdout

        res_bad = runner.invoke(app, ["process", "--track", "inexistente"])
        assert res_bad.exit_code == 1
    finally:
        if db_mod._engine is not None:
            db_mod._engine.dispose()
        db_mod._engine = None
        db_mod._SessionFactory = None
        cfg_mod.get_settings.cache_clear()
        structlog.reset_defaults()
