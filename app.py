"""
Orion API — Python + Flask + SQLite
Puerto: 3001 (localhost solamente)
Auth:   header X-Api-Key
"""

import os
import json
import hashlib
from datetime import datetime, timezone
from functools import wraps

from flask import Flask, request, jsonify
from db import get_conn, init_db, hash_password, verify_password

# ─── Configuración ────────────────────────────────────────────────────────────

API_KEY = os.environ.get('ORION_API_KEY', 'dev_secret_local')

app = Flask(__name__)
init_db()

# ─── Helpers ──────────────────────────────────────────────────────────────────

def require_key(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if request.headers.get('X-Api-Key') != API_KEY:
            return jsonify({'error': 'No autorizado'}), 401
        return f(*args, **kwargs)
    return decorated


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


# ─── AUTH ─────────────────────────────────────────────────────────────────────

@app.route('/auth/verify', methods=['POST'])
@require_key
def auth_verify():
    body = request.get_json(silent=True) or {}
    username = str(body.get('username', '')).strip().upper()
    password = str(body.get('password', ''))

    if not username or not password:
        return jsonify({'ok': False, 'error': 'Faltan credenciales'}), 400

    conn = get_conn()
    row = conn.execute(
        'SELECT id, username, password_hash, salt, rol FROM usuarios WHERE UPPER(username)=?',
        [username]
    ).fetchone()

    if not row or not verify_password(password, row['password_hash'], row['salt']):
        conn.close()
        return jsonify({'ok': False, 'error': 'Usuario o contraseña incorrectos'}), 401

    if row['salt'] is None:
        new_hash, new_salt = hash_password(password)
        conn.execute(
            'UPDATE usuarios SET password_hash=?, salt=? WHERE id=?',
            [new_hash, new_salt, row['id']]
        )
        conn.commit()

    conn.close()
    return jsonify({'ok': True, 'username': row['username'], 'rol': row['rol']})


# ─── CARPETAS ─────────────────────────────────────────────────────────────────

@app.route('/carpetas', methods=['GET'])
@require_key
def get_carpetas():
    conn = get_conn()
    rows = conn.execute("""
        SELECT c.id, c.nombre, c.estado, c.cif, c.tomador, c.actividad,
               c.corredor_id, c.creado_por, c.updated_at, c.data,
               GROUP_CONCAT(sa.username) AS ep
        FROM carpetas c
        LEFT JOIN sesiones_activas sa
            ON sa.carpeta_id = c.id
           AND sa.last_seen > datetime('now', '-3 minutes')
        GROUP BY c.id
        ORDER BY c.updated_at DESC
    """).fetchall()
    conn.close()

    result = []
    for row in rows:
        data = json.loads(row['data']) if row['data'] else {}
        data['nombre']         = row['nombre'] or data.get('nombre', '')
        data['estado']         = row['estado'] or data.get('estado', 'EN ESTUDIO')
        data['corredor_id']    = row['corredor_id'] or data.get('corredor_id')
        data['creado_por']     = row['creado_por'] or data.get('creado_por', '')
        data['actualizadaEn']  = row['updated_at'] or data.get('actualizadaEn', '')
        data['estudiando_por'] = row['ep'].split(',') if row['ep'] else []
        if 'header' not in data:
            data['header'] = {}
        data['header']['cif']       = row['cif'] or data['header'].get('cif', '')
        data['header']['tomador']   = row['tomador'] or data['header'].get('tomador', '')
        data['header']['actividad'] = row['actividad'] or data['header'].get('actividad', '')
        result.append(data)
    return jsonify(result)


def _extract_carpeta_meta(c: dict) -> tuple:
    h = c.get('header') or {}
    nombre      = c.get('nombre', '')
    estado      = c.get('estado', 'EN ESTUDIO')
    cif         = h.get('cif') or c.get('cif', '')
    tomador     = h.get('tomador') or c.get('tomador', '')
    actividad   = h.get('actividad') or c.get('actividad', '')
    corredor_id = c.get('corredor_id') or None
    creado_por  = c.get('creado_por', '')
    return nombre, estado, cif, tomador, actividad, corredor_id, creado_por


@app.route('/carpetas/<cid>', methods=['GET'])
@require_key
def get_carpeta_individual(cid):
    """Devuelve una única carpeta con el JSON completo. Fix 19/11: faltaba en V5.
    Sin este endpoint, el CarpetaScreen al abrir una flota se queda con summary stripped
    y el usuario no ve trabajo[], oferta[], sincoResultados[], etc."""
    conn = get_conn()
    try:
        row = conn.execute("""
            SELECT c.id, c.nombre, c.estado, c.cif, c.tomador, c.actividad,
                   c.corredor_id, c.creado_por, c.updated_at, c.data,
                   GROUP_CONCAT(sa.username) AS ep
            FROM carpetas c
            LEFT JOIN sesiones_activas sa
                ON sa.carpeta_id = c.id
               AND sa.last_seen > datetime('now', '-3 minutes')
            WHERE c.id = ?
            GROUP BY c.id
        """, [cid]).fetchone()
        if not row:
            return jsonify({'error': 'Carpeta no encontrada'}), 404
        data = json.loads(row['data']) if row['data'] else {}
        data['nombre']         = row['nombre'] or data.get('nombre', '')
        data['estado']         = row['estado'] or data.get('estado', 'EN ESTUDIO')
        data['corredor_id']    = row['corredor_id'] or data.get('corredor_id')
        data['creado_por']     = row['creado_por'] or data.get('creado_por', '')
        data['actualizadaEn']  = row['updated_at'] or data.get('actualizadaEn', '')
        data['estudiando_por'] = row['ep'].split(',') if row['ep'] else []
        if 'header' not in data: data['header'] = {}
        data['header']['cif']       = row['cif'] or data['header'].get('cif', '')
        data['header']['tomador']   = row['tomador'] or data['header'].get('tomador', '')
        data['header']['actividad'] = row['actividad'] or data['header'].get('actividad', '')
        return jsonify(data)
    finally:
        conn.close()


def _mat_norm(m):
    return ''.join(ch for ch in str(m or '') if ch.isalnum()).upper()


@app.route('/carpetas/<cid>/podar', methods=['POST'])
@require_key
def podar_carpeta(cid):
    """Al aplicar una plantilla nueva en Estudio: deja en SINCO, oferta y datos guardados por matrícula solo los
    vehículos que siguen en la flota. Se hace aquí, en el servidor, porque el guardado normal conserva a propósito
    estos campos cuando llegan vacíos (protección contra guardados parciales) y no dejaría vaciarlos."""
    body = request.get_json(silent=True) or {}
    quedan = {_mat_norm(m) for m in (body.get('matriculas') or [])} - {''}
    if not quedan:
        return jsonify({'ok': False, 'error': 'Faltan las matrículas de la flota'}), 400
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT data FROM carpetas WHERE id=?", [cid]).fetchone()
        if not row:
            conn.rollback()
            return jsonify({'ok': False, 'error': 'Carpeta no encontrada'}), 404
        data = json.loads(row['data'] or '{}')
        quitado = {}
        for k in ('sincoResultados', 'oferta'):
            filas = data.get(k)
            if isinstance(filas, list):
                def mat(r):
                    return _mat_norm(r.get('matricula') or r.get('Matrícula') or r.get('Matricula')) if isinstance(r, dict) else ''
                nuevas = [r for r in filas if mat(r) == '' or mat(r) in quedan]
                if len(nuevas) != len(filas):
                    quitado[k] = len(filas) - len(nuevas)
                    data[k] = nuevas
        for k in ('catalogoSeleccion', 'verificacionOk', 'verificacionRegistro'):
            mapa = data.get(k)
            if isinstance(mapa, dict):
                nuevo = {m: v for m, v in mapa.items() if _mat_norm(m) in quedan}
                if len(nuevo) != len(mapa):
                    quitado[k] = len(mapa) - len(nuevo)
                    data[k] = nuevo
        if quitado:
            ahora = datetime.now(timezone.utc).isoformat()
            conn.execute("UPDATE carpetas SET data=?, updated_at=? WHERE id=?", [json.dumps(data, ensure_ascii=False), ahora, cid])
            conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                         [body.get('usuario') or '', 'plantilla_aplicada', f'{cid} · quitado por matrícula: {json.dumps(quitado, ensure_ascii=False)}', request.remote_addr or '', ahora])
        conn.commit()
        return jsonify({'ok': True, 'quitado': quitado})
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── Versiones de una flota («Oferta 1», «Oferta 2»…) ─────────────────────────
# La flota sigue siendo una sola fila de `carpetas` (la versión en curso). Cada versión es una foto completa
# (vehículos, coberturas, primas, oferta…) guardada aparte. Borrar una versión no toca la versión en curso.

# Lo que identifica a la flota y NO forma parte de una versión: al recuperar una oferta esto no cambia.
_VERSION_FUERA = ('id', 'nombre', 'estado', 'historico', 'creadaEn', 'creado_por', 'corredor_id',
                  'estudiando_por', 'actualizadaEn')
_VERSION_ESTADOS = ('guardada', 'enviada', 'aceptada', 'descartada')


def _num_es(v):
    """Importe tolerante: 1650 · '1650.00' · '1.650,00' · '1650,5 €' → float (0 si no es un número)."""
    if v is None or isinstance(v, bool):
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = ''.join(ch for ch in str(v) if ch.isdigit() or ch in ',.-')
    if not s:
        return 0.0
    if ',' in s:
        s = s.replace('.', '').replace(',', '.')
    try:
        return float(s)
    except ValueError:
        return 0.0


def _version_foto(data):
    """Parte del JSON de la carpeta que compone una versión + sus cifras de resumen."""
    foto = {k: v for k, v in (data or {}).items() if k not in _VERSION_FUERA}
    trabajo = [r for r in (foto.get('trabajo') or []) if isinstance(r, dict) and str(r.get('matricula') or '').strip()]
    filas = trabajo or [r for r in (foto.get('original') or []) if isinstance(r, dict) and str(r.get('matricula') or '').strip()]
    solicitada = sum(_num_es(r.get('prima_referencia')) for r in filas)
    mmt = 0.0
    for r in (foto.get('oferta') or []):
        if not isinstance(r, dict):
            continue
        ov = str(r.get('_primaOverride') or '').strip()
        mmt += _num_es(ov) if ov else _num_es(r.get('oferta_prima_mmt'))
    texto = json.dumps(foto, ensure_ascii=False, sort_keys=True)
    return foto, texto, len(filas), round(solicitada, 2), round(mmt, 2), hashlib.sha256(texto.encode('utf-8')).hexdigest()


