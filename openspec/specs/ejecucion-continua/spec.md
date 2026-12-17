# Ejecución continua y orquestación por modo

## Purpose

Coordinar el flujo completo de captura, filtrado, evaluación y notificación de
forma periódica según el intervalo de cada fuente y el modo de operación activo.

## Requirements

### Requirement: Comportamiento diferenciado entre modo descubrimiento y modo en vivo

Cuando el sistema opere en modo descubrimiento, el ciclo de ejecución SHALL
limitarse a ingestar y deduplicar oportunidades sin aplicar el filtro de reglas,
sin invocar IA y sin enviar notificaciones.

Cuando el sistema opere en modo en vivo, tras ingestar oportunidades nuevas el
sistema SHALL encadenar automáticamente el filtrado por reglas, la clasificación
y redacción con IA y la notificación por Telegram para aquellas que superen cada
etapa.

#### Scenario: Ciclo ejecutado en modo descubrimiento

- **WHEN** se ejecuta un ciclo con el modo configurado en descubrimiento
- **THEN** las oportunidades nuevas se guardan en la base de datos sin
  evaluación, sin borrador y sin mensajes enviados a Telegram

#### Scenario: Ciclo ejecutado en modo en vivo

- **WHEN** se ejecuta un ciclo con el modo configurado en vivo y entran
  oportunidades válidas
- **THEN** el sistema las filtra, clasifica, genera sus borradores y las
  notifica por el bot de su carril

### Requirement: Planificación periódica independiente por fuente

El sistema SHALL permitir ejecutar un planificador continuo que sondee cada
fuente configurada según su propio intervalo en segundos y atienda las
interacciones entrantes de los bots de Telegram configurados.

El fallo de una fuente o de una llamada puntual a servicios externos en un ciclo
NO SHALL detener la planificación de las demás fuentes ni tumbar el proceso.

#### Scenario: Arranque con fuentes parcialmente configuradas

- **WHEN** el planificador inicia y solo un subconjunto de fuentes tiene
  credenciales
- **THEN** programa únicamente las fuentes configuradas con sus respectivos
  intervalos y omite las restantes sin error

### Requirement: Programación del reporte semanal automático

Cuando el planificador continuo esté activo y el envío semanal esté habilitado,
el sistema SHALL programar una tarea semanal que envíe a cada bot configurado el
reporte de los últimos siete días de su carril.

#### Scenario: Registro de tarea semanal con al menos un bot configurado

- **WHEN** el planificador inicia con el reporte semanal habilitado y un bot de
  Telegram configurado
- **THEN** queda registrada la tarea periódica semanal de envío de reportes

### Requirement: Respaldo diario programado de la base de datos

Cuando el planificador continuo esté activo con respaldos automáticos
habilitados y una base de datos SQLite en archivo, el sistema SHALL programar
una tarea diaria de copia de seguridad en caliente con rotación.

#### Scenario: Registro de tarea diaria de respaldo

- **WHEN** el planificador inicia con respaldos habilitados sobre SQLite en
  archivo
- **THEN** queda registrada la tarea diaria de respaldo en el planificador
