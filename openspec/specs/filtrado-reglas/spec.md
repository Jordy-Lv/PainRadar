# Filtrado por reglas del criterio

## Purpose

Descartar de forma determinista y sin coste de IA las oportunidades que no
cumplen los criterios mínimos del usuario por carril, dejando constancia del
motivo de descarte.

## Requirements

### Requirement: Evaluación previa mediante reglas del criterio

El sistema SHALL evaluar cada oportunidad pendiente contra las reglas del carril
correspondiente definidas en el archivo de criterio antes de invocar cualquier
servicio de inteligencia artificial.

Toda oportunidad evaluada SHALL quedar registrada con el indicador de si superó
las reglas, el vertical detectado cuando exista y, en caso de rechazo, el motivo
concreto del descarte tanto en la evaluación como en su registro de resultado.

#### Scenario: Oportunidad rechazada por palabra clave de veto

- **WHEN** una oportunidad contiene en su título, descripción o etiquetas una
  palabra clave de veto configurada para su carril
- **THEN** el sistema registra que no superó las reglas indicando la palabra de
  veto, marca su resultado como descartado y no invoca la clasificación por IA

#### Scenario: Oportunidad fuera de los verticales configurados

- **WHEN** una oportunidad no coincide con ninguna palabra clave de los
  verticales declarados en el criterio
- **THEN** el sistema la rechaza por falta de encaje con los verticales y marca
  su resultado como descartado

#### Scenario: Oportunidad fuera de la ventana de antigüedad

- **WHEN** la fecha de publicación de una oportunidad supera la antigüedad
  máxima en horas configurada para su carril
- **THEN** el sistema la rechaza por antigüedad excesiva y marca su resultado
  como descartado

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

### Requirement: Reglas específicas del carril de contribuciones y estrellas de repositorio

En contribuciones, el sistema SHALL descartar publicaciones respondidas, las que
superen el máximo de respuestas, las de repositorios excluidos y los issues cuyo
repositorio no alcance las estrellas mínimas configuradas.

El sistema SHALL cachear las estrellas por repositorio y NO SHALL interrumpir el
ciclo si la consulta falla.

#### Scenario: Repositorio con menos estrellas del mínimo

- **WHEN** un issue pertenece a un repositorio cuyas estrellas están por debajo
  del mínimo configurado
- **THEN** el sistema descarta la oportunidad indicando que el repositorio no
  alcanza la tracción mínima

#### Scenario: Reutilización del recuento de estrellas entre issues del mismo repositorio

- **WHEN** se evalúan varios issues pertenecientes al mismo repositorio dentro
  de la vigencia de la caché
- **THEN** el sistema consulta los metadatos del repositorio una sola vez
