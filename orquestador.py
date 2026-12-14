"""El orquestador de la saga: python3 orquestador.py
Recibe solicitudes (POST /sagas), ejecuta los pasos de CFG['pasos'] llamando a los servicios,
compensa si algo falla, guarda una bitacora en disco y avisa cada evento por WebSocket (/ws).
 
Reglas de la saga (iguales para todos los proyectos):
  * Cada llamada a un servicio usa el timeout CFG['timeout_paso']. Resultado de una llamada:
      'OK' (codigo 200) | 'RECHAZO' (el servicio respondio otro codigo) | 'SIN_RESPUESTA' (timeout o caido)
  * Pasos 'reservar' (compensables): si fallan, se compensa lo ya hecho en orden inverso.
    Si fallo por SIN_RESPUESTA tambien se compensa ESE paso (no sabemos si alcanzo a ejecutarse).
  * Paso pivote ('emitir'): una sola llamada. Si falla, se compensan los pasos anteriores.
  * Ultimo paso ('notificar'): se reintenta hasta CFG['reintentos_final'] veces esperando
    CFG['espera_reintento'] segundos. Si no se logra, la saga termina COMPLETADA_SIN_NOTIFICAR.
  * Las compensaciones se reintentan (hasta CFG['reintentos_comp'] veces) hasta lograrlas.
  * Estado final: COMPLETADA | COMPENSADA (fallo del paso 1 en adelante) | RECHAZADA (fallo del paso 0)
"""
import json
import os
import threading
import time
 
from cfg import CAMPO_OP, CAMPO_REC, CAMPO_SOL, CFG, DATOS, ruta, url
from mini import App, ServicioNoDisponible, error, llamar_servicio
 
app = App('orquestador')
RUTA_BIT = os.path.join(DATOS, 'bitacora.log')
SAGAS = {} # id de operacion -> saga (diccionario, ver nueva_saga)
EVENTOS = [] # todos los eventos, en orden (cada uno lleva su 'seq')
SEQ = 0 # ultimo numero de secuencia usado
CERROJO = threading.RLock() # protege SEQ, EVENTOS, la bitacora y los envios por WebSocket
 
def nueva_saga(op, solicitante, recursos):
    # Estado inicial de una saga.
    return {'op': op, 'solicitante': solicitante, 'recursos': recursos, 'estado': 'EN_CURSO',
            'fallo': None, 'incierto': False, 'motivo': None,
            'pasos': [{'nombre': p['nombre'], 'estado': 'PENDIENTE'} for p in CFG['pasos']]}
 
def resumen(s):
    # Versión corta de la saga para responder por HTTP o WebSocket.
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
    global SEQ
    with CERROJO:
        SEQ += 1
        entrada = dict(evento, seq=SEQ, t=time.time())
        anotar(entrada)
        # Una linea JSON por evento. flush + fsync: si el proceso muere justo despues,
        # el evento ya esta en disco y la recuperacion lo va a encontrar.
        with open(RUTA_BIT, 'a', encoding='utf-8') as f:
            f.write(json.dumps(entrada, ensure_ascii=False) + '\n')
            f.flush()
            os.fsync(f.fileno())
        EVENTOS.append(entrada)
        difundir(entrada)
        return entrada
 
def difundir(entrada):
    """Manda el evento a todas las pantallas conectadas por WebSocket."""
    # Solo a las pantallas que ya recibieron su estado inicial.
    for conexion in app.conexiones():
        # 'lista' se pone en al_conectar; si todavía no está, la pantalla aún no está pronta.
        if hasattr(conexion, 'lista') and conexion.lista:
            conexion.enviar(entrada)
 
def _entero(valor):
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None
 
def al_conectar(conexion):
    """Se llama cuando una pantalla se conecta a /ws. conexion.consulta trae lo que vaya despues del ?"""
    # Todo dentro de CERROJO: mientras se arma el estado inicial no se puede registrar ningun evento,
    # asi que no hay huecos ni repetidos entre lo que se envia aqui y lo que llega en vivo despues.
    with CERROJO:
        conexion.enviar({'tipo': 'estado', 'seq': SEQ, 'sagas': [resumen(x) for x in SAGAS.values()]})
        desde = _entero(conexion.consulta.get('desde'))
        if desde is not None:
            for evento in EVENTOS:          # EVENTOS esta ordenado por seq
                if evento['seq'] > desde:
                    conexion.enviar(evento)
        conexion.lista = True               # desde ahora difundir() le manda los eventos nuevos
 
