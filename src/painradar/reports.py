"""Reportes semanales por carril y analítica de demanda para Fase 0.

Sirve a los dos modos del sistema:
- En `MODE=live`: mide embudo completo, conversión (`applied -> replied -> won`
  en ventas; `answered -> accepted` en contribuciones), presupuestos por
  vertical y coste real de IA.
- En `MODE=discovery` (Fase 0): como aún no existe fila en `assessment`, infiere
  el vertical con `profiles.match_vertical(...)` para decidir verticales y
  umbrales con datos medidos en vez de intuición.
"""

from __future__ import annotations

import html
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from painradar.config import Profiles, get_profiles
from painradar.models import Opportunity, Outcome
from painradar.models.enums import OutcomeStatus, Track

SALES_SENT_STATUSES = {
    OutcomeStatus.APPLIED,
    OutcomeStatus.REPLIED,
    OutcomeStatus.WON,
    OutcomeStatus.LOST,
}
SALES_REPLY_STATUSES = {OutcomeStatus.REPLIED, OutcomeStatus.WON}
CONTRIB_PUBLISHED_STATUSES = {
    OutcomeStatus.ANSWERED,
    OutcomeStatus.ACCEPTED,
    OutcomeStatus.IGNORED,
}


@dataclass(frozen=True)
class SalesVerticalStats:
    vertical: str
    captured: int
    proposals_sent: int
    client_replies: int
    contracts_won: int
    avg_fixed_budget: float | None
    avg_hourly_rate: float | None


@dataclass(frozen=True)
class ContribVerticalStats:
    vertical: str
    captured: int
    published: int
    accepted: int
    footprint_share: float


@dataclass(frozen=True)
class SalesReport:
    days: int
    captured: int
    by_source: dict[str, int]
    passed_rules: int
    discarded: int
    notified: int
    proposals_sent: int
    client_replies: int
    contracts_won: int
    response_rate: float
    ai_cost_usd: float
    top_discard_reasons: list[tuple[str, int]] = field(default_factory=list)
    by_vertical: list[SalesVerticalStats] = field(default_factory=list)


@dataclass(frozen=True)
class ContribReport:
    days: int
    captured: int
    by_source: dict[str, int]
    passed_rules: int
    discarded: int
    notified: int
    replies_published: int
    replies_accepted: int
    acceptance_rate: float
    ai_cost_usd: float
    top_discard_reasons: list[tuple[str, int]] = field(default_factory=list)
    by_vertical: list[ContribVerticalStats] = field(default_factory=list)


