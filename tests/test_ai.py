"""Tests del clasificador y los redactores de IA (sin red, todo vía `respx`)."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
import respx
from sqlalchemy.orm import Session

from painradar.ai import (
    AINotConfigured,
    AnthropicClient,
    ClassificationOutput,
    Classifier,
    write_draft_for_opportunity,
)
from painradar.config import Profiles, Settings
from painradar.models import Assessment, Opportunity, Outcome, Source
from painradar.models.enums import DraftKind, OutcomeStatus, Track
from tests.conftest import load_fixture

MESSAGES_URL = "https://api.anthropic.com/v1/messages"
NOW = datetime(2026, 8, 21, 15, 0, tzinfo=UTC)


def _ai_settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        anthropic_api_key="sk-ant-prueba",
        anthropic_model="claude-haiku-4-5-20251001",
        database_url="sqlite://",
    )


def _seed_opportunity(
    session: Session, *, track: Track, title: str = "Migración PostgreSQL"
) -> Opportunity:
    src = Source(
        name="freelancer" if track == Track.SALES else "github",
        track=track,
        enabled=True,
        poll_interval_seconds=300,
        config_json={},
    )
    session.add(src)
    session.flush()

    opp = Opportunity(
        source_id=src.id,
        track=track,
        external_id=f"ext-{track}",
        url=f"https://example.com/{track}/1",
        title=title,
        description="Detalle técnico con SQL Server, PostgreSQL y Python.",
        tags_json=["postgresql", "python"],
        published_at=NOW,
        fetched_at=NOW,
        budget_min=600.0 if track == Track.SALES else None,
        budget_max=1200.0 if track == Track.SALES else None,
        currency="USD" if track == Track.SALES else None,
        is_hourly=False if track == Track.SALES else None,
        bids_count=3 if track == Track.SALES else None,
        client_payment_verified=True if track == Track.SALES else None,
        container="pandas-dev/pandas" if track == Track.CONTRIB else None,
        engagement_count=0 if track == Track.CONTRIB else None,
        is_answered=False if track == Track.CONTRIB else None,
        raw_json={},
    )
    opp.assessment = Assessment(passed_rules=True, vertical="datos")
    opp.outcome = Outcome(status=OutcomeStatus.NEW, updated_at=NOW)
    session.add(opp)
    session.flush()
    return opp


async def test_cliente_sin_api_key_lanza_ai_not_configured() -> None:
    client = AnthropicClient(
        settings=Settings(_env_file=None, anthropic_api_key=None)  # type: ignore[call-arg]
    )
    assert client.is_configured() is False
    with pytest.raises(AINotConfigured):
        await client.complete_json(
            system="sys",
            user="usr",
            schema=ClassificationOutput,
        )


@respx.mock
async def test_cliente_extrae_json_envuelto_en_markdown_y_reintenta_429() -> None:
    fenced_payload = {
        "model": "claude-haiku-4-5-20251001",
        "content": [
            {
                "type": "text",
                "text": (
                    "```json\n"
                    '{"vertical": "datos", "fit_score": 4, "quality_score": 5, '
                    '"effort_hours": 1.0, "red_flags": [], "reasoning": "Encaje directo"}\n'
                    "```"
                ),
            }
        ],
        "usage": {"input_tokens": 500, "output_tokens": 100},
    }
    respx.post(MESSAGES_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(200, json=fenced_payload),
        ]
    )

    client = AnthropicClient(settings=_ai_settings())
    res = await client.complete_json(
        system="sys",
        user="usr",
        schema=ClassificationOutput,
    )
    await client.aclose()

    assert res.parsed.fit_score == 4
    assert res.parsed.quality_score == 5
    # 500 * $1/MTok + 100 * $5/MTok = 0.0005 + 0.0005 = 0.001 USD
    assert res.cost_usd == 0.001


@respx.mock
async def test_classifier_persiste_assessment_y_aprueba_sales(
    session: Session, profiles: Profiles
) -> None:
    respx.post(MESSAGES_URL).mock(
        return_value=httpx.Response(200, json=load_fixture("anthropic_classify_sales"))
    )
    opp = _seed_opportunity(session, track=Track.SALES)
    ai = AnthropicClient(settings=_ai_settings())
    classifier = Classifier(ai_client=ai, profiles=profiles)

    assessment, approved = await classifier.classify_and_record(session, opp, now=NOW)
    await ai.aclose()

    assert approved is True
    assert assessment.fit_score == 5
    assert assessment.quality_score == 4
    assert assessment.model == "claude-haiku-4-5-20251001"
    assert (assessment.cost_usd or 0) > 0
    assert opp.outcome is not None
    assert opp.outcome.status == OutcomeStatus.NEW


@respx.mock
async def test_classifier_descarta_contrib_cuando_esfuerzo_supera_maximo(
    session: Session, profiles: Profiles
) -> None:
    heavy_payload = {
        "model": "claude-haiku-4-5-20251001",
        "content": [
            {
                "type": "text",
                "text": (
                    '{"vertical": "datos", "fit_score": 5, "quality_score": 4, '
                    '"effort_hours": 6.5, "red_flags": [], '
                    '"reasoning": "Requiere refactor profundo del motor SQL."}'
                ),
            }
        ],
        "usage": {"input_tokens": 300, "output_tokens": 70},
    }
    respx.post(MESSAGES_URL).mock(return_value=httpx.Response(200, json=heavy_payload))
    opp = _seed_opportunity(session, track=Track.CONTRIB)
    ai = AnthropicClient(settings=_ai_settings())
    classifier = Classifier(ai_client=ai, profiles=profiles)

    _, approved = await classifier.classify_and_record(session, opp, now=NOW)
    await ai.aclose()

    assert approved is False
    assert opp.outcome is not None
    assert opp.outcome.status == OutcomeStatus.DISCARDED
    assert "esfuerzo" in (opp.outcome.discard_reason or "")


@respx.mock
async def test_writers_crean_borrador_y_versionan_regeneracion(
    session: Session, profiles: Profiles
) -> None:
    second_proposal = load_fixture("anthropic_draft_proposal")
    second_proposal_v2 = {
        **second_proposal,
        "content": [
            {
                "type": "text",
                "text": (
                    '{"body": "Segunda versión enfocada en cero downtime con replicación '
                    'lógica y validación automatizada de vistas y procedimientos antes '
                    'del cutover final.", "angle": "Cutover sin caída", "suggested_rate": 1250}'
                ),
            }
        ],
    }
    route = respx.post(MESSAGES_URL).mock(
        side_effect=[
            httpx.Response(200, json=load_fixture("anthropic_draft_proposal")),
            httpx.Response(200, json=second_proposal_v2),
            httpx.Response(200, json=load_fixture("anthropic_draft_reply")),
        ]
    )

    opp_sales = _seed_opportunity(session, track=Track.SALES)
    opp_contrib = _seed_opportunity(
        session, track=Track.CONTRIB, title="Bug tipos enteros NULL en read_sql"
    )
    ai = AnthropicClient(settings=_ai_settings())

    d1 = await write_draft_for_opportunity(session, opp_sales, ai, profiles=profiles)
    d2 = await write_draft_for_opportunity(session, opp_sales, ai, profiles=profiles)
    d_reply = await write_draft_for_opportunity(session, opp_contrib, ai, profiles=profiles)
    await ai.aclose()

    assert route.call_count == 3
    assert d1.kind == DraftKind.PROPOSAL
    assert d1.revision == 1
    assert d1.suggested_rate == 1100.0
    assert d2.revision == 2
    assert len(opp_sales.drafts) == 2

    assert d_reply.kind == DraftKind.REPLY
    assert d_reply.revision == 1
    assert d_reply.suggested_rate is None
    assert "numpy_nullable" in d_reply.body


@respx.mock
async def test_reply_writer_rechaza_pitch_comercial_y_espacios(
    session: Session, profiles: Profiles
) -> None:
    from painradar.ai import AIError

    pitch_payload = {
        "model": "claude-haiku-4-5-20251001",
        "content": [
            {
                "type": "text",
                "text": (
                    '{"body": "Soy freelancer experto, escríbeme por privado en '
                    'https://upwork.com para ayudarte.", "angle": "pitch", "suggested_rate": null}'
                ),
            }
        ],
        "usage": {"input_tokens": 100, "output_tokens": 40},
    }
    blank_payload = {
        "model": "claude-haiku-4-5-20251001",
        "content": [
            {
                "type": "text",
                "text": '{"body": "               ", "angle": "vacio", "suggested_rate": null}',
            }
        ],
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }
    respx.post(MESSAGES_URL).mock(
        side_effect=[
            httpx.Response(200, json=pitch_payload),
            httpx.Response(200, json=blank_payload),
        ]
    )

    opp_contrib = _seed_opportunity(session, track=Track.CONTRIB)
    ai = AnthropicClient(settings=_ai_settings())

    with pytest.raises(AIError, match="promocional"):
        await write_draft_for_opportunity(session, opp_contrib, ai, profiles=profiles)

    with pytest.raises(AIError):
        await write_draft_for_opportunity(session, opp_contrib, ai, profiles=profiles)
    await ai.aclose()


@respx.mock
async def test_reply_writer_permite_presupuesto_tecnico_y_registra_coste_rechazado(
    session: Session, profiles: Profiles
) -> None:
    from datetime import timedelta

    from sqlalchemy import select

    from painradar.ai import AIError
    from painradar.models import AICall
    from painradar.reports import build_contrib_report

    tech_payload = {
        "model": "claude-haiku-4-5-20251001",
        "content": [
            {
                "type": "text",
                "text": (
                    '{"body": "Define un presupuesto de memoria y procesa los datos por '
                    'lotes para evitar agotar la RAM.", "angle": "memoria", "suggested_rate": null}'
                ),
            }
        ],
        "usage": {"input_tokens": 1000, "output_tokens": 500},
    }
    pitch_payload = {
        "model": "claude-haiku-4-5-20251001",
        "content": [
            {
                "type": "text",
                "text": (
                    '{"body": "Soy freelancer experto y te ayudo por privado.", '
                    '"angle": "pitch", "suggested_rate": null}'
                ),
            }
        ],
        "usage": {"input_tokens": 2000, "output_tokens": 1000},
    }
    respx.post(MESSAGES_URL).mock(
        side_effect=[
            httpx.Response(200, json=pitch_payload),
            httpx.Response(200, json=tech_payload),
        ]
    )

    opp_contrib = _seed_opportunity(session, track=Track.CONTRIB)
    ai = AnthropicClient(settings=_ai_settings())

    with pytest.raises(AIError, match="promocional"):
        await write_draft_for_opportunity(session, opp_contrib, ai, profiles=profiles)
    assert len(opp_contrib.drafts) == 0

    failed_calls = list(session.execute(select(AICall)).scalars().all())
    assert len(failed_calls) == 1
    assert failed_calls[0].succeeded is False
    assert failed_calls[0].cost_usd > 0

    draft = await write_draft_for_opportunity(session, opp_contrib, ai, profiles=profiles)
    await ai.aclose()
    assert "presupuesto de memoria" in draft.body

    rep = build_contrib_report(
        session, days=7, profiles=profiles, now=opp_contrib.fetched_at + timedelta(hours=1)
    )
    assert rep.ai_cost_usd == pytest.approx(failed_calls[0].cost_usd + (draft.cost_usd or 0.0))
