"""Dos bots de Telegram: uno urgente para ventas y otro de fondo para contribuciones.

Los botones inline son toda la interfaz de usuario:
- `sales`:   ✅ Postulé | ❌ Descartar | 🔄 Regenerar | 📊 Ver cliente
- `contrib`: ✅ Respondí | ❌ Paso      | 🔄 Regenerar | 🔗 Abrir

Toda pulsación valida que provenga del `chat_id` configurado para ese carril
antes de tocar `outcome` o gastar tokens regenerando un borrador.
"""

from __future__ import annotations

import html
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from painradar.ai.client import AIError, AnthropicClient
from painradar.ai.writers import write_draft_for_opportunity
from painradar.config import Profiles, Settings, get_profiles, get_settings
from painradar.logging_setup import get_logger
from painradar.models import Draft, Opportunity, Outcome
from painradar.models.enums import OutcomeStatus, Track

log = get_logger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"
MAX_TELEGRAM_TEXT = 4000


class TelegramError(RuntimeError):
    """Fallo recuperable al hablar con la Bot API de Telegram."""


class TelegramNotConfigured(TelegramError):
    """Faltan token o chat_id para el carril solicitado."""


class TelegramNotifier:
    """Cliente de notificación y callbacks para los dos bots de Telegram."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client
        self._owns_client = client is None
        self._offsets: dict[Track, int] = {}

    def credentials_for(self, track: Track) -> tuple[str | None, str | None]:
        if track == Track.SALES:
            return (
                self.settings.telegram_sales_bot_token,
                self.settings.telegram_sales_chat_id,
            )
        return (
            self.settings.telegram_contrib_bot_token,
            self.settings.telegram_contrib_chat_id,
        )

    def is_configured(self, track: Track) -> bool:
        token, chat_id = self.credentials_for(track)
        return bool(token and chat_id)

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=TELEGRAM_API_BASE,
                timeout=httpx.Timeout(25.0, connect=10.0),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def _api_call(
        self, track: Track, method: str, payload: dict[str, Any]
    ) -> Any:
        token, _ = self.credentials_for(track)
        if not token:
            raise TelegramNotConfigured(f"Falta token de Telegram para track {track}")

        client = await self._get_client()
        try:
            response = await client.post(f"/bot{token}/{method}", json=payload)
        except httpx.HTTPError as exc:
            raise TelegramError(f"telegram ({track}) error de red en {method}: {exc}") from exc

        if response.status_code >= 400:
            raise TelegramError(
                f"telegram ({track}) HTTP {response.status_code} en {method}: "
                f"{response.text[:200]}"
            )

        try:
            body: dict[str, Any] = response.json()
        except ValueError as exc:
            raise TelegramError(
                f"telegram ({track}) devolvió cuerpo no JSON en {method}: "
                f"{response.text[:200]}"
            ) from exc

        if not isinstance(body, dict) or not body.get("ok"):
            desc = body.get("description") if isinstance(body, dict) else "respuesta inválida"
            raise TelegramError(
                f"telegram ({track}) fallo lógico en {method}: {desc}"
            )
        return body.get("result")

    async def send_html_message(self, track: Track, html_text: str) -> int:
        """Envía mensajes HTML (p. ej. reporte semanal), dividiendo si exceden el límite."""
        _, chat_id = self.credentials_for(track)
        if not self.is_configured(track) or not chat_id:
            raise TelegramNotConfigured(
                f"Faltan credenciales de Telegram para el carril {track}"
            )
        last_msg_id = 0
        for chunk in _split_html_chunks(html_text, MAX_TELEGRAM_TEXT):
            result = await self._api_call(
                track,
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
            if isinstance(result, dict):
                last_msg_id = int(result.get("message_id", 0))
        return last_msg_id

    async def acknowledge_offset(self, track: Track) -> None:
        """Confirma ante Telegram el último `update_id` procesado (útil en `run --once`)."""
        if track not in self._offsets or not self.is_configured(track):
            return
        await self._api_call(
            track,
            "getUpdates",
            {
                "offset": self._offsets[track],
                "timeout": 0,
                "limit": 1,
                "allowed_updates": ["callback_query"],
            },
        )

    async def notify_opportunity(
        self,
        session: Session,
        opportunity: Opportunity,
        draft: Draft,
        *,
        now: datetime | None = None,
    ) -> int:
        """Envía la oportunidad con su borrador al bot del carril y marca `notified`."""
        track = Track(opportunity.track)
        _, chat_id = self.credentials_for(track)
        if not self.is_configured(track) or not chat_id:
            raise TelegramNotConfigured(
                f"Faltan credenciales de Telegram para el carril {track}"
            )

        ref_now = now or datetime.now(tz=UTC)
        if (
            opportunity.outcome is not None
            and opportunity.outcome.status != OutcomeStatus.NEW
        ):
            log.info(
                "telegram.ya_notificada",
                opportunity_id=opportunity.id,
                status=str(opportunity.outcome.status),
            )
            return 0

        text = format_opportunity_message(opportunity, draft)
        keyboard = build_inline_keyboard(opportunity)

        result = await self._api_call(
            track,
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": keyboard,
            },
        )

        if opportunity.outcome is None:
            opportunity.outcome = Outcome(
                status=OutcomeStatus.NOTIFIED,
                notified_at=ref_now,
                updated_at=ref_now,
            )
        else:
            if opportunity.outcome.status == OutcomeStatus.NEW:
                opportunity.outcome.status = OutcomeStatus.NOTIFIED
            opportunity.outcome.notified_at = ref_now
            opportunity.outcome.updated_at = ref_now

        session.flush()
        msg_id = int(result.get("message_id", 0)) if isinstance(result, dict) else 0
        log.info(
            "telegram.notificado",
            opportunity_id=opportunity.id,
            track=str(track),
            message_id=msg_id,
        )
        return msg_id

    async def poll_updates_once(
        self,
        session_scope_fn: Callable[[], AbstractContextManager[Session]],
        track: Track,
        *,
        ai_client: AnthropicClient | None = None,
        profiles: Profiles | None = None,
    ) -> int:
        """Lee y procesa un lote de callbacks pendientes para el bot del carril."""
        if not self.is_configured(track):
            return 0

        params: dict[str, Any] = {
            "timeout": 0,
            "allowed_updates": ["callback_query"],
        }
        if track in self._offsets:
            params["offset"] = self._offsets[track]

        updates = await self._api_call(track, "getUpdates", params)
        if not isinstance(updates, list) or not updates:
            return 0

        processed = 0
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            update_id = upd.get("update_id")
            cb = upd.get("callback_query")
            if isinstance(cb, dict):
                try:
                    with session_scope_fn() as session:
                        handled = await self.handle_callback_query(
                            session,
                            track,
                            cb,
                            ai_client=ai_client,
                            profiles=profiles,
                        )
                        if handled:
                            processed += 1
                except TelegramError as exc:
                    # Los handlers confirman en BD antes de hablar con Telegram, así que un
                    # fallo aquí no pierde la decisión. Reintentar el update lo reprocesaría
                    # en cada sondeo (regenerando y pagando de nuevo) y bloquearía los
                    # siguientes botones del bot: se registra y se avanza el offset.
                    log.warning(
                        "telegram.callback_error",
                        track=str(track),
                        update_id=update_id,
                        error=str(exc),
                    )

            if isinstance(update_id, int):
                self._offsets[track] = update_id + 1
        return processed

    async def handle_callback_query(
        self,
        session: Session,
        track: Track,
        callback_query: dict[str, Any],
        *,
        ai_client: AnthropicClient | None = None,
        profiles: Profiles | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Procesa una pulsación de botón inline si proviene del chat autorizado."""
        _, expected_chat_id = self.credentials_for(track)
        message = callback_query.get("message") or {}
        chat = message.get("chat") or {}
        actual_chat_id = str(chat.get("id") or "")

        if not expected_chat_id or actual_chat_id != str(expected_chat_id):
            log.warning(
                "telegram.chat_no_autorizado",
                track=str(track),
                recibido=actual_chat_id,
            )
            return False

        callback_id = str(callback_query.get("id") or "")
        data = str(callback_query.get("data") or "")
        ref_now = now or datetime.now(tz=UTC)

        parts = data.split(":")
        if len(parts) == 3 and parts[0] == "act":
            return await self._handle_action_callback(
                session,
                track,
                callback_id=callback_id,
                action=parts[1],
                opp_id_raw=parts[2],
                now=ref_now,
            )

        if len(parts) == 2 and parts[0] == "client":
            return await self._handle_client_callback(
                session,
                track,
                callback_id=callback_id,
                opp_id_raw=parts[1],
            )

        if len(parts) == 2 and parts[0] == "regen":
            if self.settings.mode != "live":
                await self._answer_callback_safe(
                    track,
                    callback_id,
                    "Regeneración deshabilitada en modo discovery",
                    show_alert=True,
                )
                return False
            message_id = message.get("message_id")
            return await self._handle_regen_callback(
                session,
                track,
                callback_id=callback_id,
                chat_id=actual_chat_id,
                message_id=int(message_id) if isinstance(message_id, int) else None,
                opp_id_raw=parts[1],
                ai_client=ai_client,
                profiles=profiles,
            )

        return False

    async def _handle_action_callback(
        self,
        session: Session,
        track: Track,
        *,
        callback_id: str,
        action: str,
        opp_id_raw: str,
        now: datetime,
    ) -> bool:
        allowed = {
            "applied": OutcomeStatus.APPLIED,
            "answered": OutcomeStatus.ANSWERED,
            "discarded": OutcomeStatus.DISCARDED,
        }
        new_status = allowed.get(action)
        opportunity = _find_opportunity(session, opp_id_raw, track)
        if new_status is None or opportunity is None:
            await self._answer_callback_safe(track, callback_id, "Oportunidad no encontrada")
            return False

        later_statuses = {
            OutcomeStatus.REPLIED,
            OutcomeStatus.WON,
            OutcomeStatus.LOST,
            OutcomeStatus.ACCEPTED,
            OutcomeStatus.IGNORED,
        }
        if (
            opportunity.outcome is not None
            and OutcomeStatus(opportunity.outcome.status) in later_statuses
            and new_status in {OutcomeStatus.APPLIED, OutcomeStatus.ANSWERED}
        ):
            await self._answer_callback_safe(
                track,
                callback_id,
                f"Ya tiene un estado posterior ({opportunity.outcome.status})",
            )
            return True

        if opportunity.outcome is None:
            opportunity.outcome = Outcome(
                status=new_status,
                acted_at=now,
                updated_at=now,
            )
        else:
            opportunity.outcome.status = new_status
            opportunity.outcome.acted_at = now
            opportunity.outcome.updated_at = now

        if new_status == OutcomeStatus.DISCARDED:
            opportunity.outcome.discard_reason = "descartado desde Telegram"

        session.commit()
        labels = {
            OutcomeStatus.APPLIED: "✅ Marcada como postulada",
            OutcomeStatus.ANSWERED: "✅ Marcada como respondida",
            OutcomeStatus.DISCARDED: "❌ Descartada",
        }
        await self._answer_callback_safe(track, callback_id, labels[new_status])
        return True

    async def _handle_client_callback(
        self,
        session: Session,
        track: Track,
        *,
        callback_id: str,
        opp_id_raw: str,
    ) -> bool:
        opportunity = _find_opportunity(session, opp_id_raw, track)
        if opportunity is None:
            await self._answer_callback_safe(track, callback_id, "Oportunidad no encontrada")
            return False

        verified = (
            "Sí"
            if opportunity.client_payment_verified
            else ("No" if opportunity.client_payment_verified is False else "N/D")
        )
        rating = (
            f"{opportunity.client_rating:.2f}"
            if opportunity.client_rating is not None
            else "N/D"
        )
        spend = (
            f"${opportunity.client_spend:.0f}"
            if opportunity.client_spend is not None
            else "N/D"
        )
        bids = (
            str(opportunity.bids_count)
            if opportunity.bids_count is not None
            else "N/D"
        )
        summary = (
            f"Cliente: {opportunity.author or 'N/D'}\n"
            f"País: {opportunity.client_country or 'N/D'}\n"
            f"Rating: {rating} · Gasto: {spend}\n"
            f"Pago verificado: {verified}\n"
            f"Propuestas actuales: {bids}"
        )
        await self._answer_callback_safe(track, callback_id, summary[:195], show_alert=True)
        return True

    async def _handle_regen_callback(
        self,
        session: Session,
        track: Track,
        *,
        callback_id: str,
        chat_id: str,
        message_id: int | None,
        opp_id_raw: str,
        ai_client: AnthropicClient | None,
        profiles: Profiles | None,
    ) -> bool:
        opportunity = _find_opportunity(session, opp_id_raw, track)
        if opportunity is None:
            await self._answer_callback_safe(track, callback_id, "Oportunidad no encontrada")
            return False

        if ai_client is None or not ai_client.is_configured():
            await self._answer_callback_safe(
                track, callback_id, "ANTHROPIC_API_KEY no configurada", show_alert=True
            )
            return False

        try:
            new_draft = await write_draft_for_opportunity(
                session,
                opportunity,
                ai_client,
                profiles=profiles or get_profiles(),
            )
            # Confirmamos antes de las llamadas HTTP a Telegram para liberar el lock SQLite
            # y conservar el borrador ya pagado aunque `editMessageText` falle.
            session.commit()
        except AIError as exc:
            log.error("telegram.regen_error", opportunity_id=opportunity.id, error=str(exc))
            await self._answer_callback_safe(
                track, callback_id, "Fallo al regenerar borrador", show_alert=True
            )
            return False

        confirmation = f"🔄 Borrador regenerado (rev {new_draft.revision})"
        if message_id is not None:
            try:
                await self._api_call(
                    track,
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "text": format_opportunity_message(opportunity, new_draft),
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                        "reply_markup": build_inline_keyboard(opportunity),
                    },
                )
            except TelegramError as exc:
                # El borrador ya está guardado: no se regenera otra vez por esto.
                log.warning(
                    "telegram.regen_edit_error",
                    opportunity_id=opportunity.id,
                    error=str(exc),
                )
                confirmation += " — no se pudo actualizar el mensaje"

        await self._answer_callback_safe(track, callback_id, confirmation)
        return True

    async def _answer_callback_safe(
        self,
        track: Track,
        callback_id: str,
        text: str,
        *,
        show_alert: bool = False,
    ) -> None:
        try:
            await self._answer_callback(track, callback_id, text, show_alert=show_alert)
        except TelegramError as exc:
            log.warning("telegram.answer_callback_error", track=str(track), error=str(exc))

    async def _answer_callback(
        self,
        track: Track,
        callback_id: str,
        text: str,
        *,
        show_alert: bool = False,
    ) -> None:
        if not callback_id:
            return
        await self._api_call(
            track,
            "answerCallbackQuery",
            {
                "callback_query_id": callback_id,
                "text": text,
                "show_alert": show_alert,
            },
        )


