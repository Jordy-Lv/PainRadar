# Notificación e interacción en dos bots de Telegram

## Purpose

Entregar las oportunidades seleccionadas y sus borradores en dos bots de
Telegram separados por carril, permitiendo al usuario registrar su decisión o
regenerar el borrador mediante botones interactivos.

## Requirements

### Requirement: Notificación separada en dos bots por carril

El sistema SHALL usar bot y chat independientes para ventas y contribuciones,
enviando título, enlace, indicadores del carril, evaluación, borrador y botones,
y marcando el resultado como notificado.

Si el bot de un carril no está configurado, el sistema SHALL omitir ese envío sin
afectar al otro ni lanzar excepción.

#### Scenario: Envío de oportunidad de ventas al bot de ventas

- **WHEN** una oportunidad del carril de ventas dispone de borrador listo y el
  bot de ventas está configurado
- **THEN** el sistema envía el mensaje al chat de ventas con botones de
  postulación, descarte, regeneración y consulta de cliente, y actualiza el
  resultado a notificado

#### Scenario: Envío de oportunidad de contribuciones al bot de contribuciones

- **WHEN** una oportunidad del carril de contribuciones dispone de borrador
  listo y el bot de contribuciones está configurado
- **THEN** el sistema envía el mensaje al chat de contribuciones con botones de
  respuesta publicada, descarte, regeneración y enlace directo, y actualiza el
  resultado a notificado

### Requirement: Registro de decisiones humanas mediante botones interactivos

El sistema SHALL procesar los botones de Telegram actualizando el resultado
(`applied`, `answered` o `discarded`) con su fecha, o generando una nueva
revisión del borrador y editando el mensaje al pulsar regenerar.

El sistema SHALL ignorar toda interacción procedente de un chat no autorizado.

#### Scenario: Usuario confirma que postuló en ventas

- **WHEN** el usuario pulsa el botón de postulación realizada desde el chat
  autorizado de ventas
- **THEN** el sistema actualiza el resultado de esa oportunidad a postulada con
  marca temporal de actuación y confirma la acción al usuario

#### Scenario: Usuario solicita regenerar el borrador desde Telegram

- **WHEN** el usuario pulsa el botón de regenerar sobre una oportunidad
  notificada
- **THEN** el sistema genera una nueva revisión del borrador, actualiza el texto
  del mensaje en Telegram y mantiene el sistema sin publicar nada en la fuente
  original

#### Scenario: Interacción desde un chat no autorizado

- **WHEN** llega una pulsación de botón desde un identificador de chat que no
  coincide con el configurado
- **THEN** el sistema ignora la operación sin modificar el registro de resultado
  ni invocar a la IA
