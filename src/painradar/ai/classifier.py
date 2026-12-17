"""Clasificador de oportunidades con Claude Haiku.

En `sales` busca encaje real, seriedad del cliente y señales de alarma (red flags).
En `contrib` estima además `effort_hours`: la señal crítica para descartar
agujeros negros que se comerían el tiempo destinado a vender.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from painradar.ai.client import AIError, AIUsage, AnthropicClient, LLMCallResult
from painradar.config import Profiles, get_profiles
from painradar.logging_setup import get_logger
from painradar.models import AICall, Assessment, Opportunity, Outcome
from painradar.models.enums import OutcomeStatus, Track

log = get_logger(__name__)


class ClassificationOutput(BaseModel):
    """Contrato JSON que debe devolver el modelo al clasificar."""

    vertical: str | None = None
    fit_score: int = Field(ge=1, le=5)
    quality_score: int = Field(ge=1, le=5)
    effort_hours: float | None = Field(default=None, ge=0.0)
    red_flags: list[str] = Field(default_factory=list)
    reasoning: str = Field(min_length=1)


class Classifier:
    """Evalúa una oportunidad que ya superó `RuleFilter`."""

    def __init__(
        self,
        ai_client: AnthropicClient,
        profiles: Profiles | None = None,
    ) -> None:
        self.ai_client = ai_client
        self.profiles = profiles or get_profiles()

    async def classify(
        self, opportunity: Opportunity
    ) -> LLMCallResult[ClassificationOutput]:
        track = Track(opportunity.track)
        system_prompt = self._build_system_prompt(track)
        user_prompt = self._build_user_prompt(opportunity, track)
        call = await self.ai_client.complete_json(
            system=system_prompt,
            user=user_prompt,
            schema=ClassificationOutput,
            max_tokens=600,
            temperature=0.1,
        )
        if track == Track.CONTRIB and call.parsed.effort_hours is None:
            # Sin estimación no se puede aplicar `max_esfuerzo_horas`: es un error de
            # esquema recuperable (se reintenta en el siguiente ciclo), no un aprobado.
            raise AIError(
                "Respuesta de IA no cumple el esquema ClassificationOutput: "
                "falta `effort_hours` en el carril contrib",
                usage=AIUsage(
                    model=call.model,
                    input_tokens=call.input_tokens,
                    output_tokens=call.output_tokens,
                    cost_usd=call.cost_usd,
                ),
            )
        return call

    def passes_thresholds(
        self, opportunity: Opportunity, output: ClassificationOutput
    ) -> tuple[bool, str | None]:
        """Comprueba si la evaluación merece gastar tokens en redactar borrador."""
        track = Track(opportunity.track)
        if track == Track.SALES:
            filtros_s = self.profiles.sales.filtros
            if output.fit_score < filtros_s.min_fit_score:
                return (
                    False,
                    f"fit_score ({output.fit_score}) < mínimo ({filtros_s.min_fit_score})",
                )
            if output.quality_score < filtros_s.min_quality_score:
                return (
                    False,
                    f"quality_score ({output.quality_score}) "
                    f"< mínimo ({filtros_s.min_quality_score})",
                )
            return True, None

        filtros_c = self.profiles.contrib.filtros
        if output.effort_hours is None:
            return False, "esfuerzo no estimado por el clasificador"
        if output.effort_hours > filtros_c.max_esfuerzo_horas:
            return (
                False,
                f"esfuerzo estimado ({output.effort_hours:.1f}h) "
                f"> máximo ({filtros_c.max_esfuerzo_horas:g}h)",
            )
        if output.fit_score < filtros_c.min_fit_score:
            return (
                False,
                f"fit_score ({output.fit_score}) < mínimo ({filtros_c.min_fit_score})",
            )
        if output.quality_score < filtros_c.min_quality_score:
            return (
                False,
                f"quality_score ({output.quality_score}) "
                f"< mínimo ({filtros_c.min_quality_score})",
            )
        return True, None

    async def classify_and_record(
        self,
        session: Session,
        opportunity: Opportunity,
        *,
        now: datetime | None = None,
    ) -> tuple[Assessment, bool]:
        """Clasifica, persiste en `assessment` y descarta en `outcome` si no da la talla."""
        ref_now = now or datetime.now(tz=UTC)
        try:
            call = await self.classify(opportunity)
        except AIError as exc:
            if exc.usage is not None:
                session.add(
                    AICall(
                        opportunity_id=opportunity.id,
                        track=str(opportunity.track),
                        operation="classify",
                        model=exc.usage.model,
                        input_tokens=exc.usage.input_tokens,
                        output_tokens=exc.usage.output_tokens,
                        cost_usd=exc.usage.cost_usd,
                        succeeded=False,
                    )
                )
                session.commit()
            raise
        out = call.parsed

        valid_ids = {v.id for v in self.profiles.verticales}
        chosen_vertical = (
            out.vertical
            if out.vertical in valid_ids
            else (opportunity.assessment.vertical if opportunity.assessment else None)
        )

        assessment = opportunity.assessment
        if assessment is None:
            assessment = Assessment(
                opportunity_id=opportunity.id,
                passed_rules=True,
            )
            opportunity.assessment = assessment
            session.add(assessment)

        assessment.vertical = chosen_vertical
        assessment.fit_score = out.fit_score
        assessment.quality_score = out.quality_score
        assessment.effort_hours = out.effort_hours
        assessment.red_flags_json = list(out.red_flags)
        assessment.reasoning = out.reasoning
        assessment.model = call.model
        assessment.cost_usd = call.cost_usd

        session.refresh(opportunity, ["outcome"])
        passed, reject_reason = self.passes_thresholds(opportunity, out)
        if not passed and (
            opportunity.outcome is None
            or opportunity.outcome.status == OutcomeStatus.NEW
        ):
            if opportunity.outcome is None:
                opportunity.outcome = Outcome(
                    status=OutcomeStatus.DISCARDED,
                    discard_reason=reject_reason,
                    updated_at=ref_now,
                )
            else:
                opportunity.outcome.status = OutcomeStatus.DISCARDED
                opportunity.outcome.discard_reason = reject_reason
                opportunity.outcome.updated_at = ref_now

        session.flush()
        log.info(
            "ia.clasificada",
            opportunity_id=opportunity.id,
            track=str(opportunity.track),
            vertical=chosen_vertical,
            fit=out.fit_score,
            quality=out.quality_score,
            effort_hours=out.effort_hours,
            aprobada=passed,
            cost_usd=call.cost_usd,
        )
        return assessment, passed

    def _build_system_prompt(self, track: Track) -> str:
        verticals_desc = "\n".join(
            f"- {v.id}: {v.angulo} (keywords: {', '.join(v.keywords[:12])})"
            for v in self.profiles.verticales
        )
        role_goal = (
            "Evalúas proyectos freelance pagados (carril SALES). Penaliza alcances "
            "vagos, presupuestos irreales para lo pedido, clientes sin pago verificado "
            "que piden urgencia extrema o trabajos gratuitos disfrazados de prueba."
            if track == Track.SALES
            else "Evalúas preguntas e issues abiertos (carril CONTRIB) donde busco "
            "aportar valor técnico real y rápido para construir reputación pública. "
            "Debes estimar `effort_hours` con realismo (leer contexto, reproducir y "
            "redactar solución o parche)."
        )
        return (
            "Eres el clasificador técnico de PainRadar.\n"
            f"{role_goal}\n\n"
            f"Verticales del usuario:\n{verticals_desc}\n\n"
            "Responde ÚNICAMENTE con un objeto JSON válido (sin texto adicional) con "
            "las claves:\n"
            '- "vertical": id exacto del vertical más afín o null\n'
            '- "fit_score": entero 1..5 (¿encaja con lo que sé hacer?)\n'
            '- "quality_score": entero 1..5 (¿merece mi tiempo y tiene buena pinta?)\n'
            '- "effort_hours": número decimal con horas estimadas de esfuerzo\n'
            '- "red_flags": lista de alertas breves en español (vacía si no hay)\n'
            '- "reasoning": explicación concisa en español (1-2 frases)'
        )

    def _build_user_prompt(self, opportunity: Opportunity, track: Track) -> str:
        tags = ", ".join(opportunity.tags_json or []) or "-"
        if track == Track.SALES:
            meta = (
                f"Presupuesto: min={opportunity.budget_min}, max={opportunity.budget_max}, "
                f"moneda={opportunity.currency}, por_hora={opportunity.is_hourly}\n"
                f"Propuestas actuales: {opportunity.bids_count}\n"
                f"Cliente: país={opportunity.client_country}, rating={opportunity.client_rating}, "
                f"pago_verificado={opportunity.client_payment_verified}"
            )
        else:
            meta = (
                f"Contenedor: {opportunity.container}\n"
                f"Respuestas actuales: {opportunity.engagement_count}\n"
                f"Puntuación/reacciones: {opportunity.score}"
            )
        return (
            f"Título: {opportunity.title}\n"
            f"Etiquetas: {tags}\n"
            f"{meta}\n\n"
            f"Descripción:\n{opportunity.description[:4000]}"
        )
