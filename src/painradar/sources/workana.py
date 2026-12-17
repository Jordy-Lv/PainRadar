"""Workana vía alertas por correo IMAP — carril de ventas.

Workana no ofrece API pública de búsqueda de proyectos, pero envía alertas
inmediatas por correo. Este adapter lee esas alertas por IMAP sobre TLS en modo
estrictamente **solo lectura** (`readonly=True` + `BODY.PEEK[]`): jamás marca
como leídos, mueve ni borra correos del buzón del usuario. La deduplicación
corre a cargo de `dedupe.py` sobre la URL canónica limpia de parámetros UTM.
"""

from __future__ import annotations

import asyncio
import contextlib
import email
import html
import imaplib
import re
import ssl
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime

from painradar.config import Settings, get_settings
from painradar.logging_setup import get_logger
from painradar.models.enums import Track
from painradar.models.schemas import NormalizedOpportunity
from painradar.sources.base import SourceError, SourceNotConfigured

log = get_logger(__name__)

_IMAP_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

MAX_EMAIL_BODY_CHARS = 150_000

_ANCHOR_JOB_RE = re.compile(
    r'<a\b[^<>]{0,400}?href=["\']https?://(?:www\.)?workana\.com/(?:[a-z]{2}/)?job/'
    r'([a-zA-Z0-9_-]+)(?:\?[^"\']*)?["\'][^<>]{0,400}?>((?:(?!<a\b).){0,1500}?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_PLAIN_JOB_RE = re.compile(
    r"https?://(?:www\.)?workana\.com/(?:[a-z]{2}/)?job/([a-zA-Z0-9_-]+)",
    re.IGNORECASE,
)
_BLOCK_END_RE = re.compile(r"</(?:p|div|li|tr|h[1-6])>|<br\s*/?>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_RANGE_BUDGET_RE = re.compile(
    r"(?:USD|US\$|\$)\s*([\d.,]+)\s*(?:-|–|a|to)\s*(?:USD|US\$|\$)?\s*([\d.,]+)"
    r"(\s*/\s*h(?:ora|our)?|\s*por\s+hora|\s*hourly)?",
    re.IGNORECASE,
)
_UNDER_BUDGET_RE = re.compile(
    r"(?:menos\s+de|less\s+than)\s*(?:USD|US\$|\$)\s*([\d.,]+)",
    re.IGNORECASE,
)
_OVER_BUDGET_RE = re.compile(
    r"(?:m[aá]s\s+de|more\s+than|over)\s*(?:USD|US\$|\$)\s*([\d.,]+)",
    re.IGNORECASE,
)
_HOURLY_SINGLE_RE = re.compile(
    r"(?:por\s+hora|hourly)?\s*(?:USD|US\$|\$)\s*([\d.,]+)\s*(?:/\s*h(?:ora|our)?|por\s+hora)",
    re.IGNORECASE,
)
_SKILLS_RE = re.compile(
    r"(?:habilidades|skills|categor[ií]as)\s*:\s*([^\n\r<]{2,200})",
    re.IGNORECASE,
)
_COUNTRY_RE = re.compile(
    r"(?:pa[ií]s|country)\s*:\s*([A-Za-zÁÉÍÓÚáéíóúÑñ'-]+(?:\s+[A-Za-zÁÉÍÓÚáéíóúÑñ'-]+){0,2})"
    r"(?=\s*(?:[\n\r·|,.]|habilidades|skills|propuestas|presupuesto|$))",
    re.IGNORECASE,
)
_BIDS_RE = re.compile(
    r"(?:propuestas|proposals|bids)\s*:\s*(\d+)",
    re.IGNORECASE,
)

MailboxFetcher = Callable[[int], list[bytes]]


