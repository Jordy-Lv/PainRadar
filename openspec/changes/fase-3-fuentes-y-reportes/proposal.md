# Fase 3 — Fuentes de Workana y Upwork, reportes semanales y cierre de outcomes

## Why

Con un único marketplace activo en el carril de ventas (`freelancer`), el radar
depende de una sola bolsa de demanda y pierde oportunidades de clientes en
Latinoamérica (Workana) y en el mercado internacional de mayor tarifa (Upwork).
Además, sin un reporte periódico por carril y una vía cómoda para registrar
respuestas de clientes o contribuciones aceptadas días después, el registro en
`outcome` se acumula sin cerrar el bucle de aprendizaje para ajustar
`config/perfiles.yaml` con datos reales.

## What Changes

- **`WorkanaAdapter` (`sources/workana.py`)**: ingesta proyectos de alertas de
  correo de Workana mediante IMAP sobre SSL en modo solo lectura (sin alterar el
  buzón del usuario), extrayendo enlaces canónicos, presupuesto fijo/horario y
  habilidades tanto de correos individuales como de resúmenes con varios proyectos.
- **`UpworkAdapter` (`sources/upwork.py`)**: consulta proyectos recientes mediante
  la API GraphQL oficial de Upwork autenticada con OAuth2 (token directo o
  intercambio/renovación con `client_id`/`client_secret`), extrayendo tarifa o
  presupuesto, propuestas actuales y métricas de reputación/gasto del cliente.
- **Motor de reportes semanales y Fase 0 (`reports.py`)**: calcula el embudo por
  carril, coste de IA, motivos principales de descarte y desglose por vertical
  (presupuestos, propuestas y tasa de respuesta en `sales`; respuestas
  publicadas, aceptadas y concentración del rastro público en `contrib`),
  funcionando tanto en `MODE=live` como en `MODE=discovery`.
- **Entrega semanal en cada bot de Telegram y tarea en `APScheduler`**: formatea
  y envía cada reporte semanal a su bot respectivo (`sales` y `contrib`), con
  programación semanal opcional en el planificador continuo.
- **Comandos CLI `painradar report` y `painradar outcome`**: visualización en
  terminal, envío bajo demanda a Telegram (`--send-telegram`) y actualización de
  desenlaces diferidos (`replied`, `won`, `lost`, `accepted`, `ignored`).

## Capabilities

### New Capabilities

- `reportes-metricas`: Cálculo de métricas de embudo, presupuestos, tasas de conversión y concentración por vertical para ambos carriles (incluyendo modo descubrimiento) y entrega semanal a cada bot de Telegram.

### Modified Capabilities

- `fuentes-ventas`: Incorpora la obtención de proyectos de Workana mediante alertas por correo (IMAP en solo lectura) y de Upwork mediante GraphQL autenticado.
- `cli-operacion`: Añade los comandos de generación/envío de reportes (`report`) y de actualización manual de resultados diferidos (`outcome`).
- `ejecucion-continua`: Incorpora el envío periódico programado del reporte semanal a los bots configurados.

## Impact

- Nuevos módulos: `src/painradar/sources/workana.py`, `src/painradar/sources/upwork.py`, `src/painradar/reports.py`.
- Módulos modificados: `src/painradar/sources/base.py`, `src/painradar/sources/__init__.py`, `src/painradar/pipeline/ingest.py`, `src/painradar/notify/telegram.py`, `src/painradar/scheduler.py`, `src/painradar/config.py`, `src/painradar/cli.py`, `.env.example`, `README.md`.
- Cero dependencias externas nuevas: IMAP usa `imaplib` + `email` de la biblioteca estándar de Python en hilo separado (`asyncio.to_thread`) y Upwork usa `httpx`.
