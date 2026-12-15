# Diseño — Fase 2

## Context

Ver `proposal.md` — Why. La Fase 1 dejó listas en el esquema SQLite (`tables.py`
y migración inicial `f2e0db8598cc`) las tablas `assessment`, `draft` y `outcome`,
así como las variables de entorno de Anthropic y de los dos bots de Telegram en
`Settings`. La restricción dominante sigue siendo la de Fase 1: el sistema debe
funcionar aunque falten credenciales (Anthropic o alguno de los dos bots) y
ningún test puede tocar la red.

## Goals / Non-Goals

**Goals**

- Filtrar en local antes de llamar a la IA para mantener el coste cercano a cero.
- Validar toda respuesta de IA contra contratos Pydantic estrictos y registrar coste y modelo.
- Entregar borradores en dos bots independientes de Telegram y cerrar el bucle hacia `outcome` con botones inline.
- Soportar ejecución sin credenciales de IA o de Telegram degradando de forma explícita y controlada.

**Non-Goals**

- Automatizar el envío de propuestas en marketplaces o la publicación de comentarios en GitHub, Stack Exchange o Reddit.
- Añadir frameworks pesados de agentes o clientes de terceros cuando una petición HTTP plana basta.
- Construir interfaz web: los botones inline de Telegram y el CLI cubren toda la operación.

## Decisions

**Consumo directo por HTTP (`httpx`) para Anthropic y Telegram en lugar de SDKs dedicados.**
El proyecto ya usa `httpx.AsyncClient` con backoff para todas las fuentes y
`respx` para aislar la red en los tests. Tanto la API Messages de Anthropic
(`/v1/messages`) como la Bot API de Telegram (`/bot<token>/sendMessage`,
`editMessageText`, `answerCallbackQuery`, `getUpdates`) son endpoints JSON
planos. Usar `httpx` evita arrastrar dos SDKs pesados (`anthropic`,
`python-telegram-bot`), mantiene `mypy --strict` limpio sin stubs externos y
permite probar todo el flujo con el mismo `respx` de la Fase 1.

**Separar clasificación (`Classifier`) y redacción (`ProposalWriter` / `ReplyWriter`) en dos llamadas.**
Clasificar todas las oportunidades que pasan reglas cuesta una fracción mínima
de tokens y descarta las de bajo encaje o esfuerzo excesivo (`effort_hours >
max_esfuerzo_horas`) *antes* de redactar el borrador. Además, separar el
redactor permite regenerar borradores desde el botón `🔄 Regenerar` de Telegram
creando una nueva fila en `draft` (`revision + 1`) sin repetir la clasificación.

**Caché en memoria con TTL para estrellas de repositorios de GitHub en `RuleFilter`.**
La Search API de issues de GitHub no devuelve `stargazers_count` ni admite
filtrar por estrellas. Consultar `/repos/{owner}/{repo}` dentro del adapter
multiplicaría llamadas antes incluso de deduplicar. Resolverlo en `RuleFilter`
tras la deduplicación y con una caché `(owner/repo -> stars)` evita llamadas
repetidas para issues del mismo repositorio y falla en abierto si GitHub
limita la cuota sin tumbar el ciclo.

**Persistencia inmediata del descarte en `assessment` y `outcome`.**
Toda oportunidad evaluada que no supere reglas o umbrales de IA recibe su fila
en `assessment` (`passed_rules=False` o puntuaciones bajas) y pasa su `outcome`
a `discarded` con `discard_reason`. Así nunca se reevalúa en ciclos siguientes
y queda trazabilidad completa para auditar si el criterio está demasiado
estricto.

**Autorización por `chat_id` en callbacks de Telegram y `getUpdates` por long-polling ligero.**
Un bot de Telegram es público por nombre de usuario: cualquiera que lo encuentre
podría enviar interacciones si no se valida el origen. El procesador de
callbacks ignora cualquier interacción cuyo `chat.id` no coincida con el
configurado para ese carril. Se usa `getUpdates` con offset en memoria en vez
de webhooks para no exigir IP pública, dominio ni TLS en un despliegue personal.

## Risks / Trade-offs

- **Respuestas de IA con JSON envuelto en bloques Markdown** → el cliente extrae
  el objeto JSON antes de validar con Pydantic y, si la estructura no cumple el
  esquema, registra error recuperable sin abortar el resto del lote.
- **Presupuesto fijo frente a tarifa por hora en `sales`** → `RuleFilter`
  compara proyectos por hora contra `tarifa_min_usd` del vertical detectado y
  proyectos a precio cerrado contra `presupuesto_min_usd`, evitando descartar
  proyectos de `$35/h` por compararlos contra un mínimo fijo de `$100`.
- **Límite de 4096 caracteres y escapado HTML en Telegram** → todo campo externo
  se escapa con `html.escape` y el cuerpo se recorta de forma segura si excede
  el máximo permitido por la API.
- **Pérdida de offset de `getUpdates` al reiniciar proceso** → Telegram solo
  retiene updates pendientes 24h y las transiciones sobre `outcome` son
  idempotentes (`applied`, `answered`, `discarded`).

## Migration Plan

No requiere migración de esquema Alembic: `assessment`, `draft` y `outcome` ya
contienen todas las columnas necesarias desde la revisión `f2e0db8598cc`. Se
añaden variables opcionales con valor por defecto en `Settings` y umbrales con
default en `config/perfiles.yaml`. Retroceder consiste en volver a `MODE=discovery`.
