import hashlib
import os
import shutil
import sqlite3
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(BASE_DIR, "aerolinea.db")


def get_connection():
    conn = sqlite3.connect(DB_FILE, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def hash_password(password):
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def ejecutar_consulta(query, params=(), uno=False):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(query, params)
        return cursor.fetchone() if uno else cursor.fetchall()
    finally:
        conn.close()


def ejecutar_comando(query, params=()):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(query, params)
        conn.commit()
    finally:
        conn.close()


def ejecutar_comando_retornando_id(query, params=()):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(query, params)
        nuevo_id = cursor.lastrowid
        conn.commit()
        return nuevo_id
    finally:
        conn.close()


def registrar_log(usuario, accion):
    fecha = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ejecutar_comando(
        "INSERT INTO logs(usuario, accion, fecha) VALUES(?, ?, ?)",
        (usuario, accion, fecha),
    )


def obtener_usuario_por_username(username):
    return ejecutar_consulta(
        "SELECT id, username, password, rol, intentos_fallidos, bloqueado, piloto_disponible FROM usuarios WHERE username=?",
        (username,),
        uno=True,
    )


def obtener_usuario_por_id(user_id):
    return ejecutar_consulta(
        "SELECT id, username, password, rol, intentos_fallidos, bloqueado, piloto_disponible FROM usuarios WHERE id=?",
        (user_id,),
        uno=True,
    )


def obtener_rol_usuario(user_id):
    usuario = obtener_usuario_por_id(user_id)
    return usuario["rol"] if usuario else None


def obtener_roles_usuario(user_id):
    rol = obtener_rol_usuario(user_id)
    return [rol] if rol else []


def tiene_privilegio(user_id, privilegio):
    rol = obtener_rol_usuario(user_id)
    privilegios_por_rol = {
        "admin": [
            "gestionar_vuelos",
            "gestionar_usuarios",
            "ver_reportes",
            "ver_logs",
            "cambiar_contrasena",
            "ver_vuelos",
        ],
        "piloto": ["ver_vuelos_asignados", "ver_pasajeros", "ver_vuelos"],
        "vendedor": ["vender_tiquetes", "ver_vuelos"],
        "cliente": ["ver_vuelos", "registrar_vuelo", "cambiar_contrasena"],
    }
    return privilegio in privilegios_por_rol.get(rol, []) or rol == "admin"


def crear_usuario(username, password, rol):
    try:
        disponible = 1 if rol == "piloto" else 0
        return ejecutar_comando_retornando_id(
            "INSERT INTO usuarios(username, password, rol, intentos_fallidos, bloqueado, piloto_disponible) VALUES(?, ?, ?, 0, 0, ?)",
            (username, hash_password(password), rol, disponible),
        )
    except sqlite3.IntegrityError:
        return None


def obtener_pilotos(disponibles_solo=False, incluir_id=None):
    query = "SELECT id, username, piloto_disponible FROM usuarios WHERE rol='piloto'"
    params = []
    if disponibles_solo:
        query += " AND (piloto_disponible=1"
        if incluir_id is not None:
            query += " OR id=?"
            params.append(incluir_id)
        query += ")"
    query += " ORDER BY username"
    return ejecutar_consulta(query, tuple(params))


def actualizar_disponibilidad_piloto(piloto_id, disponible):
    ejecutar_comando(
        "UPDATE usuarios SET piloto_disponible=? WHERE id=? AND rol='piloto'",
        (1 if disponible else 0, piloto_id),
    )


def actualizar_password_usuario(user_id, password_nueva):
    ejecutar_comando(
        "UPDATE usuarios SET password=? WHERE id=?",
        (hash_password(password_nueva), user_id),
    )


def crear_vuelo(destino, fecha, hora, capacidad, precio_boleto=0.0, piloto_id=None):
    return ejecutar_comando_retornando_id(
        "INSERT INTO vuelos(destino, fecha, hora, capacidad, precio_boleto, piloto_id, activo) VALUES(?, ?, ?, ?, ?, ?, 1)",
        (destino, fecha, hora, 0 if capacidad is None else capacidad, float(precio_boleto or 0), piloto_id),
    )


def obtener_vuelo(vuelo_id):
    return ejecutar_consulta(
        """
        SELECT v.id, v.destino, v.fecha, v.hora, v.capacidad, v.piloto_id, v.activo,
                   v.precio_boleto,
               COALESCE(u.username, 'Sin asignar') AS piloto
        FROM vuelos v
        LEFT JOIN usuarios u ON u.id = v.piloto_id
        WHERE v.id=?
        """,
        (vuelo_id,),
        uno=True,
    )


def obtener_usuarios_por_rol(rol):
    return ejecutar_consulta(
        "SELECT id, username FROM usuarios WHERE rol=? ORDER BY username",
        (rol,),
    )


def listar_roles():
    return ejecutar_consulta("SELECT nombre FROM roles ORDER BY nombre")


def crear_rol(nombre):
    try:
        return ejecutar_comando_retornando_id(
            "INSERT INTO roles(nombre) VALUES(?)",
            (nombre.strip().lower(),),
        )
    except sqlite3.IntegrityError:
        return None


def crear_tiquete(vuelo_id, cliente_id, vendedor_id=None):
    fecha_registro = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    comprobante = f"TK-{vuelo_id}-{cliente_id}-{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
    try:
        tiquete_id = ejecutar_comando_retornando_id(
            """
            INSERT INTO tiquetes(vuelo_id, cliente_id, vendedor_id, fecha_registro, comprobante)
            VALUES(?, ?, ?, ?, ?)
            """,
            (vuelo_id, cliente_id, vendedor_id, fecha_registro, comprobante),
        )
    except sqlite3.IntegrityError:
        return None
    vuelo = obtener_vuelo(vuelo_id)
    if vuelo:
        registrar_venta(tiquete_id, vuelo_id, cliente_id, vendedor_id, float(vuelo["precio_boleto"] or 0))
    return tiquete_id


def registrar_venta(tiquete_id, vuelo_id, cliente_id, vendedor_id, valor_boleto):
    fecha_venta = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ejecutar_comando(
        """
        INSERT INTO ventas(tiquete_id, vuelo_id, cliente_id, vendedor_id, valor_boleto, total, fecha_venta)
        VALUES(?, ?, ?, ?, ?, ?, ?)
        """,
        (tiquete_id, vuelo_id, cliente_id, vendedor_id, valor_boleto, valor_boleto, fecha_venta),
    )


def obtener_tiquete(tiquete_id):
    return ejecutar_consulta(
        """
     SELECT t.id, t.comprobante, t.fecha_registro, t.vendedor_id,
         c.username AS cliente, v.destino, v.fecha, v.hora,
         COALESCE(s.username, 'Compra directa') AS vendedor,
         v.precio_boleto
        FROM tiquetes t
        JOIN usuarios c ON c.id = t.cliente_id
        JOIN vuelos v ON v.id = t.vuelo_id
        LEFT JOIN usuarios s ON s.id = t.vendedor_id
        WHERE t.id=?
        """,
        (tiquete_id,),
        uno=True,
    )


def backup_bd(user):
    fecha = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_name = os.path.join(BASE_DIR, f"backup_aerolinea_{fecha}.db")
    shutil.copy(DB_FILE, backup_name)
    print(f"Backup creado: {backup_name}")


def crear_tablas():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS usuarios (
            id INTEGER PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            rol TEXT NOT NULL,
            intentos_fallidos INTEGER DEFAULT 0,
            bloqueado INTEGER DEFAULT 0,
            piloto_disponible INTEGER DEFAULT 0
        )
        """
    )

    cursor.execute("PRAGMA table_info(usuarios)")
    columnas_usuarios = [row[1] for row in cursor.fetchall()]
    if "piloto_disponible" not in columnas_usuarios:
        cursor.execute("ALTER TABLE usuarios ADD COLUMN piloto_disponible INTEGER DEFAULT 0")
        cursor.execute("UPDATE usuarios SET piloto_disponible=1 WHERE rol='piloto'")

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS roles (
            id INTEGER PRIMARY KEY,
            nombre TEXT UNIQUE NOT NULL
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS vuelos (
            id INTEGER PRIMARY KEY,
            destino TEXT NOT NULL,
            fecha TEXT NOT NULL,
            hora TEXT NOT NULL,
            capacidad INTEGER NOT NULL,
            precio_boleto REAL DEFAULT 0,
            piloto_id INTEGER,
            activo INTEGER DEFAULT 1,
            FOREIGN KEY(piloto_id) REFERENCES usuarios(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute("PRAGMA table_info(vuelos)")
    columnas_vuelos = [row[1] for row in cursor.fetchall()]
    if "precio_boleto" not in columnas_vuelos:
        cursor.execute("ALTER TABLE vuelos ADD COLUMN precio_boleto REAL DEFAULT 0")

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS ventas (
            id INTEGER PRIMARY KEY,
            tiquete_id INTEGER NOT NULL UNIQUE,
            vuelo_id INTEGER NOT NULL,
            cliente_id INTEGER NOT NULL,
            vendedor_id INTEGER,
            valor_boleto REAL NOT NULL,
            total REAL NOT NULL,
            fecha_venta TEXT NOT NULL,
            FOREIGN KEY(tiquete_id) REFERENCES tiquetes(id) ON DELETE CASCADE,
            FOREIGN KEY(vuelo_id) REFERENCES vuelos(id) ON DELETE CASCADE,
            FOREIGN KEY(cliente_id) REFERENCES usuarios(id) ON DELETE CASCADE,
            FOREIGN KEY(vendedor_id) REFERENCES usuarios(id) ON DELETE SET NULL
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS tiquetes (
            id INTEGER PRIMARY KEY,
            vuelo_id INTEGER NOT NULL,
            cliente_id INTEGER NOT NULL,
            vendedor_id INTEGER,
            fecha_registro TEXT NOT NULL,
            comprobante TEXT NOT NULL UNIQUE,
            FOREIGN KEY(vuelo_id) REFERENCES vuelos(id) ON DELETE CASCADE,
            FOREIGN KEY(cliente_id) REFERENCES usuarios(id) ON DELETE CASCADE,
            FOREIGN KEY(vendedor_id) REFERENCES usuarios(id) ON DELETE SET NULL,
            UNIQUE(vuelo_id, cliente_id)
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY,
            usuario TEXT NOT NULL,
            accion TEXT NOT NULL,
            fecha TEXT NOT NULL
        )
        """
    )

    conn.commit()
    conn.close()


