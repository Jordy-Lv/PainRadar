## MODIFIED Requirements

### Requirement: Reglas específicas del carril de ventas

En el carril de ventas, el sistema SHALL verificar el presupuesto o tarifa
mínima, el número máximo de propuestas existentes y la lista de países
excluidos configurados.

Cuando la oportunidad declare una moneda presente en el mapa de tasas a USD del
criterio, el sistema SHALL convertir el importe a USD antes de compararlo contra
el presupuesto mínimo fijo o contra la tarifa mínima horaria del vertical.

#### Scenario: Proyecto fijo con presupuesto inferior al mínimo

- **WHEN** un proyecto de precio fijo declara un presupuesto máximo inferior al
  mínimo configurado en ventas
- **THEN** el sistema lo descarta indicando presupuesto insuficiente

#### Scenario: Proyecto fijo en moneda extranjera inferior al mínimo en USD

- **WHEN** un proyecto declara 500 INR (equivalente a ~6 USD) y el mínimo en
  ventas es 100 USD
- **THEN** el sistema convierte el importe a USD y lo descarta por presupuesto
  insuficiente

#### Scenario: Proyecto por horas que cumple la tarifa del vertical

- **WHEN** un proyecto por horas ofrece una tarifa igual o superior a la tarifa
  mínima del vertical con el que coincide, aunque el número sea menor al
  presupuesto mínimo de proyectos fijos
- **THEN** el sistema lo considera válido respecto al criterio económico

#### Scenario: Exceso de competencia o país excluido

- **WHEN** un proyecto supera el máximo de propuestas existentes o pertenece a
  un país excluido en la configuración
- **THEN** el sistema lo descarta registrando el motivo correspondiente
