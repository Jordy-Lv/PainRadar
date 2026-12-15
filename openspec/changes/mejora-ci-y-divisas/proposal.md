# Pulido — Normalización de divisas en reglas y CI automatizado

## Why

En el carril de ventas, Freelancer.com devuelve proyectos en múltiples
monedas (`USD`, `EUR`, `INR`, `AUD`, etc.). Comparar el importe nominal contra
`presupuesto_min_usd` o `tarifa_min_usd` deja pasar proyectos de `500 INR`
(~$6 USD) como si fueran `$500 USD`, consumiendo tokens de IA y ruido en
Telegram. Además, el proyecto carece de un flujo de integración continua que
ejecute `ruff`, `mypy`, `pytest` y `openspec validate --all --strict` en cada
Pull Request.

## What Changes

- **Normalización de divisas en `RuleFilter` (`sales`)**: convierte el importe
  efectivo de la oportunidad a USD usando `tasas_usd` configuradas en
  `config/perfiles.yaml` antes de comparar contra `presupuesto_min_usd` o
  `tarifa_min_usd`.
- **Tabla `tasas_usd` configurable en `SalesFilters` (`config.py` + `perfiles.yaml`)**:
  permite ajustar o añadir monedas sin tocar código, manteniendo valores por
  defecto razonables.
- **Workflow de GitHub Actions (`.github/workflows/ci.yml`)**: ejecuta
  automáticamente `ruff`, `mypy --strict`, `pytest` y `openspec validate --all --strict`
  en cada `push` a `main` y cada `pull_request`.

## Capabilities

### Modified Capabilities

- `filtrado-reglas`: El filtro de ventas normaliza presupuestos y tarifas a USD antes de aplicar los umbrales económicos cuando la moneda está configurada.
- `configuracion-criterio`: `sales.filtros` admite un mapa `tasas_usd` de conversión aproximada por código ISO de moneda.

## Impact

- Modifica `src/painradar/config.py`, `src/painradar/pipeline/rules.py`, `config/perfiles.yaml`, `tests/test_rules.py`, `tests/test_config.py`.
- Añade `.github/workflows/ci.yml`.
- Actualiza `openspec/specs/filtrado-reglas/spec.md` y `openspec/specs/configuracion-criterio/spec.md`.
