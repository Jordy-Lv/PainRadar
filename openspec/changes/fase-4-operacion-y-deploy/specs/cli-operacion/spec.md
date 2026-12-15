## ADDED Requirements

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
