# Clasificación con IA y redacción de borradores

## Purpose

Valorar con inteligencia artificial las oportunidades que superan el filtro de
reglas y redactar un borrador adaptado a la naturaleza de cada carril, siempre
para revisión humana y registrando el coste de cada llamada.

## Requirements

### Requirement: Clasificación estructurada por carril

Para toda oportunidad que supere las reglas, el sistema SHALL obtener de la IA
una evaluación validada con vertical, encaje (1-5), calidad (1-5), alertas,
razonamiento, esfuerzo en horas, modelo y coste en dólares.

Si la clave de IA no está configurada, el sistema SHALL omitir la clasificación
sin lanzar excepción.

#### Scenario: Clasificación satisfactoria con registro de coste

- **WHEN** una oportunidad que superó las reglas es evaluada por el servicio de
  IA
- **THEN** quedan guardadas sus puntuaciones, señales de alerta, esfuerzo
  estimado, razonamiento, modelo y coste

#### Scenario: Descarte en contribuciones por esfuerzo superior al máximo

- **WHEN** el clasificador estima para una oportunidad de contribuciones un
  esfuerzo en horas superior al máximo configurado en el criterio
- **THEN** el sistema marca su resultado como descartado por exceso de esfuerzo
  y no genera borrador

#### Scenario: Descarte por puntuación insuficiente

- **WHEN** la puntuación de encaje o de calidad devuelta por la IA queda por
  debajo del umbral mínimo configurado para su carril
- **THEN** el sistema marca el resultado como descartado y no genera borrador

### Requirement: Redacción diferenciada de borradores por carril

Si supera la clasificación, el sistema SHALL guardar un borrador acorde al carril:
propuesta comercial con ángulo y tarifa en ventas, o respuesta técnica pura en
contribuciones que NO SHALL incluir pitch, enlaces promocionales ni firma de venta.

El sistema NO SHALL publicar ni postular automáticamente en las fuentes de origen.

#### Scenario: Generación de propuesta comercial para ventas

- **WHEN** una oportunidad del carril de ventas supera la clasificación
- **THEN** el sistema guarda un borrador de tipo propuesta en revisión 1 con
  texto, ángulo, tarifa sugerida, modelo y coste

#### Scenario: Generación de respuesta técnica sin autopromoción para contribuciones

- **WHEN** una oportunidad del carril de contribuciones supera la clasificación
- **THEN** el sistema guarda un borrador de tipo respuesta en revisión 1 sin
  ofrecimiento comercial y sin realizar escritura alguna en la plataforma de
  origen

### Requirement: Regeneración versionada de borradores

El sistema SHALL permitir generar una nueva versión del borrador de una
oportunidad incrementando su número de revisión y conservando las versiones
previas almacenadas.

#### Scenario: Solicitud de nuevo borrador

- **WHEN** el usuario solicita regenerar el borrador de una oportunidad que ya
  tenía revisión 1
- **THEN** el sistema crea y almacena un nuevo borrador con revisión 2 sin
  sobrescribir el anterior