def build_sales_report(
    session: Session,
    *,
    days: int = 7,
    profiles: Profiles | None = None,
    now: datetime | None = None,
) -> SalesReport:
    prof = profiles or get_profiles()
    rows = _fetch_window_opportunities(session, Track.SALES, days=days, now=now)

    by_source: Counter[str] = Counter()
    discard_reasons: Counter[str] = Counter()
    passed_rules = 0
    discarded = 0
    notified = 0
    proposals_sent = 0
    client_replies = 0
    contracts_won = 0
    ai_cost = 0.0

    vert_captured: Counter[str] = Counter()
    vert_sent: Counter[str] = Counter()
    vert_replies: Counter[str] = Counter()
    vert_won: Counter[str] = Counter()
    vert_fixed: dict[str, list[float]] = {}
    vert_hourly: dict[str, list[float]] = {}

    for opp in rows:
        by_source[opp.source.name if opp.source else "desconocida"] += 1
        vertical = _infer_vertical_id(opp, prof)
        vert_captured[vertical] += 1

        ai_cost += _opportunity_ai_cost(opp)
        if opp.assessment and opp.assessment.passed_rules:
            passed_rules += 1

        status = OutcomeStatus(opp.outcome.status) if opp.outcome else OutcomeStatus.NEW
        if status == OutcomeStatus.DISCARDED:
            discarded += 1
            reason = (
                (opp.outcome.discard_reason if opp.outcome else None)
                or (opp.assessment.rule_reason if opp.assessment else None)
                or "sin motivo"
            )
            discard_reasons[reason] += 1
        if (opp.outcome and opp.outcome.notified_at is not None) or status in (
            SALES_SENT_STATUSES | {OutcomeStatus.NOTIFIED}
        ):
            notified += 1

        if status in SALES_SENT_STATUSES:
            proposals_sent += 1
            vert_sent[vertical] += 1
        has_reply_milestone = bool(
            opp.outcome and opp.outcome.notes and "[replied]" in opp.outcome.notes
        )
        if status in SALES_REPLY_STATUSES or has_reply_milestone:
            client_replies += 1
            vert_replies[vertical] += 1
        if status == OutcomeStatus.WON:
            contracts_won += 1
            vert_won[vertical] += 1

        ref_budget = _reference_budget(opp)
        if ref_budget is not None:
            budget_usd = prof.sales.filtros.to_usd_strict(ref_budget, opp.currency)
            if budget_usd is not None:
                if opp.is_hourly:
                    vert_hourly.setdefault(vertical, []).append(budget_usd)
                else:
                    vert_fixed.setdefault(vertical, []).append(budget_usd)

    ordered_verts = _ordered_vertical_keys(prof, vert_captured)
    by_vertical = [
        SalesVerticalStats(
            vertical=vid,
            captured=vert_captured[vid],
            proposals_sent=vert_sent[vid],
            client_replies=vert_replies[vid],
            contracts_won=vert_won[vid],
            avg_fixed_budget=_mean_or_none(vert_fixed.get(vid)),
            avg_hourly_rate=_mean_or_none(vert_hourly.get(vid)),
        )
        for vid in ordered_verts
    ]

    response_rate = (
        round(client_replies / proposals_sent, 4) if proposals_sent > 0 else 0.0
    )

    return SalesReport(
        days=days,
        captured=len(rows),
        by_source=dict(sorted(by_source.items())),
        passed_rules=passed_rules,
        discarded=discarded,
        notified=notified,
        proposals_sent=proposals_sent,
        client_replies=client_replies,
        contracts_won=contracts_won,
        response_rate=response_rate,
        ai_cost_usd=round(ai_cost, 6),
        top_discard_reasons=discard_reasons.most_common(3),
        by_vertical=by_vertical,
    )


def build_contrib_report(
    session: Session,
    *,
    days: int = 7,
    profiles: Profiles | None = None,
    now: datetime | None = None,
) -> ContribReport:
    prof = profiles or get_profiles()
    rows = _fetch_window_opportunities(session, Track.CONTRIB, days=days, now=now)

    by_source: Counter[str] = Counter()
    discard_reasons: Counter[str] = Counter()
    passed_rules = 0
    discarded = 0
    notified = 0
    published = 0
    accepted = 0
    ai_cost = 0.0

    vert_captured: Counter[str] = Counter()
    vert_published: Counter[str] = Counter()
    vert_accepted: Counter[str] = Counter()

    for opp in rows:
        by_source[opp.source.name if opp.source else "desconocida"] += 1
        vertical = _infer_vertical_id(opp, prof)
        vert_captured[vertical] += 1

        ai_cost += _opportunity_ai_cost(opp)
        if opp.assessment and opp.assessment.passed_rules:
            passed_rules += 1

        status = OutcomeStatus(opp.outcome.status) if opp.outcome else OutcomeStatus.NEW
        if status == OutcomeStatus.DISCARDED:
            discarded += 1
            reason = (
                (opp.outcome.discard_reason if opp.outcome else None)
                or (opp.assessment.rule_reason if opp.assessment else None)
                or "sin motivo"
            )
            discard_reasons[reason] += 1

        if (opp.outcome and opp.outcome.notified_at is not None) or status in (
            CONTRIB_PUBLISHED_STATUSES | {OutcomeStatus.NOTIFIED}
        ):
            notified += 1

        if status in CONTRIB_PUBLISHED_STATUSES:
            published += 1
            vert_published[vertical] += 1
        if status == OutcomeStatus.ACCEPTED:
            accepted += 1
            vert_accepted[vertical] += 1

    ordered_verts = _ordered_vertical_keys(prof, vert_captured)
    by_vertical = [
        ContribVerticalStats(
            vertical=vid,
            captured=vert_captured[vid],
            published=vert_published[vid],
            accepted=vert_accepted[vid],
            footprint_share=(
                round(vert_published[vid] / published, 4) if published > 0 else 0.0
            ),
        )
        for vid in ordered_verts
    ]

    acceptance_rate = round(accepted / published, 4) if published > 0 else 0.0

    return ContribReport(
        days=days,
        captured=len(rows),
        by_source=dict(sorted(by_source.items())),
        passed_rules=passed_rules,
        discarded=discarded,
        notified=notified,
        replies_published=published,
        replies_accepted=accepted,
        acceptance_rate=acceptance_rate,
        ai_cost_usd=round(ai_cost, 6),
        top_discard_reasons=discard_reasons.most_common(3),
        by_vertical=by_vertical,
    )