def _version_guardar(conn, cid, data, usuario, nota):
    """Inserta la versión siguiente de la flota. Devuelve (numero, creada). Si la versión en curso es idéntica
    a la última guardada no se duplica: devuelve ese número y creada=False."""
    _, texto, n, sol, mmt, huella = _version_foto(data)
    ult = conn.execute("SELECT numero, huella FROM carpeta_versiones WHERE carpeta_id=? ORDER BY numero DESC LIMIT 1", [cid]).fetchone()
    if ult and ult['huella'] == huella:
        return ult['numero'], False
    # el número de una oferta borrada no se reutiliza: se sigue desde el más alto que haya existido
    tope = conn.execute("SELECT seq FROM carpeta_versiones_num WHERE carpeta_id=?", [cid]).fetchone()
    numero = max(ult['numero'] if ult else 0, tope['seq'] if tope else 0) + 1
    conn.execute("INSERT INTO carpeta_versiones_num (carpeta_id, seq) VALUES (?, ?) ON CONFLICT(carpeta_id) DO UPDATE SET seq=excluded.seq", [cid, numero])
    conn.execute("""INSERT INTO carpeta_versiones (carpeta_id, numero, nota, creada_por, creada_en, num_vehiculos,
                    prima_solicitada, prima_mmt, huella, data) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                 [cid, numero, (nota or '')[:500], (usuario or '')[:80], datetime.now(timezone.utc).isoformat(), n, sol, mmt, huella, texto])
    return numero, True


def _version_fila(r):
    return {'numero': r['numero'], 'nombre': f"Oferta {r['numero']}", 'estado': r['estado'], 'nota': r['nota'],
            'creada_por': r['creada_por'], 'creada_en': r['creada_en'], 'num_vehiculos': r['num_vehiculos'],
            'prima_solicitada': r['prima_solicitada'], 'prima_mmt': r['prima_mmt']}


@app.route('/carpetas/<cid>/versiones', methods=['GET'])
@require_key
def get_versiones(cid):
    conn = get_conn()
    try:
        row = conn.execute("SELECT data, updated_at FROM carpetas WHERE id=?", [cid]).fetchone()
        if not row:
            return jsonify({'error': 'Carpeta no encontrada'}), 404
        _, _, n, sol, mmt, huella = _version_foto(json.loads(row['data'] or '{}'))
        filas = conn.execute("""SELECT numero, estado, nota, creada_por, creada_en, num_vehiculos, prima_solicitada, prima_mmt, huella
                                FROM carpeta_versiones WHERE carpeta_id=? ORDER BY numero DESC""", [cid]).fetchall()
        return jsonify({
            'en_curso': {'num_vehiculos': n, 'prima_solicitada': sol, 'prima_mmt': mmt, 'actualizada_en': row['updated_at'],
                         # número de la versión guardada que es idéntica a lo que hay en curso (o null si hay cambios sin guardar como oferta)
                         'igual_a': next((f['numero'] for f in filas if f['huella'] == huella), None)},
            'siguiente': max([f['numero'] for f in filas] + [(conn.execute("SELECT seq FROM carpeta_versiones_num WHERE carpeta_id=?", [cid]).fetchone() or {'seq': 0})['seq']]) + 1,
            'versiones': [_version_fila(f) for f in filas],
        })
    finally:
        conn.close()


@app.route('/carpetas/<cid>/versiones', methods=['POST'])
@require_key
def post_version(cid):
    """Guarda la versión en curso (lo que hay en BD) como la siguiente «Oferta N»."""
    body = request.get_json(silent=True) or {}
    conn = get_conn()
    try:
        row = conn.execute("SELECT data FROM carpetas WHERE id=?", [cid]).fetchone()
        if not row:
            return jsonify({'ok': False, 'error': 'Carpeta no encontrada'}), 404
        numero, creada = _version_guardar(conn, cid, json.loads(row['data'] or '{}'), body.get('usuario'), body.get('nota'))
        if creada:
            conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                         [body.get('usuario') or '', 'version_guardada', f'{cid} · Oferta {numero}', request.remote_addr or '', datetime.now(timezone.utc).isoformat()])
        conn.commit()
        return jsonify({'ok': True, 'numero': numero, 'creada': creada})
    finally:
        conn.close()


@app.route('/carpetas/<cid>/versiones/<int:numero>', methods=['GET'])
@require_key
def get_version(cid, numero):
    conn = get_conn()
    try:
        r = conn.execute("SELECT * FROM carpeta_versiones WHERE carpeta_id=? AND numero=?", [cid, numero]).fetchone()
        if not r:
            return jsonify({'error': 'Versión no encontrada'}), 404
        return jsonify({**_version_fila(r), 'data': json.loads(r['data'] or '{}')})
    finally:
        conn.close()


@app.route('/carpetas/<cid>/versiones/<int:numero>', methods=['PUT'])
@require_key
def put_version(cid, numero):
    """Solo cambia la etiqueta (estado) o la nota. El contenido de una versión no se modifica nunca."""
    body = request.get_json(silent=True) or {}
    conn = get_conn()
    try:
        r = conn.execute("SELECT estado, nota FROM carpeta_versiones WHERE carpeta_id=? AND numero=?", [cid, numero]).fetchone()
        if not r:
            return jsonify({'ok': False, 'error': 'Versión no encontrada'}), 404
        estado = body.get('estado', r['estado'])
        if estado not in _VERSION_ESTADOS:
            return jsonify({'ok': False, 'error': 'Estado no válido'}), 400
        nota = str(body.get('nota', r['nota']) or '')[:500]
        conn.execute("UPDATE carpeta_versiones SET estado=?, nota=? WHERE carpeta_id=? AND numero=?", [estado, nota, cid, numero])
        conn.commit()
        return jsonify({'ok': True})
    finally:
        conn.close()


@app.route('/carpetas/<cid>/versiones/<int:numero>/borrar', methods=['POST'])
@require_key
def borrar_version(cid, numero):
    """Borra una oferta guardada (pedido por el jefe el 30/11). La versión en curso no se toca y los números de las
    demás no cambian. Queda apuntado en la auditoría quién la borró."""
    body = request.get_json(silent=True) or {}
    conn = get_conn()
    try:
        r = conn.execute("SELECT num_vehiculos, prima_mmt, creada_por, creada_en FROM carpeta_versiones WHERE carpeta_id=? AND numero=?", [cid, numero]).fetchone()
        if not r:
            return jsonify({'ok': False, 'error': 'Versión no encontrada'}), 404
        conn.execute("DELETE FROM carpeta_versiones WHERE carpeta_id=? AND numero=?", [cid, numero])
        conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                     [body.get('usuario') or '', 'version_borrada',
                      f"{cid} · Oferta {numero} ({r['num_vehiculos']} veh., MMT {r['prima_mmt']}, creada por {r['creada_por']} el {r['creada_en'][:10]})",
                      request.remote_addr or '', datetime.now(timezone.utc).isoformat()])
        conn.commit()
        return jsonify({'ok': True})
    finally:
        conn.close()


@app.route('/carpetas/<cid>/versiones/<int:numero>/recuperar', methods=['POST'])
@require_key
def recuperar_version(cid, numero):
    """Pone una versión guardada como versión en curso. Antes guarda lo que había en curso como la siguiente
    «Oferta N» (si no era idéntico a la última guardada), así nunca se pierde nada."""
    body = request.get_json(silent=True) or {}
    usuario = body.get('usuario') or ''
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT data FROM carpetas WHERE id=?", [cid]).fetchone()
        v = conn.execute("SELECT data FROM carpeta_versiones WHERE carpeta_id=? AND numero=?", [cid, numero]).fetchone()
        if not row or not v:
            conn.rollback()
            return jsonify({'ok': False, 'error': 'Flota o versión no encontrada'}), 404
        actual = json.loads(row['data'] or '{}')
        guardada, creada = _version_guardar(conn, cid, actual, usuario, f'Guardada automáticamente antes de recuperar la Oferta {numero}')
        ahora = datetime.now(timezone.utc).isoformat()
        nueva = {k: actual[k] for k in _VERSION_FUERA if k in actual}
        nueva.update(json.loads(v['data'] or '{}'))
        nueva['historico'] = list(actual.get('historico') or []) + [{
            'fecha': ahora, 'accion': f'Recuperada la Oferta {numero}',
            'observaciones': (f'Lo que había en curso quedó guardado como Oferta {guardada}' if creada else f'Lo que había en curso ya estaba guardado como Oferta {guardada}'),
            'usuario': usuario}]
        nueva['actualizadaEn'] = ahora
        conn.execute("UPDATE carpetas SET data=?, updated_at=? WHERE id=?", [json.dumps(nueva, ensure_ascii=False), ahora, cid])
        conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                     [usuario, 'version_recuperada', f'{cid} · Oferta {numero} (en curso guardado como Oferta {guardada})', request.remote_addr or '', ahora])
        conn.commit()
        return jsonify({'ok': True, 'recuperada': numero, 'guardada_como': guardada, 'guardada_nueva': creada})
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@app.route('/carpetas', methods=['POST'])
@require_key
def post_carpetas():
    body   = request.get_json(silent=True) or {}
    action = body.get('action')
    conn   = get_conn()
    # LOG temporal para diagnosticar quién reescribe corredor_id
    try:
        import sys
        c_log = body.get('carpeta', {}) if action=='upsert' else {}
        print(f'[POST carpetas] action={action} id={c_log.get("id","-")[:30]} corredor_id={c_log.get("corredor_id","-")}', file=sys.stderr, flush=True)
    except: pass

    try:
        if action == 'upsert':
            c = body.get('carpeta', {})
            cid = str(c.get('id') or '').strip()
            if not cid:
                return jsonify({'ok': False, 'error': 'Falta id de la carpeta'}), 400
            # GUARDADO PARCIAL (fix 23/11): la pantalla Flotas v7 envía una carpeta mínima (nombre, CIF,
            # estado, corredor, vencimiento…), sin `historico`. Antes eso REEMPLAZABA el JSON entero y se
            # perdían histórico, tarifa, comisiones, descuentos y casi toda la cabecera. Una carpeta completa
            # (la del Estudio) siempre trae `historico`; si no viene, se funde con lo que ya hay en BD.
            if 'historico' not in c:
                prev = conn.execute("SELECT data FROM carpetas WHERE id=?", [cid]).fetchone()
                if prev and prev['data']:
                    try:
                        old_full = json.loads(prev['data'])
                        if isinstance(old_full, dict):
                            merged = dict(old_full)
                            new_header = c.get('header')
                            merged.update(c)
                            if isinstance(old_full.get('header'), dict) and isinstance(new_header, dict):
                                merged['header'] = {**old_full['header'], **new_header}
                            c = merged
                    except Exception:
                        pass
            # La ficha de Flotas marca `_sin_corredor` cuando el usuario deja la flota SIN corredor a propósito
            # (sin esa marca, un corredor vacío se interpreta como «no viene» y se conserva el de la BD).
            sin_corredor = bool(c.pop('_sin_corredor', False)) and not c.get('corredor_id')
            nombre, estado, cif, tomador, actividad, corredor_id, creado_por = _extract_carpeta_meta(c)
            # MERGE-PRESERVE: si el cliente envía la carpeta SIN los campos pesados
            # (trabajo, automaticoVehicles, oferta, original, sincoResultados,
            # primasMmtInforme, emision), preservamos los que ya están en BD.
            # Eso evita que un save parcial desde la UI trunque datos previos.
            # Bug detectado 19/11: Vidriera Arandina perdió 44 vehículos por esto.
            PRESERVE_KEYS = ('trabajo', 'automaticoVehicles', 'oferta', 'original',
                             'sincoResultados', 'primasMmtInforme', 'emision',
                             'catalogoSeleccion', 'configCoberturas')
            existing = conn.execute("SELECT data, corredor_id FROM carpetas WHERE id=?", [cid]).fetchone()
            if existing and existing['data']:
                try:
                    old = json.loads(existing['data'])
                    for k in PRESERVE_KEYS:
                        has_key    = k in c
                        has_value  = has_key and c.get(k) not in (None, '', [], {})
                        # Si el campo no viene, o viene vacío cuando antes había contenido → preservar
                        if not has_value and k in old and old[k] not in (None, '', [], {}):
                            c[k] = old[k]
                except Exception:
                    pass
            # PRESERVAR corredor_id de la columna si el cliente envía null o un ID fantasma
            # (p.ej. tras un dedupe, la UI aún tiene el ID viejo cacheado).
            if corredor_id:
                existe_cor = conn.execute("SELECT 1 FROM corredores WHERE id=?", [corredor_id]).fetchone()
                if not existe_cor:
                    # cliente envió ID inexistente → preservar lo que hay en BD (que está validado)
                    corredor_id = existing['corredor_id'] if existing else None
            elif existing and existing['corredor_id'] and not sin_corredor:
                # cliente envió null, preservar BD
                corredor_id = existing['corredor_id']
            # También limpiar corredor_id dentro del JSON data para que la próxima vez
            # el cliente lo reciba correcto
            if corredor_id:
                c['corredor_id'] = corredor_id
            elif 'corredor_id' in c and not c['corredor_id']:
                c['corredor_id'] = None
            conn.execute("""
                INSERT INTO carpetas
                    (id, nombre, estado, cif, tomador, actividad, corredor_id,
                     creado_por, updated_at, data)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    nombre=excluded.nombre, estado=excluded.estado,
                    cif=excluded.cif, tomador=excluded.tomador,
                    actividad=excluded.actividad, corredor_id=excluded.corredor_id,
                    updated_at=excluded.updated_at, data=excluded.data
            """, [cid, nombre, estado, cif, tomador, actividad, corredor_id,
                  creado_por, now_iso(), json.dumps(c)])
            conn.commit()

        elif action == 'delete':
            cid = body.get('id')
            previa = conn.execute("SELECT nombre, estado FROM carpetas WHERE id=?", [cid]).fetchone()
            conn.execute("DELETE FROM sesiones_activas WHERE carpeta_id=?", [cid])
            conn.execute("DELETE FROM carpetas WHERE id=?", [cid])
            if previa:
                # Queda constancia de quién borra cada flota (también las contratadas)
                conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                             [str(body.get('usuario') or '')[:80], 'flota_borrar', f"{previa['nombre']} · estaba {previa['estado']} · id {cid}",
                              request.remote_addr or '', now_iso()])
            conn.commit()

        elif action == 'replaceAll':
            carpetas = body.get('carpetas', [])
            try:
                conn.execute("DELETE FROM carpetas")
                for c in carpetas:
                    cid = str(c.get('id') or '').strip()
                    if not cid:
                        continue
                    nombre, estado, cif, tomador, actividad, corredor_id, creado_por = _extract_carpeta_meta(c)
                    conn.execute("""
                        INSERT INTO carpetas
                            (id, nombre, estado, cif, tomador, actividad, corredor_id,
                             creado_por, updated_at, data)
                        VALUES (?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(id) DO UPDATE SET
                            nombre=excluded.nombre, estado=excluded.estado,
                            cif=excluded.cif, tomador=excluded.tomador,
                            actividad=excluded.actividad, corredor_id=excluded.corredor_id,
                            updated_at=excluded.updated_at, data=excluded.data
                    """, [cid, nombre, estado, cif, tomador, actividad, corredor_id,
                          creado_por, now_iso(), json.dumps(c)])
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        else:
            return jsonify({'error': 'Acción desconocida'}), 400
    finally:
        conn.close()

    return jsonify({'ok': True})


# ─── CORREDORES ───────────────────────────────────────────────────────────────

@app.route('/corredores', methods=['GET'])
@require_key
def get_corredores():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM corredores ORDER BY nombre ASC").fetchall()
    conn.close()

    result = []
    for row in rows:
        r = dict(row)
        result.append({
            'id':                  r['id'],
            'codigo':              r.get('codigo', ''),
            'nombre':              r.get('nombre', ''),
            'cif':                 r.get('cif', ''),
            'domicilio':           r.get('domicilio', ''),
            'comisionBase':        r.get('comision', 0),
            'porcentajeComision':  r.get('comision', 0),
            'comisionExtra':       r.get('comision_extra', 0),
            'periodicidad':        r.get('periodicidad', 'mensual'),
            'formaPago':           r.get('forma_pago', ''),
            'contacto':            r.get('contacto', ''),
            'email':               r.get('email', ''),
            'telefono':            r.get('telefono', ''),
            'observaciones':       r.get('observaciones', ''),
            'sucursal':            r.get('sucursal') or None,
            'comercial':           r.get('comercial') or None,
            'idPerceptor':         r.get('id_perceptor', ''),
            'creado_por':          r.get('creado_por', ''),
            'creadoEn':            r.get('created_at', ''),
            'actualizadoEn':       r.get('updated_at', ''),
        })
    return jsonify(result)


@app.route('/corredores', methods=['POST'])
@require_key
def post_corredores():
    body   = request.get_json(silent=True) or {}
    action = body.get('action')
    conn   = get_conn()

    try:
        if action == 'upsert':
            c = body.get('corredor', {})
            comision = float(
                c.get('comisionBase')
                if c.get('comisionBase') is not None
                else (c.get('porcentajeComision') if c.get('porcentajeComision') is not None else c.get('comision', 0))
            )
            comision_extra = float(c.get('comisionExtra') if c.get('comisionExtra') is not None else 0)
            conn.execute("""
                INSERT INTO corredores
                    (id, codigo, nombre, cif, domicilio, comision, comision_extra, periodicidad,
                     forma_pago, contacto, email, telefono, observaciones,
                     sucursal, comercial, id_perceptor, creado_por, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    codigo=excluded.codigo, nombre=excluded.nombre,
                    cif=excluded.cif, domicilio=excluded.domicilio,
                    comision=excluded.comision, comision_extra=excluded.comision_extra,
                    periodicidad=excluded.periodicidad,
                    forma_pago=excluded.forma_pago, contacto=excluded.contacto,
                    email=excluded.email, telefono=excluded.telefono,
                    observaciones=excluded.observaciones, sucursal=excluded.sucursal,
                    comercial=excluded.comercial, id_perceptor=excluded.id_perceptor,
                    updated_at=excluded.updated_at
            """, [
                c['id'], c.get('codigo', ''), c.get('nombre', ''), c.get('cif', ''),
                c.get('domicilio', ''), comision, comision_extra, c.get('periodicidad', 'mensual'),
                c.get('formaPago', ''), c.get('contacto', ''), c.get('email', ''),
                c.get('telefono', ''), c.get('observaciones', ''),
                c.get('sucursal') or '', c.get('comercial') or '',
                c.get('idPerceptor', ''),
                c.get('creado_por', ''), now_iso(),
            ])
            conn.commit()

        elif action == 'delete':
            conn.execute("DELETE FROM corredores WHERE id=?", [body.get('id')])
            conn.commit()

        elif action == 'upsertBatch':
            lista = body.get('corredores', [])
            if not lista:
                return jsonify({'error': 'Sin corredores'}), 400
            try:
                for c in lista:
                    comision = float(
                        c.get('comisionBase')
                        if c.get('comisionBase') is not None
                        else (c.get('porcentajeComision') if c.get('porcentajeComision') is not None else c.get('comision', 0))
                    )
                    comision_extra = float(c.get('comisionExtra') if c.get('comisionExtra') is not None else 0)
                    conn.execute("""
                        INSERT INTO corredores
                            (id, codigo, nombre, cif, domicilio, comision, comision_extra, periodicidad,
                             forma_pago, contacto, email, telefono, observaciones,
                             sucursal, comercial, id_perceptor, creado_por, updated_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(id) DO UPDATE SET
                            codigo=excluded.codigo, nombre=excluded.nombre,
                            cif=excluded.cif, domicilio=excluded.domicilio,
                            comision=excluded.comision, comision_extra=excluded.comision_extra,
                            periodicidad=excluded.periodicidad,
                            forma_pago=excluded.forma_pago, contacto=excluded.contacto,
                            email=excluded.email, telefono=excluded.telefono,
                            observaciones=excluded.observaciones, sucursal=excluded.sucursal,
                            comercial=excluded.comercial,
                            id_perceptor=excluded.id_perceptor,
                            updated_at=excluded.updated_at
                    """, [
                        c['id'], c.get('codigo', ''), c.get('nombre', ''), c.get('cif', ''),
                        c.get('domicilio', ''), comision, comision_extra, c.get('periodicidad', 'mensual'),
                        c.get('formaPago', ''), c.get('contacto', ''), c.get('email', ''),
                        c.get('telefono', ''), c.get('observaciones', ''),
                        c.get('sucursal') or '', c.get('comercial') or '',
                        c.get('idPerceptor', ''),
                        c.get('creado_por', ''), now_iso(),
                    ])
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        elif action == 'deleteAll':
            conn.execute("DELETE FROM corredores")
            conn.commit()

        else:
            return jsonify({'error': 'Acción desconocida'}), 400
    finally:
        conn.close()

    return jsonify({'ok': True})


# ─── SESIONES ─────────────────────────────────────────────────────────────────

@app.route('/sesion', methods=['POST'])
@require_key
def post_sesion():
    body       = request.get_json(silent=True) or {}
    action     = body.get('action')
    carpeta_id = body.get('carpeta_id')
    username   = body.get('username')

    if not carpeta_id or not username:
        return jsonify({'error': 'carpeta_id y username requeridos'}), 400

    conn = get_conn()
    try:
        if action in ('join', 'heartbeat'):
            conn.execute("""
                INSERT INTO sesiones_activas (carpeta_id, username, last_seen)
                VALUES (?, ?, ?)
                ON CONFLICT(carpeta_id, username) DO UPDATE SET last_seen=excluded.last_seen
            """, [carpeta_id, username, now_iso()])
            conn.commit()
        elif action == 'leave':
            conn.execute(
                "DELETE FROM sesiones_activas WHERE carpeta_id=? AND username=?",
                [carpeta_id, username]
            )
            conn.commit()
        else:
            return jsonify({'error': 'Acción desconocida'}), 400
    finally:
        conn.close()

    return jsonify({'ok': True})


# ─── USUARIOS ─────────────────────────────────────────────────────────────────

@app.route('/usuarios', methods=['GET'])
@require_key
def get_usuarios():
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, username, rol, created_at FROM usuarios ORDER BY username"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


# ─── SILVERDAT CACHE ──────────────────────────────────────────────────────────

@app.route('/silverdat-cache/<matricula>', methods=['GET'])
@require_key
def get_silverdat_cache(matricula):
    conn = get_conn()
    row = conn.execute(
        'SELECT datos, fecha_consulta FROM vehiculos_silverdat WHERE matricula=?',
        [matricula.strip().upper()]
    ).fetchone()
    conn.close()
    if not row:
        return jsonify({'ok': False}), 404
    return jsonify({'ok': True, 'datos': row['datos'], 'fecha_consulta': row['fecha_consulta']})


@app.route('/silverdat-cache', methods=['POST'])
@require_key
def post_silverdat_cache():
    body = request.get_json(silent=True) or {}
    matricula      = str(body.get('matricula', '')).strip().upper()
    datos          = body.get('datos', '')
    consultado_por = str(body.get('consultado_por', '')).strip()
    carpeta_id     = str(body.get('carpeta_id', '')).strip()
    carpeta_nombre = str(body.get('carpeta_nombre', '')).strip()
    corredor_id    = str(body.get('corredor_id', '')).strip()

    if not matricula or not datos:
        return jsonify({'ok': False, 'error': 'Faltan datos'}), 400

    ts = now_iso()
    conn = get_conn()
    try:
        conn.execute("""
            INSERT INTO vehiculos_silverdat (matricula, datos, fecha_consulta)
            VALUES (?, ?, ?)
            ON CONFLICT(matricula) DO UPDATE SET datos=excluded.datos, fecha_consulta=excluded.fecha_consulta
        """, [matricula, datos, ts])
        conn.execute("""
            INSERT INTO historial_silverdat
                (matricula, fecha_consulta, consultado_por, carpeta_id, carpeta_nombre, corredor_id)
            VALUES (?, ?, ?, ?, ?, ?)
        """, [matricula, ts, consultado_por, carpeta_id, carpeta_nombre, corredor_id])
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ─── SILVERDAT SESSION (compartida entre instancias PM2) ─────────────────────

@app.route('/silverdat-session', methods=['GET', 'POST'])
@require_key
def silverdat_session_endpoint():
    conn = get_conn()
    try:
        if request.method == 'GET':
            row = conn.execute("SELECT * FROM silverdat_session WHERE id=1").fetchone()
            if not row:
                return jsonify({'ok': False})
            expires = datetime.fromisoformat(row['expires_at'])
            if datetime.now(timezone.utc) > expires.replace(tzinfo=timezone.utc) if expires.tzinfo is None else datetime.now(timezone.utc) > expires:
                conn.execute("DELETE FROM silverdat_session WHERE id=1")
                conn.commit()
                return jsonify({'ok': False})
            return jsonify({
                'ok': True,
                'cookie': row['cookie'],
                'dat_id': row['dat_id'],
                'logged_in_at': row['logged_in_at'],
                'expires_at': row['expires_at'],
            })
        else:
            body = request.get_json(silent=True) or {}
            if body.get('clear'):
                conn.execute("DELETE FROM silverdat_session WHERE id=1")
                conn.commit()
                return jsonify({'ok': True})
            cookie = body.get('cookie', '')
            if not cookie:
                return jsonify({'ok': False, 'error': 'cookie requerida'}), 400
            conn.execute("""
                INSERT OR REPLACE INTO silverdat_session (id, cookie, dat_id, logged_in_at, expires_at)
                VALUES (1, ?, ?, ?, ?)
            """, [cookie, body.get('dat_id', ''), body.get('logged_in_at', now_iso()), body.get('expires_at', now_iso())])
            conn.commit()
            return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@app.route('/silverdat-historial', methods=['GET'])
@require_key
def get_silverdat_historial():
    conn = get_conn()
    rows = conn.execute("""
        SELECT h.id, h.matricula, h.fecha_consulta, h.consultado_por,
               h.carpeta_id, h.carpeta_nombre, h.corredor_id,
               COALESCE(c.nombre, '') AS corredor_nombre
        FROM historial_silverdat h
        LEFT JOIN corredores c ON c.id = h.corredor_id
        ORDER BY h.fecha_consulta DESC
    """).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/silverdat-historial/check', methods=['POST'])
@require_key
def check_silverdat_historial():
    body = request.get_json(silent=True) or {}
    matriculas = [str(m).strip().upper() for m in body.get('matriculas', []) if str(m).strip()]
    if not matriculas:
        return jsonify({'ok': True, 'conocidas': []})

    placeholders = ','.join('?' * len(matriculas))
    conn = get_conn()
    rows = conn.execute(f"""
        SELECT h.matricula, MAX(h.fecha_consulta) AS fecha_consulta,
               h.consultado_por, h.carpeta_nombre, h.corredor_id,
               COALESCE(c.nombre, '') AS corredor_nombre
        FROM historial_silverdat h
        LEFT JOIN corredores c ON c.id = h.corredor_id
        WHERE h.matricula IN ({placeholders})
        GROUP BY h.matricula
    """, matriculas).fetchall()
    conn.close()
    return jsonify({'ok': True, 'conocidas': [dict(r) for r in rows]})


# ─── ADMIN — PRIMAS ───────────────────────────────────────────────────────────

@app.route('/admin/primas', methods=['GET'])
@require_key
def get_primas():
    conn = get_conn()
    rows = conn.execute(
        "SELECT tipo_vehiculo, cobertura, ambito, prima, updated_at, updated_by FROM primas_config ORDER BY tipo_vehiculo, ambito, cobertura"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/admin/primas', methods=['PUT'])
@require_key
def put_primas():
    body    = request.get_json(silent=True) or {}
    updates = body.get('updates', [])  # [{tipo_vehiculo, cobertura, ambito, prima}]
    by      = str(body.get('updated_by', '')).strip()
    if not updates:
        return jsonify({'error': 'Sin datos'}), 400

    ts = now_iso()
    conn = get_conn()
    try:
        for u in updates:
            conn.execute("""
                INSERT INTO primas_config (tipo_vehiculo, cobertura, ambito, prima, updated_at, updated_by)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(tipo_vehiculo, cobertura, ambito)
                DO UPDATE SET prima=excluded.prima, updated_at=excluded.updated_at, updated_by=excluded.updated_by
            """, [u['tipo_vehiculo'], u['cobertura'], u['ambito'], float(u['prima']), ts, by])
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True, 'updated': len(updates)})


# ─── ADMIN — AJUSTES ──────────────────────────────────────────────────────────

@app.route('/admin/ajustes', methods=['GET'])
@require_key
def get_ajustes():
    conn = get_conn()
    rows = conn.execute("SELECT clave, valor, descripcion, updated_at FROM ajustes_config ORDER BY clave").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/admin/ajustes', methods=['PUT'])
@require_key
def put_ajustes():
    body    = request.get_json(silent=True) or {}
    updates = body.get('updates', [])  # [{clave, valor}]
    if not updates:
        return jsonify({'error': 'Sin datos'}), 400

    ts = now_iso()
    conn = get_conn()
    try:
        for u in updates:
            conn.execute("""
                UPDATE ajustes_config SET valor=?, updated_at=? WHERE clave=?
            """, [float(u['valor']), ts, u['clave']])
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True})


# ─── ADMIN — AUDITORÍA ────────────────────────────────────────────────────────

@app.route('/admin/audit', methods=['POST'])
@require_key
def post_audit():
    body    = request.get_json(silent=True) or {}
    usuario = str(body.get('usuario', '')).strip()
    accion  = str(body.get('accion', '')).strip()
    detalle = str(body.get('detalle', '')).strip()
    ip      = str(body.get('ip', '')).strip()

    if not accion:
        return jsonify({'error': 'accion requerida'}), 400

    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
            [usuario, accion, detalle, ip, now_iso()]
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True})


@app.route('/admin/audit', methods=['GET'])
@require_key
def get_audit():
    limit  = min(int(request.args.get('limit', 100)), 500)
    offset = int(request.args.get('offset', 0))
    user   = request.args.get('usuario', '')
    date   = request.args.get('fecha', '')

    query  = "SELECT id, usuario, accion, detalle, ip, ts FROM audit_log WHERE 1=1"
    params = []
    if user:
        query += " AND UPPER(usuario)=?"
        params.append(user.upper())
    if date:
        query += " AND ts LIKE ?"
        params.append(f"{date}%")
    query += " ORDER BY ts DESC LIMIT ? OFFSET ?"
    params += [limit, offset]

    conn = get_conn()
    rows = conn.execute(query, params).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    conn.close()
    return jsonify({'rows': [dict(r) for r in rows], 'total': total})


# ─── ADMIN — MEJORAS ──────────────────────────────────────────────────────────

@app.route('/admin/mejoras', methods=['GET'])
@require_key
def get_mejoras():
    estado = request.args.get('estado', '')
    query  = "SELECT id, usuario, titulo, descripcion, estado, ts FROM mejoras"
    params = []
    if estado:
        query += " WHERE estado=?"
        params.append(estado)
    query += " ORDER BY ts DESC"

    conn = get_conn()
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/admin/mejoras', methods=['POST'])
@require_key
def post_mejora():
    body = request.get_json(silent=True) or {}
    usuario     = str(body.get('usuario', '')).strip()
    titulo      = str(body.get('titulo', '')).strip()
    descripcion = str(body.get('descripcion', '')).strip()

    if not titulo or not descripcion:
        return jsonify({'error': 'titulo y descripcion requeridos'}), 400

    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO mejoras (usuario, titulo, descripcion, estado, ts) VALUES (?, ?, ?, 'pendiente', ?)",
            [usuario, titulo, descripcion, now_iso()]
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True})


@app.route('/admin/mejoras/<int:mejora_id>', methods=['PUT'])
@require_key
def put_mejora(mejora_id):
    body   = request.get_json(silent=True) or {}
    estado = str(body.get('estado', '')).strip()
    if estado not in ('pendiente', 'revisando', 'aprobada', 'descartada'):
        return jsonify({'error': 'Estado inválido'}), 400

    conn = get_conn()
    try:
        conn.execute("UPDATE mejoras SET estado=? WHERE id=?", [estado, mejora_id])
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True})


# ─── ADMIN — ESTADÍSTICAS ─────────────────────────────────────────────────────

@app.route('/admin/stats', methods=['GET'])
@require_key
def get_stats():
    conn = get_conn()
    try:
        hoy   = datetime.now(timezone.utc).strftime('%Y-%m-%d')
        mes   = datetime.now(timezone.utc).strftime('%Y-%m')

        total_carpetas   = conn.execute("SELECT COUNT(*) FROM carpetas").fetchone()[0]
        carpetas_estudio = conn.execute("SELECT COUNT(*) FROM carpetas WHERE estado='EN ESTUDIO'").fetchone()[0]
        carpetas_contrat = conn.execute("SELECT COUNT(*) FROM carpetas WHERE estado='CONTRATADA'").fetchone()[0]
        total_corredores = conn.execute("SELECT COUNT(*) FROM corredores").fetchone()[0]
        total_usuarios   = conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]
        sd_hoy           = conn.execute("SELECT COUNT(*) FROM historial_silverdat WHERE fecha_consulta LIKE ?", [f"{hoy}%"]).fetchone()[0]
        sd_mes           = conn.execute("SELECT COUNT(*) FROM historial_silverdat WHERE fecha_consulta LIKE ?", [f"{mes}%"]).fetchone()[0]
        sd_total         = conn.execute("SELECT COUNT(*) FROM vehiculos_silverdat").fetchone()[0]
        mejoras_pend     = conn.execute("SELECT COUNT(*) FROM mejoras WHERE estado='pendiente'").fetchone()[0]
        acciones_hoy     = conn.execute("SELECT COUNT(*) FROM audit_log WHERE ts LIKE ?", [f"{hoy}%"]).fetchone()[0]

        ultimas_acciones = conn.execute("""
            SELECT usuario, accion, detalle, ts FROM audit_log
            ORDER BY ts DESC LIMIT 10
        """).fetchall()

    finally:
        conn.close()

    return jsonify({
        'carpetas': {
            'total': total_carpetas,
            'en_estudio': carpetas_estudio,
            'contratadas': carpetas_contrat,
        },
        'corredores': total_corredores,
        'usuarios': total_usuarios,
        'silverdat': {
            'hoy': sd_hoy,
            'mes': sd_mes,
            'cache_total': sd_total,
        },
        'mejoras_pendientes': mejoras_pend,
        'acciones_hoy': acciones_hoy,
        'ultimas_acciones': [dict(r) for r in ultimas_acciones],
    })


# ─── FLOTAS HISTÓRICAS ────────────────────────────────────────────────────────

import uuid as _uuid

@app.route('/flotas-historicas', methods=['GET'])
@require_key
def get_flotas_historicas():
    estado = request.args.get('estado', '').strip()
    cif    = request.args.get('cif',    '').strip()
    q      = request.args.get('q',      '').strip()
    conn   = get_conn()

    if cif:
        rows = conn.execute(
            "SELECT * FROM flotas_historicas WHERE upper(trim(cif)) = upper(?) ORDER BY nombre",
            (cif,)
        ).fetchall()
    elif q:
        words = [w for w in q.upper().split() if len(w) >= 2]
        if words:
            conds  = ' AND '.join(['(upper(nombre) LIKE ? OR upper(tomador) LIKE ?)'] * len(words))
            params = []
            for w in words:
                params.extend([f'%{w}%', f'%{w}%'])
            rows = conn.execute(
                f"SELECT * FROM flotas_historicas WHERE {conds} ORDER BY nombre LIMIT 30",
                params
            ).fetchall()
        else:
            rows = []
    elif estado:
        rows = conn.execute(
            "SELECT * FROM flotas_historicas WHERE estado=? ORDER BY updated_at DESC",
            (estado.upper(),)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM flotas_historicas ORDER BY updated_at DESC"
        ).fetchall()

    conn.close()
    result = []
    for row in rows:
        r = dict(row)
        try:
            r['coberturas'] = json.loads(r['coberturas'])
        except Exception:
            r['coberturas'] = []
        result.append(r)
    return jsonify(result)


@app.route('/flotas-historicas', methods=['POST'])
@require_key
def post_flotas_historicas():
    body = request.get_json(silent=True) or {}
    fid  = str(_uuid.uuid4())
    ts   = now_iso()
    coberturas = json.dumps(body.get('coberturas', []))
    conn = get_conn()
    try:
        conn.execute("""
            INSERT INTO flotas_historicas
              (id, nombre, estado, tomador, cif, actividad,
               corredor_nombre, comision, coberturas, prima_total,
               fecha_inicio, fecha_vencimiento, periodicidad,
               num_poliza, compania, total_vehiculos, categoria_flota,
               notas, created_by, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, [
            fid,
            str(body.get('nombre', '')).strip(),
            str(body.get('estado', 'CONTRATADA')).upper().strip(),
            str(body.get('tomador', '')).strip(),
            str(body.get('cif', '')).strip(),
            str(body.get('actividad', '')).strip(),
            str(body.get('corredor_nombre', '')).strip(),
            float(body.get('comision', 0) or 0),
            coberturas,
            float(body.get('prima_total', 0) or 0),
            str(body.get('fecha_inicio', '')).strip(),
            str(body.get('fecha_vencimiento', '')).strip(),
            str(body.get('periodicidad', 'anual')).strip(),
            str(body.get('num_poliza', '')).strip(),
            str(body.get('compania', '')).strip(),
            int(body.get('total_vehiculos', 0) or 0),
            str(body.get('categoria_flota', '')).strip(),
            str(body.get('notas', '')).strip(),
            str(body.get('created_by', '')).strip(),
            ts, ts,
        ])
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True, 'id': fid}), 201


@app.route('/flotas-historicas/<fid>', methods=['PUT'])
@require_key
def put_flota_historica(fid):
    body = request.get_json(silent=True) or {}
    ts   = now_iso()
    coberturas = json.dumps(body.get('coberturas', []))
    conn = get_conn()
    try:
        conn.execute("""
            UPDATE flotas_historicas SET
              nombre=?, estado=?, tomador=?, cif=?, actividad=?,
              corredor_nombre=?, comision=?, coberturas=?, prima_total=?,
              fecha_inicio=?, fecha_vencimiento=?, periodicidad=?,
              num_poliza=?, compania=?, total_vehiculos=?, categoria_flota=?,
              notas=?, updated_at=?
            WHERE id=?
        """, [
            str(body.get('nombre', '')).strip(),
            str(body.get('estado', 'CONTRATADA')).upper().strip(),
            str(body.get('tomador', '')).strip(),
            str(body.get('cif', '')).strip(),
            str(body.get('actividad', '')).strip(),
            str(body.get('corredor_nombre', '')).strip(),
            float(body.get('comision', 0) or 0),
            coberturas,
            float(body.get('prima_total', 0) or 0),
            str(body.get('fecha_inicio', '')).strip(),
            str(body.get('fecha_vencimiento', '')).strip(),
            str(body.get('periodicidad', 'anual')).strip(),
            str(body.get('num_poliza', '')).strip(),
            str(body.get('compania', '')).strip(),
            int(body.get('total_vehiculos', 0) or 0),
            str(body.get('categoria_flota', '')).strip(),
            str(body.get('notas', '')).strip(),
            ts, fid,
        ])
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True})


