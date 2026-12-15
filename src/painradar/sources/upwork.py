"""Upwork — fuente del carril de ventas mediante su API GraphQL oficial.

Soporta dos modos de autenticación OAuth2 sin tocar código:
1. Token directo (`UPWORK_ACCESS_TOKEN`), opcionalmente renovable si también se
   define `UPWORK_REFRESH_TOKEN` junto con `UPWORK_CLIENT_ID/SECRET`.
2. Intercambio `client_credentials` / `refresh_token` contra el endpoint oficial
   de OAuth2 de Upwork cuando solo se configuran `UPWORK_CLIENT_ID/SECRET`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from painradar.config import Profiles, Settings, get_profiles, get_settings
from painradar.logging_setup import get_logger
from painradar.models.enums import Track
from painradar.models.schemas import NormalizedOpportunity
from painradar.sources.base import (
    RETRYABLE_STATUS,
    HttpSourceAdapter,
    SourceError,
    SourceNotConfigured,
    _parse_retry_after,
)

log = get_logger(__name__)

API_BASE = "https://api.upwork.com"
GRAPHQL_PATH = "/graphql"
TOKEN_URL = "https://www.upwork.com/api/v3/oauth2/token"

JOB_SEARCH_QUERY = """
query MarketplaceJobs($filter: MarketplaceJobPostingsSearchFilter) {
  marketplaceJobPostingsSearch(
    marketPlaceJobFilter: $filter
    searchType: USER_JOBS_SEARCH
    sortAttributes: [{ field: RECENCY }]
  ) {
    edges {
      node {
        id
        ciphertext
        title
        description
        createdDateTime
        engagement
        totalApplicants
        amount {
          rawValue
          currency
        }
        hourlyBudgetMin {
          rawValue
          currency
        }
        hourlyBudgetMax {
          rawValue
          currency
        }
        skills {
          prettyName
        }
        client {
          verificationStatus
          totalFeedback
          totalSpent {
            rawValue
          }
          location {
            country
          }
        }
      }
    }
  }
}
""".strip()


class UpworkAdapter(HttpSourceAdapter):
    name = "upwork"
    track = Track.SALES
    base_url = API_BASE

    def __init__(
        self,
        settings: Settings | None = None,
        profiles: Profiles | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.profiles = profiles or get_profiles()
        self._token: str | None = self.settings.upwork_access_token or None
        self._refresh_token: str | None = self.settings.upwork_refresh_token or None
        self._token_expires_at: datetime | None = None
        super().__init__(client=client)

    def load_oauth_state(self, state: Any) -> None:
        """Restaura tokens OAuth2 rotados desde almacenamiento persistente."""
        if not isinstance(state, dict):
            return
        cfg_cid = self.settings.upwork_client_id or ""
        if state.get("configured_client_id", "") != cfg_cid:
            return
        cfg_rt = self.settings.upwork_refresh_token or ""
        refresh_matches = state.get("configured_refresh_token", "") == cfg_rt
        if refresh_matches and state.get("refresh_token"):
            self._refresh_token = str(state["refresh_token"])
        cfg_at = self.settings.upwork_access_token or ""
        if (
            refresh_matches
            and state.get("configured_access_token", "") == cfg_at
            and state.get("access_token")
        ):
            raw_exp = state.get("expires_at")
            if isinstance(raw_exp, str) and raw_exp:
                try:
                    exp = datetime.fromisoformat(raw_exp)
                    if exp.tzinfo is None:
                        exp = exp.replace(tzinfo=UTC)
                    if datetime.now(tz=UTC) < exp:
                        self._token = str(state["access_token"])
                        self._token_expires_at = exp
                except ValueError:
                    pass

    def export_oauth_state(self) -> dict[str, Any]:
        """Serializa el estado OAuth2 actual para persistirlo entre ejecuciones."""
        return {
            "configured_client_id": self.settings.upwork_client_id or "",
            "configured_refresh_token": self.settings.upwork_refresh_token or "",
            "configured_access_token": self.settings.upwork_access_token or "",
            "refresh_token": self._refresh_token,
            "access_token": self._token,
            "expires_at": (
                self._token_expires_at.isoformat() if self._token_expires_at else None
            ),
        }

    def is_configured(self) -> bool:
        return bool(
            self.settings.upwork_access_token
            or (self.settings.upwork_client_id and self.settings.upwork_client_secret)
        )

    def _headers(self) -> dict[str, str]:
        headers = super()._headers()
        headers["Content-Type"] = "application/json"
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    async def _ensure_token(self, *, force_refresh: bool = False) -> str:
        now = datetime.now(tz=UTC)
        if not force_refresh and self._token and (
            self._token_expires_at is None or now < self._token_expires_at
        ):
            return self._token

        if not (self.settings.upwork_client_id and self.settings.upwork_client_secret):
            raise SourceNotConfigured(
                "Faltan credenciales de Upwork (UPWORK_ACCESS_TOKEN o UPWORK_CLIENT_ID/SECRET)"
            )

        form_data: dict[str, str] = {}
        refresh_tok = getattr(self, "_refresh_token", None) or self.settings.upwork_refresh_token
        if refresh_tok:
            form_data["grant_type"] = "refresh_token"
            form_data["refresh_token"] = refresh_tok
        else:
            form_data["grant_type"] = "client_credentials"

        try:
            async with httpx.AsyncClient(timeout=20.0) as auth_client:
                response = await auth_client.post(
                    TOKEN_URL,
                    data=form_data,
                    auth=(
                        self.settings.upwork_client_id,
                        self.settings.upwork_client_secret,
                    ),
                    headers={"User-Agent": "painradar/0.1"},
                )
        except httpx.HTTPError as exc:
            raise SourceError(f"upwork: error de red al obtener token — {exc}") from exc

        if response.status_code != 200:
            raise SourceError(
                f"upwork: token HTTP {response.status_code} — {response.text[:200]}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise SourceError("upwork: respuesta OAuth2 no es JSON válido") from exc

        access_token = payload.get("access_token") if isinstance(payload, dict) else None
        if not access_token:
            raise SourceError("upwork: respuesta OAuth2 sin access_token")

        raw_exp = payload.get("expires_in", 3600)
        try:
            expires_in = int(raw_exp)
        except (TypeError, ValueError) as exc:
            raise SourceError(f"upwork: expires_in inválido: {raw_exp!r}") from exc
        if expires_in <= 0:
            raise SourceError(f"upwork: expires_in debe ser > 0: {expires_in}")
        new_expiry = now + timedelta(seconds=expires_in * 0.9)

        self._token = str(access_token)
        if payload.get("refresh_token"):
            self._refresh_token = str(payload["refresh_token"])
        self._token_expires_at = new_expiry
        await self.aclose()
        return self._token

    async def fetch(self, limit: int = 50) -> list[NormalizedOpportunity]:
        if not self.is_configured():
            raise SourceNotConfigured(
                "Faltan credenciales de Upwork (UPWORK_CLIENT_ID / UPWORK_CLIENT_SECRET)"
            )

        await self._ensure_token()
        search_expr = self._build_search_expression()
        filter_vars: dict[str, Any] = {
            "pagination_eq": {"first": min(50, max(1, limit))},
        }
        if search_expr:
            filter_vars["searchExpression_eq"] = search_expr
        variables: dict[str, Any] = {"filter": filter_vars}
        payload = await self._post_graphql(JOB_SEARCH_QUERY, variables)

        edges = (
            ((payload.get("data") or {}).get("marketplaceJobPostingsSearch") or {}).get(
                "edges"
            )
            or []
        )
        failed_edge_indices = _extract_failed_edge_indices(payload.get("errors"))
        if failed_edge_indices:
            log.warning(
                "upwork.partial_graphql_errors",
                source=self.name,
                failed_edges=sorted(failed_edge_indices),
            )
        collected: list[NormalizedOpportunity] = []
        for idx, edge in enumerate(edges):
            if idx in failed_edge_indices:
                continue
            node = edge.get("node") if isinstance(edge, dict) else None
            if not isinstance(node, dict):
                continue
            normalized = self.normalize(node)
            if normalized is not None:
                collected.append(normalized)
            if len(collected) >= limit:
                break

        log.info("fuente.fetch", source=self.name, encontrados=len(collected))
        return collected

    def _build_search_expression(self) -> str:
        keywords: list[str] = []
        for vertical in self.profiles.verticales:
            for kw in vertical.keywords[:4]:
                if kw not in keywords:
                    keywords.append(kw)
        if not keywords:
            return ""
        quoted = [f'"{kw}"' if " " in kw else kw for kw in keywords[:10]]
        return " OR ".join(quoted)

    async def _post_graphql(
        self, query: str, variables: dict[str, Any]
    ) -> dict[str, Any]:
        last_error: Exception | None = None
        refreshed_on_401 = False

        for attempt in range(self.max_retries + 1):
            client = await self._get_client()
            try:
                response = await client.post(
                    GRAPHQL_PATH, json={"query": query, "variables": variables}
                )
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt + 1 < self.max_retries:
                    await self._sleep_backoff(attempt)
                    continue
                break

            if (
                response.status_code == 401
                and not refreshed_on_401
                and self.settings.upwork_client_id
                and self.settings.upwork_client_secret
            ):
                refreshed_on_401 = True
                self._token = None
                self._token_expires_at = None
                await self._ensure_token(force_refresh=True)
                continue

            if response.status_code in RETRYABLE_STATUS:
                retry_after = _parse_retry_after(response)
                log.warning(
                    "fuente.rate_limit",
                    source=self.name,
                    status=response.status_code,
                    attempt=attempt + 1,
                    retry_after=retry_after,
                )
                last_error = SourceError(f"{self.name}: HTTP {response.status_code}")
                if attempt + 1 < self.max_retries:
                    await self._sleep_backoff(attempt, retry_after)
                    continue
                break

            if response.status_code >= 400:
                raise SourceError(
                    f"{self.name}: HTTP {response.status_code} en {GRAPHQL_PATH} — "
                    f"{response.text[:200]}"
                )

            try:
                data: Any = response.json()
            except ValueError as exc:
                raise SourceError(
                    f"{self.name}: respuesta GraphQL no es JSON válido"
                ) from exc

            if not isinstance(data, dict):
                raise SourceError(f"{self.name}: respuesta GraphQL debe ser un objeto JSON")

            search_result = (data.get("data") or {}).get("marketplaceJobPostingsSearch")
            if data.get("errors") and not search_result:
                raise SourceError(f"{self.name}: GraphQL errors — {data['errors']}")
            return data

        raise SourceError(
            f"{self.name}: agotados {self.max_retries} intentos"
        ) from last_error

    def normalize(self, raw: dict[str, Any]) -> NormalizedOpportunity | None:
        raw_id = raw.get("id")
        ciphertext = str(raw.get("ciphertext") or "").strip()
        if not raw_id and not ciphertext:
            return None

        slug = ciphertext or (
            str(raw_id) if str(raw_id).startswith("~") else f"~{raw_id}"
        )
        ext_id = str(raw_id or slug)

        engagement = str(raw.get("engagement") or "").upper()
        h_min_obj = raw.get("hourlyBudgetMin") or {}
        h_max_obj = raw.get("hourlyBudgetMax") or {}
        fixed_obj = raw.get("amount") or {}

        h_min = _as_float(h_min_obj.get("rawValue"))
        h_max = _as_float(h_max_obj.get("rawValue"))
        f_amt = _as_float(fixed_obj.get("rawValue"))

        is_hourly = (
            engagement == "HOURLY"
            or h_min is not None
            or h_max is not None
        )
        if is_hourly:
            budget_min = h_min
            budget_max = h_max if h_max is not None else h_min
            currency = (
                h_max_obj.get("currency")
                or h_min_obj.get("currency")
                or "USD"
            )
        else:
            budget_min = f_amt
            budget_max = f_amt
            currency = fixed_obj.get("currency") or ("USD" if f_amt is not None else None)

        client_info = raw.get("client") or {}
        verif = str(client_info.get("verificationStatus") or "").upper()
        payment_verified: bool | None = (
            True
            if verif == "VERIFIED"
            else (False if verif == "UNVERIFIED" else None)
        )
        spent_obj = client_info.get("totalSpent")
        spent_val = (
            _as_float(spent_obj.get("rawValue"))
            if isinstance(spent_obj, dict)
            else _as_float(spent_obj)
        )
        loc_obj = client_info.get("location") or {}

        skills = [
            str(s["prettyName"])
            for s in (raw.get("skills") or [])
            if isinstance(s, dict) and s.get("prettyName")
        ]

        return NormalizedOpportunity(
            source_name=self.name,
            track=self.track,
            external_id=ext_id,
            url=f"https://www.upwork.com/jobs/{slug}",
            title=str(raw.get("title") or "(sin título)"),
            description=str(raw.get("description") or "")[:8000],
            tags=skills,
            published_at=_parse_iso(raw.get("createdDateTime")),
            budget_min=budget_min,
            budget_max=budget_max,
            currency=str(currency) if currency else None,
            is_hourly=is_hourly,
            bids_count=_as_int(raw.get("totalApplicants")),
            client_country=(
                str(loc_obj.get("country")) if loc_obj.get("country") else None
            ),
            client_rating=_as_float(client_info.get("totalFeedback")),
            client_spend=spent_val,
            client_payment_verified=payment_verified,
            raw=raw,
        )


def _parse_iso(value: Any) -> datetime:
    if not value:
        return datetime.now(tz=UTC)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return datetime.now(tz=UTC)


def _extract_failed_edge_indices(errors: Any) -> set[int]:
    """Identifica índices de `edges` afectados por errores parciales de GraphQL."""
    failed: set[int] = set()
    if not isinstance(errors, list):
        return failed
    for err in errors:
        if not isinstance(err, dict):
            continue
        path = err.get("path")
        if (
            isinstance(path, list)
            and len(path) >= 3
            and path[0] == "marketplaceJobPostingsSearch"
            and path[1] == "edges"
            and isinstance(path[2], int)
        ):
            failed.add(path[2])
    return failed


def _as_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
