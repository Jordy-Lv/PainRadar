"""Tests offline de las fuentes de Fase 3: Workana (IMAP) y Upwork (GraphQL)."""

from __future__ import annotations

import httpx
import pytest
import respx
from sqlalchemy.orm import Session

from painradar.config import Profiles, Settings
from painradar.models.enums import Track
from painradar.pipeline.ingest import ingest_source
from painradar.sources import ADAPTERS
from painradar.sources.upwork import GRAPHQL_PATH, TOKEN_URL, UpworkAdapter
from painradar.sources.workana import WorkanaAdapter
from tests.conftest import FIXTURES, load_fixture


def test_catalogo_incluye_las_seis_fuentes() -> None:
    assert set(ADAPTERS) == {
        "freelancer",
        "workana",
        "upwork",
        "github",
        "stackexchange",
        "reddit",
    }


def test_workana_y_upwork_sin_credenciales_no_configuradas(monkeypatch) -> None:
    for var in (
        "IMAP_HOST",
        "IMAP_USER",
        "IMAP_PASSWORD",
        "UPWORK_CLIENT_ID",
        "UPWORK_CLIENT_SECRET",
        "UPWORK_ACCESS_TOKEN",
        "UPWORK_REFRESH_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)
    empty = Settings(_env_file=None)  # type: ignore[call-arg]
    assert WorkanaAdapter(settings=empty).is_configured() is False
    assert UpworkAdapter(settings=empty).is_configured() is False


async def test_workana_parsea_correo_multiproyecto_y_deduplica(
    session: Session,
) -> None:
    raw_eml = (FIXTURES / "workana_alert_digest.eml").read_bytes()
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        imap_host="imap.example.com",
        imap_user="u@example.com",
        imap_password="secret",
        database_url="sqlite://",
    )
    adapter = WorkanaAdapter(settings=cfg, mailbox_fetcher=lambda _limit: [raw_eml])

    items = await adapter.fetch(limit=10)
    assert len(items) == 2

    first, second = items[0], items[1]
    assert first.track == Track.SALES
    assert str(first.url) == "https://www.workana.com/job/pipeline-etl-sql-bigquery"
    assert first.budget_min == 500.0
    assert first.budget_max == 1000.0
    assert first.is_hourly is False
    assert first.bids_count == 3
    assert first.client_country == "Colombia"
    assert "BigQuery" in first.tags

    assert str(second.url) == "https://www.workana.com/job/api-fastapi-integracion-erp"
    assert second.is_hourly is True
    assert second.budget_min == 30.0
    assert second.budget_max == 45.0
    assert second.client_country == "Chile"

    # Ingesta dos veces: segunda corrida = 0 nuevos, 2 duplicados.
    r1 = await ingest_source(session, adapter, limit=10)
    session.commit()
    r2 = await ingest_source(session, adapter, limit=10)
    session.commit()

    assert r1.new == 2
    assert r2.new == 0
    assert r2.duplicates == 2


@respx.mock
async def test_upwork_intercambia_oauth_y_normaliza_fijo_y_horario(
    session: Session, profiles: Profiles, monkeypatch
) -> None:
    monkeypatch.delenv("UPWORK_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("UPWORK_REFRESH_TOKEN", raising=False)
    token_route = respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200, json={"access_token": "upw-tok-1", "expires_in": 3600}
        )
    )
    gql_route = respx.post(f"https://api.upwork.com{GRAPHQL_PATH}").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(200, json=load_fixture("upwork_graphql_jobs")),
        ]
    )

    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        upwork_client_id="cid",
        upwork_client_secret="csecret",
        database_url="sqlite://",
    )
    adapter = UpworkAdapter(settings=cfg, profiles=profiles)

    result = await ingest_source(session, adapter, limit=10)
    await adapter.aclose()
    session.commit()

    assert token_route.call_count == 1
    assert gql_route.call_count == 2
    assert (
        gql_route.calls[0].request.headers["Authorization"] == "Bearer upw-tok-1"
    )
    assert result.ok
    assert result.new == 2

    fixed, hourly = result.items[0], result.items[1]
    assert str(fixed.url) == "https://www.upwork.com/jobs/~01upworkfixed99"
    assert fixed.is_hourly is False
    assert fixed.budget_max == 1200.0
    assert fixed.bids_count == 6
    assert fixed.client_payment_verified is True
    assert fixed.client_rating == 4.95
    assert fixed.client_spend == 48500.0
    assert fixed.client_country == "United States"

    assert hourly.is_hourly is True
    assert hourly.budget_min == 35.0
    assert hourly.budget_max == 55.0
    assert hourly.client_payment_verified is False


