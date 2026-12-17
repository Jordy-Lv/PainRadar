# Fase 2 — Inteligencia, borradores y los dos bots de Telegram

## Why

La Fase 1 dejó resuelta la ingesta limpia y deduplicada en los dos carriles, pero
capturar oportunidades crudas en SQLite no ahorra tiempo ni gana proyectos si el
usuario sigue teniendo que leer ruido, descartar a mano y redactar cada mensaje
desde cero.

Esta fase cierra el circuito operativo de PainRadar en modo `live`: filtra con
reglas baratas antes de gastar un céntimo en IA, evalúa con Claude Haiku lo que
sí encaja, redacta un borrador adaptado al carril y lo entrega al instante en
dos bots de Telegram separados para que el humano decida con un toque —
manteniendo intacta la regla de no postular ni publicar jamás de forma automática.

## What Changes

- **Filtro determinista por carril (`RuleFilter`)**: aplica `config/perfiles.yaml`
  antes de invocar IA (vetos, antigüedad máxima, coincidencia con vertical;
  presupuesto/tarifa mínima, propuestas máximas y países excluidos en `sales`;
  hilos sin responder, límite de respuestas, repositorios excluidos y estrellas
  mínimas con caché de repositorios de GitHub en `contrib`). Registra el
  veredicto en `assessment` y descarta en `outcome` lo que no pasa.
- **Clasificador con IA (`Classifier`)**: evalúa oportunidades con Claude Haiku
  vía HTTP asíncrono validando la salida JSON con Pydantic (`fit_score`,
  `quality_score`, `vertical`, `red_flags` en ventas y `effort_hours` en
  contribuciones para respetar `max_esfuerzo_horas`), guardando modelo y coste
  en USD.
- **Redactores por carril (`ProposalWriter` y `ReplyWriter`)**: genera propuestas
  comerciales breves (120-180 palabras con ángulo y tarifa sugerida) para
  `sales`, y respuestas técnicas concretas **sin pitch ni firma comercial** para
  `contrib`, soportando revisiones sucesivas (`revision`) en la tabla `draft`.
- **Dos bots de Telegram (`TelegramNotifier` + callbacks)**: envía cada borrador
  al bot correspondiente (`sales` o `contrib`) con teclados inline para marcar
  `applied` / `answered`, descartar, ver métricas del cliente o regenerar el
  borrador (`editMessageText`), actualizando `outcome` solo desde el `chat_id`
  autorizado.
- **Pipeline en vivo y planificador (`APScheduler`)**: conecta ingesta → filtro →
  IA → Telegram cuando `MODE=live` (manteniendo `MODE=discovery` libre de filtro
  e IA) y añade ejecución periódica por fuente más escucha de callbacks.
- **Ampliación del CLI**: añade `painradar process` (procesar oportunidades
  pendientes, con `--dry-run`) y `painradar run` (`--once` o continuo).

## Capabilities

### New Capabilities

- `filtrado-reglas`: Filtrado determinista previo a la IA gobernado por `config/perfiles.yaml`, incluyendo caché de estrellas de repositorios de GitHub y registro de descartes.
- `clasificacion-borradores`: Clasificación estructurada con Claude Haiku y redacción de borradores diferenciados por carril (`proposal` comercial vs `reply` técnico sin autopromoción), con control de revisiones y coste.
- `notificacion-telegram`: Entrega en dos bots de Telegram independientes por carril y gestión de botones inline para actualizar `outcome` y regenerar borradores.
- `ejecucion-continua`: Orquestación del pipeline según `MODE` (`discovery` vs `live`) y ejecución periódica por fuente con `APScheduler` junto al sondeo de callbacks.

### Modified Capabilities

- `cli-operacion`: Incorpora comandos para procesar oportunidades pendientes por el pipeline de inteligencia y para arrancar la ejecución continua o de ciclo único.
- `configuracion-criterio`: Añade umbrales opcionales de puntuación mínima de IA por carril en `perfiles.yaml` (con valores por defecto compatibles) y selección de modelo Anthropic por entorno.

## Impact

- Nuevos módulos en `src/painradar/`:
  - `pipeline/rules.py` (`RuleFilter`, `RuleDecision`, `GithubRepoCache`)
  - `pipeline/process.py` (orquestador reglas → clasificador → redactor → notificación)
  - `ai/client.py`, `ai/classifier.py`, `ai/writers.py`
  - `notify/telegram.py` (`TelegramNotifier` + procesador de callbacks)
  - `scheduler.py` (`AsyncIOScheduler` por fuente + polling de bots)
- Módulos modificados: `src/painradar/config.py`, `src/painradar/cli.py`, `.env.example`, `config/perfiles.yaml`.
- Sin migraciones destructivas ni nuevas dependencias pesadas: las tablas `assessment`, `draft` y `outcome` ya existen en la migración inicial, y tanto Anthropic Messages API como Telegram Bot API se consumen con `httpx` + `pydantic` (totalmente testeables en frío con `respx`).
