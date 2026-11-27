# Historias de usuario de mantenimiento

Proyecto: **TurnApp** (reserva de turnos para barberías). Cada historia corresponde a una actividad
de mantenimiento de software y se implementa en su propia rama `feature/hu-0X-...`.

| Id | Historia | Tipo de mantenimiento | Responsable |
|----|----------|-----------------------|-------------|
| HU-01 | Como **cliente** quiero que el sistema me avise cuando consulto los horarios de un barbero que no existe, para no ver horas disponibles falsas. | Correctivo | Lauren Caballero |
| HU-02 | Como **administrador** quiero que las sesiones vencidas se eliminen automáticamente, para que la base de datos no crezca sin control. | Preventivo | Lauren Caballero |
| HU-03 | Como **dueño de una barbería** quiero configurar el horario de atención sin modificar el código, para adaptar el sistema a mi local. | Adaptativo | Michael Alfonso |
| HU-04 | Como **cliente** quiero reprogramar un turno pendiente a otra fecha u hora, para no tener que cancelarlo y reservar de nuevo. | Perfectivo | Michael Alfonso |
| HU-05 | Como **barbero** quiero ver el resumen de mi día (turnos pendientes, atendidos, cancelados e ingresos), para conocer mi avance. | Perfectivo | Michael Alfonso |

## Criterios de aceptación

**HU-01.** Dado un `barber_id` que no existe, cuando se consultan `GET /api/slots`, entonces la respuesta es 404 con el mensaje "Barbero no encontrado". Para un barbero existente el resultado no cambia.

**HU-02.** Dado que existen sesiones con fecha de vencimiento pasada, cuando alguien inicia sesión, entonces esas sesiones se eliminan y las vigentes se conservan.

**HU-03.** Dadas las variables de entorno `TURNAPP_OPEN_HOUR` y `TURNAPP_CLOSE_HOUR`, cuando arranca el servidor, entonces los horarios disponibles van de la apertura al cierre en bloques de 30 minutos. Sin variables se mantiene el horario de 9:00 a 18:00. Un horario inválido impide el arranque con un mensaje claro.

**HU-04.** Dado un turno pendiente propio con más de 30 minutos de anticipación, cuando el cliente envía `POST /api/turns/{id}/reschedule` con una fecha y hora libres, entonces el turno cambia de horario y el anterior queda libre. Si el horario nuevo está ocupado, ya pasó o el turno no es suyo, la respuesta es 409, 400 o 404 según el caso.

**HU-05.** Dado un barbero con sesión iniciada, cuando consulta `GET /api/barber/summary?date=AAAA-MM-DD`, entonces recibe el número de turnos pendientes, atendidos y cancelados de ese día y el ingreso de los turnos atendidos. La agenda del barbero muestra el ingreso del día.

## Relación con las actividades de mantenimiento

* **Correctivo** (HU-01): corrige un defecto que ya existe en la versión en uso.
* **Preventivo** (HU-02): evita un problema futuro (crecimiento de la tabla de sesiones).
* **Adaptativo** (HU-03): adapta el sistema a un cambio del entorno (el horario del local).
* **Perfectivo** (HU-04 y HU-05): añade capacidades que mejoran el uso sin corregir errores.

## Flujo de ramas

```
main        <- versión estable (integración final, por pull request desde develop)
develop     <- integración y pruebas (GitHub Actions ejecuta las pruebas en cada push)
feature/*   <- desarrollo de cada historia; chore/* y docs/* para tareas de apoyo
```
Cada historia se desarrolla en su rama, se prueba localmente, se integra a `develop` y, cuando las
pruebas pasan, `develop` se integra a `main`.