def format_sales_report_telegram(report: SalesReport) -> str:
    """Resumen semanal HTML para el bot de ventas."""
    sources_str = (
        ", ".join(f"{html.escape(k)}: {v}" for k, v in report.by_source.items())
        or "ninguna"
    )
    lines = [
        f"📊 <b>Reporte semanal — Ventas ({report.days}d)</b>",
        f"📥 Capturadas: <b>{report.captured}</b> ({sources_str})",
        f"🧹 Pasaron reglas: {report.passed_rules} · Descartadas: {report.discarded}",
        f"📨 Postulaciones enviadas: <b>{report.proposals_sent}</b>",
        (
            f"💬 Respuestas: <b>{report.client_replies}</b> "
            f"({report.response_rate * 100:.1f}%) · 🏆 Ganados: <b>{report.contracts_won}</b>"
        ),
        f"🤖 Coste IA: ${report.ai_cost_usd:.4f} USD",
    ]
    if report.by_vertical:
        lines.append("\n<b>Por vertical:</b>")
        for vs in report.by_vertical:
            fixed = f"${vs.avg_fixed_budget:.0f}" if vs.avg_fixed_budget else "-"
            hourly = f"${vs.avg_hourly_rate:.0f}/h" if vs.avg_hourly_rate else "-"
            lines.append(
                f"• <b>{html.escape(vs.vertical)}</b>: {vs.captured} cap · "
                f"{vs.proposals_sent} post · {vs.client_replies} resp · "
                f"prom {fixed} ({hourly})"
            )
    return "\n".join(lines)


def format_contrib_report_telegram(report: ContribReport) -> str:
    """Resumen semanal HTML para el bot de contribuciones."""
    sources_str = (
        ", ".join(f"{html.escape(k)}: {v}" for k, v in report.by_source.items())
        or "ninguna"
    )
    lines = [
        f"🛠️ <b>Reporte semanal — Contribuciones ({report.days}d)</b>",
        f"📥 Capturadas: <b>{report.captured}</b> ({sources_str})",
        f"🧹 Pasaron reglas: {report.passed_rules} · Descartadas: {report.discarded}",
        f"✍️ Respuestas publicadas: <b>{report.replies_published}</b>",
        (
            f"✅ Aceptadas / mergeadas: <b>{report.replies_accepted}</b> "
            f"({report.acceptance_rate * 100:.1f}%)"
        ),
        f"🤖 Coste IA: ${report.ai_cost_usd:.4f} USD",
    ]
    if report.by_vertical:
        lines.append("\n<b>Rastro público por vertical:</b>")
        for vc in report.by_vertical:
            lines.append(
                f"• <b>{html.escape(vc.vertical)}</b>: {vc.published} pub "
                f"({vc.footprint_share * 100:.0f}% del rastro) · "
                f"{vc.accepted} acept · {vc.captured} cap"
            )
    return "\n".join(lines)


