## ADDED Requirements

### Requirement: Programación del reporte semanal automático

Cuando el planificador continuo esté activo y el envío semanal esté habilitado,
el sistema SHALL programar una tarea semanal que envíe a cada bot configurado el
reporte de los últimos siete días de su carril.

#### Scenario: Registro de tarea semanal con al menos un bot configurado

- **WHEN** el planificador inicia con el reporte semanal habilitado y un bot de
  Telegram configurado
- **THEN** queda registrada la tarea periódica semanal de envío de reportes
