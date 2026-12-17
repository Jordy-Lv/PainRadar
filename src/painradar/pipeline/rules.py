"""Filtrado determinista por reglas antes de gastar en IA.

Todo el criterio sale de `config/perfiles.yaml`. Lo que no pasa las reglas
recibe su fila en `assessment` (`passed_rules=False`) y su `outcome` pasa a
`discarded` con el motivo exacto, para que no se reevalúe en el siguiente ciclo
y para poder auditar qué está descartando el filtro.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy.orm import Session

from painradar.config import Profiles, Settings, get_profiles, get_settings
from painradar.logging_setup import get_logger
from painradar.models import Assessment, Opportunity, Outcome
from painradar.models.enums import OutcomeStatus, Track

log = get_logger(__name__)

GITHUB_API_BASE = "https://api.github.com"
DEFAULT_REPO_CACHE_TTL_SECONDS = 86_400


@dataclass(frozen=True)
class RuleDecision:
    """Veredicto determinista del filtro de reglas."""

    passed: bool
    vertical: str | None = None
    reason: str | None = None


class GithubRepoCache:
    """Caché en memoria con TTL para metadatos de repositorios de GitHub.

    La Search API de issues no devuelve `stargazers_count` ni admite filtrar
    por estrellas. Consultar `/repos/{owner}/{repo}` aquí, tras deduplicar y
    con caché, evita pagar una petición por cada issue del mismo repo.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
        ttl_seconds: int = DEFAULT_REPO_CACHE_TTL_SECONDS,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client
        self._owns_client = client is None
        self._ttl = timedelta(seconds=ttl_seconds)
        self._failure_ttl = min(self._ttl, timedelta(minutes=5))
        self._cache: dict[str, tuple[int | None, datetime]] = {}

    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": "painradar/0.1",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.settings.github_token:
            headers["Authorization"] = f"Bearer {self.settings.github_token}"
        return headers

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=GITHUB_API_BASE,
                timeout=httpx.Timeout(15.0, connect=10.0),
                headers=self._headers(),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    def _store_cache(
        self, key: str, value: int | None, expires_at: datetime, ref_now: datetime
    ) -> None:
        self._cache[key] = (value, expires_at)
        if len(self._cache) > 2000:
            self._cache = {k: v for k, v in self._cache.items() if ref_now < v[1]}

    async def get_stars(self, repo: str, *, now: datetime | None = None) -> int | None:
        """Devuelve las estrellas del repo o `None` si la consulta falla."""
        ref_now = now or datetime.now(tz=UTC)
        key = repo.strip().lower()
        cached = self._cache.get(key)
        if cached is not None and ref_now < cached[1]:
            return cached[0]

        client = await self._get_client()
        fail_until = ref_now + self._failure_ttl
        try:
            response = await client.get(f"/repos/{repo.strip()}")
        except httpx.HTTPError as exc:
            log.warning("github.repo_cache_error", repo=repo, error=str(exc))
            self._store_cache(key, None, fail_until, ref_now)
            return None

        if response.status_code != 200:
            log.warning(
                "github.repo_cache_http",
                repo=repo,
                status=response.status_code,
            )
            self._store_cache(key, None, fail_until, ref_now)
            return None

        try:
            data = response.json()
        except ValueError:
            log.warning("github.repo_cache_json_invalido", repo=repo)
            self._store_cache(key, None, fail_until, ref_now)
            return None
        if not isinstance(data, dict):
            log.warning("github.repo_cache_json_inesperado", repo=repo)
            self._store_cache(key, None, fail_until, ref_now)
            return None
        raw_stars = data.get("stargazers_count")
        if not isinstance(raw_stars, int):
            self._store_cache(key, None, fail_until, ref_now)
            return None

        self._store_cache(key, raw_stars, ref_now + self._ttl, ref_now)
        return raw_stars


