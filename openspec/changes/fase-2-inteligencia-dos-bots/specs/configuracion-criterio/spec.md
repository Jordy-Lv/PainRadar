## ADDED Requirements

### Requirement: Umbrales de puntuación de clasificación por carril

El archivo de criterio SHALL permitir definir, para cada carril, las
puntuaciones mínimas exigidas de encaje técnico y de calidad para que una
oportunidad clasificada por IA pase a la generación de borrador, contando con
valores por defecto razonables si no se especifican.

#### Scenario: Carga de umbrales mínimos de clasificación

- **WHEN** se carga el archivo de criterio con o sin umbrales explícitos de
  puntuación mínima
- **THEN** la configuración expone valores válidos de encaje mínimo y calidad
  mínima para ambos carriles
