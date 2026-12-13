"""El orquestador de la saga:   python3 orquestador.py
Recibe solicitudes (POST /sagas), ejecuta los pasos de CFG['pasos'] llamando a los servicios,
compensa si algo falla, guarda una bitacora en disco y avisa cada evento por WebSocket (/ws).

Reglas de la saga (iguales para todos los proyectos):
  * Cada llamada a un servicio usa el timeout CFG['timeout_paso'].  Resultado de una llamada:
      'OK' (codigo 200) | 'RECHAZO' (el servicio respondio otro codigo) | 'SIN_RESPUESTA' (timeout o caido)
  * Pasos 'reservar' (compensables): si fallan, se compensa lo ya hecho en orden inverso.
    Si fallo por SIN_RESPUESTA tambien se compensa ESE paso (no sabemos si alcanzo a ejecutarse).
  * Paso pivote ('emitir'): una sola llamada. Si falla, se compensan los pasos anteriores.
  * Ultimo paso ('notificar'): se reintenta hasta CFG['reintentos_final'] veces esperando
    CFG['espera_reintento'] segundos. Si no se logra, la saga termina COMPLETADA_SIN_NOTIFICAR.
  * Las compensaciones se reintentan (hasta CFG['reintentos_comp'] veces) hasta lograrlas.
  * Estado final:  COMPLETADA | COMPENSADA (fallo del paso 1 en adelante) | RECHAZADA (fallo del paso 0)
"""
import json
import os
import threading
import time

from cfg import CAMPO_OP, CAMPO_REC, CAMPO_SOL, CFG, DATOS, ruta, url
from mini import App, ServicioNoDisponible, error, llamar_servicio

app = App('orquestador')
RUTA_BIT = os.path.join(DATOS, 'bitacora.log')
SAGAS = {}            # id de operacion -> saga (diccionario, ver nueva_saga)
EVENTOS = []          # todos los eventos, en orden (cada uno lleva su 'seq')
SEQ = 0               # ultimo numero de secuencia usado
CERROJO = threading.RLock()   # protege SEQ, EVENTOS, la bitacora y los envios por WebSocket


def nueva_saga(op, solicitante, recursos):
    return {'op': op, 'solicitante': solicitante, 'recursos': recursos, 'estado': 'EN_CURSO',
            'fallo': None, 'incierto': False, 'motivo': None,
            'pasos': [{'nombre': p['nombre'], 'estado': 'PENDIENTE'} for p in CFG['pasos']]}


def resumen(s):
    return {'op': s['op'], 'estado': s['estado'], 'motivo': s['motivo'],
            'pasos': [{'nombre': p['nombre'], 'estado': p['estado']} for p in s['pasos']]}


def anotar(entrada):
    """Gancho: agrega datos a cada evento antes de escribirlo (lo usa el modulo extra)."""
    pass


def hablar(i, accion, cuerpo):
    """Hace la llamada HTTP al servicio i. Devuelve (codigo, datos). Lanza ServicioNoDisponible."""
    codigo, datos = llamar_servicio(url(i, ruta(i, accion)), 'POST', cuerpo, espera=CFG['timeout_paso'])
    return codigo, datos


# ------------------------------------------------------------------ bitacora y WebSocket
def registrar(evento):
    """Agrega un evento a la bitacora y lo difunde. evento es un dict con al menos 'tipo' y 'op'."""
    # 1. Dentro de CERROJO: sube SEQ en 1 (global) y arma entrada = dict(evento, seq=SEQ, t=time.time()).
    # 2. Llama a anotar(entrada).
    # 3. Escribela como UNA linea JSON en RUTA_BIT (modo 'a'), haz flush() y os.fsync(...) para que
    # quede en disco aunque el proceso muera de inmediato.
    # 4. Agregala a EVENTOS y llama a difundir(entrada) (todo dentro del mismo CERROJO).
    # 5. Devuelve la entrada.
    raise NotImplementedError('TODO: completa esta funcion')


