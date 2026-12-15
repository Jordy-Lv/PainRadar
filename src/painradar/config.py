"""Configuración: variables de entorno (secretos) + perfiles.yaml (criterio)."""

from __future__ import annotations

import functools
import math
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROFILES_PATH = PROJECT_ROOT / "config" / "perfiles.yaml"


class Settings(BaseSettings):
    """Secretos y ajustes de entorno. Todo opcional: cada fase activa lo suyo."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False
    )

    # track sales
    freelancer_oauth_token: str | None = None
    freelancer_env: Literal["prod", "sandbox"] = "prod"
    imap_host: str | None = None
    imap_port: int = 993
    imap_user: str | None = None
    imap_password: str | None = None
    imap_folder: str = "INBOX"
    imap_lookback_days: int = 3
    upwork_client_id: str | None = None
    upwork_client_secret: str | None = None
    upwork_access_token: str | None = None
    upwork_refresh_token: str | None = None

    # track contrib
    github_token: str | None = None
    stackexchange_key: str | None = None
    reddit_client_id: str | None = None
    reddit_client_secret: str | None = None
    reddit_user_agent: str = "painradar/0.1"

    # ia
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-haiku-4-5-20251001"

    # dos bots: uno vende, otro ayuda
    telegram_sales_bot_token: str | None = None
    telegram_sales_chat_id: str | None = None
    telegram_contrib_bot_token: str | None = None
    telegram_contrib_chat_id: str | None = None
    telegram_poll_seconds: int = 10
    weekly_report_enabled: bool = True
    weekly_report_day: str = "sun"
    weekly_report_hour_utc: int = Field(default=20, ge=0, le=23)

    # operacion y despliegue (fase 4)
    backup_enabled: bool = True
    backup_dir: Path = Path("data/backups")
    backup_retain_count: int = Field(default=7, ge=1)
    backup_hour_utc: int = Field(default=3, ge=0, le=23)
    health_max_stale_factor: float = Field(default=3.0, ge=1.0)

    database_url: str = "sqlite:///data/painradar.db"
    mode: Literal["discovery", "live"] = "discovery"
    log_level: str = "INFO"
    profiles_path: Path = DEFAULT_PROFILES_PATH

    @property
    def freelancer_base_url(self) -> str:
        if self.freelancer_env == "sandbox":
            return "https://www.freelancer-sandbox.com/api"
        return "https://www.freelancer.com/api"


# ---------------------------------------------------------------- perfiles


class Vertical(BaseModel):
    id: str
    keywords: list[str] = Field(default_factory=list)
    angulo: str = ""
    tarifa_min_usd: float | None = None


DEFAULT_USD_RATES: dict[str, float] = {
    "USD": 1.0,
    "EUR": 1.08,
    "GBP": 1.27,
    "CAD": 0.72,
    "AUD": 0.65,
    "INR": 0.012,
    "BRL": 0.18,
    "MXN": 0.05,
    "COP": 0.00024,
    "ARS": 0.001,
}


class SalesFilters(BaseModel):
    presupuesto_min_usd: float = 0
    max_propuestas_existentes: int = 999
    paises_excluidos: list[str] = Field(default_factory=list)
    keywords_veto: list[str] = Field(default_factory=list)
    max_antiguedad_horas: float = 24
    min_fit_score: int = Field(default=3, ge=1, le=5)
    min_quality_score: int = Field(default=3, ge=1, le=5)
    tasas_usd: dict[str, float] = Field(default_factory=lambda: dict(DEFAULT_USD_RATES))

    @field_validator("tasas_usd")
    @classmethod
    def _validate_tasas_usd(cls, rates: dict[str, float]) -> dict[str, float]:
        for code, rate in rates.items():
            if not math.isfinite(rate) or rate <= 0:
                raise ValueError(f"Tasa USD inválida para {code}: {rate}")
        return rates

    def to_usd(self, amount: float, currency: str | None) -> float:
        """Convierte un importe a USD usando `tasas_usd` (o nominal si no está)."""
        converted = self.to_usd_strict(amount, currency)
        return amount if converted is None else converted

    def to_usd_strict(self, amount: float, currency: str | None) -> float | None:
        """Convierte a USD o devuelve `None` si la divisa no tiene tasa configurada."""
        if not currency:
            return amount
        code = currency.strip().upper()
        for k, rate in self.tasas_usd.items():
            if k.strip().upper() == code and rate > 0:
                return amount * rate
        return None


class ContribFilters(BaseModel):
    """El criterio aquí no es dinero: es 'puedo aportar algo real y llego a tiempo'."""

    max_antiguedad_horas: float = 12
    max_respuestas_existentes: int = 2
    solo_sin_responder: bool = True
    max_esfuerzo_horas: float = 2.0
    keywords_veto: list[str] = Field(default_factory=list)
    min_fit_score: int = Field(default=3, ge=1, le=5)
    min_quality_score: int = Field(default=3, ge=1, le=5)


class GithubTargets(BaseModel):
    labels: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    excluir_repos: list[str] = Field(default_factory=list)
    min_stars: int = 0


class StackExchangeTargets(BaseModel):
    sites: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class RedditTargets(BaseModel):
    subreddits: list[str] = Field(default_factory=list)


class ContribConfig(BaseModel):
    filtros: ContribFilters = Field(default_factory=ContribFilters)
    github: GithubTargets = Field(default_factory=GithubTargets)
    stackexchange: StackExchangeTargets = Field(default_factory=StackExchangeTargets)
    reddit: RedditTargets = Field(default_factory=RedditTargets)


class SalesConfig(BaseModel):
    filtros: SalesFilters = Field(default_factory=SalesFilters)


class Profiles(BaseModel):
    """`perfiles.yaml` completo: qué sé hacer y qué merece mi tiempo."""

    verticales: list[Vertical] = Field(default_factory=list)
    sales: SalesConfig = Field(default_factory=SalesConfig)
    contrib: ContribConfig = Field(default_factory=ContribConfig)

    def match_vertical(self, *texts: str) -> Vertical | None:
        """Primer vertical cuyas keywords aparezcan en el texto. Barato, sin IA."""
        haystack = " ".join(t.lower() for t in texts if t)
        best: tuple[int, Vertical] | None = None
        for vertical in self.verticales:
            hits = sum(1 for kw in vertical.keywords if kw.lower() in haystack)
            if hits and (best is None or hits > best[0]):
                best = (hits, vertical)
        return best[1] if best else None


def load_profiles(path: Path | None = None) -> Profiles:
    target = path or get_settings().profiles_path
    if not target.exists():
        return Profiles()
    data: dict[str, Any] = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    return Profiles.model_validate(data)


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


@functools.lru_cache(maxsize=1)
def get_profiles() -> Profiles:
    return load_profiles()
