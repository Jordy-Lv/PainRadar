"""Tests del filtrado determinista (`RuleFilter`) y `GithubRepoCache`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import respx
from sqlalchemy.orm import Session

from painradar.config import Profiles, Settings
from painradar.models import Opportunity, Outcome, Source
from painradar.models.enums import OutcomeStatus, Track
from painradar.pipeline.rules import GithubRepoCache, RuleFilter, record_rule_decision
from tests.conftest import load_fixture

REF_NOW = datetime(2026, 8, 21, 14, 0, tzinfo=UTC)


def _seed_source(session: Session, name: str, track: Track) -> Source:
    src = Source(name=name, track=track, enabled=True, poll_interval_seconds=300, config_json={})
    session.add(src)
    session.flush()
    return src


def _make_opp(
    session: Session,
    source: Source,
    *,
    ext_id: str = "1",
    url: str = "https://www.freelancer.com/projects/sql/demo-1",
    title: str = "Migración SQL Server a PostgreSQL con ETL",
    description: str = "Necesitamos mover tablas y pipelines de datos.",
    published_at: datetime | None = None,
    budget_min: float | None = 500.0,
    budget_max: float | None = 1200.0,
    currency: str | None = "USD",
    is_hourly: bool | None = False,
    bids_count: int | None = 5,
    client_country: str | None = "United States",
    container: str | None = None,
    engagement_count: int | None = None,
    is_answered: bool | None = None,
) -> Opportunity:
    opp = Opportunity(
        source_id=source.id,
        track=source.track,
        external_id=ext_id,
        url=url,
        title=title,
        description=description,
        tags_json=[],
        published_at=published_at or (REF_NOW - timedelta(hours=1)),
        fetched_at=REF_NOW,
        budget_min=budget_min,
        budget_max=budget_max,
        currency=currency,
        is_hourly=is_hourly,
        bids_count=bids_count,
        client_country=client_country,
        container=container,
        engagement_count=engagement_count,
        is_answered=is_answered,
        raw_json={},
    )
    opp.outcome = Outcome(status=OutcomeStatus.NEW, updated_at=REF_NOW)
    session.add(opp)
    session.flush()
    return opp


async def test_rechaza_keyword_veto_y_marca_discarded(
    session: Session, profiles: Profiles
) -> None:
    src = _seed_source(session, "freelancer", Track.SALES)
    opp = _make_opp(
        session,
        src,
        title="Wordpress theme + PostgreSQL fix",
        description="Ajuste rápido",
    )
    rf = RuleFilter(profiles=profiles)

    decision = await rf.evaluate(opp, now=REF_NOW)
    assessment = record_rule_decision(session, opp, decision, now=REF_NOW)

    assert decision.passed is False
    assert "veto" in (decision.reason or "")
    assert assessment.passed_rules is False
    assert opp.outcome is not None
    assert opp.outcome.status == OutcomeStatus.DISCARDED


async def test_rechaza_fuera_de_vertical_y_por_antiguedad(
    session: Session, profiles: Profiles
) -> None:
    src = _seed_source(session, "freelancer", Track.SALES)
    opp_no_vert = _make_opp(
        session,
        src,
        ext_id="2",
        url="https://www.freelancer.com/projects/3d/render-casa",
        title="Render arquitectónico 3D en Blender",
        description="Modelado de interiores",
    )
    opp_old = _make_opp(
        session,
        src,
        ext_id="3",
        url="https://www.freelancer.com/projects/sql/viejo",
        published_at=REF_NOW - timedelta(hours=30),
    )

    rf = RuleFilter(profiles=profiles)
    d1 = await rf.evaluate(opp_no_vert, now=REF_NOW)
    d2 = await rf.evaluate(opp_old, now=REF_NOW)

    assert d1.passed is False
    assert "vertical" in (d1.reason or "")
    assert d2.passed is False
    assert "antigüedad" in (d2.reason or "")


async def test_sales_distingue_presupuesto_fijo_de_tarifa_horaria(
    session: Session, profiles: Profiles
) -> None:
    src = _seed_source(session, "freelancer", Track.SALES)
    opp_fixed_low = _make_opp(
        session,
        src,
        ext_id="4",
        url="https://www.freelancer.com/projects/sql/barato",
        budget_min=20.0,
        budget_max=50.0,
        is_hourly=False,
    )
    opp_hourly_ok = _make_opp(
        session,
        src,
        ext_id="5",
        url="https://www.freelancer.com/projects/sql/hora-ok",
        budget_min=25.0,
        budget_max=40.0,
        is_hourly=True,
    )
    opp_hourly_low = _make_opp(
        session,
        src,
        ext_id="6",
        url="https://www.freelancer.com/projects/sql/hora-baja",
        budget_min=10.0,
        budget_max=15.0,
        is_hourly=True,
    )

    rf = RuleFilter(profiles=profiles)
    assert (await rf.evaluate(opp_fixed_low, now=REF_NOW)).passed is False
    ok_hourly = await rf.evaluate(opp_hourly_ok, now=REF_NOW)
    assert ok_hourly.passed is True
    assert ok_hourly.vertical == "datos"
    assert (await rf.evaluate(opp_hourly_low, now=REF_NOW)).passed is False


async def test_sales_convierte_divisa_extranjera_a_usd(
    session: Session, profiles: Profiles
) -> None:
    src = _seed_source(session, "freelancer", Track.SALES)
    # 500 INR son ~6 USD -> debe rechazarse frente al mínimo de 100 USD.
    opp_inr = _make_opp(
        session,
        src,
        ext_id="inr-1",
        url="https://www.freelancer.com/projects/sql/inr-barato",
        budget_min=300.0,
        budget_max=500.0,
        currency="INR",
        is_hourly=False,
    )
    # 95 EUR son ~102.6 USD -> debe pasar el mínimo de 100 USD.
    opp_eur = _make_opp(
        session,
        src,
        ext_id="eur-1",
        url="https://www.freelancer.com/projects/sql/eur-ok",
        budget_min=80.0,
        budget_max=95.0,
        currency="EUR",
        is_hourly=False,
    )

    rf = RuleFilter(profiles=profiles)
    d_inr = await rf.evaluate(opp_inr, now=REF_NOW)
    d_eur = await rf.evaluate(opp_eur, now=REF_NOW)

    assert d_inr.passed is False
    assert "INR" in (d_inr.reason or "")
    assert d_eur.passed is True


async def test_sales_rechaza_competencia_alta_y_pais_excluido(
    session: Session, profiles: Profiles
) -> None:
    profiles.sales.filtros.paises_excluidos = ["NowhereLand"]
    src = _seed_source(session, "freelancer", Track.SALES)

    opp_crowded = _make_opp(
        session,
        src,
        ext_id="7",
        url="https://www.freelancer.com/projects/sql/lleno",
        bids_count=40,
    )
    opp_country = _make_opp(
        session,
        src,
        ext_id="8",
        url="https://www.freelancer.com/projects/sql/pais",
        client_country="nowhereland",
    )

    rf = RuleFilter(profiles=profiles)
    assert "propuestas" in ((await rf.evaluate(opp_crowded, now=REF_NOW)).reason or "")
    assert "país excluido" in ((await rf.evaluate(opp_country, now=REF_NOW)).reason or "")


@respx.mock
async def test_contrib_filtra_respuestas_y_cachea_estrellas_github(
    session: Session, settings: Settings, profiles: Profiles
) -> None:
    pandas_route = respx.get("https://api.github.com/repos/pandas-dev/pandas").mock(
        return_value=httpx.Response(200, json=load_fixture("github_repo_pandas"))
    )
    tiny_route = respx.get("https://api.github.com/repos/user/tiny-repo").mock(
        return_value=httpx.Response(200, json={"stargazers_count": 7})
    )

    src = _seed_source(session, "github", Track.CONTRIB)
    opp_pandas_1 = _make_opp(
        session,
        src,
        ext_id="101",
        url="https://github.com/pandas-dev/pandas/issues/101",
        title="Bug en read_sql con PostgreSQL y pandas",
        container="pandas-dev/pandas",
        engagement_count=0,
        is_answered=False,
    )
    opp_pandas_2 = _make_opp(
        session,
        src,
        ext_id="102",
        url="https://github.com/pandas-dev/pandas/issues/102",
        title="Fallo de tipos SQL en pandas DataFrame",
        container="pandas-dev/pandas",
        engagement_count=0,
        is_answered=False,
    )
    opp_tiny = _make_opp(
        session,
        src,
        ext_id="103",
        url="https://github.com/user/tiny-repo/issues/1",
        title="Ayuda con script Python y SQLite",
        container="user/tiny-repo",
        engagement_count=0,
        is_answered=False,
    )
    opp_answered = _make_opp(
        session,
        src,
        ext_id="104",
        url="https://github.com/pandas-dev/pandas/issues/104",
        title="Consulta SQL lenta en pandas",
        container="pandas-dev/pandas",
        engagement_count=3,
        is_answered=True,
    )

    cache = GithubRepoCache(settings=settings)
    rf = RuleFilter(profiles=profiles, repo_cache=cache)

    d1 = await rf.evaluate(opp_pandas_1, now=REF_NOW)
    d2 = await rf.evaluate(opp_pandas_2, now=REF_NOW)
    d_tiny = await rf.evaluate(opp_tiny, now=REF_NOW)
    d_ans = await rf.evaluate(opp_answered, now=REF_NOW)
    await cache.aclose()

    assert d1.passed is True
    assert d2.passed is True
    # Dos issues del mismo repo = una sola llamada HTTP gracias a la caché.
    assert pandas_route.call_count == 1
    assert tiny_route.call_count == 1
    assert d_tiny.passed is False
    assert "estrellas" in (d_tiny.reason or "")
    assert d_ans.passed is False
    assert "respuestas" in (d_ans.reason or "")


@respx.mock
async def test_github_repo_cache_falla_en_abierto_ante_error_http(
    session: Session, settings: Settings, profiles: Profiles
) -> None:
    respx.get("https://api.github.com/repos/org/api-down").mock(
        return_value=httpx.Response(503, text="service unavailable")
    )
    src = _seed_source(session, "github", Track.CONTRIB)
    opp = _make_opp(
        session,
        src,
        ext_id="201",
        url="https://github.com/org/api-down/issues/5",
        title="Error en migración FastAPI + SQLAlchemy",
        container="org/api-down",
        engagement_count=0,
        is_answered=False,
    )

    cache = GithubRepoCache(settings=settings)
    rf = RuleFilter(profiles=profiles, repo_cache=cache)
    decision = await rf.evaluate(opp, now=REF_NOW)
    await cache.aclose()

    assert decision.passed is True
