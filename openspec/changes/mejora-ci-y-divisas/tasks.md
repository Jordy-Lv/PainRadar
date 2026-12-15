# Tareas — Pulido CI y divisas

- [x] 1.1 Añadir `tasas_usd` en `SalesFilters` (`config.py`) y `config/perfiles.yaml`, verificando carga y validación
- [x] 1.2 Convertir presupuesto y tarifa horaria a USD en `RuleFilter._evaluate_sales` (`rules.py`) cuando la moneda esté en `tasas_usd`, añadiendo tests en `tests/test_rules.py` y `tests/test_config.py`
- [x] 1.3 Añadir `.github/workflows/ci.yml` ejecutando `ruff`, `mypy`, `pytest` y `openspec validate --all --strict`
- [x] 1.4 Sincronizar specs en `openspec/specs/` y correr validación completa (`ruff`, `mypy`, `pytest`, `openspec validate --all --strict` y `docker build` si hay daemon activo)
