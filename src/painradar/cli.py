"""Interfaz de línea de comandos de PainRadar."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from painradar.config import get_profiles, get_settings
from painradar.db import create_all, session_scope
from painradar.logging_setup import setup_logging
from painradar.models.enums import OutcomeStatus, Track
from painradar.notify.telegram import TelegramError, TelegramNotifier
from painradar.ops import backup_sqlite, check_health
from painradar.pipeline.ingest import ingest_source
from painradar.pipeline.process import process_pending_opportunities
from painradar.reports import (
    ContribReport,
    SalesReport,
    build_contrib_report,
    build_sales_report,
    format_contrib_report_telegram,
    format_sales_report_telegram,
    update_opportunity_outcome,
)
from painradar.scheduler import run_forever, run_once
from painradar.sources import ADAPTERS, build_adapter

app = typer.Typer(
    help="Radar de oportunidades: trabajo pagado (sales) y contribuciones (contrib).",
    no_args_is_help=True,
)
console = Console()


@app.callback()
def _main() -> None:
    setup_logging(get_settings().log_level)


@app.command("init-db")
def init_db() -> None:
    """Crea el esquema de la base de datos."""
    create_all()
    console.print(f"[green]Base de datos lista:[/green] {get_settings().database_url}")


@app.command("sources")
def list_sources() -> None:
    """Lista las fuentes y si tienen credenciales configuradas."""
    table = Table(title="Fuentes")
    table.add_column("Fuente")
    table.add_column("Track")
    table.add_column("Configurada")

    for name in sorted(ADAPTERS):
        adapter = build_adapter(name)
        ok = adapter.is_configured()
        table.add_row(
            name,
            str(adapter.track),
            "[green]sí[/green]" if ok else "[yellow]no[/yellow]",
        )
    console.print(table)


@app.command("fetch")
def fetch(
    source: Annotated[
        str | None, typer.Option("--source", "-s", help="Nombre de la fuente")
    ] = None,
    track: Annotated[str | None, typer.Option("--track", "-t", help="sales | contrib")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n")] = 50,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Imprime sin escribir en la base")
    ] = False,
) -> None:
    """Trae oportunidades de una fuente (o de todo un track)."""
    names = _resolve_sources(source, track)
    if not names:
        console.print("[red]Ninguna fuente coincide con el filtro.[/red]")
        raise typer.Exit(code=1)

    asyncio.run(_run_fetch(names, limit=limit, dry_run=dry_run))


async def _run_fetch(names: list[str], *, limit: int, dry_run: bool) -> None:
    for name in names:
        adapter = build_adapter(name)
        try:
            if dry_run:
                # El dry-run abre una sesión igual para no divergir del camino real,
                # pero ingest_source no escribe nada cuando dry_run=True.
                with session_scope() as session:
                    result = await ingest_source(session, adapter, limit=limit, dry_run=True)
            else:
                with session_scope() as session:
                    result = await ingest_source(session, adapter, limit=limit)
        finally:
            await adapter.aclose()

        if not result.ok:
            console.print(f"[yellow]{name}:[/yellow] {result.error}")
            continue

        console.print(
            f"[bold]{name}[/bold]: {result.fetched} traídos, "
            f"{result.new} nuevos, {result.duplicates} duplicados"
        )
        if dry_run:
            _print_items(result.items)


def _print_items(items: list) -> None:  # type: ignore[type-arg]
    table = Table(show_lines=False)
    table.add_column("Publicado", style="dim", no_wrap=True)
    table.add_column("Título", max_width=60)
    table.add_column("Presupuesto / contexto")
    table.add_column("Etiquetas", max_width=30)

    for item in items[:40]:
        context = (
            item.budget_display
            if item.track == Track.SALES
            else f"{item.container or '-'} · {item.engagement_count or 0} resp."
        )
        table.add_row(
            item.published_at.strftime("%m-%d %H:%M"),
            item.title,
            context,
            ", ".join(item.tags[:4]),
        )
    console.print(table)


@app.command("profile")
def show_profile() -> None:
    """Muestra los verticales cargados desde config/perfiles.yaml."""
    profiles = get_profiles()
    table = Table(title="Verticales")
    table.add_column("id")
    table.add_column("keywords", max_width=60)
    table.add_column("tarifa min")
    for vertical in profiles.verticales:
        table.add_row(
            vertical.id,
            ", ".join(vertical.keywords[:8]) + ("..." if len(vertical.keywords) > 8 else ""),
            f"${vertical.tarifa_min_usd:.0f}/h" if vertical.tarifa_min_usd else "-",
        )
    console.print(table)


@app.command("process")
def process_cmd(
    track: Annotated[str | None, typer.Option("--track", "-t", help="sales | contrib")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n")] = 50,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Evalúa reglas sin escribir ni llamar a IA/Telegram"),
    ] = False,
) -> None:
    """Procesa oportunidades pendientes: reglas -> IA -> borrador -> Telegram."""
    try:
        wanted_track = Track(track) if track else None
    except ValueError as exc:
        console.print(f"[red]Track inválido:[/red] {track}")
        raise typer.Exit(code=1) from exc

    with session_scope() as session:
        stats = asyncio.run(
            process_pending_opportunities(
                session,
                track=wanted_track,
                limit=limit,
                dry_run=dry_run,
            )
        )

    console.print(
        f"[bold]Procesadas:[/bold] {stats.evaluated} evaluadas · "
        f"{stats.passed_rules} pasaron reglas ({stats.discarded_rules} descartadas) · "
        f"{stats.classified} clasificadas ({stats.discarded_ai} descartadas IA) · "
        f"{stats.drafted} borradores · {stats.notified} notificadas"
    )


@app.command("run")
def run_cmd(
    once: Annotated[
        bool, typer.Option("--once", help="Corre un solo ciclo y termina")
    ] = False,
    limit: Annotated[int, typer.Option("--limit", "-n")] = 50,
) -> None:
    """Ejecuta el ciclo completo de PainRadar (continuo o una sola pasada)."""
    create_all()
    if once:
        summary = asyncio.run(run_once(limit=limit))
        total_new = sum(r.new for r in summary.ingested if r.ok)
        console.print(
            f"[bold]Ciclo ({summary.mode}):[/bold] "
            f"{len(summary.ingested)} fuentes consultadas · {total_new} oportunidades nuevas"
        )
        if summary.processed is not None:
            st = summary.processed
            console.print(
                f"[bold]Pipeline live:[/bold] {st.passed_rules} pasaron reglas · "
                f"{st.drafted} borradores · {st.notified} notificadas · "
                f"{summary.callbacks_handled} callbacks"
            )
        return

    try:
        asyncio.run(run_forever(limit=limit))
    except KeyboardInterrupt:
        console.print("[yellow]Planificador detenido.[/yellow]")


@app.command("report")
def report_cmd(
    days: Annotated[int, typer.Option("--days", "-d", help="Ventana en días")] = 7,
    track: Annotated[str | None, typer.Option("--track", "-t", help="sales | contrib")] = None,
    send_telegram: Annotated[
        bool,
        typer.Option("--send-telegram", help="Envía el resumen a los bots configurados"),
    ] = False,
) -> None:
    """Muestra el reporte de rendimiento por carril y vertical (y opcionalmente lo envía)."""
    if days < 1:
        console.print("[red]La ventana --days debe ser mayor o igual a 1.[/red]")
        raise typer.Exit(code=1)
    try:
        wanted_track = Track(track) if track else None
    except ValueError as exc:
        console.print(f"[red]Track inválido:[/red] {track}")
        raise typer.Exit(code=1) from exc

    profiles = get_profiles()
    sales_rep: SalesReport | None = None
    contrib_rep: ContribReport | None = None

    with session_scope() as session:
        if wanted_track in (None, Track.SALES):
            sales_rep = build_sales_report(session, days=days, profiles=profiles)
        if wanted_track in (None, Track.CONTRIB):
            contrib_rep = build_contrib_report(session, days=days, profiles=profiles)

    if sales_rep is not None:
        _print_sales_report(sales_rep)
    if contrib_rep is not None:
        _print_contrib_report(contrib_rep)

    if send_telegram:
        asyncio.run(_send_reports_telegram(sales_rep, contrib_rep))


async def _send_reports_telegram(
    sales_rep: SalesReport | None, contrib_rep: ContribReport | None
) -> None:
    notifier = TelegramNotifier()
    try:
        if sales_rep is not None:
            if notifier.is_configured(Track.SALES):
                try:
                    await notifier.send_html_message(
                        Track.SALES, format_sales_report_telegram(sales_rep)
                    )
                    console.print("[green]Reporte de ventas enviado a Telegram.[/green]")
                except TelegramError as exc:
                    console.print(f"[red]Error enviando reporte de ventas:[/red] {exc}")
            else:
                console.print("[yellow]Bot de ventas no configurado; envío omitido.[/yellow]")

        if contrib_rep is not None:
            if notifier.is_configured(Track.CONTRIB):
                try:
                    await notifier.send_html_message(
                        Track.CONTRIB, format_contrib_report_telegram(contrib_rep)
                    )
                    console.print("[green]Reporte de contribuciones enviado a Telegram.[/green]")
                except TelegramError as exc:
                    console.print(
                        f"[red]Error enviando reporte de contribuciones:[/red] {exc}"
                    )
            else:
                console.print(
                    "[yellow]Bot de contribuciones no configurado; envío omitido.[/yellow]"
                )
    finally:
        await notifier.aclose()


def _print_sales_report(rep: SalesReport) -> None:
    console.print(
        f"\n[bold]Ventas ({rep.days}d):[/bold] {rep.captured} capturadas · "
        f"{rep.passed_rules} pasaron reglas · {rep.proposals_sent} postuladas · "
        f"{rep.client_replies} respuestas ({rep.response_rate * 100:.1f}%) · "
        f"{rep.contracts_won} ganadas · IA ${rep.ai_cost_usd:.4f}"
    )
    table = Table(title="Ventas por vertical")
    table.add_column("Vertical")
    table.add_column("Capturadas", justify="right")
    table.add_column("Postuladas", justify="right")
    table.add_column("Respuestas", justify="right")
    table.add_column("Prom. fijo", justify="right")
    table.add_column("Prom. hora", justify="right")
    for vs in rep.by_vertical:
        table.add_row(
            vs.vertical,
            str(vs.captured),
            str(vs.proposals_sent),
            str(vs.client_replies),
            f"${vs.avg_fixed_budget:.0f}" if vs.avg_fixed_budget else "-",
            f"${vs.avg_hourly_rate:.0f}/h" if vs.avg_hourly_rate else "-",
        )
    console.print(table)


def _print_contrib_report(rep: ContribReport) -> None:
    console.print(
        f"\n[bold]Contribuciones ({rep.days}d):[/bold] {rep.captured} capturadas · "
        f"{rep.passed_rules} pasaron reglas · {rep.replies_published} publicadas · "
        f"{rep.replies_accepted} aceptadas ({rep.acceptance_rate * 100:.1f}%) · "
        f"IA ${rep.ai_cost_usd:.4f}"
    )
    table = Table(title="Rastro público por vertical")
    table.add_column("Vertical")
    table.add_column("Capturadas", justify="right")
    table.add_column("Publicadas", justify="right")
    table.add_column("Aceptadas", justify="right")
    table.add_column("% Rastro", justify="right")
    for vc in rep.by_vertical:
        table.add_row(
            vc.vertical,
            str(vc.captured),
            str(vc.published),
            str(vc.accepted),
            f"{vc.footprint_share * 100:.0f}%",
        )
    console.print(table)


@app.command("outcome")
def outcome_cmd(
    opportunity_id: Annotated[int, typer.Argument(help="ID de la oportunidad")],
    status: Annotated[
        str,
        typer.Argument(help="replied | won | lost | accepted | ignored | discarded"),
    ],
    notes: Annotated[
        str | None, typer.Option("--notes", "-m", help="Nota opcional")
    ] = None,
) -> None:
    """Actualiza el resultado diferido de una oportunidad."""
    try:
        wanted_status = OutcomeStatus(status)
    except ValueError as exc:
        valid = ", ".join(s.value for s in OutcomeStatus)
        console.print(f"[red]Estado inválido:[/red] {status}. Válidos: {valid}")
        raise typer.Exit(code=1) from exc

    try:
        with session_scope() as session:
            updated = update_opportunity_outcome(
                session, opportunity_id, wanted_status, notes=notes
            )
    except LookupError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Outcome actualizado:[/green] oportunidad #{opportunity_id} -> {updated.status}"
    )


@app.command("health")
def health_cmd(
    max_stale_factor: Annotated[
        float | None,
        typer.Option("--max-stale-factor", help="Multiplicador sobre el intervalo de sondeo"),
    ] = None,
) -> None:
    """Verifica BD, esquema y frescura de fuentes (exit 0 sano, 1 degradado)."""
    try:
        with session_scope() as session:
            report = check_health(session, max_stale_factor=max_stale_factor)
    except Exception as exc:
        console.print(f"[red]Error al verificar salud:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    table = Table(title=f"Salud del sistema ({'OK' if report.healthy else 'DEGRADADO'})")
    table.add_column("Fuente")
    table.add_column("Estado")
    table.add_column("Último éxito")
    for src in report.sources:
        age = f"{src.age_seconds:.0f}s" if src.age_seconds is not None else "-"
        table.add_row(src.name, src.status, age)
    if report.sources:
        console.print(table)

    if not report.healthy:
        console.print(f"[red]Estado degradado:[/red] {report.detail}")
        raise typer.Exit(code=1)
    console.print("[green]Sistema sano.[/green]")


@app.command("backup")
def backup_cmd(
    output_dir: Annotated[
        Path | None,
        typer.Option("--output-dir", "-o", help="Directorio destino de copias"),
    ] = None,
    retain: Annotated[
        int | None,
        typer.Option("--retain", "-r", help="Número de copias recientes a conservar"),
    ] = None,
) -> None:
    """Crea una copia de seguridad en caliente de SQLite WAL y aplica rotación."""
    try:
        res = backup_sqlite(output_dir=output_dir, retain=retain)
    except (ValueError, FileNotFoundError, sqlite3.Error, OSError) as exc:
        console.print(f"[red]Error de respaldo:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Respaldo creado:[/green] {res.path} "
        f"({res.size_bytes} bytes, {res.pruned} antiguos eliminados)"
    )


def _resolve_sources(source: str | None, track: str | None) -> list[str]:
    if source:
        return [source] if source in ADAPTERS else []
    if track:
        wanted = Track(track)
        return [name for name, cls in ADAPTERS.items() if cls.track == wanted]
    return sorted(ADAPTERS)


if __name__ == "__main__":
    app()
