"""Tests de reportes semanales, inferencia Fase 0, outcomes diferidos y envío por bot."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import respx
import structlog
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from painradar.cli import app
from painradar.config import Profiles, Settings
from painradar.models import Assessment, Draft, Opportunity, Outcome, Source
from painradar.models.enums import DraftKind, OutcomeStatus, Track
from painradar.notify import TelegramNotifier
from painradar.reports import (
    build_contrib_report,
    build_sales_report,
    update_opportunity_outcome,
)
from painradar.scheduler import send_weekly_reports_job
from tests.conftest import load_fixture

NOW = datetime.now(tz=UTC)


def _seed_opp(
    session: Session,
    source: Source,
    *,
    ext_id: str,
    title: str,
    status: OutcomeStatus,
    vertical: str | None = None,
    with_assessment: bool = True,
    budget_min: float | None = None,
    budget_max: float | None = None,
    is_hourly: bool | None = False,
    ai_cost: float = 0.0,
    discard_reason: str | None = None,
) -> Opportunity:
    opp = Opportunity(
        source_id=source.id,
        track=source.track,
        external_id=ext_id,
        url=f"https://example.com/{source.name}/{ext_id}",
        title=title,
        description=title,
        tags_json=[],
        published_at=NOW - timedelta(days=1),
        fetched_at=NOW - timedelta(days=1),
        budget_min=budget_min,
        budget_max=budget_max,
        currency="USD" if budget_min or budget_max else None,
        is_hourly=is_hourly,
        raw_json={},
    )
    if with_assessment:
        opp.assessment = Assessment(
            passed_rules=(status != OutcomeStatus.DISCARDED),
            vertical=vertical,
            cost_usd=ai_cost,
        )
    if ai_cost > 0:
        opp.drafts.append(
            Draft(
                kind=DraftKind.PROPOSAL if source.track == Track.SALES else DraftKind.REPLY,
                body="Borrador de prueba suficiente",
                revision=1,
                cost_usd=ai_cost,
            )
        )
    opp.outcome = Outcome(
        status=status,
        discard_reason=discard_reason,
        updated_at=NOW,
    )
    session.add(opp)
    session.flush()
    return opp


def test_reporte_ventas_y_discovery_sin_assessment(
    session: Session, profiles: Profiles
) -> None:
    s_fl = Source(
        name="freelancer",
        track=Track.SALES,
        enabled=True,
        poll_interval_seconds=180,
        config_json={},
    )
    s_wk = Source(
        name="workana",
        track=Track.SALES,
        enabled=True,
        poll_interval_seconds=300,
        config_json={},
    )
    session.add_all([s_fl, s_wk])
    session.flush()

    # 1 postulada que respondió cliente (fijo $1000)
    opp1 = _seed_opp(
        session,
        s_fl,
        ext_id="s1",
        title="Migración PostgreSQL",
        status=OutcomeStatus.APPLIED,
        vertical="datos",
        budget_min=800.0,
        budget_max=1200.0,
        is_hourly=False,
        ai_cost=0.002,
    )
    # Actualización diferida -> el cliente respondió!
    update_opportunity_outcome(
        session, opp1.id, OutcomeStatus.REPLIED, notes="Pidió llamada", now=NOW
    )

    # 1 postulada por hora sin respuesta aún ($40/h)
    _seed_opp(
        session,
        s_wk,
        ext_id="s2",
        title="API FastAPI con Docker",
        status=OutcomeStatus.APPLIED,
        vertical="backend",
        budget_min=35.0,
        budget_max=45.0,
        is_hourly=True,
        ai_cost=0.001,
    )

    # 1 capturada en MODE=discovery (sin assessment) -> debe inferir vertical "automatizacion"
    _seed_opp(
        session,
        s_wk,
        ext_id="s3",
        title="Automatización con Playwright y Zapier",
        status=OutcomeStatus.NEW,
        with_assessment=False,
        budget_min=400.0,
        budget_max=600.0,
        is_hourly=False,
    )

    rep = build_sales_report(session, days=7, profiles=profiles, now=NOW)

    assert rep.captured == 3
    assert rep.by_source == {"freelancer": 1, "workana": 2}
    assert rep.proposals_sent == 2
    assert rep.client_replies == 1
    assert rep.response_rate == 0.5
    # opp1 (0.002 assessment + 0.002 draft) + opp2 (0.001 + 0.001) = 0.006
    assert rep.ai_cost_usd == 0.006

    by_v = {v.vertical: v for v in rep.by_vertical}
    assert by_v["datos"].avg_fixed_budget == 1000.0
    assert by_v["backend"].avg_hourly_rate == 40.0
    assert by_v["automatizacion"].captured == 1


def test_reporte_ventas_convierte_divisas_a_usd(
    session: Session, profiles: Profiles
) -> None:
    src = Source(
        name="freelancer",
        track=Track.SALES,
        enabled=True,
        poll_interval_seconds=180,
        config_json={},
    )
    session.add(src)
    session.flush()

    opp = _seed_opp(
        session,
        src,
        ext_id="inr-rep-1",
        title="Proyecto PostgreSQL",
        status=OutcomeStatus.NEW,
        with_assessment=False,
        budget_min=1000.0,
        budget_max=1000.0,
        is_hourly=False,
    )
    opp.currency = "INR"
    session.flush()

    rep = build_sales_report(session, days=7, profiles=profiles, now=NOW)
    by_v = {v.vertical: v for v in rep.by_vertical}
    # 1000 INR * 0.012 = 12.0 USD
    assert by_v["datos"].avg_fixed_budget == 12.0


def test_reporte_conserva_reply_al_pasar_a_lost(
    session: Session, profiles: Profiles
) -> None:
    src = Source(
        name="freelancer",
        track=Track.SALES,
        enabled=True,
        poll_interval_seconds=180,
        config_json={},
    )
    session.add(src)
    session.flush()

    opp = _seed_opp(
        session,
        src,
        ext_id="rep-lost-1",
        title="Proyecto PostgreSQL",
        status=OutcomeStatus.APPLIED,
        vertical="datos",
    )
    update_opportunity_outcome(session, opp.id, OutcomeStatus.REPLIED, now=NOW)
    update_opportunity_outcome(session, opp.id, OutcomeStatus.LOST, notes="Eligió otro", now=NOW)

    rep = build_sales_report(session, days=7, profiles=profiles, now=NOW)
    assert rep.proposals_sent == 1
    assert rep.client_replies == 1
    assert rep.response_rate == 1.0


@respx.mock
async def test_reporte_contrib_rastro_publico_y_envio_dos_bots(
    session: Session, profiles: Profiles
) -> None:
    s_gh = Source(
        name="github",
        track=Track.CONTRIB,
        enabled=True,
        poll_interval_seconds=600,
        config_json={},
    )
    session.add(s_gh)
    session.flush()

    _seed_opp(
        session,
        s_gh,
        ext_id="c1",
        title="Issue pandas SQL",
        status=OutcomeStatus.ACCEPTED,
        vertical="datos",
    )
    _seed_opp(
        session,
        s_gh,
        ext_id="c2",
        title="Issue ETL PostgreSQL",
        status=OutcomeStatus.ANSWERED,
        vertical="datos",
    )
    _seed_opp(
        session,
        s_gh,
        ext_id="c3",
        title="Issue FastAPI async",
        status=OutcomeStatus.ANSWERED,
        vertical="backend",
    )

    rep = build_contrib_report(session, days=7, profiles=profiles, now=NOW)
    assert rep.replies_published == 3
    assert rep.replies_accepted == 1
    assert round(rep.acceptance_rate, 2) == 0.33
    by_v = {v.vertical: v for v in rep.by_vertical}
    # 2 de 3 respuestas publicadas están en "datos" -> 66.67% del rastro público.
    assert round(by_v["datos"].footprint_share, 2) == 0.67
    assert round(by_v["backend"].footprint_share, 2) == 0.33

    sales_route = respx.post(
        "https://api.telegram.org/bot111:sales/sendMessage"
    ).mock(return_value=httpx.Response(200, json=load_fixture("telegram_send_message")))
    contrib_route = respx.post(
        "https://api.telegram.org/bot222:contrib/sendMessage"
    ).mock(return_value=httpx.Response(200, json=load_fixture("telegram_send_message")))

    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        telegram_sales_bot_token="111:sales",
        telegram_sales_chat_id="9001",
        telegram_contrib_bot_token="222:contrib",
        telegram_contrib_chat_id="9002",
        database_url="sqlite://",
    )
    notifier = TelegramNotifier(settings=cfg)

    @contextmanager
    def _scope() -> Iterator[Session]:
        yield session

    sent = await send_weekly_reports_job(
        notifier=notifier, session_scope_fn=_scope, profiles=profiles, days=7
    )
    await notifier.aclose()

    assert Track.SALES in sent and Track.CONTRIB in sent
    assert sales_route.call_count == 1
    assert contrib_route.call_count == 1
    contrib_msg = json.loads(contrib_route.calls[0].request.content)["text"]
    assert "Contribuciones" in contrib_msg
    assert "datos" in contrib_msg


def test_cli_report_y_outcome(monkeypatch: Any, tmp_path: Any) -> None:
    db_file = tmp_path / "rep_cli.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")

    import painradar.config as cfg_mod
    import painradar.db as db_mod

    cfg_mod.get_settings.cache_clear()
    db_mod._engine = None
    db_mod._SessionFactory = None

    runner = CliRunner()
    try:
        assert runner.invoke(app, ["init-db"]).exit_code == 0

        with db_mod.session_scope() as s:
            src = Source(
                name="freelancer",
                track=Track.SALES,
                enabled=True,
                poll_interval_seconds=180,
                config_json={},
            )
            s.add(src)
            s.flush()
            opp = _seed_opp(
                s,
                src,
                ext_id="cli-1",
                title="Proyecto SQL Server",
                status=OutcomeStatus.APPLIED,
                vertical="datos",
            )
            opp_id = opp.id

        res_out = runner.invoke(
            app, ["outcome", str(opp_id), "won", "--notes", "Contrato cerrado"]
        )
        assert res_out.exit_code == 0
        assert "won" in res_out.stdout

        res_rep = runner.invoke(app, ["report", "--days", "7", "--track", "sales"])
        assert res_rep.exit_code == 0
        assert "1 ganadas" in res_rep.stdout
    finally:
        if db_mod._engine is not None:
            db_mod._engine.dispose()
        db_mod._engine = None
        db_mod._SessionFactory = None
        cfg_mod.get_settings.cache_clear()
        structlog.reset_defaults()


def test_reporte_excluye_divisas_sin_tasa_y_preserva_milestone_replied(
    session: Session, profiles: Profiles
) -> None:
    s_up = Source(
        name="upwork",
        track=Track.SALES,
        enabled=True,
        poll_interval_seconds=180,
        config_json={},
    )
    session.add(s_up)
    session.flush()
    opp_usd = _seed_opp(
        session,
        s_up,
        ext_id="usd-1",
        title="Proyecto USD",
        status=OutcomeStatus.NOTIFIED,
        vertical="datos",
        budget_min=1000.0,
        budget_max=1000.0,
    )
    opp_usd.currency = "USD"
    opp_xyz = _seed_opp(
        session,
        s_up,
        ext_id="xyz-1",
        title="Proyecto XYZ",
        status=OutcomeStatus.NOTIFIED,
        vertical="datos",
        budget_min=50000.0,
        budget_max=50000.0,
    )
    opp_xyz.currency = "XYZ"
    session.flush()
    opp_rep = _seed_opp(
        session,
        s_up,
        ext_id="rep-1",
        title="Proyecto con respuesta",
        status=OutcomeStatus.APPLIED,
        vertical="datos",
    )
    opp_rep.budget_min = None
    opp_rep.budget_max = None
    session.flush()
    update_opportunity_outcome(session, opp_rep.id, OutcomeStatus.REPLIED, now=NOW)
    update_opportunity_outcome(
        session, opp_rep.id, OutcomeStatus.LOST, notes="Eligió otro", now=NOW
    )
    update_opportunity_outcome(
        session, opp_rep.id, OutcomeStatus.LOST, notes="Nota editada", now=NOW
    )

    rep = build_sales_report(session, days=7, profiles=profiles, now=NOW)
    by_v = {v.vertical: v for v in rep.by_vertical}
    assert by_v["datos"].avg_fixed_budget == 1000.0
    assert rep.client_replies == 1
