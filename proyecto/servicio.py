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


def _id_valido(op):
    return isinstance(op, str) and op.strip() != ''


def _recursos_validos(recursos):
    if not isinstance(recursos, list) or not (1 <= len(recursos) <= 2):
        return False
    for r in recursos:
        if not isinstance(r, str) or r.strip() == '':
            return False
    # no permite duplicados
    return len(set(recursos)) == len(recursos)


def reservar(op, recursos):
    """Reserva 1 cupo de CADA recurso de la lista, todo o nada. recursos: lista de 1 o 2 nombres.
    Respuestas:  200 {'estado': 'RESERVADO'}  |  409 sin_cupo  |  409 op_liberada"""
    if not _id_valido(op) or not _recursos_validos(recursos):
        return error(400, 'solicitud_invalida', 'id_cirugia o recursos invalidos')

    # Quita duplicados por seguridad y usa lista limpia para operar.
    recursos_limpios = list(dict.fromkeys(recursos))
    claves = list(recursos_limpios) + ['op:' + op]

    def trabajo():
        actual = almacen.leer_op(op)
        if actual is not None:
            estado = actual.get('estado')
            if estado == 'LIBERADO':
                return error(409, 'op_liberada', 'la operacion ya fue liberada')
            if estado in ('RESERVADO', 'EMITIDO', 'NOTIFICADO'):
                # Idempotencia: no se vuelven a descontar cupos.
                return 200, {'estado': 'RESERVADO'}

        # Verifica cupo de todos antes de descontar (todo o nada).
        for recurso in recursos_limpios:
            cupo = almacen.leer_cupo(recurso, S['capacidad'])
            if cupo < 1:
                return error(409, 'sin_cupo', 'no hay cupo para ' + recurso)

        for recurso in recursos_limpios:
            cupo = almacen.leer_cupo(recurso, S['capacidad'])
            almacen.guardar_cupo(recurso, cupo - 1)

        almacen.guardar_op(op, {'estado': 'RESERVADO', 'recursos': recursos_limpios})
        return 200, {'estado': 'RESERVADO'}

    return con_bloqueos(claves, trabajo)


def liberar(op, recursos):
    """Compensacion de reservar: devuelve los cupos. Debe poder repetirse sin efecto extra.
    Respuestas:  200 {'estado': 'LIBERADO'}  |  409 no_compensable (si ya se emitio)"""
    # Si la operacion NO existe: guarda LIBERADO (asi un reservar tardio de esa misma operacion
    # se rechaza) y responde 200.  Si esta RESERVADO: suma 1 a cada recurso que reservo, guarda
    # LIBERADO y responde 200.  Si ya esta LIBERADO o RECHAZADO: responde 200 sin hacer nada mas.
    # Si esta EMITIDO o NOTIFICADO: responde 409 no_compensable.
    # Usa con_bloqueos con las mismas claves que reservar (la operacion y sus recursos).
    raise NotImplementedError('TODO: completa esta funcion')


def emitir(op, recursos):
    """Paso pivote: despues de esto NO hay vuelta atras. Idempotente.
    Respuestas:  200 {'estado': 'EMITIDO'}  |  409 op_liberada (si ya se habia liberado)"""
    # Dentro de con_bloqueos(['op:' + op], ...): si la operacion esta LIBERADA responde 409 op_liberada;
    # si ya esta EMITIDO o NOTIFICADO responde 200 {'estado': 'EMITIDO'} sin tocar nada;
    # en otro caso la guarda como EMITIDO y responde 200.
    raise NotImplementedError('TODO: completa esta funcion')


def notificar(op, recursos):
    """Ultimo paso: avisar. Se puede reintentar todas las veces que haga falta (idempotente).
    Respuesta:  200 {'estado': 'NOTIFICADO'}"""
    # Dentro de con_bloqueos(['op:' + op], ...): guarda la operacion como NOTIFICADO (conserva sus
    # recursos) y responde 200 {'estado': 'NOTIFICADO'}. Si ya estaba NOTIFICADO no cambia nada.
    raise NotImplementedError('TODO: completa esta funcion')


# ------------------------------------------------------------------ lo de abajo ya viene resuelto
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
