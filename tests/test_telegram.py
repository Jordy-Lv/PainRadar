"""Tests de los dos bots de Telegram y callbacks inline."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
import respx
from sqlalchemy.orm import Session

from painradar.ai import AnthropicClient
from painradar.config import Profiles, Settings
from painradar.models import Assessment, Draft, Opportunity, Outcome, Source
from painradar.models.enums import DraftKind, OutcomeStatus, Track
from painradar.notify import TelegramNotifier
from tests.conftest import load_fixture

NOW = datetime(2026, 8, 21, 16, 0, tzinfo=UTC)
SALES_TOKEN = "111:tok-sales"
SALES_CHAT = "9001"
CONTRIB_TOKEN = "222:tok-contrib"
CONTRIB_CHAT = "9002"


def _tg_settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        mode="live",
        anthropic_api_key="sk-ant-test",
        telegram_sales_bot_token=SALES_TOKEN,
        telegram_sales_chat_id=SALES_CHAT,
        telegram_contrib_bot_token=CONTRIB_TOKEN,
        telegram_contrib_chat_id=CONTRIB_CHAT,
        database_url="sqlite://",
    )


def _create_ready_opp(session: Session, track: Track) -> tuple[Opportunity, Draft]:
    src = Source(
        name=f"src-{track}",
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
        external_id=f"id-{track}",
        url=f"https://example.com/{track}/item",
        title="Consulta con <tags> & símbolos",
        description="Detalle",
        author="acme_client",
        tags_json=["sql"],
        published_at=NOW,
        fetched_at=NOW,
        budget_min=500.0 if track == Track.SALES else None,
        budget_max=900.0 if track == Track.SALES else None,
        currency="USD" if track == Track.SALES else None,
        is_hourly=False if track == Track.SALES else None,
        bids_count=4 if track == Track.SALES else None,
        client_country="Canada" if track == Track.SALES else None,
        client_rating=4.9 if track == Track.SALES else None,
        client_payment_verified=True if track == Track.SALES else None,
        container="r/SQL" if track == Track.CONTRIB else None,
        engagement_count=0 if track == Track.CONTRIB else None,
        raw_json={},
    )
    opp.assessment = Assessment(
        passed_rules=True,
        vertical="datos",
        fit_score=5,
        quality_score=4,
        effort_hours=0.8 if track == Track.CONTRIB else None,
        red_flags_json=["Entrega urgente"] if track == Track.SALES else [],
        reasoning="Buen caso para intervenir.",
    )
    opp.outcome = Outcome(status=OutcomeStatus.NEW, updated_at=NOW)
    draft = Draft(
        kind=DraftKind.PROPOSAL if track == Track.SALES else DraftKind.REPLY,
        body="Usa a < b en la cláusula WHERE.",
        revision=1,
        suggested_rate=750.0 if track == Track.SALES else None,
    )
    opp.drafts.append(draft)
    session.add(opp)
    session.flush()
    return opp, draft


@respx.mock
async def test_dos_bots_envian_a_chats_distintos_con_teclados_propios(
    session: Session,
) -> None:
    sales_route = respx.post(
        f"https://api.telegram.org/bot{SALES_TOKEN}/sendMessage"
    ).mock(return_value=httpx.Response(200, json=load_fixture("telegram_send_message")))
    contrib_route = respx.post(
        f"https://api.telegram.org/bot{CONTRIB_TOKEN}/sendMessage"
    ).mock(return_value=httpx.Response(200, json=load_fixture("telegram_send_message")))

    opp_s, draft_s = _create_ready_opp(session, Track.SALES)
    opp_c, draft_c = _create_ready_opp(session, Track.CONTRIB)

    notifier = TelegramNotifier(settings=_tg_settings())
    await notifier.notify_opportunity(session, opp_s, draft_s, now=NOW)
    await notifier.notify_opportunity(session, opp_c, draft_c, now=NOW)
    await notifier.aclose()

    assert sales_route.call_count == 1
    assert contrib_route.call_count == 1

    sales_body = json.loads(sales_route.calls[0].request.content)
    assert sales_body["chat_id"] == SALES_CHAT
    assert "&lt;tags&gt;" in sales_body["text"]
    assert "a &lt; b" in sales_body["text"]
    sales_buttons = [
        btn["text"]
        for row in sales_body["reply_markup"]["inline_keyboard"]
        for btn in row
    ]
    assert sales_buttons == ["✅ Postulé", "❌ Descartar", "🔄 Regenerar", "📊 Ver cliente"]

    contrib_body = json.loads(contrib_route.calls[0].request.content)
    assert contrib_body["chat_id"] == CONTRIB_CHAT
    contrib_buttons = [
        btn["text"]
        for row in contrib_body["reply_markup"]["inline_keyboard"]
        for btn in row
    ]
    assert contrib_buttons == ["✅ Respondí", "❌ Paso", "🔄 Regenerar", "🔗 Abrir"]

    assert opp_s.outcome is not None and opp_s.outcome.status == OutcomeStatus.NOTIFIED
    assert opp_c.outcome is not None and opp_c.outcome.status == OutcomeStatus.NOTIFIED


@respx.mock
async def test_callbacks_actualizan_outcome_muestran_cliente_y_regeneran(
    session: Session, profiles: Profiles
) -> None:
    opp_s, _ = _create_ready_opp(session, Track.SALES)
    answer_route = respx.post(
        f"https://api.telegram.org/bot{SALES_TOKEN}/answerCallbackQuery"
    ).mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))
    edit_route = respx.post(
        f"https://api.telegram.org/bot{SALES_TOKEN}/editMessageText"
    ).mock(return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 55}}))
    respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(200, json=load_fixture("anthropic_draft_proposal"))
    )

    cfg = _tg_settings()
    notifier = TelegramNotifier(settings=cfg)
    ai = AnthropicClient(settings=cfg)

    # 1) Consultar cliente
    ok_client = await notifier.handle_callback_query(
        session,
        Track.SALES,
        {
            "id": "cb-1",
            "data": f"client:{opp_s.id}",
            "message": {"message_id": 55, "chat": {"id": int(SALES_CHAT)}},
        },
        now=NOW,
    )
    assert ok_client is True
    alert_payload = json.loads(answer_route.calls[0].request.content)
    assert alert_payload["show_alert"] is True
    assert "Canada" in alert_payload["text"]

    # 2) Regenerar borrador -> crea rev 2 y edita el mensaje en Telegram
    ok_regen = await notifier.handle_callback_query(
        session,
        Track.SALES,
        {
            "id": "cb-2",
            "data": f"regen:{opp_s.id}",
            "message": {"message_id": 55, "chat": {"id": int(SALES_CHAT)}},
        },
        ai_client=ai,
        profiles=profiles,
        now=NOW,
    )
    assert ok_regen is True
    assert len(opp_s.drafts) == 2
    assert edit_route.call_count == 1
    edited_body = json.loads(edit_route.calls[0].request.content)
    assert "rev 2" in edited_body["text"]

    # 3) Confirmar postulación
    ok_applied = await notifier.handle_callback_query(
        session,
        Track.SALES,
        {
            "id": "cb-3",
            "data": f"act:applied:{opp_s.id}",
            "message": {"message_id": 55, "chat": {"id": int(SALES_CHAT)}},
        },
        now=NOW,
    )
    await notifier.aclose()
    await ai.aclose()

    assert ok_applied is True
    assert opp_s.outcome is not None
    assert opp_s.outcome.status == OutcomeStatus.APPLIED
    assert opp_s.outcome.acted_at == NOW


@respx.mock
async def test_callback_rechaza_chat_id_no_autorizado(session: Session) -> None:
    opp_s, _ = _create_ready_opp(session, Track.SALES)
    ai_route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(200, json=load_fixture("anthropic_draft_proposal"))
    )

    notifier = TelegramNotifier(settings=_tg_settings())
    handled = await notifier.handle_callback_query(
        session,
        Track.SALES,
        {
            "id": "cb-intruso",
            "data": f"act:discarded:{opp_s.id}",
            "message": {"message_id": 10, "chat": {"id": 666666}},
        },
        now=NOW,
    )
    await notifier.aclose()

    assert handled is False
    assert ai_route.call_count == 0
    assert opp_s.outcome is not None
    assert opp_s.outcome.status == OutcomeStatus.NEW


def test_formato_telegram_respeta_limite_tras_escapar_html(session: Session) -> None:
    from painradar.notify.telegram import MAX_TELEGRAM_TEXT, format_opportunity_message

    opp_c, draft_c = _create_ready_opp(session, Track.CONTRIB)
    draft_c.body = "x < y & z > w\n" * 400
    msg = format_opportunity_message(opp_c, draft_c)

    assert len(msg) <= MAX_TELEGRAM_TEXT
    assert msg.endswith("</pre>")


@respx.mock
async def test_callback_aislado_por_carril_y_protege_estado_posterior(
    session: Session,
) -> None:
    opp_c, _ = _create_ready_opp(session, Track.CONTRIB)
    opp_s, _ = _create_ready_opp(session, Track.SALES)
    opp_s.outcome.status = OutcomeStatus.WON  # type: ignore[union-attr]
    session.commit()

    respx.post(f"https://api.telegram.org/bot{SALES_TOKEN}/answerCallbackQuery").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": True})
    )
    notifier = TelegramNotifier(settings=_tg_settings())

    # 1) Un botón del chat SALES intentando tocar una oportunidad CONTRIB debe rechazarse.
    cross = await notifier.handle_callback_query(
        session,
        Track.SALES,
        {
            "id": "cb-cross",
            "data": f"act:applied:{opp_c.id}",
            "message": {"message_id": 11, "chat": {"id": int(SALES_CHAT)}},
        },
        now=NOW,
    )
    assert cross is False
    assert opp_c.outcome is not None and opp_c.outcome.status == OutcomeStatus.NEW

    # 2) Un botón antiguo `applied` no debe pisar un estado posterior `WON`.
    stale_btn = await notifier.handle_callback_query(
        session,
        Track.SALES,
        {
            "id": "cb-old",
            "data": f"act:applied:{opp_s.id}",
            "message": {"message_id": 12, "chat": {"id": int(SALES_CHAT)}},
        },
        now=NOW,
    )
    await notifier.aclose()
    assert stale_btn is True
    assert opp_s.outcome is not None and opp_s.outcome.status == OutcomeStatus.WON


@respx.mock
async def test_send_html_message_divide_reportes_largos() -> None:
    route = respx.post(f"https://api.telegram.org/bot{SALES_TOKEN}/sendMessage").mock(
        return_value=httpx.Response(200, json=load_fixture("telegram_send_message"))
    )
    notifier = TelegramNotifier(settings=_tg_settings())
    long_report = "\n".join(f"• <b>v{i}</b>: datos de muestra largos" * 3 for i in range(60))
    await notifier.send_html_message(Track.SALES, long_report)
    await notifier.aclose()

    assert route.call_count >= 2


def _callback_update(update_id: int, data: str) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb-{update_id}",
            "data": data,
            "message": {"message_id": 55, "chat": {"id": int(SALES_CHAT)}},
        },
    }


@respx.mock
async def test_fallo_al_editar_tras_regenerar_no_repite_ni_bloquea_el_bot(
    session: Session, profiles: Profiles
) -> None:
    opp_s, _ = _create_ready_opp(session, Track.SALES)
    session.commit()
    updates = respx.post(f"https://api.telegram.org/bot{SALES_TOKEN}/getUpdates")
    updates.side_effect = [
        httpx.Response(
            200,
            json={
                "ok": True,
                "result": [
                    _callback_update(7, f"regen:{opp_s.id}"),
                    _callback_update(8, f"act:applied:{opp_s.id}"),
                ],
            },
        ),
        httpx.Response(200, json={"ok": True, "result": []}),
    ]
    respx.post(f"https://api.telegram.org/bot{SALES_TOKEN}/editMessageText").mock(
        return_value=httpx.Response(
            400, json={"ok": False, "description": "Bad Request: message to edit not found"}
        )
    )
    answer_route = respx.post(
        f"https://api.telegram.org/bot{SALES_TOKEN}/answerCallbackQuery"
    ).mock(return_value=httpx.Response(200, json={"ok": True, "result": True}))
    ai_route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(200, json=load_fixture("anthropic_draft_proposal"))
    )

    cfg = _tg_settings()
    notifier = TelegramNotifier(settings=cfg)
    ai = AnthropicClient(settings=cfg)

    @contextmanager
    def scope() -> Iterator[Session]:
        yield session

    first = await notifier.poll_updates_once(scope, Track.SALES, ai_client=ai, profiles=profiles)
    await notifier.poll_updates_once(scope, Track.SALES, ai_client=ai, profiles=profiles)

    # Se regeneró una sola vez, y el botón siguiente se procesó en el mismo lote.
    assert ai_route.call_count == 1
    assert len(opp_s.drafts) == 2
    assert first == 2
    assert opp_s.outcome is not None and opp_s.outcome.status == OutcomeStatus.APPLIED
    second_params = json.loads(updates.calls[1].request.content)
    assert second_params["offset"] == 9
    regen_answer = json.loads(answer_route.calls[0].request.content)
    assert "no se pudo actualizar" in regen_answer["text"]


@respx.mock
async def test_respuesta_caducada_en_ver_cliente_no_atasca_el_bot(
    session: Session,
) -> None:
    opp_s, _ = _create_ready_opp(session, Track.SALES)
    session.commit()
    updates = respx.post(f"https://api.telegram.org/bot{SALES_TOKEN}/getUpdates").mock(
        return_value=httpx.Response(
            200, json={"ok": True, "result": [_callback_update(20, f"client:{opp_s.id}")]}
        )
    )
    respx.post(f"https://api.telegram.org/bot{SALES_TOKEN}/answerCallbackQuery").mock(
        return_value=httpx.Response(
            400,
            json={"ok": False, "description": "Bad Request: query is too old"},
        )
    )

    notifier = TelegramNotifier(settings=_tg_settings())

    @contextmanager
    def scope() -> Iterator[Session]:
        yield session

    await notifier.poll_updates_once(scope, Track.SALES)
    await notifier.poll_updates_once(scope, Track.SALES)

    assert json.loads(updates.calls[1].request.content)["offset"] == 21
