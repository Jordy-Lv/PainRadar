## ADDED Requirements

### Requirement: Consulta y envío manual de reportes desde terminal

El sistema SHALL ofrecer un comando que muestre en terminal el reporte de uno o
ambos carriles para una ventana de días configurable y permita enviarlo bajo
demanda a los bots de Telegram configurados.

#### Scenario: Visualización de reporte de una semana

- **WHEN** el usuario ejecuta el comando de reporte indicando un número de días
- **THEN** ve en terminal las métricas de embudo y el desglose por vertical de
  los carriles seleccionados

### Requirement: Actualización manual de resultados diferidos

El sistema SHALL ofrecer un comando para actualizar el estado del registro de
resultado de una oportunidad existente (`replied`, `won`, `lost`, `accepted`,
`ignored`, `discarded`) junto con una nota opcional.

#### Scenario: Registro de respuesta de cliente sobre una postulación

- **WHEN** el usuario actualiza el resultado de una oportunidad existente a
  respondida indicando una nota
- **THEN** el registro cambia al nuevo estado, conserva la nota y actualiza su
  marca temporal
