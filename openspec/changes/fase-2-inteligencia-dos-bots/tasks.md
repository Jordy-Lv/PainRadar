# Tareas — Fase 2

## 1. Configuración y umbrales

- [x] 1.1 Añadir modelo Anthropic configurable en `Settings` y umbrales mínimos `min_fit_score` / `min_quality_score` en `SalesFilters` y `ContribFilters`, verificando con tests de carga de `config/perfiles.yaml` y `.env.example`

## 2. Filtrado por reglas y caché de repositorios

- [x] 2.1 Implementar `GithubRepoCache` con TTL en memoria sobre `httpx`, verificando con `respx` que dos issues del mismo repositorio disparan una sola petición HTTP y que un fallo HTTP no tumba el ciclo
- [x] 2.2 Implementar `RuleFilter` para ambos carriles (vetos, antigüedad, vertical, presupuesto fijo vs tarifa por hora, competencia, países excluidos, respuestas existentes y estrellas mínimas), verificando con tests unitarios cada causa de descarte y la actualización de `assessment` y `outcome`

## 3. Clasificación y redacción con IA

- [x] 3.1 Implementar cliente HTTP asíncrono para Anthropic Messages API con extracción robusta de JSON, validación Pydantic y cálculo de `cost_usd`, verificando con `respx` reintentos y degradación sin `ANTHROPIC_API_KEY`
- [x] 3.2 Implementar `Classifier` y puertas de umbral (`min_fit_score`, `min_quality_score` y `max_esfuerzo_horas` en `contrib`), verificando que persiste `Assessment` y descarta en `Outcome` lo que supera el esfuerzo o no alcanza umbral
- [x] 3.3 Implementar `ProposalWriter` (`sales`) y `ReplyWriter` (`contrib`, sin pitch ni firma comercial) con soporte de regeneración (`revision + 1`), verificando que crea filas `Draft` versionadas sin sobrescribir las previas

## 4. Dos bots de Telegram y callbacks

- [x] 4.1 Implementar `TelegramNotifier` parametrizado por carril (`sales` y `contrib`) con escapado HTML y teclados inline diferenciados, verificando con `respx` el formato, los botones y el paso de `Outcome` a `notified`
- [x] 4.2 Implementar procesador de callbacks (`applied`, `answered`, `discarded`, `client`, `regen`) y sondeo `getUpdates` validando `chat_id` autorizado, verificando con tests que rechaza chats ajenos, actualiza `Outcome` y edita el mensaje al regenerar

## 5. Orquestación, planificador y CLI

- [x] 5.1 Implementar `process_opportunities` encadenando reglas → IA → Telegram y conectarlo al modo `MODE=live` manteniendo `MODE=discovery` sin filtro ni IA, verificando ambos modos end-to-end en base en memoria
- [x] 5.2 Implementar `scheduler.py` con `AsyncIOScheduler` por fuente e integración de sondeo de callbacks de Telegram, verificando que omite fuentes sin credenciales y aísla errores por ciclo
- [x] 5.3 Añadir comandos `painradar process` y `painradar run` (`--once` y continuo) en `cli.py`, verificando su ejecución con `typer.testing.CliRunner`

## 6. Especificaciones y validación final

- [x] 6.1 Sincronizar los deltas de especificaciones hacia `openspec/specs/` y actualizar `README.md`, verificando `openspec validate --all --strict`
- [x] 6.2 Ejecutar verificación completa (`uv run ruff check`, `uv run mypy`, `uv run pytest`, `openspec validate --all --strict`) confirmando cero errores y cero acceso a red
