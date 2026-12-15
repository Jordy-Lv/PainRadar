## ADDED Requirements

### Requirement: Tasas aproximadas de conversión a USD en el criterio

El archivo de criterio SHALL permitir definir en el carril de ventas un mapa de
tasas aproximadas por código de moneda hacia USD, contando con valores por
defecto para las divisas habituales de marketplaces.

#### Scenario: Carga de tasas de conversión desde el criterio

- **WHEN** se carga el archivo de criterio con tasas configuradas para monedas
  como EUR o INR
- **THEN** la configuración expone dichas tasas normalizadas para el filtrado