# ------------------------------------------------------------------ la saga
def llamar_paso(s, n, accion):
    """Ejecuta la accion ('reservar', 'liberar', 'emitir' o 'notificar') del paso n de la saga s.
    Devuelve 'OK', 'RECHAZO' o 'SIN_RESPUESTA' segun las reglas de arriba."""
    servicio = CFG['pasos'][n]['servicio']
    # Los pasos del pivote y del aviso usan el último recurso de la lista.
    if n < len(s['recursos']):
        recurso = s['recursos'][n]
    else:
        recurso = s['recursos'][-1]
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

        # Si no se registró ningún fallo, todos los pasos quedaron OK.
        if s['fallo'] is None:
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
 
def _aplicar(e):
    """Aplica un evento leido de la bitacora al estado en memoria (SAGAS)."""
    # Actualiza SAGAS con un evento leído de la bitácora.
    tipo, op = e.get('tipo'), e.get('op')
    if tipo == 'inicio':
        SAGAS[op] = nueva_saga(op, e.get('solicitante'), e.get('recursos'))
        return
    s = SAGAS.get(op)
    if s is None:
        return
    n = e.get('paso')
    if tipo == 'paso_ok':
        s['pasos'][n]['estado'] = 'OK'
    elif tipo == 'paso_fallo':
        s['pasos'][n]['estado'] = 'FALLO'
        s['fallo'] = n
        s['incierto'] = bool(e.get('incierto'))
        s['motivo'] = e.get('motivo')
    elif tipo == 'comp_ok':
        s['pasos'][n]['estado'] = 'COMPENSADO'
    elif tipo == 'fin':
        s['estado'] = e.get('estado')
 
def recuperar():
    """Se llama al arrancar. Lee la bitacora (si existe), reconstruye SAGAS, SEQ y EVENTOS, y vuelve a
    lanzar (en hilos) las sagas que quedaron a medias."""
    global SEQ
    if not os.path.exists(RUTA_BIT):
        return
    with CERROJO:
        with open(RUTA_BIT, 'rb') as f:
            crudo = f.read()
        for linea in crudo.decode('utf-8', errors='replace').split('\n'):
            if not linea.strip():
                continue
            try:
                e = json.loads(linea)
            except ValueError:              # linea cortada por la caida: se ignora
                continue
            if not isinstance(e, dict) or not isinstance(e.get('seq'), int):
                continue
            EVENTOS.append(e)
            SEQ = max(SEQ, e['seq'])
            _aplicar(e)
        if crudo and not crudo.endswith(b'\n'):
            # La ultima linea quedo cortada: se cierra para que el proximo evento no se pegue a ella.
            with open(RUTA_BIT, 'ab') as f:
                f.write(b'\n')
        pendientes = [s for s in SAGAS.values() if s['estado'] == 'EN_CURSO']
    for s in pendientes:
        print('[orquestador] retomando %s (fallo=%s)' % (s['op'], s['fallo']), flush=True)
        threading.Thread(target=correr_saga, args=(s,), daemon=True).start()
 
# ------------------------------------------------------------------ lo de abajo ya viene resuelto
@app.get('/salud')
def salud(s):
    return 200, {'servicio': 'orquestador', 'ok': True, 'sagas': len(SAGAS)}
 
def _solicitud_valida(op, solicitante, recursos):
    """True si la solicitud trae op y solicitante no vacíos, y 3 recursos de texto."""
    if not isinstance(op, str) or op == '':
        return False
    if not isinstance(solicitante, str) or solicitante == '':
        return False
    if not isinstance(recursos, list) or len(recursos) != 3:
        return False
    for r in recursos:
        if not isinstance(r, str) or r == '':
            return False
    return True


@app.post('/sagas')
def crear(s):
    c = s.cuerpo or {}
    op, sol, rec = c.get(CAMPO_OP), c.get(CAMPO_SOL), c.get(CAMPO_REC)
    if not _solicitud_valida(op, sol, rec):
        return error(400, 'solicitud_invalida', 'se necesita %s, %s y %s (lista de 3)' % (CAMPO_OP, CAMPO_SOL, CAMPO_REC))
    with CERROJO:
        if op in SAGAS: # mismo id: es la misma solicitud, no se repite
            return 200, resumen(SAGAS[op])
        saga = nueva_saga(op, sol, rec)
        SAGAS[op] = saga
        registrar({'tipo': 'inicio', 'op': op, 'solicitante': sol, 'recursos': rec})
    threading.Thread(target=correr_saga, args=(saga,), daemon=True).start()
    return 202, resumen(saga)
 
@app.get('/sagas/<op>')
def ver(s):
    # Busca la saga y responde 404 si no existe.
    saga = SAGAS.get(s.parametros['op'])
    if saga is None:
        return error(404, 'saga_no_existe', 'no existe esa operacion')
    return 200, resumen(saga)
 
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
 