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

### Requirement: Un fallo de Telegram al atender un botón no bloquea el bot

El sistema SHALL procesar cada pulsación de botón una única vez: si Telegram
rechaza la confirmación de la pulsación o la edición del mensaje después de
haber guardado la decisión o el borrador, el sistema SHALL registrar el error y
dar el update por procesado, sin repetir el trabajo ni retener las pulsaciones
siguientes del mismo bot.

#### Scenario: No se puede editar el mensaje tras regenerar

- **WHEN** el usuario pulsa regenerar, el nuevo borrador se guarda y Telegram
  rechaza la edición del mensaje (por ejemplo, porque se borró)
- **THEN** el sistema conserva el borrador generado, avisa al usuario de que el
  mensaje no se pudo actualizar, no vuelve a invocar a la IA en sondeos
  posteriores y procesa los botones pulsados después

#### Scenario: La confirmación de una pulsación ha caducado

- **WHEN** Telegram rechaza la confirmación de una pulsación por antigua (por
  ejemplo, tras una caída del servicio)
- **THEN** el sistema registra el error y sigue procesando las pulsaciones
  siguientes del mismo bot
