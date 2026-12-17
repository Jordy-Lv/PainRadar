## ADDED Requirements

### Requirement: Respaldo diario programado de la base de datos

Cuando el planificador continuo esté activo con respaldos automáticos
habilitados y una base de datos SQLite en archivo, el sistema SHALL programar
una tarea diaria de copia de seguridad en caliente con rotación.

#### Scenario: Registro de tarea diaria de respaldo

- **WHEN** el planificador inicia con respaldos habilitados sobre SQLite en
  archivo
- **THEN** queda registrada la tarea diaria de respaldo en el planificador
