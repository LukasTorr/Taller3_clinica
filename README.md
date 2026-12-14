# Clínica: programación de una cirugía

Todo el contrato (rutas, campos, puertos, capacidades) vive en `config.json`: **no lo edites**.

## Cómo se corre

    python3 iniciar.py     # levanta todo y lo reinicia si algo se cae
    python3 prueba.py      # verificador automático; escribe salida.txt

## Archivos que debes completar (busca `TODO`)

- `bloqueo.py`, `servicio.py` (los 3 servicios son el mismo programa)
- `orquestador.py`, `gateway.py`
- `balanceador.py` (módulo extra: Balanceador de carga con dos instancias del gateway)

Al terminar, **agrega al final de este README** los integrantes del grupo, el reparto de tareas y la comparación teórica pedida en el enunciado técnico.

Los demás archivos ya vienen resueltos y no se modifican (`mini.py`, `almacen.py`, `cfg.py`, `wscliente.py`, `pantalla.py`, `cliente.py`, `iniciar.py`, `prueba.py`).

## Servicios

| id | puerto | ruta base | BD | capacidad |
|---|---|---|---|---|
| pabellon | 4101 | /pabellones | kv | 4 |
| cirujano | 4102 | /cirujanos | sql | 3 |
| cama | 4103 | /camas | kv | 4 |

---

## Integrantes y reparto de tareas

| Integrante | Rama | Tareas y archivos |
|---|---|---|
| Rafael | `feat/servicios-concurrencia` | Bloqueos por clave y lógica de los servicios (`bloqueo.py`, `servicio.py`) |
| Lucas | `feat/gateway-balanceador` | Validación de entrada, reenvío y balanceador de carga (`gateway.py`, `balanceador.py`) |
| Angel | `feat/orquestador-saga` | Flujo de la Saga, compensaciones, timeouts y reintentos (`orquestador.py`) |
| Margot | `feat/bitacora-ws-docs` | Bitácora en disco, recuperación ante caídas, WebSocket y documentación (`orquestador.py`, `README.md`, `salida.txt`) |

## Comparación teórica

### ¿Por qué usamos Saga y no Commit en Dos Fases (2PC)?

En este proyecto cada servicio (`pabellon`, `cirujano` y `cama`) es independiente, maneja su propia base de datos (`kv` en JSON y `sql` en SQLite) y se comunica solo mediante HTTP.

Si usáramos **2PC**, todos los servicios tendrían que dejar bloqueados los cupos mientras esperan a que los demás voten y confirmen toda la operación. Como los almacenes tienen latencia y los servicios pueden fallar, esos bloqueos frenarían la atención de otras cirugías; además, si el orquestador se cae a mitad de camino, los cupos quedarían retenidos sin liberarse. Con el patrón **Saga**, cada servicio reserva y libera su bloqueo local al instante, y si algo falla antes del paso pivote (`autorizar`), el orquestador ejecuta las compensaciones (`devolver`) en orden inverso para deshacer lo que alcanzó a reservar.

### ¿Qué pasa con el sistema (según CAP) si se corta la red entre el orquestador y un servicio?

Ante una partición de red (**P**) entre el orquestador y uno de los servicios, el sistema prioriza la **Disponibilidad (A)** con **Consistencia Eventual** por sobre la consistencia fuerte inmediata:

- **El sistema sigue disponible:** Si un servicio deja de responder o supera el timeout (2.0 s), el orquestador no deja la solicitud bloqueada indefinidamente; asume que falló, marca el paso como incierto y ejecuta la compensación hacia atrás para cerrar la cirugía como `COMPENSADA`. Asimismo, gracias al balanceador y a las dos instancias del gateway, la entrada al sistema sigue funcionando si una instancia cae.
- **Cómo vuelve a ser consistente:** Como ante un corte de red no se sabe si el servicio alcanzó a descontar el cupo antes de aislarse, el orquestador igual envía la compensación (`devolver`) para ese paso. Si la reserva original llega tarde cuando vuelve la red, el servicio la rechaza (`409 op_liberada`) porque ya fue liberada, y si la compensación se repite, la idempotencia por `id_cirugia` evita devolver cupos de más. De esta forma los cupos terminan cuadrados sin perderse ni duplicarse.