def update_opportunity_outcome(
    session: Session,
    opportunity_id: int,
    status: OutcomeStatus,
    *,
    notes: str | None = None,
    now: datetime | None = None,
) -> Outcome:
    """Actualiza el desenlace de una oportunidad (p. ej. `replied`, `won`, `accepted`)."""
    opp = session.execute(
        select(Opportunity).where(Opportunity.id == opportunity_id)
    ).scalar_one_or_none()
    if opp is None:
        raise LookupError(f"No existe oportunidad con id={opportunity_id}")

    ref_now = now or datetime.now(tz=UTC)
    outcome = opp.outcome
    if outcome is None:
        outcome = Outcome(
            opportunity_id=opp.id,
            status=status,
            acted_at=ref_now,
            updated_at=ref_now,
            notes=notes,
        )
        opp.outcome = outcome
        session.add(outcome)
    else:
        prev_status = OutcomeStatus(outcome.status)
        had_reply_milestone = "[replied]" in (outcome.notes or "")
        if (
            prev_status == OutcomeStatus.REPLIED
            and status == OutcomeStatus.LOST
            and not had_reply_milestone
        ):
            base_notes = (notes if notes is not None else outcome.notes) or ""
            notes = f"[replied] {base_notes}".strip()
        elif (
            had_reply_milestone
            and status != OutcomeStatus.NEW
            and notes is not None
            and "[replied]" not in notes
        ):
            notes = f"[replied] {notes}".strip()
        outcome.status = status
        if outcome.acted_at is None:
            outcome.acted_at = ref_now
        outcome.updated_at = ref_now
        if notes is not None:
            outcome.notes = notes

    session.flush()
    return outcome


def _fetch_window_opportunities(
    session: Session,
    track: Track,
    *,
    days: int,
    now: datetime | None,
) -> list[Opportunity]:
    if days < 1:
        raise ValueError("La ventana `days` debe ser >= 1")
    ref_now = now or datetime.now(tz=UTC)
    since = ref_now - timedelta(days=days)
    stmt = (
        select(Opportunity)
        .options(
            selectinload(Opportunity.source),
            selectinload(Opportunity.assessment),
            selectinload(Opportunity.drafts),
            selectinload(Opportunity.outcome),
            selectinload(Opportunity.ai_calls),
        )
        .where(Opportunity.track == track, Opportunity.fetched_at >= since)
        .order_by(Opportunity.fetched_at.desc())
    )
    return list(session.execute(stmt).scalars().all())


def _infer_vertical_id(opp: Opportunity, profiles: Profiles) -> str:
    if opp.assessment and opp.assessment.vertical:
        return opp.assessment.vertical
    matched = profiles.match_vertical(
        opp.title, opp.description, " ".join(opp.tags_json or [])
    )
    return matched.id if matched else "sin_vertical"


def _opportunity_ai_cost(opp: Opportunity) -> float:
    total = 0.0
    if opp.assessment and opp.assessment.cost_usd is not None:
        total += opp.assessment.cost_usd
    for draft in opp.drafts:
        if draft.cost_usd is not None:
            total += draft.cost_usd
    for call in opp.ai_calls:
        if not call.succeeded:
            total += call.cost_usd
    return total


def _reference_budget(opp: Opportunity) -> float | None:
    if opp.budget_min is not None and opp.budget_max is not None:
        return (opp.budget_min + opp.budget_max) / 2.0
    return opp.budget_max if opp.budget_max is not None else opp.budget_min


def _mean_or_none(values: list[float] | None) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def _ordered_vertical_keys(
    profiles: Profiles, counts: Counter[str]
) -> list[str]:
    configured = [v.id for v in profiles.verticales if counts[v.id] > 0]
    extras = sorted(k for k in counts if k not in configured and counts[k] > 0)
    return configured + extras
