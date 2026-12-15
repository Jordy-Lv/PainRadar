# Diseño — Fase 3

## Context

Ver `proposal.md` — Why. `Settings` ya declara desde la Fase 1 `imap_host`,
`imap_user`, `imap_password`, `upwork_client_id` y `upwork_client_secret`, y
`OutcomeStatus` ya contempla `replied`, `won`, `lost`, `accepted` e `ignored`.
El diseño debe mantener intacto el contrato `SourceAdapter` para que ni el
deduplicador ni el filtro ni la IA distingan si un proyecto vino de REST,
GraphQL o IMAP.

## Goals / Non-Goals

**Goals**

- Integrar Workana (IMAP) y Upwork (GraphQL) cumpliendo estrictamente `SourceAdapter` sin tocar el pipeline aguas abajo.
- Garantizar que la lectura IMAP sea no destructiva (solo lectura / `BODY.PEEK`) y no bloquee el bucle asíncrono.
- Producir métricas accionables por vertical tanto con evaluaciones de IA (`live`) como sobre datos crudos (`discovery`).
- Probar todas las fuentes y reportes al 100% en frío sin conexión de red.

**Non-Goals**

- Scraping web de Workana o Upwork fuera de canales oficiales / alertas propias (viola términos de servicio y es frágil).
- Panel web de analítica: la salida enriquecida en terminal y los resúmenes semanales en Telegram cubren la operación personal.

## Decisions

**Ampliar `SourceAdapter` con `aclose()` y usar `asyncio.to_thread` con `imaplib` estándar para Workana.**
`imaplib` y `email` vienen en la biblioteca estándar de Python 3.12 y cubren TLS,
MIME multiparte y decodificación de cabeceras RFC 2047 sin instalar librerías
IMAP asíncronas poco mantenidas. Ejecutar la lectura bloqueante en
`asyncio.to_thread` mantiene libre el event loop, e inyectar un `mailbox_fetcher`
opcional permite testear con mensajes `.eml` reales en memoria sin abrir sockets.
Abrir el buzón en `readonly=True` evita marcar como leídos correos personales del
usuario; la deduplicación corre a cargo de `dedupe.py` usando la URL canónica sin
parámetros de tracking.

**Soporte dual de credenciales OAuth2 en `UpworkAdapter`.**
La API GraphQL de Upwork exige OAuth2. Soportar tanto un `UPWORK_ACCESS_TOKEN`
directo (o renovable con `UPWORK_REFRESH_TOKEN`) como el flujo `client_credentials`
con `UPWORK_CLIENT_ID` y `UPWORK_CLIENT_SECRET` permite operar apenas Upwork
apruebe la llave sin acoplarse a un único modo de aprovisionamiento.

**Inferencia de vertical con respaldo en palabras clave para reportes de Fase 0.**
En `MODE=discovery` las oportunidades no tienen fila en `assessment`. Al generar
reportes, si `opportunity.assessment.vertical` es nulo se evalúa al vuelo
`profiles.match_vertical(...)`. Así el mismo comando `painradar report` sirve en
la Fase 0 para medir volumen y presupuesto por vertical antes de encender la IA,
y en `MODE=live` refleja el veredicto definitivo del clasificador.

**Comando `painradar outcome` para cerrar estados diferidos.**
Los botones de Telegram registran la acción inmediata (`applied`, `answered`,
`discarded`), pero que un cliente responda (`replied`), se gane el contrato
(`won`) o acepten una respuesta en Stack Overflow (`accepted`) ocurre días
después. Un subcomando directo permite actualizar ese desenlace para que las
tasas semanales de respuesta y aceptación sean reales.

## Risks / Trade-offs

- **Cambios de plantilla HTML en correos de alerta de Workana** → el parser
  combina extracción de enlaces `/job/<slug>` en HTML y texto plano con limpieza
  de etiquetas y degradación suave (si no logra extraer presupuesto, guarda la
  oportunidad con presupuesto nulo en lugar de descartarla).
- **Buzón IMAP con miles de correos antiguos** → la búsqueda IMAP acota por
  remitente (`FROM "workana"`) y ventana reciente (`SINCE`), procesando solo los
  últimos `limit` mensajes más recientes.
- **Diferencia de monedas en promedios de presupuesto** → los promedios del
  reporte agrupan importes numéricos declarados separando proyectos fijos de
  proyectos por hora para no mezclar tarifas de `$35/h` con presupuestos de `$1000`.

## Migration Plan

Sin migración Alembic: las cinco tablas actuales ya almacenan todo lo necesario.
Las nuevas variables de entorno son opcionales y cuentan con valores por defecto
seguros; si no se configuran, `workana` y `upwork` se reportan como `no` en
`painradar sources` y el scheduler las salta.