class RuleFilter:
    """Evalúa oportunidades contra `config/perfiles.yaml` según su carril."""

    def __init__(
        self,
        profiles: Profiles | None = None,
        repo_cache: GithubRepoCache | None = None,
    ) -> None:
        self.profiles = profiles or get_profiles()
        self.repo_cache = repo_cache

    async def evaluate(
        self, opportunity: Opportunity, *, now: datetime | None = None
    ) -> RuleDecision:
        ref_now = now or datetime.now(tz=UTC)
        track = Track(opportunity.track)
        veto_list = (
            self.profiles.sales.filtros.keywords_veto
            if track == Track.SALES
            else self.profiles.contrib.filtros.keywords_veto
        )

        tags_text = " ".join(opportunity.tags_json or [])
        haystack = f"{opportunity.title} {opportunity.description} {tags_text}".lower()
        matched = self.profiles.match_vertical(
            opportunity.title, opportunity.description, tags_text
        )
        vertical_id = matched.id if matched else None

        for kw in veto_list:
            if kw.lower() in haystack:
                return RuleDecision(
                    passed=False, vertical=vertical_id, reason=f"keyword de veto: {kw}"
                )

        age_rejection = self.check_age(opportunity, now=ref_now, vertical=vertical_id)
        if age_rejection is not None:
            return age_rejection

        if self.profiles.verticales and matched is None:
            return RuleDecision(passed=False, reason="sin coincidencia con ningún vertical")

        if track == Track.SALES:
            min_rate = matched.tarifa_min_usd if matched else None
            return self._evaluate_sales(opportunity, vertical_id, matched_rate=min_rate)
        return await self._evaluate_contrib(opportunity, vertical_id, now=ref_now)

    def check_age(
        self,
        opportunity: Opportunity,
        *,
        now: datetime | None = None,
        vertical: str | None = None,
    ) -> RuleDecision | None:
        """Regla de antigüedad aislada: `None` si sigue en ventana, rechazo si no.

        Es la única regla que depende del reloj, así que el orquestador la
        revalida antes de reanudar trabajo de IA en oportunidades ya evaluadas.
        """
        ref_now = now or datetime.now(tz=UTC)
        max_age_hours = (
            self.profiles.sales.filtros.max_antiguedad_horas
            if Track(opportunity.track) == Track.SALES
            else self.profiles.contrib.filtros.max_antiguedad_horas
        )
        published = _as_utc(opportunity.published_at)
        age_hours = max(0.0, (ref_now - published).total_seconds() / 3600.0)
        if age_hours > max_age_hours:
            return RuleDecision(
                passed=False,
                vertical=vertical,
                reason=f"antigüedad ({age_hours:.1f}h) > máximo ({max_age_hours:g}h)",
            )
        return None

    def _evaluate_sales(
        self,
        opportunity: Opportunity,
        vertical_id: str | None,
        *,
        matched_rate: float | None,
    ) -> RuleDecision:
        filtros = self.profiles.sales.filtros

        if opportunity.client_country:
            excluded = {c.lower() for c in filtros.paises_excluidos}
            if opportunity.client_country.lower() in excluded:
                return RuleDecision(
                    passed=False,
                    vertical=vertical_id,
                    reason=f"país excluido: {opportunity.client_country}",
                )

        if (
            opportunity.bids_count is not None
            and opportunity.bids_count > filtros.max_propuestas_existentes
        ):
            return RuleDecision(
                passed=False,
                vertical=vertical_id,
                reason=(
                    f"propuestas existentes ({opportunity.bids_count}) "
                    f"> {filtros.max_propuestas_existentes}"
                ),
            )

        effective_budget = (
            opportunity.budget_max
            if opportunity.budget_max is not None
            else opportunity.budget_min
        )
        if effective_budget is not None:
            budget_usd = filtros.to_usd(effective_budget, opportunity.currency)
            cur_label = (
                f"{effective_budget:.0f} {opportunity.currency}"
                if opportunity.currency and opportunity.currency.upper() != "USD"
                else f"{effective_budget:.0f} USD"
            )
            if opportunity.is_hourly:
                if matched_rate is not None and budget_usd < matched_rate:
                    return RuleDecision(
                        passed=False,
                        vertical=vertical_id,
                        reason=(
                            f"tarifa horaria (~{budget_usd:.0f} USD, {cur_label}) "
                            f"< mínima ({matched_rate:.0f} USD)"
                        ),
                    )
            elif budget_usd < filtros.presupuesto_min_usd:
                return RuleDecision(
                    passed=False,
                    vertical=vertical_id,
                    reason=(
                        f"presupuesto (~{budget_usd:.0f} USD, {cur_label}) "
                        f"< mínimo ({filtros.presupuesto_min_usd:.0f} USD)"
                    ),
                )

        return RuleDecision(passed=True, vertical=vertical_id)

    async def _evaluate_contrib(
        self,
        opportunity: Opportunity,
        vertical_id: str | None,
        *,
        now: datetime,
    ) -> RuleDecision:
        filtros = self.profiles.contrib.filtros
        gh_cfg = self.profiles.contrib.github

        has_answers = bool(opportunity.is_answered) or (opportunity.engagement_count or 0) > 0
        if filtros.solo_sin_responder and has_answers:
            return RuleDecision(
                passed=False,
                vertical=vertical_id,
                reason="ya tiene respuestas",
            )

        if (
            opportunity.engagement_count is not None
            and opportunity.engagement_count > filtros.max_respuestas_existentes
        ):
            return RuleDecision(
                passed=False,
                vertical=vertical_id,
                reason=(
                    f"respuestas existentes ({opportunity.engagement_count}) "
                    f"> {filtros.max_respuestas_existentes}"
                ),
            )

        if _is_github_opportunity(opportunity) and opportunity.container:
            excluded_repos = {r.lower() for r in gh_cfg.excluir_repos}
            if opportunity.container.lower() in excluded_repos:
                return RuleDecision(
                    passed=False,
                    vertical=vertical_id,
                    reason=f"repositorio excluido: {opportunity.container}",
                )

            if gh_cfg.min_stars > 0 and self.repo_cache is not None:
                stars = await self.repo_cache.get_stars(opportunity.container, now=now)
                if stars is not None and stars < gh_cfg.min_stars:
                    return RuleDecision(
                        passed=False,
                        vertical=vertical_id,
                        reason=f"estrellas del repo ({stars}) < {gh_cfg.min_stars}",
                    )

        return RuleDecision(passed=True, vertical=vertical_id)


