# Operación por línea de comandos

## Purpose

Dar al usuario control e inspección directos del sistema desde la terminal:
comprobar qué está configurado, verificar qué se está capturando y preparar la
base de datos, sin necesidad de interfaz gráfica.

## Requirements

### Requirement: Inspección del estado de las fuentes

El sistema SHALL ofrecer un comando que liste todas las fuentes disponibles,
su carril y si tienen credenciales configuradas.

Es la primera comprobación tras clonar el proyecto o tras añadir un token.

#### Scenario: Revisión tras añadir una credencial

- **WHEN** el usuario consulta el estado de las fuentes
- **THEN** obtiene la lista completa indicando carril y si cada una está
  configurada

### Requirement: Inspección del criterio cargado

El sistema SHALL ofrecer un comando que muestre los verticales efectivamente
cargados desde la configuración.

Permite confirmar que un cambio en el criterio se leyó como se esperaba, en
lugar de descubrirlo por el comportamiento.

#### Scenario: Verificación de un cambio de criterio

- **WHEN** el usuario consulta el criterio cargado
- **THEN** obtiene los verticales con sus palabras clave y tarifas mínimas

### Requirement: Ingesta manual selectiva

El sistema SHALL ofrecer un comando de ingesta que permita seleccionar una
fuente concreta o un carril completo, limitar la cantidad de resultados y
ejecutar sin escribir en la base de datos.

#### Scenario: Prueba antes de la primera ingesta real

- **WHEN** el usuario ejecuta la ingesta en modo sin escritura
- **THEN** ve las oportunidades normalizadas y la base de datos no se modifica

#### Scenario: Ingesta de un carril completo

- **WHEN** el usuario ejecuta la ingesta indicando un carril
- **THEN** se ingestan todas las fuentes de ese carril y se informa, por fuente,
  de cuántas se obtuvieron, cuántas eran nuevas y cuántas duplicadas

#### Scenario: Fuente inexistente

- **WHEN** el usuario indica una fuente que no existe
- **THEN** el sistema informa del error y termina con código de salida distinto
  de cero

### Requirement: Preparación del esquema de datos

El sistema SHALL permitir crear y migrar el esquema de la base de datos, y la
migración SHALL tomar la ubicación de la base de datos de la misma
configuración que el resto del sistema.

Tener la URL de la base de datos en dos sitios distintos es una fuente
garantizada de divergencia entre lo migrado y lo usado.

#### Scenario: Primer arranque del proyecto

- **WHEN** el usuario ejecuta la migración en una instalación nueva
- **THEN** el esquema queda creado en la ubicación configurada, creando el
  directorio si no existía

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

### Requirement: Comprobación de salud desde terminal

El sistema SHALL ofrecer un comando de verificación de salud que devuelva código
de salida cero cuando el sistema esté sano y distinto de cero cuando esté
degradado.

#### Scenario: Fallo de salud retorna código distinto de cero

- **WHEN** el usuario ejecuta el comando de salud con una fuente estancada o
  base inaccesible
- **THEN** el comando informa el motivo y termina con código de salida distinto
  de cero

### Requirement: Ejecución manual de copia de seguridad

El sistema SHALL ofrecer un comando para generar inmediatamente una copia de
seguridad en caliente de la base de datos indicando el directorio destino y la
retención.

#### Scenario: Respaldo manual desde CLI

- **WHEN** el usuario ejecuta el comando de respaldo indicando un directorio
- **THEN** se crea el archivo de respaldo y se muestra su ruta
