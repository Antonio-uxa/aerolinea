import random
import sqlite3
from functools import wraps

from flask import Flask, flash, redirect, render_template, request, session, url_for

from db import (
    actualizar_password_usuario,
    actualizar_disponibilidad_piloto,
    crear_tablas,
    crear_tiquete,
    crear_usuario,
    crear_vuelo,
    backup_bd,
    ejecutar_comando,
    ejecutar_consulta,
    hash_password,
    inicializar_roles,
    obtener_pilotos,
    obtener_usuarios_por_rol,
    obtener_usuario_por_id,
    obtener_usuario_por_username,
    obtener_vuelo,
    registrar_log,
    sembrar_datos_iniciales,
    tiene_privilegio,
)

app = Flask(__name__)
app.secret_key = "tu_clave_secreta_aqui"

crear_tablas()
sembrar_datos_iniciales()


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("login"))
        return fn(*args, **kwargs)

    return wrapper


def role_required(*roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = session.get("user")
            if not user or user.get("rol") not in roles:
                flash("Sin permiso")
                return redirect(url_for("menu" if user else "login"))
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def home_por_rol(rol):
    return {
        "admin": "admin_vuelos",
        "piloto": "mis_vuelos",
        "vendedor": "venta_tiquete",
        "cliente": "vuelos_disponibles",
    }.get(rol, "menu")


def _vuelos_query(destino=None, fecha=None, piloto_id=None, cliente_id=None, solo_activos=True):
    clausulas = []
    params = []

    if cliente_id is not None:
        params.append(cliente_id)

    if solo_activos:
        clausulas.append("v.activo=1")
    if destino:
        clausulas.append("LOWER(v.destino) LIKE LOWER(?)")
        params.append(f"%{destino}%")
    if fecha:
        clausulas.append("v.fecha=?")
        params.append(fecha)
    if piloto_id is not None:
        clausulas.append("v.piloto_id=?")
        params.append(piloto_id)

    where_sql = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
    registro_sql = (
        ", CASE WHEN EXISTS(SELECT 1 FROM tiquetes tx WHERE tx.vuelo_id = v.id AND tx.cliente_id = ?) THEN 1 ELSE 0 END AS registrado"
        if cliente_id is not None
        else ", 0 AS registrado"
    )

    query = f"""
        SELECT
            v.id,
            v.destino,
            v.fecha,
            v.hora,
            v.capacidad,
            v.precio_boleto,
            v.activo,
            COALESCE(u.username, 'Sin asignar') AS piloto,
            COALESCE(tv.vendidos, 0) AS vendidos,
            COALESCE(vv.total_vendido, 0) AS total_vendido
            {registro_sql}
        FROM vuelos v
        LEFT JOIN usuarios u ON u.id = v.piloto_id
        LEFT JOIN (SELECT vuelo_id, COUNT(*) AS vendidos FROM tiquetes GROUP BY vuelo_id) tv ON tv.vuelo_id = v.id
        LEFT JOIN (SELECT vuelo_id, SUM(total) AS total_vendido FROM ventas GROUP BY vuelo_id) vv ON vv.vuelo_id = v.id
        {where_sql}
        GROUP BY v.id, v.destino, v.fecha, v.hora, v.capacidad, v.precio_boleto, v.activo, u.username
        ORDER BY v.fecha, v.hora, v.id
    """

    vuelos = []
    for row in ejecutar_consulta(query, tuple(params)):
        vuelo = dict(row)
        vuelo["cupos"] = max(vuelo["capacidad"] - vuelo["vendidos"], 0)
        vuelo["registrado"] = bool(vuelo["registrado"])
        vuelos.append(vuelo)
    return vuelos


def _opciones_vuelos_disponibles():
    opciones = []
    for vuelo in _vuelos_query():
        if vuelo["cupos"] > 0:
            etiqueta = f"{vuelo['destino']} - {vuelo['fecha']} {vuelo['hora']} ({vuelo['cupos']} cupos)"
            opciones.append((vuelo["id"], etiqueta))
    return opciones


def _opciones_clientes():
    return [(row["id"], row["username"]) for row in obtener_usuarios_por_rol("cliente")]


def _opciones_pilotos():
    return [(row["id"], row["username"]) for row in obtener_pilotos(disponibles_solo=True)]


def _opciones_pilotos_para_edicion(piloto_actual_id=None):
    return [(row["id"], row["username"]) for row in obtener_pilotos(disponibles_solo=True, incluir_id=piloto_actual_id)]


def _piloto_asignable(piloto_id, vuelo_actual_id=None):
    if piloto_id is None:
        return True
    piloto = ejecutar_consulta(
        "SELECT id, rol, piloto_disponible FROM usuarios WHERE id=?",
        (piloto_id,),
        uno=True,
    )
    if not piloto or piloto["rol"] != "piloto":
        return False
    if piloto["piloto_disponible"] == 1:
        return True
    if vuelo_actual_id is None:
        return False
    vuelo = obtener_vuelo(vuelo_actual_id)
    return bool(vuelo and vuelo["piloto_id"] == piloto_id)


def _puede_tomar_vuelo(vuelo_id, cliente_id):
    vuelo = obtener_vuelo(vuelo_id)
    if not vuelo or vuelo["activo"] == 0:
        return False, "Vuelo no disponible", None

    aviso = None
    otro_vuelo = ejecutar_consulta(
        "SELECT vuelo_id FROM tiquetes WHERE cliente_id=? AND vuelo_id<>? LIMIT 1",
        (cliente_id, vuelo_id),
        uno=True,
    )
    if otro_vuelo:
        aviso = "Quiere agendar el mismo cliente para 2 vuelos diferentes?"

    vendidos = ejecutar_consulta(
        "SELECT COUNT(*) AS total FROM tiquetes WHERE vuelo_id=?",
        (vuelo_id,),
        uno=True,
    )["total"]

    if vendidos >= vuelo["capacidad"]:
        return False, "No hay cupos disponibles"
        return False, "No hay cupos disponibles", None
    ya_registrado = ejecutar_consulta(
        "SELECT 1 FROM tiquetes WHERE vuelo_id=? AND cliente_id=?",
        (vuelo_id, cliente_id),
        uno=True,
    )
    if ya_registrado:
        return False, "Ya estás registrado en este vuelo", None

    return True, None, aviso


@app.route("/")
def index():
    if "user" in session:
        return redirect(url_for(home_por_rol(session["user"]["rol"])))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        a = random.randint(1, 9)
        b = random.randint(1, 9)
        session["captcha_a"] = a
        session["captcha_b"] = b
        return render_template("login.html", a=a, b=b)

    try:
        suma = int(request.form.get("captcha", "0"))
    except ValueError:
        suma = -1

    if suma != session.get("captcha_a", 0) + session.get("captcha_b", 0):
        flash("CAPTCHA incorrecto")
        return redirect(url_for("login"))

    username = (request.form.get("username") or "").strip()
    password = hash_password(request.form.get("password", ""))
    user = obtener_usuario_por_username(username)

    if not user:
        registrar_log(username or "anonimo", "Login fallido: usuario no existe")
        flash("Usuario no existe")
        return redirect(url_for("login"))

    if user["bloqueado"] == 1:
        registrar_log(user["username"], "Intento acceso cuenta bloqueada")
        flash("Cuenta bloqueada")
        return redirect(url_for("login"))

    if password == user["password"]:
        ejecutar_comando("UPDATE usuarios SET intentos_fallidos=0 WHERE id=?", (user["id"],))
        session["user"] = {"id": user["id"], "username": user["username"], "rol": user["rol"]}
        registrar_log(user["username"], "Login exitoso")
        return redirect(url_for(home_por_rol(user["rol"])))

    intentos = user["intentos_fallidos"] + 1
    bloqueado = 1 if intentos >= 5 else 0
    ejecutar_comando(
        "UPDATE usuarios SET intentos_fallidos=?, bloqueado=? WHERE id=?",
        (intentos, bloqueado, user["id"]),
    )
    registrar_log(user["username"], "Login fallido")
    flash(f"Credenciales incorrectas ({intentos}/5)")
    return redirect(url_for("login"))


@app.route("/registro", methods=["GET", "POST"])
def registro_cliente():
    if "user" in session:
        return redirect(url_for("menu"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirmar = request.form.get("confirmar", "")

        if password != confirmar:
            flash("La confirmación de contraseña no coincide")
            return redirect(url_for("registro_cliente"))

        nuevo_id = crear_usuario(username, password, "cliente")
        if not nuevo_id:
            flash("No fue posible crear la cuenta")
            return redirect(url_for("registro_cliente"))

        registrar_log(username, "Registro autónomo de cliente")
        flash("Cuenta creada. Ahora puedes iniciar sesión.")
        return redirect(url_for("login"))

    return render_template("registro.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/menu")
@login_required
def menu():
    user = session["user"]
    return render_template("menu.html", rol=user["rol"], username=user["username"])


@app.route("/cambiar_password", methods=["GET", "POST"])
@login_required
def cambiar_password():
    user = session["user"]
    if request.method == "POST":
        actual = request.form.get("actual", "")
        nueva = request.form.get("nueva", "")
        confirmar = request.form.get("confirmar", "")

        usuario_db = obtener_usuario_por_id(user["id"])
        if not usuario_db:
            flash("Usuario no encontrado")
            return redirect(url_for("menu"))

        if hash_password(actual) != usuario_db["password"]:
            flash("Contraseña actual incorrecta")
            return redirect(url_for("cambiar_password"))

        if nueva != confirmar:
            flash("La confirmación de la nueva contraseña no coincide")
            return redirect(url_for("cambiar_password"))

        if not nueva:
            flash("La nueva contraseña no puede estar vacía")
            return redirect(url_for("cambiar_password"))

        actualizar_password_usuario(user["id"], nueva)
        registrar_log(user["username"], "Cambio de contraseña")
        flash("Contraseña actualizada correctamente")
        return redirect(url_for("menu"))

    fields = [
        {"label": "Contraseña actual", "name": "actual", "input_type": "password"},
        {"label": "Nueva contraseña", "name": "nueva", "input_type": "password"},
        {"label": "Confirmar nueva contraseña", "name": "confirmar", "input_type": "password"},
    ]
    return render_template("formulario.html", title="Cambiar contraseña", fields=fields, submit_label="Actualizar")


@app.route("/admin/menu")
@login_required
@role_required("admin")
def admin_menu():
    return render_template("menu.html", rol="admin", username=session["user"]["username"])


@app.route("/vuelos")
@login_required
def vuelos_disponibles():
    user = session["user"]
    destino = (request.args.get("destino") or "").strip()
    fecha = (request.args.get("fecha") or "").strip()
    vuelos = _vuelos_query(destino=destino or None, fecha=fecha or None, cliente_id=user["id"] if user["rol"] == "cliente" else None)
    return render_template(
        "vuelos.html",
        title="Vuelos disponibles",
        vuelos=vuelos,
        modo="cliente" if user["rol"] == "cliente" else "consulta",
        mostrar_filtros=True,
        filtros={"destino": destino, "fecha": fecha},
    )


@app.route("/vuelos/<int:vuelo_id>/registrar", methods=["POST"])
@login_required
@role_required("cliente")
def registrar_vuelo_cliente(vuelo_id):
    user = session["user"]
    ok, mensaje, aviso = _puede_tomar_vuelo(vuelo_id, user["id"])
    if not ok:
        flash(mensaje)
        return redirect(url_for("vuelos_disponibles"))

    if aviso:
        flash(aviso)

    tiquete_id = crear_tiquete(vuelo_id, user["id"])
    if not tiquete_id:
        flash("No se pudo registrar el vuelo")
        return redirect(url_for("vuelos_disponibles"))

    registrar_log(user["username"], f"Se registró al vuelo {vuelo_id}")
    flash("Registro confirmado")
    return redirect(url_for("comprobante_tiquete", tiquete_id=tiquete_id))


@app.route("/piloto/vuelos")
@login_required
@role_required("piloto")
def mis_vuelos():
    user = session["user"]
    vuelos = _vuelos_query(piloto_id=user["id"], solo_activos=True)
    return render_template("vuelos.html", title="Mis vuelos asignados", vuelos=vuelos, modo="piloto", mostrar_filtros=False)


@app.route("/piloto/vuelos/<int:vuelo_id>/pasajeros")
@login_required
@role_required("piloto")
def ver_pasajeros_vuelo(vuelo_id):
    user = session["user"]
    vuelo = obtener_vuelo(vuelo_id)
    if not vuelo or vuelo["piloto_id"] != user["id"]:
        flash("Sin permiso para ver este vuelo")
        return redirect(url_for("mis_vuelos"))

    pasajeros = ejecutar_consulta(
        """
        SELECT t.id, c.username AS cliente, COALESCE(s.username, 'Compra directa') AS vendedor, t.fecha_registro, t.comprobante
        FROM tiquetes t
        JOIN usuarios c ON c.id = t.cliente_id
        LEFT JOIN usuarios s ON s.id = t.vendedor_id
        WHERE t.vuelo_id=?
        ORDER BY t.id
        """,
        (vuelo_id,),
    )
    return render_template("pasajeros_vuelo.html", vuelo=vuelo, pasajeros=pasajeros, total=len(pasajeros))


@app.route("/ventas", methods=["GET", "POST"])
@login_required
@role_required("vendedor", "admin")
def venta_tiquete():
    user = session["user"]
    clientes = _opciones_clientes()
    vuelos = _opciones_vuelos_disponibles()

    if request.method == "POST":
        cliente_id = int(request.form.get("cliente_id"))
        vuelo_id = int(request.form.get("vuelo_id"))
        ok, mensaje, aviso = _puede_tomar_vuelo(vuelo_id, cliente_id)
        if not ok:
            flash(mensaje)
            return redirect(url_for("venta_tiquete"))

        if aviso:
            flash(aviso)

        tiquete_id = crear_tiquete(vuelo_id, cliente_id, user["id"])
        if not tiquete_id:
            flash("No se pudo registrar la venta")
            return redirect(url_for("venta_tiquete"))

        registrar_log(user["username"], f"Vendió tiquete {tiquete_id} para vuelo {vuelo_id}")
        flash("Venta registrada")
        return redirect(url_for("comprobante_tiquete", tiquete_id=tiquete_id))

    fields = [
        {"label": "Cliente", "name": "cliente_id", "type": "select", "options": clientes},
        {"label": "Vuelo", "name": "vuelo_id", "type": "select", "options": vuelos},
    ]
    return render_template("formulario.html", title="Venta de tiquete", fields=fields, submit_label="Vender")


@app.route("/vendedor/usuarios/nuevo", methods=["GET", "POST"])
@login_required
@role_required("vendedor")
def crear_usuario_vendedor():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        nuevo_id = crear_usuario(username, password, "cliente")
        if not nuevo_id:
            flash("No fue posible crear el usuario")
            return redirect(url_for("crear_usuario_vendedor"))
        registrar_log(session["user"]["username"], f"Creó cliente {username}")
        flash("Cliente creado")
        return redirect(url_for("venta_tiquete"))

    fields = [
        {"label": "Usuario", "name": "username"},
        {"label": "Contraseña", "name": "password", "input_type": "password"},
    ]
    return render_template("formulario.html", title="Crear usuario cliente", fields=fields, submit_label="Crear")


@app.route("/ventas/<int:tiquete_id>")
@login_required
@role_required("vendedor", "admin")
def comprobante_tiquete(tiquete_id):
    tiquete = ejecutar_consulta(
        """
        SELECT t.id, t.comprobante, t.fecha_registro, c.username AS cliente,
               v.destino, v.fecha, v.hora, v.precio_boleto, COALESCE(s.username, 'Compra directa') AS vendedor
        FROM tiquetes t
        JOIN usuarios c ON c.id = t.cliente_id
        JOIN vuelos v ON v.id = t.vuelo_id
        LEFT JOIN usuarios s ON s.id = t.vendedor_id
        WHERE t.id=?
        """,
        (tiquete_id,),
        uno=True,
    )
    if not tiquete:
        flash("Comprobante no encontrado")
        return redirect(url_for("menu"))
    return render_template("comprobante.html", tiquete=tiquete)


@app.route("/ventas/registro")
@login_required
@role_required("admin", "vendedor")
def registro_ventas():
    ventas = ejecutar_consulta(
        """
     SELECT ve.id, ve.fecha_venta,
         COALESCE(ve.valor_boleto, v.precio_boleto, 0) AS valor_comprado,
         ve.total,
               t.comprobante, v.destino, c.username AS cliente,
               COALESCE(s.username, 'Compra directa') AS vendedor
        FROM ventas ve
        JOIN tiquetes t ON t.id = ve.tiquete_id
        JOIN vuelos v ON v.id = ve.vuelo_id
        JOIN usuarios c ON c.id = ve.cliente_id
        LEFT JOIN usuarios s ON s.id = ve.vendedor_id
        ORDER BY ve.id DESC
        """
    )
    return render_template("ventas_registro.html", ventas=ventas)


@app.route("/admin/vuelos")
@login_required
@role_required("admin")
def admin_vuelos():
    vuelos = _vuelos_query(solo_activos=False)
    return render_template("vuelos.html", title="Gestión de vuelos", vuelos=vuelos, modo="admin", mostrar_filtros=False)


@app.route("/admin/vuelos/<int:vuelo_id>/finalizar", methods=["POST"])
@login_required
@role_required("admin")
def finalizar_vuelo_admin(vuelo_id):
    vuelo = obtener_vuelo(vuelo_id)
    if not vuelo:
        flash("Vuelo no encontrado")
        return redirect(url_for("admin_vuelos"))
    if vuelo["activo"] == 0:
        flash("El vuelo ya está finalizado")
        return redirect(url_for("admin_vuelos"))

    ejecutar_comando("UPDATE vuelos SET activo=0 WHERE id=?", (vuelo_id,))
    registrar_log(session["user"]["username"], f"Finalizó vuelo {vuelo_id}")
    flash("Vuelo finalizado")
    return redirect(url_for("admin_vuelos"))


@app.route("/admin/backup")
@login_required
@role_required("admin")
def admin_backup():
    backup_bd(session["user"])
    registrar_log(session["user"]["username"], "Creó backup de la base de datos")
    flash("Backup creado")
    return redirect(url_for("admin_menu"))


@app.route("/admin/pilotos")
@login_required
@role_required("admin")
def gestion_pilotos_admin():
    pilotos = obtener_pilotos(disponibles_solo=False)
    return render_template("pilotos_gestion.html", pilotos=pilotos)


@app.route("/admin/pilotos/<int:piloto_id>/disponibilidad", methods=["POST"])
@login_required
@role_required("admin")
def cambiar_disponibilidad_piloto(piloto_id):
    piloto = ejecutar_consulta(
        "SELECT id, username, rol, piloto_disponible FROM usuarios WHERE id=?",
        (piloto_id,),
        uno=True,
    )
    if not piloto or piloto["rol"] != "piloto":
        flash("Piloto no encontrado")
        return redirect(url_for("gestion_pilotos_admin"))

    nuevo_estado = 0 if piloto["piloto_disponible"] == 1 else 1
    actualizar_disponibilidad_piloto(piloto_id, nuevo_estado)
    estado_txt = "disponible" if nuevo_estado == 1 else "no disponible"
    registrar_log(session["user"]["username"], f"Marcó piloto {piloto['username']} como {estado_txt}")
    flash(f"Piloto actualizado: {estado_txt}")
    return redirect(url_for("gestion_pilotos_admin"))


@app.route("/admin/vuelos/nuevo", methods=["GET", "POST"])
@login_required
@role_required("admin")
def crear_vuelo_admin():
    pilotos = _opciones_pilotos()

    if request.method == "POST":
        destino = request.form.get("destino", "").strip()
        fecha = request.form.get("fecha", "").strip()
        hora = request.form.get("hora", "").strip()
        capacidad = int(request.form.get("capacidad", "0"))
        precio_boleto = float(request.form.get("precio_boleto", "0") or 0)
        piloto_id = request.form.get("piloto_id") or None
        piloto_id = int(piloto_id) if piloto_id else None
        if not _piloto_asignable(piloto_id):
            flash("El piloto seleccionado no está disponible")
            return redirect(url_for("crear_vuelo_admin"))
        crear_vuelo(destino, fecha, hora, capacidad, precio_boleto, piloto_id)
        registrar_log(session["user"]["username"], f"Creó vuelo {destino}")
        flash("Vuelo creado")
        return redirect(url_for("admin_vuelos"))

    fields = [
        {"label": "Destino", "name": "destino"},
        {"label": "Fecha", "name": "fecha", "input_type": "date"},
        {"label": "Hora", "name": "hora", "input_type": "time"},
        {"label": "Capacidad", "name": "capacidad", "input_type": "number"},
        {"label": "Precio del boleto", "name": "precio_boleto", "input_type": "number", "step": "0.01"},
        {"label": "Piloto asignado", "name": "piloto_id", "type": "select", "options": pilotos, "required": False},
    ]
    return render_template("formulario.html", title="Crear vuelo", fields=fields, submit_label="Crear")


@app.route("/admin/vuelos/<int:vuelo_id>/editar", methods=["GET", "POST"])
@login_required
@role_required("admin")
def editar_vuelo_admin(vuelo_id):
    vuelo = obtener_vuelo(vuelo_id)
    if not vuelo:
        flash("Vuelo no encontrado")
        return redirect(url_for("admin_vuelos"))

    pilotos = _opciones_pilotos_para_edicion(vuelo["piloto_id"])
    if request.method == "POST":
        destino = request.form.get("destino", "").strip()
        fecha = request.form.get("fecha", "").strip()
        hora = request.form.get("hora", "").strip()
        capacidad = int(request.form.get("capacidad", "0"))
        precio_boleto = float(request.form.get("precio_boleto", "0") or 0)
        piloto_id = request.form.get("piloto_id") or None
        piloto_id = int(piloto_id) if piloto_id else None
        if not _piloto_asignable(piloto_id, vuelo_id):
            flash("El piloto seleccionado no está disponible")
            return redirect(url_for("editar_vuelo_admin", vuelo_id=vuelo_id))
        ejecutar_comando(
            "UPDATE vuelos SET destino=?, fecha=?, hora=?, capacidad=?, precio_boleto=?, piloto_id=? WHERE id=?",
            (destino, fecha, hora, capacidad, precio_boleto, piloto_id, vuelo_id),
        )
        registrar_log(session["user"]["username"], f"Editó vuelo {vuelo_id}")
        flash("Vuelo actualizado")
        return redirect(url_for("admin_vuelos"))

    fields = [
        {"label": "Destino", "name": "destino", "value": vuelo["destino"]},
        {"label": "Fecha", "name": "fecha", "input_type": "date", "value": vuelo["fecha"]},
        {"label": "Hora", "name": "hora", "input_type": "time", "value": vuelo["hora"]},
        {"label": "Capacidad", "name": "capacidad", "input_type": "number", "value": vuelo["capacidad"]},
        {"label": "Precio del boleto", "name": "precio_boleto", "input_type": "number", "step": "0.01", "value": vuelo["precio_boleto"]},
        {
            "label": "Piloto asignado",
            "name": "piloto_id",
            "type": "select",
            "options": pilotos,
            "required": False,
            "selected": vuelo["piloto_id"] or "",
        },
    ]
    return render_template("formulario.html", title="Editar vuelo", fields=fields, submit_label="Guardar cambios")


@app.route("/admin/vuelos/<int:vuelo_id>/eliminar", methods=["POST"])
@login_required
@role_required("admin")
def eliminar_vuelo_admin(vuelo_id):
    if not obtener_vuelo(vuelo_id):
        flash("Vuelo no encontrado")
        return redirect(url_for("admin_vuelos"))
    ejecutar_comando("DELETE FROM vuelos WHERE id=?", (vuelo_id,))
    registrar_log(session["user"]["username"], f"Eliminó vuelo {vuelo_id}")
    flash("Vuelo eliminado")
    return redirect(url_for("admin_vuelos"))


@app.route("/admin/usuarios/nuevo", methods=["GET", "POST"])
@login_required
@role_required("admin")
def crear_usuario_admin():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        rol = request.form.get("rol")
        nuevo_id = crear_usuario(username, password, rol)
        if not nuevo_id:
            flash("No fue posible crear el usuario")
            return redirect(url_for("crear_usuario_admin"))
        registrar_log(session["user"]["username"], f"Creó usuario {username} con rol {rol}")
        flash("Usuario creado")
        return redirect(url_for("menu"))

    fields = [
        {"label": "Usuario", "name": "username"},
        {"label": "Contraseña", "name": "password", "input_type": "password"},
        {"label": "Rol", "name": "rol", "type": "select", "options": [
            ("piloto", "Piloto"),
            ("vendedor", "Vendedor"),
            ("cliente", "Cliente"),
        ]},
    ]
    return render_template("formulario.html", title="Crear usuario", fields=fields, submit_label="Crear")


@app.route("/reportes")
@login_required
@role_required("admin")
def reportes():
    vuelos = _vuelos_query(solo_activos=False)
    total_vuelos = ejecutar_consulta("SELECT COUNT(*) AS total FROM vuelos", uno=True)["total"]
    total_tiquetes = ejecutar_consulta("SELECT COUNT(*) AS total FROM tiquetes", uno=True)["total"]
    total_ventas = ejecutar_consulta("SELECT COUNT(*) AS total FROM ventas", uno=True)["total"]
    total_recaudo = ejecutar_consulta("SELECT COALESCE(SUM(total), 0) AS total FROM ventas", uno=True)["total"]
    return render_template(
        "reportes.html",
        total_vuelos=total_vuelos,
        total_tiquetes=total_tiquetes,
        total_ventas=total_ventas,
        total_recaudo=total_recaudo,
        vuelos=vuelos,
    )


@app.route("/logs")
@login_required
@role_required("admin")
def ver_logs():
    logs = ejecutar_consulta("SELECT id, usuario, accion, fecha FROM logs ORDER BY id DESC")
    return render_template("ver_logs.html", logs=logs)


if __name__ == "__main__":
    app.run(debug=True)