def record_rule_decision(
    session: Session,
    opportunity: Opportunity,
    decision: RuleDecision,
    *,
    now: datetime | None = None,
) -> Assessment:
    """Persiste el veredicto de reglas y marca `outcome` si fue descartada."""
    ref_now = now or datetime.now(tz=UTC)
    assessment = opportunity.assessment
    if assessment is None:
        assessment = Assessment(
            opportunity_id=opportunity.id,
            passed_rules=decision.passed,
            rule_reason=decision.reason,
            vertical=decision.vertical,
        )
        opportunity.assessment = assessment
        session.add(assessment)
    else:
        assessment.passed_rules = decision.passed
        assessment.rule_reason = decision.reason
        if decision.vertical is not None:
            assessment.vertical = decision.vertical

    if not decision.passed:
        session.refresh(opportunity, ["outcome"])
        if (
            opportunity.outcome is None
            or opportunity.outcome.status == OutcomeStatus.NEW
        ):
            mark_outcome_discarded(opportunity, decision.reason, now=ref_now)

    session.flush()
    return assessment


def mark_outcome_discarded(
    opportunity: Opportunity,
    reason: str | None,
    *,
    now: datetime | None = None,
) -> None:
    """Pasa `outcome` a `discarded` con motivo y fecha (crea la fila si falta)."""
    ref_now = now or datetime.now(tz=UTC)
    if opportunity.outcome is None:
        opportunity.outcome = Outcome(
            status=OutcomeStatus.DISCARDED,
            discard_reason=reason,
            updated_at=ref_now,
        )
    else:
        opportunity.outcome.status = OutcomeStatus.DISCARDED
        opportunity.outcome.discard_reason = reason
        opportunity.outcome.updated_at = ref_now


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _is_github_opportunity(opportunity: Opportunity) -> bool:
    return "github.com/" in opportunity.url.lower()