@respx.mock
async def test_upwork_refresca_token_ante_401(profiles: Profiles) -> None:
    token_route = respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "upw-new-tok",
                "refresh_token": "upw-rot-ref",
                "expires_in": 3600,
            },
        )
    )
    gql_route = respx.post(f"https://api.upwork.com{GRAPHQL_PATH}").mock(
        side_effect=[
            httpx.Response(401, text="expired"),
            httpx.Response(200, json=load_fixture("upwork_graphql_jobs")),
        ]
    )

    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        upwork_access_token="upw-stale-tok",
        upwork_refresh_token="upw-old-ref",
        upwork_client_id="cid",
        upwork_client_secret="csecret",
        database_url="sqlite://",
    )
    adapter = UpworkAdapter(settings=cfg, profiles=profiles)
    items = await adapter.fetch(limit=5)
    await adapter.aclose()

    assert token_route.call_count == 1
    assert gql_route.call_count == 2
    assert gql_route.calls[1].request.headers["Authorization"] == "Bearer upw-new-tok"
    assert len(items) == 2


def test_workana_parsea_numeros_mixtos_y_presupuesto_unico() -> None:
    from painradar.sources.workana import _parse_budget, _parse_number

    assert _parse_number("1,250.50") == 1250.5
    assert _parse_number("1.250,50") == 1250.5
    assert _parse_budget("Presupuesto: USD 500 para MVP") == (500.0, 500.0, False)


@respx.mock
async def test_upwork_rechaza_errors_con_search_null(profiles: Profiles) -> None:
    import pytest

    from painradar.sources.base import SourceError

    respx.post(f"https://api.upwork.com{GRAPHQL_PATH}").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": {"marketplaceJobPostingsSearch": None},
                "errors": [{"message": "validation error"}],
            },
        )
    )
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        upwork_access_token="upw-tok",
        database_url="sqlite://",
    )
    adapter = UpworkAdapter(settings=cfg, profiles=profiles)
    with pytest.raises(SourceError, match="GraphQL errors"):
        await adapter.fetch(limit=5)
    await adapter.aclose()


async def test_workana_anclas_sin_cierre_y_digest_texto_aislado(
    profiles: Profiles,
) -> None:
    import time

    from painradar.sources.workana import WorkanaAdapter

    cfg = Settings(_env_file=None, database_url="sqlite://")  # type: ignore[call-arg]
    adapter = WorkanaAdapter(settings=cfg)

    unclosed = '<a href="https://www.workana.com/job/fake-slug">Sin cerrar ' * 1800
    assert len(unclosed) > 100_000
    t0 = time.monotonic()
    parsed_html = adapter.parse_email_bytes(
        (
            "From: alertas@workana.com\r\n"
            "Subject: Alerta Workana\r\n"
            "Content-Type: text/html; charset=utf-8\r\n\r\n"
            + unclosed
        ).encode("utf-8")
    )
    assert time.monotonic() - t0 < 1.0
    assert parsed_html == []

    plain_digest = (
        b"From: alertas@workana.com\r\n"
        b"Subject: Workana - Nuevos proyectos\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Proyecto Uno\r\n"
        b"https://www.workana.com/job/proyecto-uno\r\n"
        b"Presupuesto: USD 500 - 1000\r\n\r\n"
        b"Proyecto Dos\r\n"
        b"https://www.workana.com/job/proyecto-dos\r\n"
        b"Presupuesto: USD 30 - 45 / hora\r\n"
    )
    items = adapter.parse_email_bytes(plain_digest)
    assert len(items) == 2
    by_id = {i.external_id: i for i in items}
    assert by_id["proyecto-uno"].is_hourly is False
    assert by_id["proyecto-uno"].budget_min == 500.0
    assert by_id["proyecto-dos"].is_hourly is True
    assert by_id["proyecto-dos"].budget_min == 30.0
    assert by_id["proyecto-dos"].budget_max == 45.0