def sembrar_datos_iniciales():
    crear_tablas()
    roles_base = ["admin", "piloto", "vendedor", "cliente"]
    for rol in roles_base:
        crear_rol(rol)

    usuarios_base = [
        ("admin", "admin", "admin"),
        ("piloto1", "piloto", "piloto"),
        ("vendedor1", "vendedor", "vendedor"),
        ("cliente1", "cliente", "cliente"),
        ("cliente2", "cliente", "cliente"),
    ]
    for username, password, rol in usuarios_base:
        crear_usuario(username, password, rol)

    if not ejecutar_consulta("SELECT 1 FROM vuelos LIMIT 1", uno=True):
        piloto = obtener_usuario_por_username("piloto1")
        piloto_id = piloto["id"] if piloto else None
        base = datetime.now() + timedelta(days=1)
        vuelos_base = [
            ("Bogotá", base.strftime("%Y-%m-%d"), "08:00", 40, 250000.0, piloto_id),
            ("Medellín", (base + timedelta(days=1)).strftime("%Y-%m-%d"), "13:30", 30, 180000.0, piloto_id),
            ("Cartagena", (base + timedelta(days=2)).strftime("%Y-%m-%d"), "18:45", 50, 320000.0, piloto_id),
        ]
        for destino, fecha, hora, capacidad, precio_boleto, piloto_asignado in vuelos_base:
            crear_vuelo(destino, fecha, hora, capacidad, precio_boleto, piloto_asignado)


def inicializar_roles():
    sembrar_datos_iniciales()