@app.route('/flotas-historicas/<fid>', methods=['DELETE'])
@require_key
def delete_flota_historica(fid):
    conn = get_conn()
    try:
        conn.execute("DELETE FROM flotas_historicas WHERE id=?", [fid])
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True})


# ─── Motor de primas ──────────────────────────────────────────────────────────

@app.route('/motor/stats', methods=['GET'])
@require_key
def get_motor_stats():
    """Devuelve estadísticas MMT para una tipología y foto dada."""
    tipologia  = request.args.get('tipologia', '').strip()
    fecha_foto = request.args.get('fecha_foto', '').strip()
    if not tipologia:
        return jsonify({'error': 'tipologia requerida'}), 400
    conn = get_conn()
    try:
        q = "SELECT * FROM mmt_stats WHERE tipologia=?"
        params = [tipologia]
        if fecha_foto:
            q += " AND fecha_foto=?"
            params.append(fecha_foto)
        q += " ORDER BY id_garantia, id_cobertura, fecha_foto"
        rows = conn.execute(q, params).fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


@app.route('/motor/tipologias', methods=['GET'])
@require_key
def get_motor_tipologias():
    """Devuelve el mapeo ORION tipo_vehiculo → MMT tipología."""
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM mmt_tipologia_map ORDER BY orion_tipo").fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


