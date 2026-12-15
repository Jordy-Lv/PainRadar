# PainRadar

Radar de oportunidades en dos carriles. Detecta antes que la competencia,
clasifica con IA, redacta un borrador y te lo manda a Telegram. **Nunca
publica ni postula solo.**

| Carril | Qué busca | Dónde | Bot |
|---|---|---|---|
| `sales` | Trabajo pagado | Freelancer.com (API oficial), Workana (IMAP), Upwork (GraphQL) | Bot de ventas |
| `contrib` | Gente a la que ayudar en abierto | GitHub, Stack Exchange, Reddit | Bot de contribuciones |

Los dos carriles comparten pipeline, base de datos y verticales. Lo que
cambia es el criterio: en `sales` gana el presupuesto, en `contrib` gana la
reputación — que es justo el activo que le falta a un perfil recién creado.

## Puesta en marcha

```bash
uv sync
cp .env.example .env      # y rellena lo que tengas
uv run alembic upgrade head
uv run painradar sources  # qué fuentes están configuradas
```

Ninguna credencial es obligatoria: cada fuente sin token se salta sola, sin
tumbar el ciclo.

## Comandos

```bash
uv run painradar sources                                  # estado de las fuentes
uv run painradar profile                                  # verticales cargados
uv run painradar fetch --source freelancer --dry-run      # imprime, no escribe
uv run painradar fetch --track contrib --limit 30         # ingesta un carril entero
uv run painradar process --dry-run                        # evalúa reglas sobre lo pendiente
uv run painradar run --once                               # un ciclo completo según MODE
uv run painradar run                                      # scheduler continuo + callbacks Telegram
uv run painradar report --days 7                          # embudo y métricas por vertical
uv run painradar outcome 12 won --notes "Contrato cerrado" # registra desenlace diferido
uv run painradar health                                   # verifica BD y frescura de fuentes
uv run painradar backup                                   # copia en caliente de SQLite WAL
```

## Deploy con Docker

```bash
cp .env.example .env      # rellena tus tokens
docker compose up -d --build
docker compose logs -f
```

## Credenciales

| Variable | Dónde se saca | Carril |
|---|---|---|
| `FREELANCER_OAUTH_TOKEN` | https://accounts.freelancer.com/settings/develop | sales |
| `IMAP_HOST` / `USER` / `PASSWORD` | Buzón con alertas de proyectos de Workana | sales |
| `UPWORK_CLIENT_ID` / `_SECRET` | https://www.upwork.com/developer/keys/app | sales |
| `GITHUB_TOKEN` | Settings → Developer settings → Tokens. Sin scopes basta | contrib |
| `STACKEXCHANGE_KEY` | https://stackapps.com/apps/oauth/register — sube la cuota de 300 a 10.000/día | contrib |
| `REDDIT_CLIENT_ID` / `_SECRET` | https://www.reddit.com/prefs/apps, tipo *script* | contrib |
| `ANTHROPIC_API_KEY` | https://console.anthropic.com | fase 2 |
| `TELEGRAM_*_BOT_TOKEN` | @BotFather, **dos bots distintos** | fase 2 |

## Desarrollo

```bash
uv run pytest          # ningún test toca la red
uv run ruff check src/ tests/
uv run mypy
uv run pre-commit install
```

Las fixtures de `tests/fixtures/` están escritas siguiendo la forma
documentada de cada API. Cuando tengas credenciales, regrábalas contra
respuestas reales — es lo único que detecta un cambio de API silencioso:

```bash
uv run python scripts/record_fixtures.py --source freelancer
```

## Estructura

```
src/painradar/
├── sources/      adapters por fuente, aislados tras un Protocol
├── pipeline/     normalizar → deduplicar → guardar → filtrar → procesar
├── ai/           clasificador + redactores (ProposalWriter / ReplyWriter) con Claude Haiku
├── notify/       dos bots de Telegram + procesador de callbacks inline
├── reports.py    reportes semanales por carril y analítica de Fase 0
├── ops.py        healthcheck y backup diario en caliente (SQLite WAL)
├── models/       tablas SQLAlchemy + esquemas Pydantic
├── scheduler.py  APScheduler periódico por fuente + polling de callbacks
├── config.py     .env (secretos) + perfiles.yaml (criterio)
└── cli.py
config/perfiles.yaml   ← el único archivo que hay que tocar para cambiar el criterio
```

## Documentación viva

El comportamiento del sistema está especificado en `openspec/specs/`, y esa es
la fuente de verdad — no el código. La regla del proyecto es que la spec se
actualiza en el mismo turno que el código (ver [CLAUDE.md](CLAUDE.md)).

```bash
openspec validate --all --strict   # 5 capacidades, 24 requisitos, 39 escenarios
openspec list
```

| Capacidad | Qué garantiza |
|---|---|
| `ingesta-oportunidades` | Contrato común, dedupe, registro de resultado, aislamiento de fallos |
| `fuentes-ventas` | Datos suficientes para decidir una postulación, respeto de límites de API |
| `fuentes-contribuciones` | Prioridad a lo no respondido y **ninguna publicación automática** |
| `configuracion-criterio` | Criterio y secretos separados; arranque sin credenciales |
| `cli-operacion` | Inspección y ejecución manual |
| `filtrado-reglas` | Filtro determinista previo a la IA y caché de estrellas de GitHub |
| `clasificacion-borradores` | Clasificación con Claude Haiku y borradores versionados por carril |
| `notificacion-telegram` | Dos bots separados y actualización de `outcome` vía botones inline |
| `ejecucion-continua` | Modo `discovery` vs `live` y planificador periódico por fuente |
| `reportes-metricas` | Embudo semanal, conversión, presupuestos y rastro público por vertical |
| `operacion-despliegue` | Healthcheck de BD/fuentes y backup en caliente con rotación |

## Estado

- **Fase 1 — completa.** Ingesta funcionando, dedupe verificado y esquema migrado.
- **Fase 2 — completa.** `RuleFilter` + caché de repos de GitHub, `Classifier`,
  `ProposalWriter` y `ReplyWriter` con Claude Haiku, dos bots de Telegram con
  callbacks inline y `APScheduler` continuo.
- **Fase 3 — completa.** `WorkanaAdapter` (IMAP solo lectura), `UpworkAdapter`
  (GraphQL + OAuth2), reportes semanales por bot/CLI y cierre de outcomes diferidos.
- **Fase 4 — completa.** `painradar health`, `painradar backup` diario en caliente
  con rotación, `Dockerfile` multi-stage no-root y `docker-compose.yml`.
- **Fase 0 (descubrimiento) — activa** en cuanto haya un token. `MODE=discovery`
  captura todo sin filtrar y sin gastar en IA, y `painradar report` agrupa la
  demanda por vertical con datos reales.

## Contribuir y licencia

Lee [CONTRIBUTING.md](CONTRIBUTING.md) antes de abrir un PR. Publicado bajo
la [licencia MIT](LICENSE).
