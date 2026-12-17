# Reportes de rendimiento y analítica por vertical

## Purpose

Medir el rendimiento real de cada carril y la demanda por vertical para ajustar
el criterio con datos objetivos, entregando un resumen periódico en terminal y en
cada bot de Telegram.

## Requirements

### Requirement: Reporte del carril de ventas por vertical y conversión

El sistema SHALL calcular para una ventana de días configurable las oportunidades
capturadas en ventas, el desglose por fuente, las propuestas enviadas, las
respuestas recibidas, los contratos ganados, la tasa de respuesta, el coste de
IA y el presupuesto promedio por vertical separando precio fijo de tarifa horaria.

Cuando una oportunidad no tenga evaluación de IA, el sistema SHALL inferir su
vertical mediante las palabras clave del criterio para soportar el análisis en
modo descubrimiento.

#### Scenario: Cálculo de conversión y presupuestos en ventas

- **WHEN** se genera el reporte de ventas sobre un periodo con oportunidades
  postuladas, respondidas y descartadas
- **THEN** el reporte refleja la tasa de respuesta correcta, los promedios de
  presupuesto por vertical y el coste acumulado de IA

#### Scenario: Análisis de demanda en modo descubrimiento

- **WHEN** se genera el reporte sobre oportunidades capturadas sin clasificación
  de IA
- **THEN** el sistema agrupa las oportunidades por vertical usando las palabras
  clave configuradas

### Requirement: Reporte del carril de contribuciones y rastro público

El sistema SHALL calcular para el carril de contribuciones las oportunidades
capturadas, las respuestas publicadas, las aceptadas, la tasa de aceptación y la
distribución porcentual de contribuciones publicadas por vertical.

#### Scenario: Concentración del rastro público por vertical

- **WHEN** se genera el reporte de contribuciones con respuestas publicadas y
  aceptadas en distintos verticales
- **THEN** el reporte indica cuántas se publicaron y aceptaron y qué porcentaje
  del rastro público corresponde a cada vertical

### Requirement: Envío de reportes semanales a los dos bots

El sistema SHALL permitir enviar el reporte de ventas al bot de ventas y el
reporte de contribuciones al bot de contribuciones, omitiendo sin error cualquier
bot que no esté configurado.

#### Scenario: Envío semanal con ambos bots configurados

- **WHEN** se solicita el envío de reportes por Telegram con los dos bots activos
- **THEN** cada bot recibe únicamente el resumen correspondiente a su carril