@app.route('/motor/params', methods=['GET'])
@require_key
def get_motor_params():
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM motor_params ORDER BY clave").fetchall()
        result = []
        for r in rows:
            d = dict(r)
            # foto_activa puede llegar como int/float; normalizarla siempre a string
            if d.get('clave') == 'foto_activa' and d.get('valor') is not None:
                raw = d['valor']
                d['valor'] = str(int(raw)) if isinstance(raw, (int, float)) else str(raw).strip()
            result.append(d)
        return jsonify({'params': result})
    finally:
        conn.close()


@app.route('/motor/params', methods=['PUT'])
@require_key
def put_motor_params():
    """Actualiza parámetros económicos del motor. Body: {clave: valor, ...}"""
    data = request.get_json(force=True) or {}
    usuario = request.headers.get('X-Username', 'sistema')
    conn = get_conn()
    try:
        for clave, valor in data.items():
            # foto_activa se trata como entero (p.ej. 202609) para evitar ambigüedad REAL vs TEXT
            if clave == 'foto_activa' and valor is not None:
                try: valor = int(str(valor).strip())
                except (ValueError, TypeError): pass
            conn.execute("""
                INSERT INTO motor_params (clave, valor, updated_at, updated_by)
                VALUES (?, ?, datetime('now'), ?)
                ON CONFLICT(clave) DO UPDATE SET
                    valor=excluded.valor,
                    updated_at=excluded.updated_at,
                    updated_by=excluded.updated_by
            """, [clave, valor, usuario])
        conn.commit()
        return jsonify({'ok': True})
    finally:
        conn.close()


@app.route('/motor/catalogo', methods=['GET'])
@require_key
def get_motor_catalogo():
    """Busca vehículos en mmt_catalogo_vehiculos. Params: marca, modelo, id_clase, q (búsqueda libre)."""
    marca    = request.args.get('marca', '').strip().upper()
    modelo   = request.args.get('modelo', '').strip().upper()
    id_clase = request.args.get('id_clase', '').strip().upper()
    q        = request.args.get('q', '').strip().upper()
    limit    = min(int(request.args.get('limit', 50)), 200)

    filters, params = [], []
    if marca:    filters.append("UPPER(marca) LIKE ?");   params.append(f'%{marca}%')
    if modelo:   filters.append("UPPER(modelo) LIKE ?");  params.append(f'%{modelo}%')
    if id_clase: filters.append("UPPER(id_clase) = ?");   params.append(id_clase)
    if q:
        filters.append("(UPPER(marca) LIKE ? OR UPPER(modelo) LIKE ? OR UPPER(version) LIKE ?)")
        params.extend([f'%{q}%', f'%{q}%', f'%{q}%'])
    if not filters:
        return jsonify({'error': 'Se requiere al menos un parámetro de búsqueda'}), 400

    sql = f"SELECT * FROM mmt_catalogo_vehiculos WHERE {' AND '.join(filters)} ORDER BY marca, modelo LIMIT ?"
    params.append(limit)
    conn = get_conn()
    try:
        rows = conn.execute(sql, params).fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


@app.route('/motor/coberturas', methods=['GET'])
@require_key
def get_motor_coberturas():
    """Devuelve el catálogo de coberturas. Params: categoria (1a_categoria|2a_categoria|motos)."""
    categoria = request.args.get('categoria', '').strip()
    conn = get_conn()
    try:
        if categoria:
            rows = conn.execute(
                "SELECT * FROM mmt_coberturas_catalog WHERE categoria=? ORDER BY id",
                [categoria]
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM mmt_coberturas_catalog ORDER BY categoria, id"
            ).fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


@app.route('/motor/primas-medias', methods=['GET'])
@require_key
def get_motor_primas_medias():
    """Devuelve primas medias MMT. Params: tipologia, fecha_foto, id_cobertura."""
    tipologia    = request.args.get('tipologia', '').strip()
    fecha_foto   = request.args.get('fecha_foto', '').strip()
    id_cobertura = request.args.get('id_cobertura', '').strip()
    conn = get_conn()
    try:
        filters, params = [], []
        if tipologia:    filters.append("tipologia=?");    params.append(tipologia)
        if fecha_foto:   filters.append("fecha_foto=?");   params.append(fecha_foto)
        if id_cobertura: filters.append("id_cobertura=?"); params.append(id_cobertura)
        where = f"WHERE {' AND '.join(filters)}" if filters else ''
        rows = conn.execute(
            f"SELECT * FROM mmt_primas_medias {where} ORDER BY tipologia, id_garantia, id_cobertura, fecha_foto",
            params
        ).fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


@app.route('/motor/import', methods=['POST'])
@require_key
def post_motor_import():
    """
    Importa estadísticas desde TARIFAS.zip.
    Body JSON: { "zip_path": "/ruta/a/TARIFAS.zip" }
    Solo accesible con API key válida (uso interno / admin).
    """
    from motor_import import import_zip, verify_import
    data = request.get_json(force=True) or {}
    zip_path = data.get('zip_path', '').strip()
    usuario  = request.headers.get('X-Username', 'sistema')
    if not zip_path:
        return jsonify({'error': 'zip_path requerido'}), 400
    if not os.path.isfile(zip_path):
        return jsonify({'error': f'Archivo no encontrado: {zip_path}'}), 404

    result = import_zip(zip_path, usuario=usuario)
    if not result['ok']:
        return jsonify({'error': result['error']}), 500

    verification = verify_import()
    result['verificacion'] = verification
    return jsonify(result)


