"""Redactores de borradores diferenciados por carril.

- `ProposalWriter` (`sales`): propuesta comercial directa (120-180 palabras),
  con insight técnico, ángulo del vertical y tarifa sugerida.
- `ReplyWriter` (`contrib`): respuesta técnica útil y concreta, **sin pitch ni
  firma comercial**. En GitHub, Stack Exchange y Reddit cualquier tufo a venta
  destruye la reputación que este carril existe para construir.

Ninguno publica nada: solo persisten filas versionadas (`revision`) en `draft`.
"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import BaseModel, StringConstraints
from sqlalchemy.orm import Session

from painradar.ai.client import AIError, AIUsage, AnthropicClient, LLMCallResult
from painradar.config import Profiles, Vertical, get_profiles
from painradar.logging_setup import get_logger
from painradar.models import AICall, Draft, Opportunity
from painradar.models.enums import DraftKind, Track

log = get_logger(__name__)


class DraftOutput(BaseModel):
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10)]
    angle: str | None = None
    suggested_rate: float | None = None


class ProposalWriter:
    """Redacta propuestas comerciales para marketplaces (`Track.SALES`)."""

    def __init__(
        self,
        ai_client: AnthropicClient,
        profiles: Profiles | None = None,
    ) -> None:
        self.ai_client = ai_client
        self.profiles = profiles or get_profiles()

    async def generate(
        self,
        opportunity: Opportunity,
        *,
        previous_body: str | None = None,
    ) -> LLMCallResult[DraftOutput]:
        vertical = _resolve_vertical(self.profiles, opportunity)
        angulo = vertical.angulo if vertical else "Especialista técnico"
        min_rate = vertical.tarifa_min_usd if vertical else None

        system = (
            "Eres el redactor de propuestas freelance de PainRadar (carril SALES).\n"
            "Reglas estrictas:\n"
            "1. Escribe en el MISMO idioma en que está publicado el proyecto.\n"
            "2. Extensión entre 120 y 180 palabras.\n"
            "3. Prohibido empezar con saludos vacíos ('Dear Sir', 'Espero que estés bien'). "
            "Arranca directo sobre el problema técnico concreto del cliente.\n"
            "4. Incluye un mini-diagnóstico o una pregunta técnica precisa que demuestre "
            "que leíste y entendiste el alcance.\n"
            f"5. Apóyate en este ángulo profesional: {angulo}.\n"
            f"6. Tarifa horaria mínima de referencia del usuario: {min_rate or 'N/A'} USD/h.\n"
            "Responde ÚNICAMENTE con un objeto JSON válido con las claves:\n"
            '- "body": texto listo para revisar y pegar\n'
            '- "angle": resumen breve del enfoque elegido (máx 180 caracteres)\n'
            '- "suggested_rate": número con tarifa o presupuesto sugerido en USD (o null)'
        )
        user = _build_writer_user_prompt(opportunity, previous_body=previous_body)
        return await self.ai_client.complete_json(
            system=system,
            user=user,
            schema=DraftOutput,
            max_tokens=700,
            temperature=0.4 if previous_body else 0.25,
        )


_CONTRIB_PITCH_RE = re.compile(
    r"\b(?:"
    r"soy\s+freelancer|i\s+am\s+a\s+freelancer|hire\s+me|contrata\s+mis\s+servicios|"
    r"escr[ií]beme\s+(?:por\s+privado|al\s+dm)|dm\s+me|send\s+me\s+a\s+dm|"
    r"my\s+(?:hourly\s+)?rate|mi\s+tarifa|whatsapp|telegram\.me|t\.me/|"
    r"fiverr\.com|upwork\.com|freelancer\.com|workana\.com|calendly\.com"
    r")\b",
    re.IGNORECASE,
)


class ReplyWriter:
    """Redacta respuestas técnicas abiertas para `Track.CONTRIB`."""

    def __init__(
        self,
        ai_client: AnthropicClient,
        profiles: Profiles | None = None,
    ) -> None:
        self.ai_client = ai_client
        self.profiles = profiles or get_profiles()

    async def generate(
        self,
        opportunity: Opportunity,
        *,
        previous_body: str | None = None,
    ) -> LLMCallResult[DraftOutput]:
        vertical = _resolve_vertical(self.profiles, opportunity)
        expertise = vertical.angulo if vertical else "Ingeniería de software y datos"

        system = (
            "Eres el redactor de contribuciones técnicas abiertas de PainRadar (carril CONTRIB).\n"
            "Reglas INNEGOCIABLES:\n"
            "1. Escribe en el MISMO idioma que la publicación original.\n"
            "2. Ve directo a la causa probable o solución técnica concreta (incluye ejemplo "
            "breve de código, consulta SQL o pasos reproducibles si aporta claridad).\n"
            "3. PROHIBIDO cualquier pitch comercial, autopromoción, 'soy freelancer', "
            "'escríbeme por privado', enlaces externos o firma comercial. En Reddit, GitHub "
            "y Stack Exchange eso causa baneo inmediato.\n"
            "4. Tono de colega ingeniero: sobrio, preciso y verificable.\n"
            f"Contexto de especialidad del autor: {expertise}.\n"
            "Responde ÚNICAMENTE con un objeto JSON válido con las claves:\n"
            '- "body": borrador de respuesta técnica pura\n'
            '- "angle": enfoque técnico aplicado (máx 180 caracteres)\n'
            '- "suggested_rate": null'
        )
        user = _build_writer_user_prompt(opportunity, previous_body=previous_body)
        call = await self.ai_client.complete_json(
            system=system,
            user=user,
            schema=DraftOutput,
            max_tokens=900,
            temperature=0.35 if previous_body else 0.2,
        )
        if _CONTRIB_PITCH_RE.search(call.parsed.body):
            raise AIError(
                "ReplyWriter generó contenido promocional prohibido en carril contrib",
                usage=AIUsage(
                    model=call.model,
                    input_tokens=call.input_tokens,
                    output_tokens=call.output_tokens,
                    cost_usd=call.cost_usd,
                ),
            )
        return call


async def write_draft_for_opportunity(
    session: Session,
    opportunity: Opportunity,
    ai_client: AnthropicClient,
    *,
    profiles: Profiles | None = None,
) -> Draft:
    """Genera y guarda una nueva revisión de `Draft` para la oportunidad."""
    prof = profiles or get_profiles()
    track = Track(opportunity.track)

    existing_drafts = sorted(opportunity.drafts, key=lambda d: d.revision)
    previous_body = existing_drafts[-1].body if existing_drafts else None
    next_revision = (existing_drafts[-1].revision + 1) if existing_drafts else 1

    try:
        if track == Track.SALES:
            kind = DraftKind.PROPOSAL
            call = await ProposalWriter(ai_client, profiles=prof).generate(
                opportunity, previous_body=previous_body
            )
        else:
            kind = DraftKind.REPLY
            call = await ReplyWriter(ai_client, profiles=prof).generate(
                opportunity, previous_body=previous_body
            )
    except AIError as exc:
        if exc.usage is not None:
            session.add(
                AICall(
                    opportunity_id=opportunity.id,
                    track=str(opportunity.track),
                    operation="draft",
                    model=exc.usage.model,
                    input_tokens=exc.usage.input_tokens,
                    output_tokens=exc.usage.output_tokens,
                    cost_usd=exc.usage.cost_usd,
                    succeeded=False,
                )
            )
            session.commit()
        raise

    draft = Draft(
        opportunity_id=opportunity.id,
        kind=kind,
        body=call.parsed.body.strip(),
        angle=(call.parsed.angle or "")[:200] or None,
        suggested_rate=call.parsed.suggested_rate if track == Track.SALES else None,
        revision=next_revision,
        model=call.model,
        cost_usd=call.cost_usd,
    )
    opportunity.drafts.append(draft)
    session.add(draft)
    session.flush()

    log.info(
        "ia.borrador_creado",
        opportunity_id=opportunity.id,
        kind=str(kind),
        revision=next_revision,
        cost_usd=call.cost_usd,
    )
    return draft


def _resolve_vertical(profiles: Profiles, opportunity: Opportunity) -> Vertical | None:
    vid = opportunity.assessment.vertical if opportunity.assessment else None
    if vid:
        for v in profiles.verticales:
            if v.id == vid:
                return v
    return profiles.match_vertical(
        opportunity.title,
        opportunity.description,
        " ".join(opportunity.tags_json or []),
    )


def _build_writer_user_prompt(
    opportunity: Opportunity, *, previous_body: str | None
) -> str:
    reasoning = (
        opportunity.assessment.reasoning
        if opportunity.assessment and opportunity.assessment.reasoning
        else ""
    )
    parts = [
        f"Fuente / Contenedor: {opportunity.container or opportunity.url}",
        f"Título: {opportunity.title}",
        f"Etiquetas: {', '.join(opportunity.tags_json or []) or '-'}",
    ]
    if opportunity.budget_min is not None or opportunity.budget_max is not None:
        unit = "/h" if opportunity.is_hourly else ""
        parts.append(
            f"Presupuesto declarado: {opportunity.budget_min}-{opportunity.budget_max} "
            f"{opportunity.currency or ''}{unit}"
        )
    if reasoning:
        parts.append(f"Notas del clasificador: {reasoning}")
    parts.append(f"\nDescripción original:\n{opportunity.description[:4000]}")

    if previous_body:
        parts.append(
            "\nBorrador anterior (NO lo repitas; cambia de ángulo, estructura y apertura):\n"
            f"{previous_body}"
        )
    return "\n".join(parts)
