"""Cliente HTTP ligero para Anthropic Messages API.

Sin SDK externo: una sola ruta REST (`/v1/messages`) sobre `httpx`, con backoff
respetando `Retry-After`, extracción defensiva de JSON, validación con Pydantic
y cálculo de coste por llamada.
"""

from __future__ import annotations

import asyncio
import json
import random
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from painradar.config import Settings, get_settings
from painradar.logging_setup import get_logger

log = get_logger(__name__)

ANTHROPIC_API_BASE = "https://api.anthropic.com"
MESSAGES_PATH = "/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
RETRYABLE_STATUS = {429, 500, 502, 503, 504, 529}

# Tarifas por millón de tokens (USD): (entrada, salida).
MODEL_PRICING_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-4-5-20251001": (1.00, 5.00),
    "claude-3-5-haiku-20241022": (0.80, 4.00),
    "claude-3-5-haiku-latest": (0.80, 4.00),
    "claude-3-haiku-20240307": (0.25, 1.25),
}
DEFAULT_PRICING_PER_MTOK: tuple[float, float] = (1.00, 5.00)


@dataclass(frozen=True)
class AIUsage:
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float


class AIError(RuntimeError):
    """Fallo recuperable al invocar o validar la respuesta del modelo."""

    def __init__(self, message: str, *, usage: AIUsage | None = None) -> None:
        super().__init__(message)
        self.usage = usage


class AINotConfigured(AIError):
    """Falta `ANTHROPIC_API_KEY`: el sistema sigue sin clasificar con IA."""


@dataclass(frozen=True)
class LLMCallResult[T: BaseModel]:
    parsed: T
    model: str
    cost_usd: float
    input_tokens: int
    output_tokens: int


class AnthropicClient:
    """Cliente asíncrono sobre `httpx` para llamadas JSON estructuradas."""

    max_retries: int = 3

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client
        self._owns_client = client is None

    def is_configured(self) -> bool:
        return bool(self.settings.anthropic_api_key)

    def _headers(self) -> dict[str, str]:
        headers = {
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
            "user-agent": "painradar/0.1",
        }
        if self.settings.anthropic_api_key:
            headers["x-api-key"] = self.settings.anthropic_api_key
        return headers

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=ANTHROPIC_API_BASE,
                timeout=httpx.Timeout(45.0, connect=10.0),
                headers=self._headers(),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def complete_json[T: BaseModel](
        self,
        *,
        system: str,
        user: str,
        schema: type[T],
        max_tokens: int = 800,
        temperature: float = 0.2,
    ) -> LLMCallResult[T]:
        if not self.is_configured():
            raise AINotConfigured("Falta ANTHROPIC_API_KEY en el entorno")

        payload = {
            "model": self.settings.anthropic_model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        data = await self._post_messages(payload)
        usage_info = _extract_usage(data, default_model=self.settings.anthropic_model)

        try:
            raw_text = _extract_text_blocks(data)
            json_obj = _extract_json_object(raw_text)
            parsed = schema.model_validate(json_obj)
        except ValidationError as exc:
            raise AIError(
                f"Respuesta de IA no cumple el esquema {schema.__name__}: {exc}",
                usage=usage_info,
            ) from exc
        except AIError as exc:
            if exc.usage is None:
                raise AIError(str(exc), usage=usage_info) from exc
            raise

        return LLMCallResult(
            parsed=parsed,
            model=usage_info.model,
            cost_usd=usage_info.cost_usd,
            input_tokens=usage_info.input_tokens,
            output_tokens=usage_info.output_tokens,
        )

    async def _post_messages(self, payload: dict[str, Any]) -> dict[str, Any]:
        client = await self._get_client()
        last_error: Exception | None = None

        for attempt in range(self.max_retries):
            try:
                response = await client.post(MESSAGES_PATH, json=payload)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt + 1 < self.max_retries:
                    await _sleep_backoff(attempt)
                continue

            if response.status_code in RETRYABLE_STATUS:
                retry_after = _parse_retry_after(response)
                log.warning(
                    "ia.reintento",
                    status=response.status_code,
                    attempt=attempt + 1,
                    retry_after=retry_after,
                )
                last_error = AIError(f"Anthropic HTTP {response.status_code}")
                if attempt + 1 < self.max_retries:
                    await _sleep_backoff(attempt, retry_after)
                continue

            if response.status_code >= 400:
                raise AIError(
                    f"Anthropic HTTP {response.status_code}: {response.text[:250]}"
                )

            return _parse_envelope(response)

        raise AIError(f"Anthropic agotó {self.max_retries} intentos") from last_error


def _extract_usage(data: dict[str, Any], *, default_model: str) -> AIUsage:
    model_name = str(data.get("model") or default_model)
    raw_usage = data.get("usage")
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    try:
        in_tok = int(usage.get("input_tokens") or 0)
    except (TypeError, ValueError):
        in_tok = 0
    try:
        out_tok = int(usage.get("output_tokens") or 0)
    except (TypeError, ValueError):
        out_tok = 0
    cost = estimate_cost_usd(model_name, in_tok, out_tok)
    return AIUsage(
        model=model_name,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cost_usd=cost,
    )


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = MODEL_PRICING_PER_MTOK.get(model, DEFAULT_PRICING_PER_MTOK)
    cost = (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0
    return round(cost, 6)


def _parse_envelope(response: httpx.Response) -> dict[str, Any]:
    """Decodifica y valida el sobre de Messages API; cualquier anomalía es `AIError`.

    Un 200 con cuerpo no-JSON (proxy, HTML de error, truncado) no debe escapar
    como `JSONDecodeError`: abortaría el lote entero en vez de solo esta oportunidad.
    """
    try:
        data = response.json()
    except ValueError as exc:
        raise AIError(
            f"Anthropic devolvió HTTP {response.status_code} con cuerpo no JSON: "
            f"{response.text[:200]}"
        ) from exc

    if not isinstance(data, dict):
        raise AIError("El sobre de respuesta de Anthropic debe ser un objeto JSON")
    if not isinstance(data.get("content"), list):
        raise AIError("El sobre de respuesta de Anthropic no trae una lista `content`")
    usage = data.get("usage")
    if usage is not None:
        if not isinstance(usage, dict):
            raise AIError("El campo `usage` de Anthropic debe ser un objeto")
        for key in ("input_tokens", "output_tokens"):
            value = usage.get(key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise AIError(f"El campo `usage.{key}` de Anthropic debe ser entero")
    return data


def _extract_text_blocks(data: dict[str, Any]) -> str:
    blocks = data.get("content") or []
    parts = [
        str(block.get("text", ""))
        for block in blocks
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    text = "\n".join(p for p in parts if p).strip()
    if not text:
        raise AIError("Anthropic devolvió respuesta sin bloques de texto")
    return text


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise AIError(f"No se encontró JSON válido en la respuesta: {text[:200]}") from None
        try:
            parsed = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise AIError(f"JSON malformado en respuesta de IA: {exc}") from exc

    if not isinstance(parsed, dict):
        raise AIError("La respuesta JSON de la IA debe ser un objeto")
    return parsed


def _parse_retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


MAX_RETRY_AFTER_SECONDS = 30.0


async def _sleep_backoff(attempt: int, retry_after: float | None = None) -> None:
    if retry_after is not None:
        delay = min(max(0.0, retry_after), MAX_RETRY_AFTER_SECONDS)
    else:
        delay = min(2**attempt, 15) + random.uniform(0, 0.5)
    await asyncio.sleep(delay)