@app.route('/motor/diagnostico', methods=['POST'])
@require_key
def post_motor_diagnostico():
    """
    Calcula el diagnóstico de coste para un grupo de vehículos.

    Body JSON:
    {
      "tipologia_mmt": "TRACTOCAMION",      # nombre exacto en mmt_stats
      "n_vehiculos": 20,
      "sinco_freq": 0.16,                   # frecuencia RC SINCO del grupo (null si no disponible)
      "coberturas": ["RCO_1","RCO_2","DEFC_1"],  # garantías hija contratadas
      "fecha_foto": "202609"                # snapshot a usar
    }

    Respuesta: coste por garantía, escenarios RC, estado, advertencias.
    """
    data = request.get_json(force=True) or {}
    tipologia   = data.get('tipologia_mmt', '').strip()
    n_veh       = data.get('n_vehiculos', 0)
    sinco_freq  = data.get('sinco_freq')        # puede ser null
    coberturas  = data.get('coberturas', [])    # lista de id_cobertura
    fecha_foto  = (data.get('fecha_foto') or '').strip()

    if not fecha_foto:
        conn_p = get_conn()
        try:
            fp = conn_p.execute("SELECT valor FROM motor_params WHERE clave='foto_activa'").fetchone()
            if fp and fp['valor'] is not None:
                # valor puede ser int/float cuando SQLite convierte el texto '202609'
                raw = fp['valor']
                fecha_foto = str(int(raw)) if isinstance(raw, (int, float)) else str(raw).strip()
        finally:
            conn_p.close()
    if not fecha_foto:
        fecha_foto = '202609'

    if not tipologia or n_veh <= 0:
        return jsonify({'error': 'tipologia_mmt y n_vehiculos > 0 requeridos'}), 400

    conn = get_conn()
    try:
        # Cargar todos los registros de esta tipología y foto
        rows = conn.execute(
            "SELECT * FROM mmt_stats WHERE tipologia=? AND fecha_foto=?",
            [tipologia, fecha_foto]
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return jsonify({
            'estado': 'no_calculable',
            'advertencias': [f'Sin datos MMT para {tipologia} / {fecha_foto}'],
            'grupos': [],
        })

    stats_by_cob = {r['id_cobertura']: dict(r) for r in rows}
    advertencias = []
    grupos = []

    # LCE_1 = "Subsidio por Paralización del vehículo" — no equivale al producto
    # AV completo. Se usa como proxy cuando la tipología no tiene AV_1 en mmt_stats.
    if 'LCE_1' in coberturas:
        advertencias.append(
            'LCE_1 (Subsidio por Paralización del vehículo) utilizado como referencia '
            'de Asistencia en Viaje — equivalencia con el producto AV completo no '
            'verificada documentalmente. La prima de esta cobertura es orientativa.'
        )

    # ── RC historial multi-foto (contexto comparativo) ────────────────────────
    conn2 = get_conn()
    try:
        rc_hist_rows = conn2.execute(
            "SELECT fecha_foto, prima, coste, exposicion, stros, lr FROM mmt_stats "
            "WHERE tipologia=? AND id_cobertura='RCO_1' ORDER BY fecha_foto",
            [tipologia]
        ).fetchall()
        rco2_hist = {r['fecha_foto']: dict(r) for r in conn2.execute(
            "SELECT fecha_foto, prima, coste, exposicion FROM mmt_stats "
            "WHERE tipologia=? AND id_cobertura='RCO_2' ORDER BY fecha_foto",
            [tipologia]
        ).fetchall()}
    finally:
        conn2.close()

    rc_historial_fotos = []
    for rh in rc_hist_rows:
        f = rh['fecha_foto']
        r2h = rco2_hist.get(f)
        exp1 = rh['exposicion'] or 0
        cp1  = rh['coste']  / exp1 if exp1 > 0 else 0
        pm1  = (rh['prima'] / exp1) if (rh['prima'] is not None and exp1 > 0) else 0
        exp2 = (r2h['exposicion'] or 0) if r2h else 0
        cp2  = (r2h['coste'] / exp2) if (r2h and exp2 > 0) else 0
        pm2  = (r2h['prima'] / exp2) if (r2h and r2h['prima'] is not None and exp2 > 0) else 0
        rc_historial_fotos.append({
            'fecha_foto':      f,
            'coste_rc_veh':    round(cp1 + cp2, 2),
            'prima_mmt_rc_veh': round(pm1 + pm2, 2),
            'lr_rco1':         round(rh['lr'], 4) if rh['lr'] is not None else None,
            'stros':           rh['stros'],
        })

    # ── RC: RCO_1 y RCO_2 con ajuste SINCO ───────────────────────────────────
    rco1 = stats_by_cob.get('RCO_1')
    rco2 = stats_by_cob.get('RCO_2')
    rc_diagnostico = None

    if rco1 and rco1['exposicion'] > 0 and rco1['stros'] > 0:
        mmt_freq_rco1    = rco1['stros'] / rco1['exposicion']
        coste_puro_rco1  = rco1['coste'] / rco1['exposicion']
        coste_puro_rco2  = (rco2['coste'] / rco2['exposicion']) if (rco2 and rco2['exposicion'] > 0) else 0
        coste_puro_rc_mmt = coste_puro_rco1 + coste_puro_rco2
        lr_rco1 = rco1.get('lr')  # ratio de pérdida de la foto activa
        # prima media MMT por veh (prima/exposicion) — dato estadístico comercial real
        prima_mmt_rco1_veh = (rco1['prima'] / rco1['exposicion']) if (rco1['prima'] is not None and rco1['exposicion'] > 0) else None
        prima_mmt_rco2_veh = (rco2['prima'] / rco2['exposicion']) if (rco2 and rco2['prima'] is not None and rco2['exposicion'] > 0) else 0
        prima_mmt_rc_veh   = round((prima_mmt_rco1_veh or 0) + prima_mmt_rco2_veh, 4)

        # Advertir si el período captura siniestralidad excepcionalmente alta
        lr_excepcional = lr_rco1 is not None and lr_rco1 > 1.5
        if lr_excepcional:
            advertencias.append(
                f'Foto {fecha_foto}: ratio de pérdida RC = {lr_rco1:.2%} — '
                f'período con siniestros de coste excepcional (coste > prima MMT). '
                f'La referencia técnica RC de esta foto puede estar distorsionada; '
                f'contrastar con períodos anteriores antes de aceptar.'
            )

        if sinco_freq is not None and sinco_freq > 0:
            ratio_sinco = sinco_freq / mmt_freq_rco1 if mmt_freq_rco1 > 0 else None

            if ratio_sinco is not None:
                coste_rc_por_veh = coste_puro_rc_mmt * ratio_sinco
                coste_rc_grupo   = n_veh * coste_rc_por_veh

                # Escenario alto: denominador RCO_1 stros (solapamiento total RCO_2 en RCO_1)
                sev_alto = (rco1['coste'] + (rco2['coste'] if rco2 else 0)) / rco1['stros']
                esc_alto = n_veh * sinco_freq * sev_alto

                # Escenario bajo: denominador RCO_1+RCO_2 stros (sin solapamiento)
                stros_bajo = rco1['stros'] + (rco2['stros'] if rco2 else 0)
                sev_bajo   = (rco1['coste'] + (rco2['coste'] if rco2 else 0)) / stros_bajo
                esc_bajo   = n_veh * sinco_freq * sev_bajo

                if ratio_sinco > 1.5:
                    advertencias.append(f'ratio_SINCO={ratio_sinco:.3f} — flota con siniestralidad superior a media MMT')

                rc_diagnostico = {
                    'tipo': 'rc_con_sinco',
                    'mmt_freq_rco1':       round(mmt_freq_rco1, 6),
                    'lr_rco1':             round(lr_rco1, 4) if lr_rco1 is not None else None,
                    'prima_mmt_veh':       prima_mmt_rc_veh,
                    'sinco_freq':          sinco_freq,
                    'ratio_sinco':         round(ratio_sinco, 4),
                    'coste_puro_rco1_veh': round(coste_puro_rco1, 4),
                    'coste_puro_rco2_veh': round(coste_puro_rco2, 4),
                    'coste_rc_por_veh':    round(coste_rc_por_veh, 2),
                    'coste_rc_grupo':      round(coste_rc_grupo, 2),
                    'escenario_alto_grupo': round(esc_alto, 2),
                    'escenario_bajo_grupo': round(esc_bajo, 2),
                    'nota': 'Escenarios condicionales — solapamiento RCO1/RCO2 no confirmado',
                    'rc_historial_fotos':  rc_historial_fotos,
                }
            else:
                advertencias.append('mmt_freq_rco1 = 0 — ratio SINCO no calculable')
                rc_diagnostico = {
                    'tipo': 'rc_sin_ratio',
                    'coste_puro_rc_mmt_veh': round(coste_puro_rc_mmt, 4),
                    'mmt_freq_rco1': round(mmt_freq_rco1, 6),
                    'lr_rco1': round(lr_rco1, 4) if lr_rco1 is not None else None,
                    'prima_mmt_veh': prima_mmt_rc_veh,
                    'rc_historial_fotos': rc_historial_fotos,
                }
        elif sinco_freq is not None and sinco_freq == 0:
            # freq=0 no implica coste futuro 0 — usar diagnóstico base MMT con aviso
            advertencias.append('Frecuencia SINCO = 0 — sin modelo de credibilidad autorizado, se muestra diagnóstico base MMT')
            rc_diagnostico = {
                'tipo': 'rc_sin_sinco',
                'coste_puro_rc_mmt_veh': round(coste_puro_rc_mmt, 4),
                'coste_rc_grupo_base':   round(n_veh * coste_puro_rc_mmt, 2),
                'mmt_freq_rco1':         round(mmt_freq_rco1, 6),
                'lr_rco1':               round(lr_rco1, 4) if lr_rco1 is not None else None,
                'prima_mmt_veh':         prima_mmt_rc_veh,
                'rc_historial_fotos':    rc_historial_fotos,
            }
        else:
            # Sin SINCO (None): coste histórico MMT directo como referencia
            advertencias.append('Sin frecuencia SINCO para este grupo — coste RC = diagnóstico MMT base')
            rc_diagnostico = {
                'tipo': 'rc_sin_sinco',
                'coste_puro_rc_mmt_veh': round(coste_puro_rc_mmt, 4),
                'coste_rc_grupo_base':   round(n_veh * coste_puro_rc_mmt, 2),
                'mmt_freq_rco1':         round(mmt_freq_rco1, 6),
                'lr_rco1':               round(lr_rco1, 4) if lr_rco1 is not None else None,
                'prima_mmt_veh':         prima_mmt_rc_veh,
                'rc_historial_fotos':    rc_historial_fotos,
            }
    else:
        lr_excepcional = False
        advertencias.append('Sin datos RCO_1 válidos para RC')

    grupos.append({'garantia': 'RC', 'detalle': rc_diagnostico})

    # ── Otras garantías (sin ajuste SINCO) ────────────────────────────────────
    coberturas_no_rc = [c for c in coberturas if c not in ('RCO_1', 'RCO_2')]
    for cob_id in coberturas_no_rc:
        g = stats_by_cob.get(cob_id)
        if not g:
            advertencias.append(f'{cob_id}: sin datos en {tipologia}/{fecha_foto}')
            grupos.append({'garantia': cob_id, 'detalle': {'tipo': 'no_calculable', 'razon': 'sin datos'}})
            continue

        if g['exposicion'] <= 0:
            advertencias.append(f'{cob_id}: exposición = 0')
            grupos.append({'garantia': cob_id, 'detalle': {'tipo': 'no_calculable', 'razon': 'exposicion = 0'}})
            continue

        coste_puro_veh = g['coste'] / g['exposicion']
        coste_grupo    = n_veh * coste_puro_veh
        # prima media MMT para esta cobertura (dato comercial real, independiente del coste técnico)
        prima_mmt_veh_cob = round(g['prima'] / g['exposicion'], 4) if (g['prima'] is not None and g['exposicion'] > 0) else None

        detalle = {
            'tipo': 'coste_historico_mmt',
            'coste_puro_veh': round(coste_puro_veh, 4),
            'coste_grupo':    round(coste_grupo, 2),
            'stros':          g['stros'],
            'exposicion':     round(g['exposicion'], 4),
            'prima_mmt_veh':  prima_mmt_veh_cob,
        }

        if g['stros'] == 0:
            advertencias.append(f'{cob_id}: cero siniestros observados en {fecha_foto} — estadística insuficiente para este período, coste MMT = 0')
            detalle['tipo'] = 'cero_siniestros'

        grupos.append({'garantia': cob_id, 'detalle': detalle})

    # ── Totales y estado ──────────────────────────────────────────────────────
    coste_total_grupo = 0.0
    prima_orientativa_mmt_total = 0.0
    prima_mmt_incompleta = False  # True si alguna cobertura no tiene prima_mmt_veh
    estado = 'calculado'

    for grp in grupos:
        d = grp.get('detalle') or {}
        tipo = d.get('tipo')
        # Coste técnico (Option A)
        if tipo == 'rc_con_sinco':
            coste_total_grupo += d.get('escenario_alto_grupo', 0)
        elif tipo == 'rc_sin_sinco':
            coste_total_grupo += d.get('coste_rc_grupo_base', 0)
            estado = 'revisar'
        elif tipo in ('coste_historico_mmt', 'cero_siniestros'):
            coste_total_grupo += d.get('coste_grupo', 0)
            if tipo == 'cero_siniestros':
                estado = 'revisar'
        elif tipo == 'no_calculable':
            estado = 'revisar'
        # Prima media MMT (Option B) — suma de prima/exposicion de cada cobertura
        pmv = d.get('prima_mmt_veh')
        if pmv is not None:
            prima_orientativa_mmt_total += pmv
        else:
            prima_mmt_incompleta = True

    prima_orientativa_mmt_veh = round(prima_orientativa_mmt_total, 2) if prima_orientativa_mmt_total > 0 else None

    # ── Prima técnica ORION (ajuste de riesgo sobre primas medias MMT) ──────────
    # RC: prima_mmt_rc × (sinco_freq / mmt_freq_rco1) si SINCO válido; prima_mmt directa si no
    # Otras garantías: prima_mmt directa sin ajuste individual
    sinco_n_exposicion  = data.get('sinco_n_exposicion')   # veh·años aprox en SINCO (opcional)

    prima_tecnica_total    = 0.0
    prima_tecnica_parcial  = False
    prima_tecnica_detalle  = []
    prima_tecnica_sin_datos = []

    rc_grp = next((g for g in grupos if g['garantia'] == 'RC'), None)
    if rc_grp:
        d_rc    = rc_grp['detalle'] or {}
        pm_rc   = d_rc.get('prima_mmt_veh')
        freq_mmt = d_rc.get('mmt_freq_rco1')
        if pm_rc is not None and pm_rc > 0:
            if sinco_freq is not None and sinco_freq > 0 and freq_mmt and freq_mmt > 0:
                ratio = sinco_freq / freq_mmt
                prima_rc_tecnica = round(pm_rc * ratio, 2)
                tipo_rc  = 'rc_ajustado_sinco'
                nota_rc  = (f'Prima MMT RC {pm_rc:.2f} × ratio {ratio:.3f} '
                            f'(freq. flota {sinco_freq:.4f} / freq. MMT {freq_mmt:.4f})')
                if ratio > 3.0:
                    advertencias.append(
                        f'Ratio SINCO/MMT RC = {ratio:.2f} (>3.0) — siniestralidad muy superior '
                        f'a la media de mercado; ajuste de RC puede ser poco fiable')
                elif ratio < 0.2:
                    advertencias.append(
                        f'Ratio SINCO/MMT RC = {ratio:.2f} (<0.2) — siniestralidad muy inferior '
                        f'a la media de mercado; ajuste de RC puede ser poco fiable')
                if sinco_n_exposicion is not None and sinco_n_exposicion < 10:
                    advertencias.append(
                        f'Exposición SINCO reducida (~{sinco_n_exposicion:.0f} veh·años) — '
                        f'ajuste de frecuencia con baja credibilidad estadística')
                prima_tecnica_detalle.append({
                    'garantia': 'RC', 'prima_tecnica_veh': prima_rc_tecnica,
                    'tipo': tipo_rc, 'ratio_sinco': round(ratio, 4), 'nota': nota_rc,
                })
            else:
                prima_rc_tecnica = round(pm_rc, 2)
                tipo_rc = 'rc_referencia_mmt'
                nota_rc = 'Sin exposición SINCO válida — prima media MMT sin ajuste individual'
                prima_tecnica_detalle.append({
                    'garantia': 'RC', 'prima_tecnica_veh': prima_rc_tecnica,
                    'tipo': tipo_rc, 'ratio_sinco': None, 'nota': nota_rc,
                })
            prima_tecnica_total += prima_rc_tecnica
        else:
            prima_tecnica_parcial = True
            prima_tecnica_sin_datos.append('RC — sin prima_mmt calculable')
    else:
        prima_tecnica_parcial = True
        prima_tecnica_sin_datos.append('RC — sin datos en mmt_stats')

    for grp in grupos:
        if grp['garantia'] == 'RC':
            continue
        d_g  = grp['detalle'] or {}
        pm_g = d_g.get('prima_mmt_veh')
        gar  = grp['garantia']
        if pm_g is not None:
            prima_tecnica_total += pm_g
            prima_tecnica_detalle.append({
                'garantia': gar, 'prima_tecnica_veh': round(pm_g, 4),
                'tipo': 'prima_mmt_referencia', 'ratio_sinco': None,
                'nota': 'Prima media comercial MMT — sin ajuste individual',
            })
        else:
            prima_tecnica_parcial = True
            prima_tecnica_sin_datos.append(f'{gar} — sin prima_mmt en mmt_stats para {tipologia}')

    prima_tecnica_orion_veh = round(prima_tecnica_total, 2) if prima_tecnica_total > 0 else None

    # ── Verificar parámetros económicos para prima rentable (Option C) ────────
    conn = get_conn()
    try:
        params = {r['clave']: r['valor'] for r in conn.execute("SELECT clave, valor FROM motor_params").fetchall()}
    finally:
        conn.close()

    params_requeridos = ('gastos_variables_pct', 'comision_pct', 'margen_pct')
    params_faltantes = [k for k in params_requeridos if params.get(k) is None]
    params_ok = len(params_faltantes) == 0

    prima_orion = None
    if params_ok:
        gv  = params.get('gastos_variables_pct', 0) or 0
        com = params.get('comision_pct', 0) or 0
        mar = params.get('margen_pct', 0) or 0
        gf_veh = params.get('gastos_fijos_por_vehiculo') or 0
        denominador = 1 - gv - com - mar
        if denominador > 0:
            prima_orion = round((coste_total_grupo + n_veh * gf_veh) / denominador, 2)
    else:
        # Mensaje específico: lista exacta de parámetros que faltan
        advertencias.append(
            f'Prima rentable ORION bloqueada — faltan en ADMIN→Motor: '
            f'{", ".join(params_faltantes)}'
        )

    return jsonify({
        'tipologia':                    tipologia,
        'fecha_foto':                   fecha_foto,
        'n_vehiculos':                  n_veh,
        'sinco_freq':                   sinco_freq,
        'coste_total_grupo':            round(coste_total_grupo, 2),
        'coste_por_vehiculo':           round(coste_total_grupo / n_veh, 2) if n_veh > 0 else None,
        'prima_orientativa_mmt_grupo':  round(prima_orientativa_mmt_total * n_veh, 2) if prima_orientativa_mmt_veh else None,
        'prima_orientativa_mmt_veh':    prima_orientativa_mmt_veh,
        'prima_mmt_parcial':            prima_mmt_incompleta,
        'prima_tecnica_orion_veh':      prima_tecnica_orion_veh,
        'prima_tecnica_orion_grupo':    round(prima_tecnica_total * n_veh, 2) if prima_tecnica_orion_veh else None,
        'prima_tecnica_parcial':        prima_tecnica_parcial,
        'prima_tecnica_sin_datos':      prima_tecnica_sin_datos,
        'prima_tecnica_detalle':        prima_tecnica_detalle,
        'prima_orion_grupo':            prima_orion,
        'prima_orion_veh':              round(prima_orion / n_veh, 2) if (prima_orion and n_veh > 0) else None,
        'estado':                       estado,
        'advertencias':                 advertencias,
        'grupos':                       grupos,
    })


# ─── CONSULTAS DE VEHÍCULOS (normales y masivas) ─────────────────────────────

@app.route('/consultas-vehiculos', methods=['GET'])
@require_key
def get_consultas_vehiculos():
    """Lista sin el contenido (data): para el directorio de consultas guardadas."""
    conn = get_conn()
    rows = conn.execute("""
        SELECT id, tipo, nombre, creado_por, n_vehiculos, n_identificados, created_at, updated_at
        FROM consultas_vehiculos ORDER BY updated_at DESC LIMIT 500
    """).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/consultas-vehiculos/<cid>', methods=['GET'])
@require_key
def get_consulta_vehiculos(cid):
    conn = get_conn()
    row = conn.execute("SELECT * FROM consultas_vehiculos WHERE id=?", [cid]).fetchone()
    conn.close()
    if not row:
        return jsonify({'ok': False, 'error': 'No existe'}), 404
    d = dict(row)
    try:
        d['data'] = json.loads(d.get('data') or '{}')
    except Exception:
        d['data'] = {}
    return jsonify({'ok': True, 'consulta': d})


@app.route('/consultas-vehiculos', methods=['POST'])
@require_key
def post_consultas_vehiculos():
    body   = request.get_json(silent=True) or {}
    action = body.get('action')
    conn   = get_conn()
    try:
        if action == 'upsert':
            c  = body.get('consulta') or {}
            cid = str(c.get('id', '')).strip()
            if not cid:
                return jsonify({'ok': False, 'error': 'Falta id'}), 400
            tipo = 'masiva' if c.get('tipo') == 'masiva' else 'normal'
            conn.execute("""
                INSERT INTO consultas_vehiculos
                    (id, tipo, nombre, creado_por, n_vehiculos, n_identificados, created_at, updated_at, data)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    nombre=excluded.nombre, n_vehiculos=excluded.n_vehiculos,
                    n_identificados=excluded.n_identificados,
                    updated_at=excluded.updated_at, data=excluded.data
            """, [cid, tipo, str(c.get('nombre', ''))[:200], str(c.get('creado_por', ''))[:80],
                  int(c.get('n_vehiculos') or 0), int(c.get('n_identificados') or 0),
                  now_iso(), now_iso(), json.dumps(c.get('data') or {})])
            conn.commit()
        elif action == 'delete':
            conn.execute("DELETE FROM consultas_vehiculos WHERE id=?", [str(body.get('id', ''))])
            conn.commit()
        else:
            return jsonify({'ok': False, 'error': 'Acción desconocida'}), 400
    finally:
        conn.close()
    return jsonify({'ok': True})


# ─── VENTANAS DE AÑOS DEL SISTEMA DE EMISIÓN ─────────────────────────────────

@app.route('/ventanas-sistema', methods=['GET'])
@require_key
def get_ventanas_sistema():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM ventanas_sistema ORDER BY id_veh").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/ventanas-sistema', methods=['POST'])
@require_key
def post_ventanas_sistema():
    """{ ventanas: [{id, fabMin, fabMax, matMin?, matMax?, fuente?}], usuario? }  Fusiona sobre lo que ya hay."""
    body = request.get_json(silent=True) or {}
    lista = body.get('ventanas') or []
    usuario = str(body.get('usuario', ''))[:80]
    conn = get_conn()
    n = 0
    try:
        for v in lista[:2000]:
            vid = str(v.get('id', '')).strip()
            if not vid.isdigit():
                continue
            def ent(k):
                try:
                    x = int(v.get(k) or 0)
                    return x if 1900 < x < 2100 else None
                except Exception:
                    return None
            fmin, fmax, mmin, mmax = ent('fabMin'), ent('fabMax'), ent('matMin'), ent('matMax')
            # okMin/okMax: años de fabricación que el sistema ACEPTÓ para esta ID (se amplían, nunca se estrechan)
            okmin, okmax = ent('okMin'), ent('okMax')
            if not (fmin and fmax) and not (mmin and mmax) and not (okmin and okmax):
                continue
            conn.execute("""
                INSERT INTO ventanas_sistema (id_veh, fab_min, fab_max, mat_min, mat_max, ok_min, ok_max, fuente, updated_by, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id_veh) DO UPDATE SET
                    fab_min = CASE WHEN excluded.fab_min > 0 THEN excluded.fab_min ELSE fab_min END,
                    fab_max = CASE WHEN excluded.fab_max > 0 THEN excluded.fab_max ELSE fab_max END,
                    mat_min = COALESCE(excluded.mat_min, mat_min),
                    mat_max = COALESCE(excluded.mat_max, mat_max),
                    ok_min = CASE WHEN excluded.ok_min IS NULL THEN ok_min WHEN ok_min IS NULL THEN excluded.ok_min ELSE MIN(ok_min, excluded.ok_min) END,
                    ok_max = CASE WHEN excluded.ok_max IS NULL THEN ok_max WHEN ok_max IS NULL THEN excluded.ok_max ELSE MAX(ok_max, excluded.ok_max) END,
                    fuente = CASE WHEN excluded.fuente <> '' THEN excluded.fuente ELSE fuente END, updated_by = excluded.updated_by, updated_at = excluded.updated_at
            """, [vid, fmin or 0, fmax or 0, mmin, mmax, okmin, okmax, str(v.get('fuente', ''))[:120], usuario, now_iso()])
            n += 1
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True, 'guardadas': n})


