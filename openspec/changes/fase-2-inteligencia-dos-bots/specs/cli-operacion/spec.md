## ADDED Requirements

### Requirement: Procesamiento manual de oportunidades pendientes

El sistema SHALL ofrecer un comando para ejecutar bajo demanda el pipeline de
filtrado, clasificación, redacción y notificación sobre las oportunidades ya
almacenadas que aún estén pendientes, permitiendo filtrar por carril, limitar el
lote y operar en modo sin efectos externos.

#### Scenario: Procesamiento manual de un carril

- **WHEN** el usuario ejecuta el comando de procesamiento indicando un carril
- **THEN** el sistema evalúa las oportunidades pendientes de ese carril e
  informa cuántas superaron las reglas, cuántas recibieron borrador y cuántas se
  notificaron

### Requirement: Ejecución del ciclo completo y modo continuo

El sistema SHALL ofrecer un comando que ejecute el ciclo completo de PainRadar,
permitiendo tanto una pasada única de todas las fuentes configuradas como la
ejecución continua mediante el planificador periódico.

#### Scenario: Pasada única desde terminal

- **WHEN** el usuario ejecuta el comando de ejecución con la opción de pasada
  única
- **THEN** el sistema corre un ciclo sobre las fuentes configuradas aplicando el
  modo activo y termina al finalizar
