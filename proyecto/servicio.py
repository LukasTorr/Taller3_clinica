"""Un servicio del proyecto. Se arranca asi:   python3 servicio.py 0     (tambien 1 y 2)
Los tres servicios son el mismo programa: lo que cambia es config.json (nombre, puerto, cupos, tipo de BD).
Cada servicio guarda en SU almacen: cupos por recurso y el registro de cada operacion (por su id).

Estados de una operacion en un servicio:  RESERVADO -> LIBERADO | EMITIDO -> NOTIFICADO | RECHAZADO
Cada funcion devuelve (codigo_http, cuerpo_dict). Usa error(...) para los errores."""
import sys
import time

from almacen import Almacen
from bloqueo import con_bloqueos
from cfg import CAMPO_OP, CAMPO_REC, CFG, ruta
from mini import App, error

I = int(sys.argv[1]) if len(sys.argv) > 1 else 0
S = CFG['servicios'][I]
app = App(S['id'])
almacen = Almacen(S['bd'], S['id'])


def _sin_duplicados(lista):
    """Devuelve una lista sin elementos repetidos, manteniendo el orden."""
    resultado = []
    for elemento in lista:
        if elemento not in resultado:
            resultado.append(elemento)
    return resultado


def _recursos_de(registro):
    """Saca la lista de recursos de un registro; si no es lista, devuelve []."""
    recursos = registro.get('recursos', [])
    if isinstance(recursos, list):
        return recursos
    return []


def _id_valido(op):
    # El id tiene que ser un texto con algo adentro.
    return isinstance(op, str) and op.strip() != ''


def _recursos_validos(recursos):
    if not isinstance(recursos, list) or not (1 <= len(recursos) <= 2):
        return False
    for r in recursos:
        if not isinstance(r, str) or r.strip() == '':
            return False
    # Acepta 1 o 2 recursos, todos textos y sin repetir.
    return len(_sin_duplicados(recursos)) == len(recursos)


def reservar(op, recursos):
    """Reserva 1 cupo de CADA recurso de la lista, todo o nada. recursos: lista de 1 o 2 nombres.
    Respuestas:  200 {'estado': 'RESERVADO'}  |  409 sin_cupo  |  409 op_liberada"""
    if not _id_valido(op) or not _recursos_validos(recursos):
        return error(400, 'solicitud_invalida', 'id_cirugia o recursos invalidos')

    # Quita duplicados por seguridad y usa lista limpia para operar.
    recursos_limpios = _sin_duplicados(recursos)
    claves = recursos_limpios + ['op:' + op]

    def trabajo():
        actual = almacen.leer_op(op)
        if actual is not None:
            estado = actual.get('estado')
            if estado == 'LIBERADO':
                return error(409, 'op_liberada', 'la operacion ya fue liberada')
            if estado in ('RESERVADO', 'EMITIDO', 'NOTIFICADO'):
                # Idempotencia: no se vuelven a descontar cupos.
                return 200, {'estado': 'RESERVADO'}

        # Verifica cupo de todos antes de descontar. Guardamos los valores para no leer dos veces.
        cupos = {}
        for recurso in recursos_limpios:
            cupo = almacen.leer_cupo(recurso, S['capacidad'])
            if cupo < 1:
                return error(409, 'sin_cupo', 'no hay cupo para ' + recurso)
            cupos[recurso] = cupo

        # Como ya tenemos los cupos, recién ahora descontamos.
        for recurso in recursos_limpios:
            almacen.guardar_cupo(recurso, cupos[recurso] - 1)

        almacen.guardar_op(op, {'estado': 'RESERVADO', 'recursos': recursos_limpios})
        return 200, {'estado': 'RESERVADO'}

    return con_bloqueos(claves, trabajo)