def build_inline_keyboard(opportunity: Opportunity) -> dict[str, Any]:
    """Teclado inline adaptado al modo mental de cada carril."""
    track = Track(opportunity.track)
    opp_id = opportunity.id
    if track == Track.SALES:
        return {
            "inline_keyboard": [
                [
                    {"text": "✅ Postulé", "callback_data": f"act:applied:{opp_id}"},
                    {"text": "❌ Descartar", "callback_data": f"act:discarded:{opp_id}"},
                ],
                [
                    {"text": "🔄 Regenerar", "callback_data": f"regen:{opp_id}"},
                    {"text": "📊 Ver cliente", "callback_data": f"client:{opp_id}"},
                ],
            ]
        }

    return {
        "inline_keyboard": [
            [
                {"text": "✅ Respondí", "callback_data": f"act:answered:{opp_id}"},
                {"text": "❌ Paso", "callback_data": f"act:discarded:{opp_id}"},
            ],
            [
                {"text": "🔄 Regenerar", "callback_data": f"regen:{opp_id}"},
                {"text": "🔗 Abrir", "url": opportunity.url},
            ],
        ]
    }


def format_opportunity_message(opportunity: Opportunity, draft: Draft) -> str:
    """Formatea el mensaje HTML cuidando escapado y el tope de 4096 caracteres."""
    track = Track(opportunity.track)
    assessment = opportunity.assessment
    vertical = html.escape(assessment.vertical if assessment and assessment.vertical else "-")
    fit = assessment.fit_score if assessment and assessment.fit_score is not None else "-"
    qual = (
        assessment.quality_score
        if assessment and assessment.quality_score is not None
        else "-"
    )
    title = html.escape(opportunity.title)
    url = html.escape(opportunity.url, quote=True)

    header_lines: list[str] = []
    if track == Track.SALES:
        header_lines.append(f"🎯 <b>[{vertical}]</b> Fit {fit}/5 · Calidad {qual}/5")
        budget = html.escape(_format_budget(opportunity))
        bids = opportunity.bids_count if opportunity.bids_count is not None else "?"
        header_lines.append(f"💰 {budget} · 📨 {bids} propuestas")
        country = html.escape(opportunity.client_country or "País N/D")
        rating = (
            f"⭐ {opportunity.client_rating:.1f}"
            if opportunity.client_rating is not None
            else "⭐ N/D"
        )
        pay = (
            "✅ Pago verificado"
            if opportunity.client_payment_verified
            else "⚠️ Sin verificar"
        )
        header_lines.append(f"👤 {country} · {rating} · {pay}")
        if assessment and assessment.red_flags_json:
            flags = html.escape("; ".join(assessment.red_flags_json[:3]))
            header_lines.append(f"🚩 {flags}")
    else:
        eff = (
            f" · ⏱️ ~{assessment.effort_hours:.1f}h"
            if assessment and assessment.effort_hours is not None
            else ""
        )
        header_lines.append(
            f"🛠️ <b>[{vertical}]</b> Fit {fit}/5 · Calidad {qual}/5{eff}"
        )
        container = html.escape(opportunity.container or "-")
        resp = opportunity.engagement_count or 0
        header_lines.append(f"📦 {container} · 💬 {resp} resp.")

    header_lines.append(f'🔗 <a href="{url}">{title}</a>')
    if assessment and assessment.reasoning:
        reasoning_short = assessment.reasoning[:700]
        header_lines.append(f"💡 {html.escape(reasoning_short)}")

    rate_hint = (
        f" · Tarifa sug.: ${draft.suggested_rate:.0f}"
        if draft.suggested_rate is not None
        else ""
    )
    header_lines.append(f"\n📝 <b>Borrador (rev {draft.revision}){rate_hint}:</b>")

    prefix = "\n".join(header_lines) + "\n<pre>"
    suffix = "</pre>"
    available = max(0, MAX_TELEGRAM_TEXT - len(prefix) - len(suffix))
    escaped_body = _escape_fitting(draft.body, available)
    return f"{prefix}{escaped_body}{suffix}"


