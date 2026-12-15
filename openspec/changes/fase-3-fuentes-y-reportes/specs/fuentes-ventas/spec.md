## ADDED Requirements

### Requirement: Obtención de alertas de Workana por correo IMAP

El sistema SHALL obtener proyectos recientes de Workana leyendo alertas de correo
mediante IMAP sobre conexión segura en modo de solo lectura, sin marcar como
leídos ni modificar los mensajes del buzón del usuario.

El sistema SHALL normalizar enlaces canónicos sin parámetros de seguimiento y
extraer título, descripción, presupuesto y etiquetas tanto de correos de un solo
proyecto como de resúmenes con múltiples proyectos.

#### Scenario: Correo de alerta con múltiples proyectos de Workana

- **WHEN** el buzón contiene un correo de alerta de Workana con varios enlaces de
  proyectos y parámetros de seguimiento
- **THEN** el sistema produce una oportunidad normalizada por cada proyecto único
  con su URL limpia y sin alterar el estado del correo en el servidor

#### Scenario: Credenciales IMAP ausentes

- **WHEN** falta alguno de los parámetros IMAP obligatorios
- **THEN** la fuente se reporta como no configurada y no intenta conexión

### Requirement: Obtención de proyectos de Upwork mediante GraphQL

El sistema SHALL obtener proyectos recientes de Upwork mediante su API GraphQL
oficial autenticada con OAuth2, renovando u obteniendo el token de acceso cuando
se configuren credenciales de cliente.

De cada proyecto, el sistema SHALL normalizar presupuesto fijo o rango horario,
recuento de propuestas y datos del cliente (país, valoración, gasto histórico y
verificación).

#### Scenario: Consulta GraphQL normalizada con datos del cliente

- **WHEN** la API GraphQL de Upwork devuelve proyectos fijos y por hora
- **THEN** el sistema normaliza cada proyecto con su modalidad horaria, rango de
  presupuesto, propuestas actuales y métricas de reputación y gasto del cliente