# ─── FACTURACIÓN DE FLOTAS (recibos RC / RW) ─────────────────────────────────
# El cálculo lo hace ORION; aquí se guarda la configuración por flota y el histórico, y se impide
# facturar dos veces el mismo recibo de la compañía (índices únicos + transacción).

_FACT_COLS = ("id, carpeta_id, flota_nombre, tomador_id, tomador_nombre, tomador_cif, serie, vencimiento, numero, estado, "
              "recibos, vehiculos, neta, impuesto, importe, comision, liquido, pct_comision, texto_periodo, archivo, sha256, "
              "creado_por, creado_en, anulada_por, anulada_en, motivo_anulacion")


def _fact_usuario(body):
    return str((body or {}).get('usuario') or '')[:80]


@app.route('/facturacion/resumen', methods=['GET'])
@require_key
def facturacion_resumen():
    """Portada de Facturación: por flota, sus datos de ciclo y lo emitido (solo documentos activos)."""
    conn = get_conn()
    try:
        flotas = {}
        for r in conn.execute("SELECT carpeta_id, data FROM facturacion_config").fetchall():
            try:
                c = json.loads(r['data'] or '{}')
            except Exception:
                c = {}
            # La configuración entera (es pequeña): la portada decide con ella qué le falta a cada flota,
            # con las mismas condiciones que la ficha.
            flotas[r['carpeta_id']] = {'config': c if isinstance(c, dict) and c.get('corredor') else None, 'documentos': []}
        for r in conn.execute("SELECT id, carpeta_id, serie, vencimiento, numero, recibos, neta, impuesto, importe, comision, liquido, texto_periodo, creado_en, creado_por FROM facturas WHERE estado='emitida' ORDER BY creado_en DESC").fetchall():
            f = flotas.setdefault(r['carpeta_id'], {'config': None, 'documentos': []})
            f['documentos'].append({k: r[k] for k in r.keys() if k != 'carpeta_id'})
        return jsonify({'flotas': flotas})
    finally:
        conn.close()


@app.route('/facturacion/<carpeta_id>', methods=['GET'])
@require_key
def facturacion_get(carpeta_id):
    conn = get_conn()
    try:
        row = conn.execute("SELECT data, updated_by, updated_at FROM facturacion_config WHERE carpeta_id=?", [carpeta_id]).fetchone()
        try:
            config = json.loads(row['data']) if row else None
        except Exception:
            config = None
        facturas = [dict(r) for r in conn.execute(
            f"SELECT {_FACT_COLS} FROM facturas WHERE carpeta_id=? ORDER BY creado_en DESC, serie", [carpeta_id]).fetchall()]
        return jsonify({'config': config, 'config_por': row['updated_by'] if row else '', 'config_en': row['updated_at'] if row else '',
                        'facturas': facturas})
    finally:
        conn.close()


@app.route('/facturacion/<carpeta_id>/config', methods=['PUT'])
@require_key
def facturacion_config_put(carpeta_id):
    body = request.get_json(silent=True) or {}
    config = body.get('config')
    if not isinstance(config, dict):
        return jsonify({'error': 'Falta la configuración'}), 400
    conn = get_conn()
    try:
        conn.execute("""INSERT INTO facturacion_config (carpeta_id, data, updated_by, updated_at) VALUES (?,?,?,?)
                        ON CONFLICT(carpeta_id) DO UPDATE SET data=excluded.data, updated_by=excluded.updated_by, updated_at=excluded.updated_at""",
                     [carpeta_id, json.dumps(config, ensure_ascii=False), _fact_usuario(body), now_iso()])
        conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                     [_fact_usuario(body), 'facturacion_config', f"Datos de facturación de {config.get('flota', carpeta_id)}", request.remote_addr or '', now_iso()])
        conn.commit()
        return jsonify({'ok': True})
    finally:
        conn.close()


def _fact_ya_facturados(conn, recibos, serie):
    """Recibos de la compañía que ya están en una factura activa del mismo tipo (de cualquier flota)."""
    ya = []
    recibos = [str(r) for r in recibos if str(r).strip()]
    for i in range(0, len(recibos), 500):
        trozo = recibos[i:i + 500]
        q = ",".join("?" * len(trozo))
        for r in conn.execute(f"""SELECT fr.recibo, f.id AS factura_id, f.numero, f.flota_nombre, f.tomador_nombre, f.creado_en, f.creado_por
                                   FROM facturas_recibos fr JOIN facturas f ON f.id = fr.factura_id
                                   WHERE fr.activo = 1 AND fr.serie = ? AND fr.recibo IN ({q})""", [serie] + trozo).fetchall():
            ya.append(dict(r))
    return ya


@app.route('/facturacion/<carpeta_id>/comprobar', methods=['POST'])
@require_key
def facturacion_comprobar(carpeta_id):
    """{ serie, recibos: [...], sha256: [...] } → recibos ya facturados en ese tipo y archivos ya usados."""
    body = request.get_json(silent=True) or {}
    conn = get_conn()
    try:
        ya = _fact_ya_facturados(conn, (body.get('recibos') or [])[:20000], str(body.get('serie') or ''))
        archivos = []
        for h in (body.get('sha256') or [])[:10]:
            for r in conn.execute("SELECT numero, flota_nombre, tomador_nombre, creado_en, archivo FROM facturas WHERE sha256=? AND estado='emitida'", [str(h)]).fetchall():
                archivos.append(dict(r))
        return jsonify({'ya_facturados': ya, 'archivos': archivos})
    finally:
        conn.close()


