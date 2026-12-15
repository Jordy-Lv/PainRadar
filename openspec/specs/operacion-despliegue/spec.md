# Operación y despliegue continuo

## Purpose

Garantizar la observabilidad básica y la integridad de los datos en operación
continua 24/7 mediante comprobaciones de salud y copias de seguridad atómicas
con rotación.

## Requirements

### Requirement: Verificación de salud del sistema

El sistema SHALL verificar la conectividad con la base de datos, la existencia
del esquema y la frescura del último ciclo exitoso de las fuentes habilitadas y
configuradas, reportando el estado global como sano o degradado.

Si una fuente configurada supera el umbral de antigüedad configurado sin éxito,
el sistema SHALL reportar estado degradado; si la fuente nunca ha ejecutado aún,
no se considerará degradada durante el arranque inicial.

#### Scenario: Sistema sano con fuentes al día

- **WHEN** la base de datos responde y las fuentes configuradas registran un
  éxito reciente dentro de su ventana esperada
- **THEN** la verificación reporta estado sano

#### Scenario: Fuente configurada estancada

- **WHEN** una fuente configurada y habilitada supera el tiempo máximo permitido
  sin un ciclo exitoso
- **THEN** la verificación reporta estado degradado indicando la fuente afectada

### Requirement: Copia de seguridad en caliente con rotación

El sistema SHALL generar copias de seguridad consistentes en caliente de la
base de datos SQLite utilizando la API de respaldo nativa compatible con modo WAL,
sin detener el planificador ni corromper escrituras activas.

El sistema SHALL aplicar retención automática eliminando copias antiguas cuando
se supere el límite configurado de archivos conservados.

#### Scenario: Creación de respaldo y rotación automática

- **WHEN** se ejecutan copias de seguridad sucesivas con retención configurada
  en un máximo de dos archivos
- **THEN** la base respaldada es íntegra y legible y en el directorio destino
  permanecen únicamente las dos copias más recientes
