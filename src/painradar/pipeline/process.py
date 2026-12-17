"""Orquestador de Fase 2: reglas -> clasificador IA -> borrador -> Telegram.

Es idempotente y reanudable:
- Si en un ciclo anterior faltaba `ANTHROPIC_API_KEY`, las oportunidades que ya
  pasaron `RuleFilter` siguen con `outcome=new` y retoman en clasificación sin
  repetir reglas.
- Si faltaban los tokens de Telegram, las oportunidades que ya tienen `Draft`
  siguen con `outcome=new` y se notifican sin volver a pagar a Anthropic.
- Antes de reanudar trabajo de IA sobre una oportunidad ya evaluada se revalida
  la antigüedad (la única regla que depende del reloj) y se revalidan los
  umbrales con las puntuaciones cacheadas; lo que ya no califica se persiste como
  `discarded` con su motivo para que no se reseleccione en cada ciclo.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, selectinload

from painradar.ai.classifier import ClassificationOutput, Classifier
from painradar.ai.client import AIError, AINotConfigured, AnthropicClient
from painradar.ai.writers import write_draft_for_opportunity
from painradar.config import Profiles, Settings, get_profiles, get_settings
from painradar.logging_setup import get_logger
from painradar.models import Assessment, Opportunity, Outcome
from painradar.models.enums import OutcomeStatus, Track
from painradar.notify.telegram import (
    TelegramError,
    TelegramNotConfigured,
    TelegramNotifier,
)
from painradar.pipeline.rules import (
    GithubRepoCache,
    RuleFilter,
    mark_outcome_discarded,
    record_rule_decision,
)

log = get_logger(__name__)


@dataclass
class ProcessStats:
    evaluated: int = 0
    passed_rules: int = 0
    discarded_rules: int = 0
    classified: int = 0
    discarded_ai: int = 0
    drafted: int = 0
    notified: int = 0
    errors: int = 0


def select_pending_opportunities(
    session: Session,
    *,
    track: Track | None = None,
    limit: int = 50,
    ai_available: bool = True,
    profiles: Profiles | None = None,
    now: datetime | None = None,
) -> list[Opportunity]:
    """Oportunidades aún en estado `new` (o sin fila `outcome` por legado).

    Si `track` es `None`, reparte el cupo entre ambos carriles para evitar que
    un carril bloqueado (p. ej. `sales` sin bot) deje al otro sin procesar.
    Cuando `ai_available=False`, excluye filas vigentes esperando IA para que
    no consuman el cupo de oportunidades listas para reglas, descarte por
    antigüedad o notificación.
    """
    base = (
        select(Opportunity)
        .options(
            selectinload(Opportunity.assessment),
            selectinload(Opportunity.drafts),
            selectinload(Opportunity.outcome),
        )
        .outerjoin(Outcome, Outcome.opportunity_id == Opportunity.id)
        .where(or_(Outcome.id.is_(None), Outcome.status == OutcomeStatus.NEW))
        .order_by(Opportunity.published_at.desc(), Opportunity.id.desc())
    )
    if not ai_available:
        prof = profiles or get_profiles()
        ref_now = now or datetime.now(tz=UTC)
        sales_cutoff = ref_now - timedelta(hours=prof.sales.filtros.max_antiguedad_horas)
        contrib_cutoff = ref_now - timedelta(hours=prof.contrib.filtros.max_antiguedad_horas)
        base = base.outerjoin(Assessment, Assessment.opportunity_id == Opportunity.id).where(
            or_(
                Assessment.id.is_(None),
                Assessment.passed_rules.is_(False),
                Opportunity.drafts.any(),
                and_(
                    Opportunity.track == Track.SALES,
                    Opportunity.published_at < sales_cutoff,
                ),
                and_(
                    Opportunity.track == Track.CONTRIB,
                    Opportunity.published_at < contrib_cutoff,
                ),
            )
        )
    if track is not None:
        return list(
            session.execute(base.where(Opportunity.track == track).limit(limit))
            .scalars()
            .all()
        )

    per_track = max(1, (limit + 1) // 2)
    sales_rows = list(
        session.execute(base.where(Opportunity.track == Track.SALES).limit(per_track))
        .scalars()
        .all()
    )
    contrib_rows = list(
        session.execute(base.where(Opportunity.track == Track.CONTRIB).limit(per_track))
        .scalars()
        .all()
    )
    merged: list[Opportunity] = []
    for i in range(max(len(sales_rows), len(contrib_rows))):
        if i < len(sales_rows):
            merged.append(sales_rows[i])
        if i < len(contrib_rows):
            merged.append(contrib_rows[i])
    return merged[:limit]


async def process_pending_opportunities(
    session: Session,
    *,
    settings: Settings | None = None,
    profiles: Profiles | None = None,
    repo_cache: GithubRepoCache | None = None,
    ai_client: AnthropicClient | None = None,
    notifier: TelegramNotifier | None = None,
    track: Track | None = None,
    limit: int = 50,
    dry_run: bool = False,
    now: datetime | None = None,
) -> ProcessStats:
    """Procesa un lote de oportunidades pendientes respetando degradación sin tokens."""
    cfg = settings or get_settings()
    prof = profiles or get_profiles()

    own_cache = repo_cache is None
    cache = repo_cache or GithubRepoCache(settings=cfg)
    own_ai = ai_client is None
    ai = ai_client or AnthropicClient(settings=cfg)
    own_notifier = notifier is None
    tg = notifier or TelegramNotifier(settings=cfg)

    rule_filter = RuleFilter(profiles=prof, repo_cache=cache)
    classifier = Classifier(ai_client=ai, profiles=prof)
    stats = ProcessStats()

    try:
        pending = select_pending_opportunities(
            session,
            track=track,
            limit=limit,
            ai_available=ai.is_configured(),
            profiles=prof,
            now=now,
        )
        for opp in pending:
            if not dry_run:
                session.refresh(opp, ["outcome"])
                if opp.outcome is not None and opp.outcome.status != OutcomeStatus.NEW:
                    continue
            await _process_single(
                session,
                opp,
                stats=stats,
                rule_filter=rule_filter,
                classifier=classifier,
                ai_client=ai,
                notifier=tg,
                profiles=prof,
                dry_run=dry_run,
                now=now,
            )
    finally:
        if own_cache:
            await cache.aclose()
        if own_ai:
            await ai.aclose()
        if own_notifier:
            await tg.aclose()

    log.info(
        "pipeline.procesado",
        evaluadas=stats.evaluated,
        pasaron_reglas=stats.passed_rules,
        descartadas_reglas=stats.discarded_rules,
        clasificadas=stats.classified,
        descartadas_ia=stats.discarded_ai,
        borradores=stats.drafted,
        notificadas=stats.notified,
        errores=stats.errors,
        dry_run=dry_run,
    )
    return stats


async def _process_single(
    session: Session,
    opportunity: Opportunity,
    *,
    stats: ProcessStats,
    rule_filter: RuleFilter,
    classifier: Classifier,
    ai_client: AnthropicClient,
    notifier: TelegramNotifier,
    profiles: Profiles,
    dry_run: bool,
    now: datetime | None,
) -> None:
    stats.evaluated += 1
    opp_track = Track(opportunity.track)

    # 1. Reglas deterministas (si aún no se evaluaron).
    assessment = opportunity.assessment
    if assessment is None:
        decision = await rule_filter.evaluate(opportunity, now=now)
        if dry_run:
            if decision.passed:
                stats.passed_rules += 1
            else:
                stats.discarded_rules += 1
            return

        assessment = record_rule_decision(session, opportunity, decision, now=now)
        session.commit()
        if not decision.passed:
            stats.discarded_rules += 1
            return
        stats.passed_rules += 1
    else:
        if not assessment.passed_rules:
            if (
                not dry_run
                and (
                    opportunity.outcome is None
                    or opportunity.outcome.status == OutcomeStatus.NEW
                )
            ):
                mark_outcome_discarded(
                    opportunity,
                    assessment.rule_reason or "descartada por reglas",
                    now=now,
                )
                session.commit()
            stats.discarded_rules += 1
            return
        # La antigüedad depende del reloj: una oportunidad que pasó reglas hace días
        # (p. ej. sin ANTHROPIC_API_KEY) no debe reanudar trabajo de IA si ya
        # superó `max_antiguedad_horas`. Si ya tiene borrador solo falta notificar.
        needs_ai_work = assessment.fit_score is None or not opportunity.drafts
        if needs_ai_work:
            stale = rule_filter.check_age(opportunity, now=now)
            if stale is not None:
                stats.discarded_rules += 1
                if not dry_run:
                    mark_outcome_discarded(opportunity, stale.reason, now=now)
                    session.commit()
                    log.info(
                        "pipeline.descarte_antiguedad_reanudacion",
                        opportunity_id=opportunity.id,
                        motivo=stale.reason,
                    )
                return
        stats.passed_rules += 1
        if dry_run:
            return

    # 2. Clasificación con IA (si aún no tiene fit_score).
    if assessment.fit_score is None:
        if not ai_client.is_configured():
            log.info("pipeline.ia_omitida", motivo="sin ANTHROPIC_API_KEY")
            return
        try:
            assessment, passed_ai = await classifier.classify_and_record(
                session, opportunity, now=now
            )
            session.commit()
            stats.classified += 1
        except AINotConfigured:
            return
        except AIError as exc:
            stats.errors += 1
            log.error(
                "pipeline.clasificacion_error",
                opportunity_id=opportunity.id,
                error=str(exc),
            )
            return

        if not passed_ai:
            stats.discarded_ai += 1
            return
        session.refresh(opportunity, ["outcome"])
        if opportunity.outcome is not None and opportunity.outcome.status != OutcomeStatus.NEW:
            return
    else:
        # Ya clasificada en una corrida previa: verificamos que siga cumpliendo umbrales.
        cached_out = ClassificationOutput(
            vertical=assessment.vertical,
            fit_score=assessment.fit_score,
            quality_score=assessment.quality_score or 1,
            effort_hours=assessment.effort_hours,
            red_flags=list(assessment.red_flags_json or []),
            reasoning=assessment.reasoning or "-",
        )
        passed_cached, reject_reason = classifier.passes_thresholds(opportunity, cached_out)
        if not passed_cached:
            # Persistir el descarte: si quedara en `new` se reseleccionaría en cada
            # ciclo y los reportes la omitirían.
            mark_outcome_discarded(opportunity, reject_reason, now=now)
            session.commit()
            stats.discarded_ai += 1
            return

    # 3. Generación de borrador (si aún no tiene ninguno).
    if not opportunity.drafts:
        if not ai_client.is_configured():
            return
        try:
            draft = await write_draft_for_opportunity(
                session, opportunity, ai_client, profiles=profiles
            )
            session.commit()
            stats.drafted += 1
        except AIError as exc:
            stats.errors += 1
            log.error(
                "pipeline.borrador_error",
                opportunity_id=opportunity.id,
                error=str(exc),
            )
            return
        session.refresh(opportunity, ["outcome"])
        if opportunity.outcome is not None and opportunity.outcome.status != OutcomeStatus.NEW:
            return
    else:
        draft = sorted(opportunity.drafts, key=lambda d: d.revision)[-1]

    # 4. Notificación al bot de Telegram del carril.
    if not notifier.is_configured(opp_track):
        log.info(
            "pipeline.telegram_omitido",
            track=str(opp_track),
            motivo="bot no configurado",
        )
        return

    try:
        await notifier.notify_opportunity(session, opportunity, draft, now=now)
        session.commit()
        stats.notified += 1
    except TelegramNotConfigured:
        return
    except TelegramError as exc:
        stats.errors += 1
        log.error(
            "pipeline.telegram_error",
            opportunity_id=opportunity.id,
            track=str(opp_track),
            error=str(exc),
        )