class WorkanaAdapter:
    """Lee correos de alerta de Workana por IMAP sin tocar el estado del buzón."""

    name: str = "workana"
    track: Track = Track.SALES

    def __init__(
        self,
        settings: Settings | None = None,
        mailbox_fetcher: MailboxFetcher | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._mailbox_fetcher = mailbox_fetcher

    def is_configured(self) -> bool:
        return bool(
            self.settings.imap_host
            and self.settings.imap_user
            and self.settings.imap_password
        )

    async def aclose(self) -> None:
        return None

    async def fetch(self, limit: int = 50) -> list[NormalizedOpportunity]:
        if not self.is_configured() and self._mailbox_fetcher is None:
            raise SourceNotConfigured(
                "Faltan IMAP_HOST / IMAP_USER / IMAP_PASSWORD para alertas de Workana"
            )

        fetcher = self._mailbox_fetcher or self._fetch_imap_sync
        try:
            collected = await asyncio.to_thread(self._fetch_and_parse_sync, fetcher, limit)
        except SourceError:
            raise
        except Exception as exc:
            raise SourceError(f"workana IMAP error: {exc}") from exc

        log.info(
            "fuente.fetch",
            source=self.name,
            encontrados=len(collected),
        )
        return list(collected.values())[:limit]

    def _fetch_and_parse_sync(
        self, fetcher: MailboxFetcher, limit: int
    ) -> dict[str, NormalizedOpportunity]:
        raw_messages = fetcher(limit)
        collected: dict[str, NormalizedOpportunity] = {}
        for raw_msg in raw_messages:
            try:
                parsed = self.parse_email_bytes(raw_msg)
            except Exception as exc:
                log.warning("workana.correo_malformado", error=str(exc))
                continue
            for opp in parsed:
                # Llegan del más reciente al más antiguo: conservamos la primera ocurrencia.
                collected.setdefault(opp.external_id, opp)
                if len(collected) >= limit:
                    return collected
        return collected

    def _fetch_imap_sync(self, limit: int) -> list[bytes]:
        host = self.settings.imap_host or ""
        user = self.settings.imap_user or ""
        password = self.settings.imap_password or ""
        since_dt = datetime.now(tz=UTC) - timedelta(
            days=max(1, self.settings.imap_lookback_days)
        )
        imap_date = (
            f"{since_dt.day:02d}-{_IMAP_MONTHS[since_dt.month - 1]}-{since_dt.year}"
        )

        try:
            conn = imaplib.IMAP4_SSL(
                host,
                self.settings.imap_port,
                ssl_context=ssl.create_default_context(),
                timeout=20.0,
            )
        except OSError as exc:
            raise SourceError(f"workana no pudo conectar a {host}: {exc}") from exc

        messages: list[bytes] = []
        try:
            conn.login(user, password)
            folder = self.settings.imap_folder.strip()
            if " " in folder and not (folder.startswith('"') and folder.endswith('"')):
                folder = f'"{folder}"'
            status, _ = conn.select(folder, readonly=True)
            if status != "OK":
                raise SourceError(
                    f"workana no pudo abrir carpeta {self.settings.imap_folder}"
                )

            status, data = conn.search(
                None, f'(FROM "workana" SINCE {imap_date})'
            )
            if status != "OK":
                raise SourceError(f"workana fallo SEARCH IMAP: {status}")
            if not data or not data[0]:
                return []

            msg_ids = data[0].split()
            for msg_id in reversed(msg_ids[-limit:]):
                f_status, msg_data = conn.fetch(msg_id, "(BODY.PEEK[])")
                if f_status != "OK":
                    raise SourceError(f"workana fallo FETCH IMAP: {f_status}")
                if not msg_data:
                    continue
                for part in msg_data:
                    if isinstance(part, tuple) and isinstance(part[1], bytes):
                        messages.append(part[1])
        except imaplib.IMAP4.error as exc:
            raise SourceError(f"workana fallo IMAP: {exc}") from exc
        finally:
            with contextlib.suppress(Exception):
                conn.logout()

        return messages

    def parse_email_bytes(self, raw_bytes: bytes) -> list[NormalizedOpportunity]:
        """Extrae uno o varios proyectos de un mensaje RFC822 de Workana."""
        msg = email.message_from_bytes(raw_bytes)
        subject = _decode_mime_header(msg.get("Subject"))
        published_at = _parse_email_date(msg.get("Date"))
        html_body, text_body = _extract_bodies(msg)

        items: dict[str, NormalizedOpportunity] = {}

        if html_body:
            bounded_html = html_body[:MAX_EMAIL_BODY_CHARS]
            matches = list(_ANCHOR_JOB_RE.finditer(bounded_html))
            for idx, match in enumerate(matches):
                slug = match.group(1).strip()
                anchor_title = _clean_text(match.group(2))
                # Ignora enlaces secundarios como "Ver proyecto" si ya capturamos el slug.
                if slug in items:
                    continue
                next_pos = min(len(bounded_html), match.end() + 1800)
                for later in matches[idx + 1 :]:
                    if later.group(1).strip() != slug:
                        next_pos = later.start()
                        break
                snippet = _clean_text(bounded_html[match.end() : next_pos])
                title = (
                    anchor_title
                    if anchor_title and not _is_generic_cta(anchor_title)
                    else (_clean_subject(subject) or slug.replace("-", " ").title())
                )
                items[slug] = self._build_opportunity(
                    slug=slug,
                    title=title,
                    snippet=snippet,
                    published_at=published_at,
                    subject=subject,
                )

        if not items and text_body:
            bounded_text = text_body[:MAX_EMAIL_BODY_CHARS]
            plain_matches = list(_PLAIN_JOB_RE.finditer(bounded_text))
            is_digest = len(plain_matches) > 1
            for idx, match in enumerate(plain_matches):
                slug = match.group(1).strip()
                if slug in items:
                    continue
                prev_end = plain_matches[idx - 1].end() if idx > 0 else 0
                # En digests, los metadatos de cada proyecto van tras su propia URL;
                # retroceder antes de la URL arrastraría presupuesto/skills del proyecto previo.
                start_ctx = match.end() if is_digest else max(prev_end, match.start() - 250)
                end_ctx = (
                    plain_matches[idx + 1].start()
                    if idx + 1 < len(plain_matches)
                    else min(len(bounded_text), match.end() + 1200)
                )
                raw_lines = bounded_text[start_ctx:end_ctx].splitlines()
                clean_lines = [" ".join(ln.split()) for ln in raw_lines if ln.strip()]
                snippet = "\n".join(clean_lines)
                slug_title = slug.replace("-", " ").title()
                title = (
                    slug_title
                    if is_digest
                    else (_clean_subject(subject) or slug_title)
                )
                items[slug] = self._build_opportunity(
                    slug=slug,
                    title=title,
                    snippet=snippet,
                    published_at=published_at,
                    subject=subject,
                )

        return list(items.values())

    def _build_opportunity(
        self,
        *,
        slug: str,
        title: str,
        snippet: str,
        published_at: datetime,
        subject: str,
    ) -> NormalizedOpportunity:
        b_min, b_max, is_hourly = _parse_budget(snippet)
        tags = _parse_skills(snippet)
        country_match = _COUNTRY_RE.search(snippet)
        bids_match = _BIDS_RE.search(snippet)

        return NormalizedOpportunity(
            source_name=self.name,
            track=self.track,
            external_id=slug,
            url=f"https://www.workana.com/job/{slug}",
            title=title[:500],
            description=snippet[:4000],
            tags=tags,
            published_at=published_at,
            budget_min=b_min,
            budget_max=b_max,
            currency="USD" if (b_min is not None or b_max is not None) else None,
            is_hourly=is_hourly,
            bids_count=int(bids_match.group(1)) if bids_match else None,
            client_country=country_match.group(1).strip() if country_match else None,
            raw={"subject": subject, "slug": slug, "snippet": snippet[:2000]},
        )


def _decode_safe(payload: bytes, charset: str | None) -> str:
    try:
        return payload.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _decode_mime_header(raw_header: str | None) -> str:
    if not raw_header:
        return ""
    chunks: list[str] = []
    for part, enc in decode_header(raw_header):
        if isinstance(part, bytes):
            chunks.append(_decode_safe(part, enc))
        else:
            chunks.append(str(part))
    return "".join(chunks).strip()


def _parse_email_date(raw_date: str | None) -> datetime:
    if not raw_date:
        return datetime.now(tz=UTC)
    try:
        dt = parsedate_to_datetime(raw_date)
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except (TypeError, ValueError):
        return datetime.now(tz=UTC)


def _extract_bodies(msg: Message) -> tuple[str, str]:
    html_parts: list[str] = []
    text_parts: list[str] = []

    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        ctype = part.get_content_type()
        if part.get_content_disposition() == "attachment":
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue
        charset = part.get_content_charset() or "utf-8"
        decoded = _decode_safe(payload, charset)
        if ctype == "text/html":
            html_parts.append(decoded)
        elif ctype == "text/plain":
            text_parts.append(decoded)

    return "\n".join(html_parts), "\n".join(text_parts)


def _clean_text(raw_html: str) -> str:
    with_breaks = _BLOCK_END_RE.sub("\n", raw_html)
    unescaped = html.unescape(_TAG_RE.sub(" ", with_breaks))
    lines = [" ".join(line.split()) for line in unescaped.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _is_generic_cta(text: str) -> bool:
    lowered = text.strip().lower()
    return lowered in {
        "ver proyecto",
        "enviar propuesta",
        "postular",
        "view project",
        "apply now",
    }


def _clean_subject(subject: str) -> str:
    cleaned = re.sub(
        r"^(?:workana\s*[-:|]\s*|nuevo\s+proyecto\s*[-:|]\s*)+",
        "",
        subject,
        flags=re.IGNORECASE,
    ).strip()
    return cleaned


def _parse_number(raw: str) -> float | None:
    token = raw.strip()
    if not token:
        return None
    if "," in token and "." in token:
        if token.rfind(".") > token.rfind(","):
            token = token.replace(",", "")
        else:
            token = token.replace(".", "").replace(",", ".")
    # Soporta miles con punto (1.000) o coma (1,000) cuando hay 3 dígitos finales.
    elif re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", token):
        token = token.replace(".", "").replace(",", "")
    else:
        token = token.replace(",", ".")
    try:
        return float(token)
    except ValueError:
        return None


_SINGLE_FIXED_BUDGET_RE = re.compile(
    r"(?:presupuesto|budget)\s*:?\s*(?:USD|US\$|\$)\s*([\d.,]+)",
    re.IGNORECASE,
)


def _parse_budget(text: str) -> tuple[float | None, float | None, bool | None]:
    m_range = _RANGE_BUDGET_RE.search(text)
    if m_range:
        low = _parse_number(m_range.group(1))
        high = _parse_number(m_range.group(2))
        hourly = bool(m_range.group(3))
        return low, high, hourly

    m_hourly = _HOURLY_SINGLE_RE.search(text)
    if m_hourly:
        rate = _parse_number(m_hourly.group(1))
        return rate, rate, True

    m_under = _UNDER_BUDGET_RE.search(text)
    if m_under:
        return 0.0, _parse_number(m_under.group(1)), False

    m_over = _OVER_BUDGET_RE.search(text)
    if m_over:
        return _parse_number(m_over.group(1)), None, False

    m_single = _SINGLE_FIXED_BUDGET_RE.search(text)
    if m_single:
        amt = _parse_number(m_single.group(1))
        return amt, amt, False

    return None, None, None


def _parse_skills(text: str) -> list[str]:
    match = _SKILLS_RE.search(text)
    if not match:
        return []
    raw_list = match.group(1).split(".")[0]
    skills = [s.strip() for s in re.split(r"[,;|]", raw_list) if s.strip()]
    return skills[:12]
