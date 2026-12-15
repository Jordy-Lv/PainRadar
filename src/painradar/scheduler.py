"""Planificador continuo y ejecución de ciclo completo según `MODE`.

- En `MODE=discovery`: solo ingesta y deduplica. Cero filtro, cero coste de IA,
  cero ruido en Telegram.
- En `MODE=live`: tras ingestar una fuente con elementos nuevos, corre el
  pipeline completo (reglas -> IA -> borrador -> Telegram) y sondea callbacks
  de los bots activos.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy.orm import Session

from painradar.ai.client import AnthropicClient
from painradar.config import Profiles, Settings, get_profiles, get_settings
from painradar.db import session_scope
from painradar.logging_setup import get_logger
from painradar.models.enums import Track
from painradar.notify.telegram import TelegramError, TelegramNotifier
from painradar.ops import backup_sqlite, sqlite_file_path_from_url
from painradar.pipeline.ingest import IngestResult, ingest_source
from painradar.pipeline.process import ProcessStats, process_pending_opportunities
from painradar.pipeline.rules import GithubRepoCache
from painradar.reports import (
    build_contrib_report,
    build_sales_report,
    format_contrib_report_telegram,
    format_sales_report_telegram,
)
from painradar.sources import (
    ADAPTERS,
    DEFAULT_POLL_INTERVALS,
    SourceAdapter,
    build_adapter,
)

log = get_logger(__name__)

SessionScopeFn = Callable[[], AbstractContextManager[Session]]


@dataclass
class CycleSummary:
    mode: str
    ingested: list[IngestResult] = field(default_factory=list)
    processed: ProcessStats | None = None
    callbacks_handled: int = 0


def _make_adapter(
    source_name: str, *, settings: Settings, profiles: Profiles
) -> SourceAdapter:
    cls = ADAPTERS[source_name]
    params = inspect.signature(cls).parameters
    kwargs: dict[str, object] = {"settings": settings}
    if "profiles" in params:
        kwargs["profiles"] = profiles
    return build_adapter(source_name, **kwargs)


async def poll_source_job(
    source_name: str,
    *,
    settings: Settings,
    profiles: Profiles,
    session_scope_fn: SessionScopeFn = session_scope,
    repo_cache: GithubRepoCache | None = None,
    ai_client: AnthropicClient | None = None,
    notifier: TelegramNotifier | None = None,
    track_locks: dict[Track, asyncio.Lock] | None = None,
    limit: int = 50,
) -> tuple[IngestResult, ProcessStats | None]:
    """Ejecuta un ciclo aislado para una fuente concreta."""
    adapter = _make_adapter(source_name, settings=settings, profiles=profiles)
    try:
        with session_scope_fn() as session:
            ingest_res = await ingest_source(session, adapter, limit=limit)
    finally:
        await adapter.aclose()

    proc_stats: ProcessStats | None = None
    if settings.mode == "live" and ingest_res.ok:
        lock = track_locks.get(adapter.track) if track_locks else None
        if lock is not None:
            async with lock:
                with session_scope_fn() as session:
                    proc_stats = await process_pending_opportunities(
                        session,
                        settings=settings,
                        profiles=profiles,
                        repo_cache=repo_cache,
                        ai_client=ai_client,
                        notifier=notifier,
                        track=adapter.track,
                        limit=max(limit, ingest_res.new),
                    )
        else:
            with session_scope_fn() as session:
                proc_stats = await process_pending_opportunities(
                    session,
                    settings=settings,
                    profiles=profiles,
                    repo_cache=repo_cache,
                    ai_client=ai_client,
                    notifier=notifier,
                    track=adapter.track,
                    limit=max(limit, ingest_res.new),
                )

    return ingest_res, proc_stats


def _merge_stats(target: ProcessStats, part: ProcessStats) -> None:
    target.evaluated += part.evaluated
    target.passed_rules += part.passed_rules
    target.discarded_rules += part.discarded_rules
    target.classified += part.classified
    target.discarded_ai += part.discarded_ai
    target.drafted += part.drafted
    target.notified += part.notified
    target.errors += part.errors


async def poll_telegram_callbacks_job(
    *,
    notifier: TelegramNotifier,
    session_scope_fn: SessionScopeFn = session_scope,
    ai_client: AnthropicClient | None = None,
    profiles: Profiles | None = None,
    track_locks: dict[Track, asyncio.Lock] | None = None,
) -> int:
    """Sondea actualizaciones pendientes de los dos bots sin tumbar el proceso."""
    total = 0
    for track in (Track.SALES, Track.CONTRIB):
        if not notifier.is_configured(track):
            continue
        lock = track_locks.get(track) if track_locks else None
        try:
            if lock is not None:
                async with lock:
                    total += await notifier.poll_updates_once(
                        session_scope_fn,
                        track,
                        ai_client=ai_client,
                        profiles=profiles,
                    )
            else:
                total += await notifier.poll_updates_once(
                    session_scope_fn,
                    track,
                    ai_client=ai_client,
                    profiles=profiles,
                )
        except TelegramError as exc:
            log.warning("scheduler.telegram_poll_error", track=str(track), error=str(exc))
    return total


async def send_weekly_reports_job(
    *,
    notifier: TelegramNotifier,
    session_scope_fn: SessionScopeFn = session_scope,
    profiles: Profiles | None = None,
    days: int = 7,
) -> dict[Track, int]:
    """Genera y envía el reporte semanal de cada carril a su propio bot."""
    prof = profiles or get_profiles()
    sent: dict[Track, int] = {}

    with session_scope_fn() as session:
        sales_rep = build_sales_report(session, days=days, profiles=prof)
        contrib_rep = build_contrib_report(session, days=days, profiles=prof)

    payloads = {
        Track.SALES: format_sales_report_telegram(sales_rep),
        Track.CONTRIB: format_contrib_report_telegram(contrib_rep),
    }
    for track, html_text in payloads.items():
        if not notifier.is_configured(track):
            continue
        try:
            msg_id = await notifier.send_html_message(track, html_text)
            sent[track] = msg_id
            log.info("scheduler.reporte_enviado", track=str(track), message_id=msg_id)
        except TelegramError as exc:
            log.error("scheduler.reporte_error", track=str(track), error=str(exc))

    return sent


async def run_backup_job(*, settings: Settings) -> None:
    """Ejecuta respaldo diario en caliente en hilo separado sin bloquear el loop."""
    try:
        res = await asyncio.to_thread(
            backup_sqlite,
            database_url=settings.database_url,
            output_dir=settings.backup_dir,
            retain=settings.backup_retain_count,
        )
        log.info("scheduler.backup_ok", path=str(res.path), pruned=res.pruned)
    except Exception as exc:
        log.error("scheduler.backup_error", error=str(exc))


async def run_once(
    *,
    settings: Settings | None = None,
    profiles: Profiles | None = None,
    session_scope_fn: SessionScopeFn = session_scope,
    limit: int = 50,
) -> CycleSummary:
    """Ejecuta una pasada completa sobre las fuentes configuradas y termina."""
    cfg = settings or get_settings()
    prof = profiles or get_profiles()
    summary = CycleSummary(mode=cfg.mode)

    repo_cache = GithubRepoCache(settings=cfg)
    ai_client = AnthropicClient(settings=cfg)
    notifier = TelegramNotifier(settings=cfg)
    track_locks = {Track.SALES: asyncio.Lock(), Track.CONTRIB: asyncio.Lock()}

    try:
        agg_stats = ProcessStats() if cfg.mode == "live" else None
        for name in sorted(ADAPTERS):
            adapter = _make_adapter(name, settings=cfg, profiles=prof)
            configured = adapter.is_configured()
            await adapter.aclose()
            if not configured:
                log.info("scheduler.fuente_omitida", source=name, motivo="no configurada")
                continue

            try:
                ingest_res, src_stats = await poll_source_job(
                    name,
                    settings=cfg,
                    profiles=prof,
                    session_scope_fn=session_scope_fn,
                    repo_cache=repo_cache,
                    ai_client=ai_client,
                    notifier=notifier,
                    track_locks=track_locks,
                    limit=limit,
                )
                summary.ingested.append(ingest_res)
                if agg_stats is not None and src_stats is not None:
                    _merge_stats(agg_stats, src_stats)
            except Exception as exc:
                log.error("scheduler.fuente_error", source=name, error=str(exc))
                summary.ingested.append(IngestResult(source=name, error=str(exc)))

        if cfg.mode == "live":
            with session_scope_fn() as session:
                tail_stats = await process_pending_opportunities(
                    session,
                    settings=cfg,
                    profiles=prof,
                    repo_cache=repo_cache,
                    ai_client=ai_client,
                    notifier=notifier,
                    limit=limit,
                )
            if agg_stats is not None:
                _merge_stats(agg_stats, tail_stats)
                summary.processed = agg_stats

            summary.callbacks_handled = await poll_telegram_callbacks_job(
                notifier=notifier,
                session_scope_fn=session_scope_fn,
                ai_client=ai_client,
                profiles=prof,
            )
            for tr in (Track.SALES, Track.CONTRIB):
                if notifier.is_configured(tr):
                    try:
                        await notifier.acknowledge_offset(tr)
                    except TelegramError as exc:
                        log.warning("scheduler.ack_error", track=str(tr), error=str(exc))
    finally:
        await repo_cache.aclose()
        await ai_client.aclose()
        await notifier.aclose()

    return summary


def build_scheduler(
    *,
    settings: Settings,
    profiles: Profiles,
    repo_cache: GithubRepoCache,
    ai_client: AnthropicClient,
    notifier: TelegramNotifier,
    track_locks: dict[Track, asyncio.Lock] | None = None,
    session_scope_fn: SessionScopeFn = session_scope,
    limit: int = 50,
) -> AsyncIOScheduler:
    """Construye el `AsyncIOScheduler` registrando solo las fuentes con credenciales."""
    scheduler = AsyncIOScheduler(timezone=UTC)
    locks = track_locks or {Track.SALES: asyncio.Lock(), Track.CONTRIB: asyncio.Lock()}

    for name in sorted(ADAPTERS):
        adapter = _make_adapter(name, settings=settings, profiles=profiles)
        configured = adapter.is_configured()
        if not configured:
            log.info("scheduler.fuente_omitida", source=name, motivo="no configurada")
            continue

        interval = DEFAULT_POLL_INTERVALS.get(name, 300)
        scheduler.add_job(
            poll_source_job,
            trigger="interval",
            seconds=interval,
            id=f"source:{name}",
            kwargs={
                "source_name": name,
                "settings": settings,
                "profiles": profiles,
                "session_scope_fn": session_scope_fn,
                "repo_cache": repo_cache,
                "ai_client": ai_client,
                "notifier": notifier,
                "track_locks": locks,
                "limit": limit,
            },
            max_instances=1,
            coalesce=True,
        )
        log.info("scheduler.fuente_programada", source=name, interval_s=interval)

    if any(notifier.is_configured(t) for t in (Track.SALES, Track.CONTRIB)):
        if settings.mode == "live":
            scheduler.add_job(
                poll_telegram_callbacks_job,
                trigger="interval",
                seconds=max(2, settings.telegram_poll_seconds),
                id="telegram:callbacks",
                kwargs={
                    "notifier": notifier,
                    "session_scope_fn": session_scope_fn,
                    "ai_client": ai_client,
                    "profiles": profiles,
                    "track_locks": locks,
                },
                max_instances=1,
                coalesce=True,
            )
            log.info(
                "scheduler.telegram_programado",
                interval_s=max(2, settings.telegram_poll_seconds),
            )

        if settings.weekly_report_enabled:
            scheduler.add_job(
                send_weekly_reports_job,
                trigger="cron",
                day_of_week=settings.weekly_report_day,
                hour=settings.weekly_report_hour_utc,
                minute=0,
                id="reports:weekly",
                kwargs={
                    "notifier": notifier,
                    "session_scope_fn": session_scope_fn,
                    "profiles": profiles,
                    "days": 7,
                },
                max_instances=1,
                coalesce=True,
            )
            log.info(
                "scheduler.reporte_semanal_programado",
                day=settings.weekly_report_day,
                hour_utc=settings.weekly_report_hour_utc,
            )

    if settings.backup_enabled and sqlite_file_path_from_url(settings.database_url) is not None:
        scheduler.add_job(
            run_backup_job,
            trigger="cron",
            hour=settings.backup_hour_utc,
            minute=15,
            id="ops:backup",
            kwargs={"settings": settings},
            max_instances=1,
            coalesce=True,
        )
        log.info("scheduler.backup_programado", hour_utc=settings.backup_hour_utc)

    return scheduler


async def run_forever(
    *,
    settings: Settings | None = None,
    profiles: Profiles | None = None,
    limit: int = 50,
) -> None:
    """Arranca una pasada inicial y mantiene el planificador activo."""
    cfg = settings or get_settings()
    prof = profiles or get_profiles()

    repo_cache = GithubRepoCache(settings=cfg)
    ai_client = AnthropicClient(settings=cfg)
    notifier = TelegramNotifier(settings=cfg)
    track_locks = {Track.SALES: asyncio.Lock(), Track.CONTRIB: asyncio.Lock()}

    scheduler = build_scheduler(
        settings=cfg,
        profiles=prof,
        repo_cache=repo_cache,
        ai_client=ai_client,
        notifier=notifier,
        track_locks=track_locks,
        limit=limit,
    )

    try:
        # Pasada inicial aislada antes de activar el planificador para evitar solapamientos.
        for name in sorted(ADAPTERS):
            adapter = _make_adapter(name, settings=cfg, profiles=prof)
            ok = adapter.is_configured()
            await adapter.aclose()
            if not ok:
                continue
            try:
                await poll_source_job(
                    name,
                    settings=cfg,
                    profiles=prof,
                    repo_cache=repo_cache,
                    ai_client=ai_client,
                    notifier=notifier,
                    track_locks=track_locks,
                    limit=limit,
                )
            except Exception as exc:
                log.error("scheduler.inicio_fuente_error", source=name, error=str(exc))

        if cfg.mode == "live":
            try:
                with session_scope() as session:
                    await process_pending_opportunities(
                        session,
                        settings=cfg,
                        profiles=prof,
                        repo_cache=repo_cache,
                        ai_client=ai_client,
                        notifier=notifier,
                        limit=limit,
                    )
            except Exception as exc:
                log.error("scheduler.inicio_procesado_error", error=str(exc))

        scheduler.start()
        log.info("scheduler.iniciado", mode=cfg.mode, jobs=len(scheduler.get_jobs()))
        stop_event = asyncio.Event()
        await stop_event.wait()
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)
        await repo_cache.aclose()
        await ai_client.aclose()
        await notifier.aclose()