def liberar(op, recursos):
    """Compensacion de reservar: devuelve los cupos. Debe poder repetirse sin efecto extra.
    Respuestas:  200 {'estado': 'LIBERADO'}  |  409 no_compensable (si ya se emitio)"""
    if not _id_valido(op):
        return error(400, 'solicitud_invalida', 'id_cirugia invalido')

    recursos_lista = recursos if isinstance(recursos, list) else []
    recursos_limpios = []
    for r in recursos_lista:
        if isinstance(r, str) and r != '':
            recursos_limpios.append(r)
    recursos_lista = recursos_limpios

    # Leemos primero la operación para saber qué recursos hay que bloquear.
    def leer_previa():
        return almacen.leer_op(op)

    previa = con_bloqueos(['op:' + op], leer_previa)
    reservados_previos = []
    if previa is not None:
        reservados_previos = _recursos_de(previa)

    claves = _sin_duplicados(recursos_lista + reservados_previos) + ['op:' + op]

    def trabajo():
        actual = almacen.leer_op(op)
        if actual is None:
            # Si no existia ni en la lectura previa, la compensacion llego antes.
            # Si aparecio entre ambas lecturas, respetamos el estado actual.
            if previa is None:
                almacen.guardar_op(op, {'estado': 'LIBERADO', 'recursos': _sin_duplicados(recursos_lista)})
                return 200, {'estado': 'LIBERADO'}
            actual = previa

        estado = actual.get('estado')
        recursos_op = _recursos_de(actual)

        if estado == 'LIBERADO':
            # Liberar dos veces no devuelve el cupo dos veces.
            return 200, {'estado': 'LIBERADO'}

        if estado in ('EMITIDO', 'NOTIFICADO'):
            return error(409, 'no_compensable', 'la operacion ya no se puede compensar')

        if estado == 'RESERVADO':
            # Devuelve cupo solo una vez y marca liberado.
            for recurso in recursos_op:
                cupo = almacen.leer_cupo(recurso, S['capacidad'])
                almacen.guardar_cupo(recurso, cupo + 1)
            almacen.guardar_op(op, {'estado': 'LIBERADO', 'recursos': recursos_op})
            return 200, {'estado': 'LIBERADO'}

        # Estado desconocido: se deja liberado para no bloquear compensacion.
        almacen.guardar_op(op, {'estado': 'LIBERADO', 'recursos': recursos_op})
        return 200, {'estado': 'LIBERADO'}

    return con_bloqueos(claves, trabajo)


def emitir(op, recursos):
    """Paso pivote: despues de esto NO hay vuelta atras. Idempotente.
    Respuestas:  200 {'estado': 'EMITIDO'}  |  409 op_liberada (si ya se habia liberado)"""
    if not _id_valido(op):
        return error(400, 'solicitud_invalida', 'id_cirugia invalido')

    def trabajo():
        actual = almacen.leer_op(op)
        if actual is None:
            recursos_op = recursos if isinstance(recursos, list) else []
            almacen.guardar_op(op, {'estado': 'EMITIDO', 'recursos': recursos_op})
            return 200, {'estado': 'EMITIDO'}

        estado = actual.get('estado')
        recursos_op = _recursos_de(actual)

        if estado == 'LIBERADO':
            return error(409, 'op_liberada', 'la operacion ya fue liberada')
        if estado in ('EMITIDO', 'NOTIFICADO'):
            # El pivote se marca una sola vez; reintentarlo no hace daño.
            return 200, {'estado': 'EMITIDO'}

        almacen.guardar_op(op, {'estado': 'EMITIDO', 'recursos': recursos_op})
        return 200, {'estado': 'EMITIDO'}

    return con_bloqueos(['op:' + op], trabajo)


def notificar(op, recursos):
    """Ultimo paso: avisar. Se puede reintentar todas las veces que haga falta (idempotente).
    Respuesta:  200 {'estado': 'NOTIFICADO'}"""
    if not _id_valido(op):
        return error(400, 'solicitud_invalida', 'id_cirugia invalido')

    def trabajo():
        actual = almacen.leer_op(op)
        if actual is None:
            recursos_op = recursos if isinstance(recursos, list) else []
            almacen.guardar_op(op, {'estado': 'NOTIFICADO', 'recursos': recursos_op})
            return 200, {'estado': 'NOTIFICADO'}

        recursos_op = _recursos_de(actual)

        if actual.get('estado') == 'NOTIFICADO':
            # Reintentar el aviso no cambia el resultado.
            return 200, {'estado': 'NOTIFICADO'}

        almacen.guardar_op(op, {'estado': 'NOTIFICADO', 'recursos': recursos_op})
        return 200, {'estado': 'NOTIFICADO'}

    return con_bloqueos(['op:' + op], trabajo)


# ------------------------------------------------------------------ lo de abajo ya viene resuelto
# Engancha cada acción a su ruta POST.
def _registrar(accion, funcion):
    @app.post(ruta(I, accion))
    def manejador(s):
        c = s.cuerpo or {}
        op, recursos = c.get(CAMPO_OP), c.get(CAMPO_REC)
        if accion == 'reservar':
            # Validacion base pedida para apartar.
            if not _id_valido(op) or not _recursos_validos(recursos):
                return error(400, 'solicitud_invalida', 'id_cirugia o recursos invalidos')
        else:
            if not _id_valido(op):
                return error(400, 'solicitud_invalida', 'id_cirugia invalido')
            if not isinstance(recursos, list):
                recursos = []
        codigo, cuerpo = funcion(op, recursos)
        return codigo, cuerpo


for _accion, _funcion in (('reservar', reservar), ('liberar', liberar), ('emitir', emitir), ('notificar', notificar)):
    _registrar(_accion, _funcion)


@app.get('/salud')
def salud(s):
    return 200, {'servicio': S['id'], 'ok': True}


@app.get('/estado')
def estado(s):
    return 200, dict(almacen.volcado(), servicio=S['id'], capacidad=S['capacidad'])




if __name__ == '__main__':
    app.ejecutar(S['puerto'])