def difundir(entrada):
    """Manda el evento a todas las pantallas conectadas por WebSocket."""
    # Recorre app.conexiones() y envia entrada a cada una con conexion.enviar(entrada).
    raise NotImplementedError('TODO: completa esta funcion')


def al_conectar(conexion):
    """Se llama cuando una pantalla se conecta a /ws.  conexion.consulta trae lo que vaya despues del ?"""
    # Dentro de CERROJO:
    # a) Envia {'tipo': 'estado', 'seq': SEQ, 'sagas': [resumen(s) para cada saga en SAGAS]}.
    # b) Si la URL trae ?desde=N (conexion.consulta.get('desde')), envia ademas cada evento de
    # EVENTOS con seq > N, en orden: asi una pantalla que se cayo se pone al dia sin repetir nada.
    raise NotImplementedError('TODO: completa esta funcion')


# ------------------------------------------------------------------ la saga
def llamar_paso(s, n, accion):
    """Ejecuta la accion ('reservar', 'liberar', 'emitir' o 'notificar') del paso n de la saga s.
    Devuelve 'OK', 'RECHAZO' o 'SIN_RESPUESTA' segun las reglas de arriba."""
    servicio = CFG['pasos'][n]['servicio']
    recurso = s['recursos'][min(n, 2)]
    cuerpo = {CAMPO_OP: s['op'], CAMPO_REC: [recurso]}
    try:
        codigo, _ = hablar(servicio, accion, cuerpo)
    except ServicioNoDisponible:
        return 'SIN_RESPUESTA'
    return 'OK' if codigo == 200 else 'RECHAZO'


def correr_saga(s):
    """Lleva la saga hasta un estado final. Tambien sirve para RETOMAR una saga a medias (ver recuperar):
    no repitas los pasos que ya estan OK, y si ya hay un fallo registrado (s['fallo']) sigue con la compensacion."""
    pasos = CFG['pasos']
    op = s['op']

    # FASE 1: ejecucion hacia adelante (solo si no existe un fallo previo registrado)
    if s['fallo'] is None:
        for n, paso in enumerate(pasos):
            if s['pasos'][n]['estado'] == 'OK':
                continue
            registrar({'tipo': 'paso_intento', 'op': op, 'paso': n, 'nombre': paso['nombre']})
            intentos = CFG['reintentos_final'] if paso.get('reintentable') else 1
            resultado = 'SIN_RESPUESTA'
            for intento in range(intentos):
                resultado = llamar_paso(s, n, paso['accion'])
                if resultado == 'OK':
                    break
                if intento + 1 < intentos:
                    time.sleep(CFG['espera_reintento'])
            if resultado == 'OK':
                s['pasos'][n]['estado'] = 'OK'
                registrar({'tipo': 'paso_ok', 'op': op, 'paso': n, 'nombre': paso['nombre']})
                continue
            if paso.get('reintentable'):
                s['pasos'][n]['estado'] = 'FALLO'
                s['motivo'] = '%s: %s' % (paso['nombre'], resultado)
                s['estado'] = 'COMPLETADA_SIN_NOTIFICAR'
                registrar({'tipo': 'fin', 'op': op, 'estado': s['estado']})
                return
            s['pasos'][n]['estado'] = 'FALLO'
            s['fallo'] = n
            s['incierto'] = (resultado == 'SIN_RESPUESTA')
            s['motivo'] = '%s: %s' % (paso['nombre'], resultado)
            registrar({
                'tipo': 'paso_fallo',
                'op': op,
                'paso': n,
                'nombre': paso['nombre'],
                'motivo': s['motivo'],
                'incierto': s['incierto'],
            })
            break
        else:
            s['estado'] = 'COMPLETADA'
            registrar({'tipo': 'fin', 'op': op, 'estado': s['estado']})
            return

    # FASE 2: compensacion en orden inverso desde el paso fallado hasta el paso 0
    for n in range(s['fallo'], -1, -1):
        paso = pasos[n]
        accion_comp = paso.get('compensa')
        if not accion_comp:
            continue
        estado_paso = s['pasos'][n]['estado']
        debe_compensar = (
            estado_paso == 'OK'
            or (n == s['fallo'] and s['incierto'] and estado_paso != 'COMPENSADO')
        )
        if not debe_compensar:
            continue
        for intento in range(CFG['reintentos_comp']):
            if llamar_paso(s, n, accion_comp) == 'OK':
                s['pasos'][n]['estado'] = 'COMPENSADO'
                registrar({'tipo': 'comp_ok', 'op': op, 'paso': n, 'nombre': paso['nombre']})
                break
            if intento + 1 < CFG['reintentos_comp']:
                time.sleep(CFG['espera_reintento'])

    s['estado'] = 'RECHAZADA' if s['fallo'] == 0 else 'COMPENSADA'
    registrar({'tipo': 'fin', 'op': op, 'estado': s['estado']})