@app.route('/facturacion/<carpeta_id>/emitir', methods=['POST'])
@require_key
def facturacion_emitir(carpeta_id):
    """
    { usuario, documentos: [{ id, flota, tomador: {id,nombre,cif}, serie, vencimiento, numero, texto_periodo, pct_comision,
                              totales: {recibos, vehiculos, neta, impuesto, importe, comision, liquido}, archivo, sha256,
                              recibos: [nº de recibo...], data: {...} }] }
    Todo o nada: si un recibo ya está facturado o ya hay una emisión activa para ese vencimiento, no se guarda nada.
    """
    body = request.get_json(silent=True) or {}
    docs = body.get('documentos') or []
    usuario = _fact_usuario(body)
    if not docs or len(docs) > 40:
        return jsonify({'error': 'No hay documentos que emitir'}), 400
    for d in docs:
        if d.get('serie') not in ('RC', 'RW') or not d.get('id') or not d.get('numero') or not d.get('vencimiento') or not d.get('recibos'):
            return jsonify({'error': 'Documento incompleto'}), 400
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        ya = []
        for serie in ('RC', 'RW'):
            del_tipo = [str(r) for d in docs if d['serie'] == serie for r in d['recibos']]
            if len(set(del_tipo)) != len(del_tipo):
                conn.rollback()
                return jsonify({'error': 'Hay recibos repetidos entre los documentos'}), 400
            ya += _fact_ya_facturados(conn, del_tipo, serie)
        if ya:
            conn.rollback()
            return jsonify({'error': 'Hay recibos que ya están facturados', 'ya_facturados': ya}), 409
        for d in docs:
            t = d.get('tomador') or {}
            activa = conn.execute("SELECT numero, creado_en FROM facturas WHERE carpeta_id=? AND tomador_id=? AND serie=? AND vencimiento=? AND estado='emitida'",
                                  [carpeta_id, str(t.get('id', '')), d['serie'], d['vencimiento']]).fetchone()
            if activa:
                conn.rollback()
                return jsonify({'error': f"Ya hay un recibo de ese tipo ({activa['numero']}) emitido para este tomador y periodo. Bórralo o anúlalo en el histórico antes de emitir otro."}), 409
            tot = d.get('totales') or {}
            conn.execute("""INSERT INTO facturas (id, carpeta_id, flota_nombre, tomador_id, tomador_nombre, tomador_cif, serie, vencimiento, numero,
                                recibos, vehiculos, neta, impuesto, importe, comision, liquido, pct_comision, texto_periodo, archivo, sha256, data, creado_por, creado_en)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         [str(d['id']), carpeta_id, str(d.get('flota', '')), str(t.get('id', '')), str(t.get('nombre', '')), str(t.get('cif', '')),
                          d['serie'], str(d['vencimiento']), str(d['numero']),
                          int(tot.get('recibos') or 0), int(tot.get('vehiculos') or 0), float(tot.get('neta') or 0), float(tot.get('impuesto') or 0),
                          float(tot.get('importe') or 0), float(tot.get('comision') or 0), float(tot.get('liquido') or 0), float(d.get('pct_comision') or 0),
                          str(d.get('texto_periodo', '')), str(d.get('archivo', ''))[:200], str(d.get('sha256', ''))[:80],
                          json.dumps(d.get('data') or {}, ensure_ascii=False), usuario, now_iso()])
            conn.executemany("INSERT INTO facturas_recibos (recibo, factura_id, carpeta_id, activo, serie) VALUES (?,?,?,1,?)",
                             [(str(r), str(d['id']), carpeta_id, d['serie']) for r in d['recibos']])
            conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                         [usuario, 'facturacion_emitir',
                          f"{d['numero']} · {d.get('flota', '')} · {t.get('nombre', '')} · {int(tot.get('recibos') or 0)} recibos · {float(tot.get('importe') or 0):.2f} €",
                          request.remote_addr or '', now_iso()])
        conn.commit()
        return jsonify({'ok': True, 'emitidas': [d['id'] for d in docs]})
    except Exception as e:
        conn.rollback()
        # los índices únicos son la última barrera si dos personas emiten a la vez
        if 'UNIQUE' in str(e).upper():
            return jsonify({'error': 'Otra persona acaba de emitir estos recibos. Vuelve a comprobar.'}), 409
        return jsonify({'error': f'No se pudo guardar la emisión: {e}'}), 500
    finally:
        conn.close()


@app.route('/facturacion/factura/<factura_id>', methods=['GET'])
@require_key
def facturacion_factura_get(factura_id):
    conn = get_conn()
    try:
        r = conn.execute(f"SELECT {_FACT_COLS}, data FROM facturas WHERE id=?", [factura_id]).fetchone()
        if not r:
            return jsonify({'error': 'No existe'}), 404
        out = dict(r)
        try:
            out['data'] = json.loads(out['data'] or '{}')
        except Exception:
            out['data'] = {}
        return jsonify(out)
    finally:
        conn.close()


@app.route('/facturacion/factura/<factura_id>/anular', methods=['POST'])
@require_key
def facturacion_factura_anular(factura_id):
    """El documento se conserva como anulado y sus recibos quedan libres para una emisión corregida."""
    body = request.get_json(silent=True) or {}
    motivo = str(body.get('motivo') or '').strip()[:300]
    if not motivo:
        return jsonify({'error': 'Indica el motivo de la anulación'}), 400
    conn = get_conn()
    try:
        r = conn.execute("SELECT numero, flota_nombre, estado FROM facturas WHERE id=?", [factura_id]).fetchone()
        if not r:
            return jsonify({'error': 'No existe'}), 404
        if r['estado'] != 'emitida':
            return jsonify({'error': 'Ese documento ya estaba anulado'}), 409
        conn.execute("UPDATE facturas SET estado='anulada', anulada_por=?, anulada_en=?, motivo_anulacion=? WHERE id=?",
                     [_fact_usuario(body), now_iso(), motivo, factura_id])
        conn.execute("UPDATE facturas_recibos SET activo=0 WHERE factura_id=?", [factura_id])
        conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                     [_fact_usuario(body), 'facturacion_anular', f"{r['numero']} · {r['flota_nombre']} · {motivo}", request.remote_addr or '', now_iso()])
        conn.commit()
        return jsonify({'ok': True})
    finally:
        conn.close()


@app.route('/facturacion/factura/<factura_id>/borrar', methods=['POST'])
@require_key
def facturacion_factura_borrar(factura_id):
    """Borra del todo un recibo emitido o anulado: desaparece del histórico y deja de sumar. Queda en el registro de auditoría."""
    body = request.get_json(silent=True) or {}
    conn = get_conn()
    try:
        r = conn.execute("SELECT numero, flota_nombre, tomador_nombre, estado, importe, recibos FROM facturas WHERE id=?", [factura_id]).fetchone()
        if not r:
            return jsonify({'error': 'No existe'}), 404
        conn.execute("DELETE FROM facturas_recibos WHERE factura_id=?", [factura_id])
        conn.execute("DELETE FROM facturas WHERE id=?", [factura_id])
        conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                     [_fact_usuario(body), 'facturacion_borrar',
                      f"{r['numero']} · {r['flota_nombre']} · {r['tomador_nombre']} · {r['recibos']} recibos · {r['importe']:.2f} € · estaba {r['estado']}",
                      request.remote_addr or '', now_iso()])
        conn.commit()
        return jsonify({'ok': True})
    finally:
        conn.close()


# ─── V5: SUCURSALES / COMERCIALES / FLOTAS NUEVAS ─────────────────────────────

@app.route('/sucursales', methods=['GET'])
@require_key
def get_sucursales():
    conn = get_conn()
    try:
        rows = conn.execute("SELECT id, nombre, activa FROM sucursales ORDER BY nombre").fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


@app.route('/comerciales', methods=['GET'])
@require_key
def get_comerciales():
    conn = get_conn()
    try:
        rows = conn.execute("""
            SELECT c.id, c.nombre, c.sucursal_id, c.activo, s.nombre AS sucursal
            FROM comerciales c LEFT JOIN sucursales s ON s.id = c.sucursal_id
            WHERE c.activo = 1
            ORDER BY s.nombre, c.nombre
        """).fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


@app.route('/flotas-v5', methods=['GET'])
@require_key
def get_flotas_v5():
    """Listado completo de flotas V5 con sucursal/corredor/comercial y último estudio."""
    conn = get_conn()
    try:
        rows = conn.execute("""
            SELECT
                f.id, f.cif, f.nombre, f.nombre_comercial, f.actividad,
                f.corredor_id, f.sucursal, f.es_historica,
                f.comercial_traido_id,
                co.nombre AS corredor_nombre, co.codigo AS corredor_codigo, co.sucursal AS corredor_sucursal,
                cm.nombre AS comercial_traido,
                (SELECT e.estado FROM estudios e
                 WHERE e.flota_id = f.id ORDER BY e.actualizado_en DESC LIMIT 1) AS estado_actual,
                (SELECT e.prima_ofertada_total FROM estudios e
                 WHERE e.flota_id = f.id ORDER BY e.actualizado_en DESC LIMIT 1) AS prima_ofertada,
                (SELECT e.prima_emitida_total FROM estudios e
                 WHERE e.flota_id = f.id ORDER BY e.actualizado_en DESC LIMIT 1) AS prima_emitida,
                (SELECT e.fecha_vcto FROM estudios e
                 WHERE e.flota_id = f.id ORDER BY e.actualizado_en DESC LIMIT 1) AS fecha_vcto,
                (SELECT COUNT(*) FROM estudios e WHERE e.flota_id = f.id) AS n_estudios,
                (SELECT COUNT(*) FROM emisiones em WHERE em.flota_id = f.id) AS n_emisiones,
                (SELECT em.num_vehiculos FROM emisiones em
                 WHERE em.flota_id = f.id ORDER BY em.fecha_emision DESC LIMIT 1) AS num_vehiculos_emision,
                (SELECT em.fecha_emision FROM emisiones em
                 WHERE em.flota_id = f.id ORDER BY em.fecha_emision DESC LIMIT 1) AS fecha_emision,
                (SELECT em.fecha_vcto FROM emisiones em
                 WHERE em.flota_id = f.id ORDER BY em.fecha_emision DESC LIMIT 1) AS fecha_vcto_emision,
                (SELECT fa.num_vehiculos_fin FROM flota_anual fa
                 WHERE fa.flota_id = f.id ORDER BY fa.año DESC LIMIT 1) AS num_vehiculos_anual,
                (SELECT fa.prima_total FROM flota_anual fa
                 WHERE fa.flota_id = f.id ORDER BY fa.año DESC LIMIT 1) AS prima_anual_total,
                f.creada_en
            FROM flotas f
            LEFT JOIN corredores co ON co.id = f.corredor_id
            LEFT JOIN comerciales cm ON cm.id = f.comercial_traido_id
            ORDER BY f.nombre COLLATE NOCASE
        """).fetchall()
        return jsonify([dict(r) for r in rows])
    finally:
        conn.close()


@app.route('/kpis-globales', methods=['GET'])
@require_key
def get_kpis_globales():
    """KPI único para Dashboard, Estudio y v7 Flotas. Calculado desde `carpetas.data` completo.

    Lee: header.fechaVencimiento, trabajo[].prima_referencia, oferta[].oferta_prima_mmt,
         automaticoVehicles[] para nº vehículos.
    """
    import re
    from datetime import datetime, date, timedelta
    conn = get_conn()
    try:
        rows = conn.execute("""
            SELECT id, nombre, estado, cif, corredor_id, data, updated_at
            FROM carpetas
        """).fetchall()

        def iso(s):
            if not s: return None
            s = str(s).strip()
            if re.match(r'^\d{4}-\d{2}-\d{2}', s):
                try: return datetime.strptime(s[:10], '%Y-%m-%d').date()
                except: return None
            for fmt in ['%d/%m/%Y','%d-%m-%Y','%d/%m/%y']:
                try: return datetime.strptime(s, fmt).date()
                except: pass
            return None

        def num(v):
            if v is None or v == '': return 0.0
            try:
                s = str(v).strip()
                if ',' in s and '.' in s: s = s.replace('.','').replace(',','.')
                elif ',' in s: s = s.replace(',','.')
                return float(s)
            except: return 0.0

        PRIMA_KEYS_TRABAJO = ['prima_referencia','primaMmt','prima_mmt']
        PRIMA_KEYS_OFERTA  = ['oferta_prima_mmt','prima_mmt','primaMmt','prima_cliente','prima']

        hoy = date.today()
        total = len(rows)
        por_estado = {'CONTRATADA':0,'EN ESTUDIO':0,'OFERTADA':0,'RECHAZADA':0}
        prima_estudio = prima_ofertada = prima_contratada = 0.0
        prima_year = 0.0
        vehiculos_total = 0
        flotas_con_detalle = 0
        sin_cif = sin_corredor = 0
        corredores_usados = set()
        venc_7 = venc_15 = venc_30 = venc_60 = vencidas = 0
        emisiones_year = 0

        for r in rows:
            try: d = json.loads(r['data']) if r['data'] else {}
            except: d = {}
            hdr = d.get('header', {}) if isinstance(d.get('header'), dict) else {}
            estado = (r['estado'] or 'EN ESTUDIO').upper()
            por_estado[estado] = por_estado.get(estado, 0) + 1

            # Nº vehículos: prioridad trabajo real → automaticoVehicles
            tr = d.get('trabajo', []) or []
            av = d.get('automaticoVehicles', []) or []
            tr_real = [v for v in tr if isinstance(v, dict) and (v.get('matricula') or v.get('Matrícula'))]
            veh_list = tr_real if tr_real else [v for v in av if isinstance(v, dict) and (v.get('matricula') or v.get('Matrícula'))]
            nveh = len(veh_list)
            vehiculos_total += nveh
            if nveh > 0: flotas_con_detalle += 1

            # Prima: trabajo[].prima_referencia como base; si no, oferta[].oferta_prima_mmt
            prima = 0.0
            for v in veh_list:
                if not isinstance(v, dict): continue
                for k in PRIMA_KEYS_TRABAJO:
                    if k in v:
                        n = num(v[k])
                        if n > 0: prima += n; break
            if prima == 0:
                oferta_arr = d.get('oferta', []) or []
                for o in oferta_arr:
                    if not isinstance(o, dict): continue
                    for k in PRIMA_KEYS_OFERTA:
                        if k in o:
                            n = num(o[k])
                            if n > 0: prima += n; break

            if estado == 'EN ESTUDIO':    prima_estudio    += prima
            elif estado == 'OFERTADA':    prima_ofertada   += prima
            elif estado == 'CONTRATADA':  prima_contratada += prima

            # CIF y corredor
            cif = (r['cif'] or hdr.get('cif','') or '').strip()
            if not cif: sin_cif += 1
            if r['corredor_id']:
                corredores_usados.add(r['corredor_id'])
            else:
                sin_corredor += 1

            # Vencimientos
            fv = iso(hdr.get('fechaVencimiento'))
            if estado == 'CONTRATADA' and fv:
                dias = (fv - hoy).days
                if dias < 0:                     vencidas += 1
                else:
                    if dias <= 7:   venc_7 += 1
                    if dias <= 15:  venc_15 += 1
                    if dias <= 30:  venc_30 += 1
                    if dias <= 60:  venc_60 += 1
                if fv.year == hoy.year:
                    emisiones_year += 1
                    prima_year += prima

        offered = por_estado.get('CONTRATADA',0) + por_estado.get('OFERTADA',0) + por_estado.get('RECHAZADA',0)
        ratio = round(por_estado.get('CONTRATADA',0)/offered*100) if offered else 0
        tasa_total = round(por_estado.get('CONTRATADA',0)/total*100) if total else 0

        return jsonify({
            'total_flotas': total,
            'por_estado': por_estado,
            'vehiculos_total': vehiculos_total,
            'flotas_con_detalle': flotas_con_detalle,
            'corredores_activos': len(corredores_usados),
            'sin_cif': sin_cif,
            'sin_corredor': sin_corredor,
            'primas': {
                'en_estudio': round(prima_estudio),
                'ofertada_pendiente': round(prima_ofertada),
                'contratada_total': round(prima_contratada),
                'emitida_year': round(prima_year),
                'emisiones_year': emisiones_year,
            },
            'renovaciones': {
                '7d': venc_7, '15d': venc_15, '30d': venc_30, '60d': venc_60,
                'vencidas': vencidas,
            },
            'ratios': {
                'tasa_contratacion_total': tasa_total,
                'ratio_contratacion_cerradas': ratio,
            },
        })
    finally:
        conn.close()


@app.route('/carpetas-summary', methods=['GET'])
@require_key
def get_carpetas_summary():
    """Resumen ligero por carpeta para v7 Flotas. UNA sola fuente de verdad: tabla carpetas.

    Campos: id, nombre, cif, actividad, corredor_id, estado, fecha_vcto (ISO),
            num_vehiculos, prima_total (suma de trabajo[].prima_referencia).
    """
    import re
    from datetime import datetime
    conn = get_conn()
    try:
        rows = conn.execute("""
            SELECT id, nombre, estado, cif, tomador, actividad, corredor_id, updated_at, data
            FROM carpetas ORDER BY updated_at DESC
        """).fetchall()

        def iso(s):
            if not s: return ''
            s = str(s).strip()
            if re.match(r'^\d{4}-\d{2}-\d{2}', s): return s[:10]
            for fmt in ['%d/%m/%Y','%d-%m-%Y','%Y/%m/%d','%d/%m/%y']:
                try: return datetime.strptime(s, fmt).strftime('%Y-%m-%d')
                except: pass
            return ''

        PRIMA_KEYS = ['prima_referencia','primaMmt','prima_mmt','primaMMT','primaOfertada','primaCliente','primaFinal','prima']

        def num(v):
            if v is None or v == '': return 0.0
            try:
                s = str(v).strip()
                if ',' in s and '.' in s: s = s.replace('.','').replace(',','.')
                elif ',' in s: s = s.replace(',','.')
                return float(s)
            except: return 0.0

        out = []
        for r in rows:
            try: d = json.loads(r['data']) if r['data'] else {}
            except: d = {}
            header = d.get('header', {}) if isinstance(d.get('header'), dict) else {}
            trabajo = d.get('trabajo', []) or []
            automaticos = d.get('automaticoVehicles', []) or []
            # nº vehículos: primero trabajo, si vacío usar automaticoVehicles
            vehs = trabajo if any(isinstance(v, dict) and (v.get('matricula') or v.get('Matrícula')) for v in trabajo) else automaticos
            # suma primas
            total_prima = 0.0
            for v in vehs:
                if not isinstance(v, dict): continue
                for k in PRIMA_KEYS:
                    if k in v:
                        n = num(v[k])
                        if n > 0: total_prima += n; break
            out.append({
                'id': r['id'],
                'nombre': r['nombre'] or '',
                'cif': r['cif'] or header.get('cif','') or '',
                'actividad': r['actividad'] or header.get('actividad','') or '',
                'corredor_id': r['corredor_id'],
                'estado': (r['estado'] or 'EN ESTUDIO').upper(),
                'fecha_vcto': iso(header.get('fechaVencimiento','')),
                'num_vehiculos': sum(1 for v in vehs if isinstance(v, dict) and (v.get('matricula') or v.get('Matrícula'))),
                'prima_total': round(total_prima, 2),
                'actualizada': r['updated_at'] or '',
                # Datos de la ficha de flota (pantalla Flotas): se leen y se guardan tal cual
                'observaciones': d.get('observaciones') or '',
                'comercial_id': d.get('comercial_id') or None,
                'tomador': r['tomador'] or header.get('tomador','') or '',
                'efecto': iso(header.get('efecto','')),
                'cia_actual': header.get('ciaActual','') or '',
                'poliza_actual': header.get('polizaActual','') or '',
                'periodicidad': header.get('periodicidad','') or '',
            })
        return jsonify(out)
    finally:
        conn.close()


@app.route('/flotas-v5-batch', methods=['GET'])
@require_key
def get_flotas_v5_estudios_batch():
    """Todos los estudios de todas las flotas en un solo payload. Para pintar historia en v7."""
    conn = get_conn()
    try:
        rows = conn.execute("""
            SELECT e.flota_id, e.id, e.estado, e.fecha_vcto,
                   e.prima_ofertada_total, e.prima_emitida_total,
                   e.actualizado_en, e.creado_en, e.comercial_id,
                   cm.nombre AS comercial_nombre
            FROM estudios e
            LEFT JOIN comerciales cm ON cm.id = e.comercial_id
            ORDER BY e.flota_id, e.actualizado_en DESC
        """).fetchall()
        em = conn.execute("""
            SELECT em.flota_id, em.id, em.estudio_id, em.numero_poliza,
                   em.fecha_emision, em.fecha_vcto, em.prima_emitida, em.num_vehiculos
            FROM emisiones em
            ORDER BY em.flota_id, em.fecha_emision DESC
        """).fetchall()
        anual = conn.execute("""
            SELECT flota_id, año, num_vehiculos_inicio, num_vehiculos_fin,
                   prima_total, siniestros_coste
            FROM flota_anual
            ORDER BY flota_id, año DESC
        """).fetchall()
        return jsonify({
            'estudios': [dict(r) for r in rows],
            'emisiones': [dict(r) for r in em],
            'anuales':   [dict(r) for r in anual],
        })
    finally:
        conn.close()


@app.route('/flotas-v5/<fid>', methods=['GET'])
@require_key
def get_flota_v5_detalle(fid):
    """Detalle completo de una flota V5 con todos sus estudios y emisiones."""
    conn = get_conn()
    try:
        flota = conn.execute("""
            SELECT f.*,
                co.nombre AS corredor_nombre, co.codigo AS corredor_codigo,
                cm.nombre AS comercial_traido
            FROM flotas f
            LEFT JOIN corredores co ON co.id = f.corredor_id
            LEFT JOIN comerciales cm ON cm.id = f.comercial_traido_id
            WHERE f.id = ?
        """, (fid,)).fetchone()
        if not flota:
            return jsonify({'error': 'Flota no encontrada'}), 404
        estudios = conn.execute("""
            SELECT e.*, cm.nombre AS comercial_nombre
            FROM estudios e
            LEFT JOIN comerciales cm ON cm.id = e.comercial_id
            WHERE e.flota_id = ? ORDER BY e.actualizado_en DESC
        """, (fid,)).fetchall()
        emisiones = conn.execute("""
            SELECT * FROM emisiones WHERE flota_id = ? ORDER BY fecha_emision DESC
        """, (fid,)).fetchall()
        return jsonify({
            'flota': dict(flota),
            'estudios': [dict(e) for e in estudios],
            'emisiones': [dict(em) for em in emisiones],
        })
    finally:
        conn.close()


@app.route('/flotas-v5/kpis', methods=['GET'])
@require_key
def get_flotas_v5_kpis():
    """KPIs para la pantalla de flotas v7: total, en curso, ratio, prima emitida año."""
    conn = get_conn()
    try:
        def q1(sql, *args):
            return conn.execute(sql, args).fetchone()[0]

        # Estado actual = del último estudio por flota
        total = q1("SELECT COUNT(*) FROM flotas")
        en_estudio = q1("""
            SELECT COUNT(DISTINCT f.id) FROM flotas f
            WHERE (SELECT e.estado FROM estudios e WHERE e.flota_id=f.id ORDER BY e.actualizado_en DESC LIMIT 1) = 'EN ESTUDIO'
        """)
        ofertadas = q1("""
            SELECT COUNT(DISTINCT f.id) FROM flotas f
            WHERE (SELECT e.estado FROM estudios e WHERE e.flota_id=f.id ORDER BY e.actualizado_en DESC LIMIT 1) = 'OFERTADA'
        """)
        contratadas = q1("""
            SELECT COUNT(DISTINCT f.id) FROM flotas f
            WHERE (SELECT e.estado FROM estudios e WHERE e.flota_id=f.id ORDER BY e.actualizado_en DESC LIMIT 1) = 'CONTRATADA'
        """)
        rechazadas = q1("""
            SELECT COUNT(DISTINCT f.id) FROM flotas f
            WHERE (SELECT e.estado FROM estudios e WHERE e.flota_id=f.id ORDER BY e.actualizado_en DESC LIMIT 1) = 'RECHAZADA'
        """)
        sin_cif = q1("SELECT COUNT(*) FROM flotas WHERE cif IS NULL OR cif = ''")
        prima_ofertada_curso = conn.execute("""
            SELECT COALESCE(SUM(e.prima_ofertada_total), 0) FROM estudios e
            WHERE e.flota_id IN (
                SELECT f.id FROM flotas f
                WHERE (SELECT e2.estado FROM estudios e2 WHERE e2.flota_id=f.id ORDER BY e2.actualizado_en DESC LIMIT 1)
                      IN ('EN ESTUDIO','OFERTADA')
            )
            AND e.actualizado_en = (
                SELECT MAX(actualizado_en) FROM estudios WHERE flota_id = e.flota_id
            )
        """).fetchone()[0]

        prima_emitida_total = q1("SELECT COALESCE(SUM(prima_emitida), 0) FROM emisiones")
        total_corredores = q1("SELECT COUNT(*) FROM corredores")
        total_comerciales = q1("SELECT COUNT(*) FROM comerciales WHERE activo = 1")

        # Ratio contratación = contratadas / (contratadas + ofertadas + rechazadas)
        base_ratio = contratadas + ofertadas + rechazadas
        ratio = round(100 * contratadas / base_ratio, 1) if base_ratio > 0 else 0

        return jsonify({
            'total': total,
            'en_estudio': en_estudio,
            'ofertadas': ofertadas,
            'contratadas': contratadas,
            'rechazadas': rechazadas,
            'sin_cif': sin_cif,
            'en_curso': en_estudio + ofertadas,
            'prima_ofertada_en_curso': prima_ofertada_curso,
            'prima_emitida_total': prima_emitida_total,
            'total_corredores': total_corredores,
            'total_comerciales': total_comerciales,
            'ratio_contratacion': ratio,
        })
    finally:
        conn.close()


# ─── MOTOR DE PRIMAS NUEVO (20 nov 2026) ─────────────────────────────────────
# PRIMA_TOTAL = PRIMA_BASE + SUPLEMENTOS
# Lee de primas_base y primas_suplementos (fuente única de verdad, editable desde Admin)

@app.route('/primas/tabla', methods=['GET'])
@require_key
def get_primas_tabla():
    """Devuelve matriz completa primas_base + suplementos para la UI del Admin."""
    conn = get_conn()
    try:
        base = conn.execute("""SELECT id,categoria,tipo_vehiculo,tipo_key,cobertura,cob_key,ambito,prima,aplica,notas,actualizado_en
                               FROM primas_base ORDER BY categoria, id""").fetchall()
        sup  = conn.execute("""SELECT id,categoria,tipo_suplemento,modalidad,valor,es_porcentaje,clave,descripcion,actualizado_en
                               FROM primas_suplementos ORDER BY categoria, id""").fetchall()
        return jsonify({
            'base': [dict(r) for r in base],
            'suplementos': [dict(r) for r in sup],
        })
    finally:
        conn.close()


@app.route('/primas/base/<int:pid>', methods=['PUT'])
@require_key
def update_prima_base(pid):
    """Actualiza una fila de primas_base (desde Admin)."""
    body = request.get_json(silent=True) or {}
    conn = get_conn()
    try:
        antes = conn.execute("SELECT categoria,tipo_vehiculo,cobertura,ambito,prima,aplica FROM primas_base WHERE id=?", (pid,)).fetchone()
        if not antes:
            return jsonify({'ok': False, 'error': 'Prima no encontrada'}), 404
        prima, aplica = float(body.get('prima', 0)), int(body.get('aplica', 1))
        conn.execute("""UPDATE primas_base SET prima=?, aplica=?, notas=?, actualizado_en=datetime('now')
                        WHERE id=?""",
                     (prima, aplica, body.get('notas', ''), pid))
        # Auditoría: quién cambió qué prima, de cuánto a cuánto
        conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                     [str(body.get('usuario') or 'admin'), 'tarifa_prima',
                      f"{antes['tipo_vehiculo']} · {antes['cobertura']} · {antes['ambito']}: "
                      f"{antes['prima'] if antes['aplica'] else 'no aplica'} → {prima if aplica else 'no aplica'}",
                      request.remote_addr or '', now_iso()])
        conn.commit()
        return jsonify({'ok': True})
    finally:
        conn.close()


@app.route('/primas/suplemento/<int:sid>', methods=['PUT'])
@require_key
def update_prima_suplemento(sid):
    """Actualiza un suplemento (asistencia/animales/isotermo)."""
    body = request.get_json(silent=True) or {}
    conn = get_conn()
    try:
        antes = conn.execute("SELECT categoria,tipo_suplemento,modalidad,valor,descripcion FROM primas_suplementos WHERE id=?", (sid,)).fetchone()
        if not antes:
            return jsonify({'ok': False, 'error': 'Suplemento no encontrado'}), 404
        valor = float(body.get('valor', 0))
        conn.execute("""UPDATE primas_suplementos SET valor=?, es_porcentaje=?, actualizado_en=datetime('now')
                        WHERE id=?""",
                     (valor, int(body.get('es_porcentaje', 0)), sid))
        conn.execute("INSERT INTO audit_log (usuario, accion, detalle, ip, ts) VALUES (?, ?, ?, ?, ?)",
                     [str(body.get('usuario') or 'admin'), 'tarifa_suplemento',
                      f"{antes['descripcion'] or antes['tipo_suplemento']} ({antes['categoria']}): {antes['valor']} → {valor}",
                      request.remote_addr or '', now_iso()])
        conn.commit()
        return jsonify({'ok': True})
    finally:
        conn.close()


@app.route('/primas/calcular', methods=['POST'])
@require_key
def calcular_prima():
    """Calcula la prima de UN vehículo según categoría + tipo + cobertura + ámbito + flags.

    Body esperado:
    {
      "categoria": "1" | "2" | "3",
      "tipo_vehiculo": "Cabeza tractora" | "Furgoneta derivada turismo" | ...,
      "cobertura": "Terceros sin lunas" | "RC" | "RC + lunas" | ...,
      "ambito": "nacional" | "internacional" | "unico",  (opcional, default según cat)
      "asistencia": "" | "oro" | "oro_plus" | "platino" | "nacional" | "internacional",
      "animales": true | false,
      "isotermo": true | false
    }

    Respuesta:
    {
      "prima_base": N,
      "suplemento_asistencia": N,
      "suplemento_animales": N,
      "suplemento_isotermo": N,
      "prima_total": N,
      "desglose": "texto legible"
    }
    """
    b = request.get_json(silent=True) or {}
    categoria = str(b.get('categoria', '')).strip()
    tipo = str(b.get('tipo_vehiculo', '')).strip()
    cobertura = str(b.get('cobertura', '')).strip()
    ambito = str(b.get('ambito', 'unico')).strip().lower() or 'unico'
    asistencia = str(b.get('asistencia', '')).strip().lower()
    animales = bool(b.get('animales', False))
    isotermo = bool(b.get('isotermo', False))

    conn = get_conn()
    try:
        # Si cat 1, el ámbito es 'unico'
        if categoria == '1': ambito = 'unico'

        # 1) Prima base
        row = conn.execute("""SELECT prima, aplica FROM primas_base
                              WHERE categoria=? AND tipo_vehiculo=? AND cobertura=? AND ambito=?""",
                           (categoria, tipo, cobertura, ambito)).fetchone()
        if not row:
            return jsonify({'error': f'Sin prima para cat={categoria} tipo={tipo} cob={cobertura} amb={ambito}',
                            'prima_total': 0}), 404
        if not row['aplica']:
            return jsonify({'error': f'No aplica ({tipo} + {cobertura})', 'prima_total': 0}), 400
        prima_base = float(row['prima'])

        # 2) Suplemento isotermo (solo 2ª cat): +X% sobre base
        sup_isotermo = 0.0
        if isotermo and categoria == '2':
            s = conn.execute("""SELECT valor, es_porcentaje FROM primas_suplementos
                                WHERE categoria='2' AND tipo_suplemento='isotermo'""").fetchone()
            if s:
                if s['es_porcentaje']:
                    sup_isotermo = round(prima_base * (float(s['valor'])/100), 2)
                else:
                    sup_isotermo = float(s['valor'])

        # 3) Suplemento asistencia
        sup_asistencia = 0.0
        if asistencia:
            s = conn.execute("""SELECT valor FROM primas_suplementos
                                WHERE categoria=? AND tipo_suplemento='asistencia' AND modalidad=?""",
                             (categoria, asistencia)).fetchone()
            if s: sup_asistencia = float(s['valor'])

        # 4) Suplemento animales (solo 1ª cat)
        sup_animales = 0.0
        if animales and categoria == '1':
            s = conn.execute("""SELECT valor FROM primas_suplementos
                                WHERE categoria='1' AND tipo_suplemento='animales'""").fetchone()
            if s: sup_animales = float(s['valor'])

        total = round(prima_base + sup_isotermo + sup_asistencia + sup_animales, 2)
        desglose = f'{prima_base}€ base'
        if sup_isotermo: desglose += f' + {sup_isotermo}€ isotermo'
        if sup_asistencia: desglose += f' + {sup_asistencia}€ asist({asistencia})'
        if sup_animales: desglose += f' + {sup_animales}€ animales'

        return jsonify({
            'prima_base': prima_base,
            'suplemento_isotermo': sup_isotermo,
            'suplemento_asistencia': sup_asistencia,
            'suplemento_animales': sup_animales,
            'prima_total': total,
            'desglose': desglose,
        })
    finally:
        conn.close()


# ─── Ping ─────────────────────────────────────────────────────────────────────

@app.route('/ping', methods=['GET'])
def ping():
    return jsonify({'status': 'ok', 'service': 'orion-api'})


# ─── Arranque ─────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    try:
        from waitress import serve
        port = int(os.environ.get('PORT', 3001))
        print(f"[orion-api] Iniciando en http://127.0.0.1:{port}")
        serve(app, host='127.0.0.1', port=port, threads=12)
    except ImportError:
        app.run(host='127.0.0.1', port=int(os.environ.get('PORT', 3001)), debug=False, threaded=True)
