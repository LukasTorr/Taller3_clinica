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


Integrantes y reparto de tareas
Integrante	Rama	                     Archivos	                                                    Verificaciones
Rafael	    feat/servicios-concurrencia	 bloqueo.py, servicio.py	                                     05, 06, 07, 08, 09
Lucas	    feat/gateway-balanceador	 gateway.py, balanceador.py	                                     01, 02, 03, E1 a E4
Angel	    feat/orquestador-saga	     orquestador.py (saga, compensación, timeouts, reintentos)	     04, 10, 11, 12, 13, 14
Margot	    feat/bitacora-ws-docs	     orquestador.py (bitácora, recuperación, WebSocket), README.md, salida.txt	15, 16