@respx.mock
async def test_upwork_errores_parciales_y_rotacion_refresh_token(
    session: Session, profiles: Profiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    from painradar.pipeline.ingest import ingest_source
    from painradar.sources.upwork import GRAPHQL_PATH, TOKEN_URL, UpworkAdapter

    monkeypatch.delenv("UPWORK_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("UPWORK_REFRESH_TOKEN", raising=False)

    token_route = respx.post(TOKEN_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "access_token": "acc-1",
                    "refresh_token": "rt-rotated-2",
                    "expires_in": 3600,
                },
            ),
            httpx.Response(
                200,
                json={
                    "access_token": "acc-2",
                    "refresh_token": "rt-rotated-3",
                    "expires_in": 3600,
                },
            ),
        ]
    )
    gql_route = respx.post(f"https://api.upwork.com{GRAPHQL_PATH}").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "data": {
                        "marketplaceJobPostingsSearch": {
                            "edges": [
                                {
                                    "node": {
                                        "id": "job-bad",
                                        "ciphertext": "~jobbad",
                                        "title": "Job sin amount",
                                        "description": "Falló amount en GraphQL",
                                        "createdDateTime": "2026-08-21T18:00:00Z",
                                        "amount": None,
                                    }
                                },
                                {
                                    "node": {
                                        "id": "job-ok",
                                        "ciphertext": "~jobok",
                                        "title": "Job válido",
                                        "description": "ETL Python",
                                        "createdDateTime": "2026-08-21T18:05:00Z",
                                        "amount": {"rawValue": "900", "currency": "USD"},
                                    }
                                },
                            ]
                        }
                    },
                    "errors": [
                        {
                            "message": "amount failed",
                            "path": ["marketplaceJobPostingsSearch", "edges", 0, "node", "amount"],
                        }
                    ],
                },
            ),
            httpx.Response(
                200,
                json={
                    "data": {"marketplaceJobPostingsSearch": {"edges": []}},
                },
            ),
        ]
    )

    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        upwork_client_id="cid",
        upwork_client_secret="csec",
        upwork_refresh_token="rt-initial-1",
        database_url="sqlite://",
    )
    a1 = UpworkAdapter(settings=cfg, profiles=profiles)
    res1 = await ingest_source(session, a1, limit=10)
    await a1.aclose()
    assert res1.ok is True
    assert res1.new == 1
    assert res1.items[0].external_id == "job-ok"

    from sqlalchemy import select

    from painradar.models import Source

    src_row = session.execute(select(Source).where(Source.name == "upwork")).scalar_one()
    oauth = dict(src_row.config_json["oauth"])
    oauth["expires_at"] = "2020-01-01T00:00:00+00:00"
    src_row.config_json = {**src_row.config_json, "oauth": oauth}
    session.flush()

    a2 = UpworkAdapter(settings=cfg, profiles=profiles)
    res2 = await ingest_source(session, a2, limit=10)
    await a2.aclose()
    assert res2.ok is True
    assert token_route.call_count == 2
    assert gql_route.call_count == 2
    assert "refresh_token=rt-rotated-2" in token_route.calls[1].request.content.decode("utf-8")
