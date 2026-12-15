# Diseño — Normalización de divisas y CI

## Context

Ver `proposal.md` — Why.

## Decisions

**Tabla estática configurable en `config/perfiles.yaml` en lugar de API de tipos de cambio.**
PainRadar no necesita precisión bancaria ni otra dependencia/API externa que
pueda fallar o limitar peticiones. Una tabla aproximada `tasas_usd` en
`perfiles.yaml` (p. ej. `INR: 0.012`, `EUR: 1.08`, `COP: 0.00024`) basta para
filtrar basura evidente antes de la IA y cumple el invariante de que todo el
criterio viva en `perfiles.yaml`. Si llega una moneda desconocida o `None`, se
mantiene el valor nominal para no descartar por error un formato inesperado.