def recuperar():
    """Se llama al arrancar. Lee la bitacora (si existe), reconstruye SAGAS, SEQ y EVENTOS, y vuelve a
    lanzar (en hilos) las sagas que quedaron a medias."""
    # 1. Si no existe RUTA_BIT no hay nada que hacer. Si existe, lee cada linea (ignora una linea
    # cortada al final: json invalido). Cada entrada va a EVENTOS y SEQ = el mayor 'seq' visto.
    # 2. Reconstruye cada saga siguiendo los eventos: 'inicio' (usa nueva_saga con 'solicitante' y
    # 'recursos'), 'paso_ok' -> paso OK, 'paso_fallo' -> paso FALLO y s['fallo'], s['incierto'],
    # s['motivo'], 'comp_ok' -> paso COMPENSADO, 'fin' -> s['estado'].
    # 3. Para cada saga que siga EN_CURSO lanza threading.Thread(target=correr_saga, args=(s,)).
    raise NotImplementedError('TODO: completa esta funcion')


# ------------------------------------------------------------------ lo de abajo ya viene resuelto
@app.get('/salud')
def salud(s):
    return 200, {'servicio': 'orquestador', 'ok': True, 'sagas': len(SAGAS)}


@app.post('/sagas')
def crear(s):
    c = s.cuerpo or {}
    op, sol, rec = c.get(CAMPO_OP), c.get(CAMPO_SOL), c.get(CAMPO_REC)
    if not (isinstance(op, str) and op and isinstance(sol, str) and sol and isinstance(rec, list)
            and len(rec) == 3 and all(isinstance(r, str) and r for r in rec)):
        return error(400, 'solicitud_invalida', 'se necesita %s, %s y %s (lista de 3)' % (CAMPO_OP, CAMPO_SOL, CAMPO_REC))
    with CERROJO:
        if op in SAGAS:                                 # mismo id: es la misma solicitud, no se repite
            return 200, resumen(SAGAS[op])
        saga = nueva_saga(op, sol, rec)
        SAGAS[op] = saga
        registrar({'tipo': 'inicio', 'op': op, 'solicitante': sol, 'recursos': rec})
    threading.Thread(target=correr_saga, args=(saga,), daemon=True).start()
    return 202, resumen(saga)


@app.get('/sagas/<op>')
def ver(s):
    saga = SAGAS.get(s.parametros['op'])
    return (200, resumen(saga)) if saga else error(404, 'saga_no_existe', 'no existe esa operacion')


@app.get('/sagas')
def listar(s):
    return 200, [resumen(x) for x in SAGAS.values()]


app.websocket('/ws', al_conectar)


if __name__ == '__main__':
    try:
        recuperar()
    except NotImplementedError:
        print('AVISO: recuperar() todavia no esta implementada; el orquestador arranca sin recuperar la bitacora', flush=True)
    app.ejecutar(CFG['puertos']['orquestador'])