def _escape_fitting(raw_text: str, max_escaped_len: int) -> str:
    """Escapa HTML garantizando que el resultado no supere `max_escaped_len`."""
    if max_escaped_len <= 0:
        return ""
    full = html.escape(raw_text)
    if len(full) <= max_escaped_len:
        return full
    lo, hi = 0, len(raw_text)
    best = ""
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = html.escape(raw_text[:mid].rstrip() + "...")
        if len(candidate) <= max_escaped_len:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _split_html_chunks(html_text: str, max_len: int) -> list[str]:
    """Divide un reporte HTML largo por líneas completas sin partir etiquetas."""
    if len(html_text) <= max_len:
        return [html_text]
    chunks: list[str] = []
    current: list[str] = []
    total = 0
    for line in html_text.splitlines():
        add_len = len(line) + (1 if current else 0)
        if current and total + add_len > max_len:
            chunks.append("\n".join(current))
            current = [line[:max_len]]
            total = len(current[0])
        elif len(line) > max_len:
            chunks.append(html.escape(line[:max_len]))
            current = []
            total = 0
        else:
            current.append(line)
            total += add_len
    if current:
        chunks.append("\n".join(current))
    return chunks or [html.escape(html_text[:max_len])]


def _format_budget(opportunity: Opportunity) -> str:
    if opportunity.budget_min is None and opportunity.budget_max is None:
        return "sin presupuesto"
    cur = opportunity.currency or ""
    unit = "/h" if opportunity.is_hourly else ""
    if opportunity.budget_min is not None and opportunity.budget_max is not None:
        return f"{opportunity.budget_min:.0f}-{opportunity.budget_max:.0f} {cur}{unit}".strip()
    val = (
        opportunity.budget_min
        if opportunity.budget_min is not None
        else opportunity.budget_max
    )
    return f"{val:.0f} {cur}{unit}".strip() if val is not None else "sin presupuesto"


def _find_opportunity(
    session: Session, opp_id_raw: str, track: Track | None = None
) -> Opportunity | None:
    try:
        opp_id = int(opp_id_raw)
    except ValueError:
        return None
    stmt = select(Opportunity).where(Opportunity.id == opp_id)
    if track is not None:
        stmt = stmt.where(Opportunity.track == track)
    return session.execute(stmt).scalar_one_or_none()
