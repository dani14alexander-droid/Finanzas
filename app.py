from pathlib import Path
from bisect import bisect_right
from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import cache, lru_cache, wraps
from zoneinfo import ZoneInfo
from io import BytesIO
from math import ceil
import math
import calendar
import csv
import hashlib
import json
import os
import re
import uuid
from threading import Lock
from cuentas import (CUENTAS, INICIO_CUENTAS, RESERVA_CREDITOS, MERCADO_PAGO,
    calcular_saldos_cuentas, calcular_reserva_creditos, calcular_facturaciones_cmr,
    inicio_facturacion, es_traspaso_reserva)

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None

try:
    from psycopg_pool import ConnectionPool
except ImportError:
    ConnectionPool = None

from flask import Flask, Response, g, has_request_context, redirect, render_template, request, send_file, url_for


app = Flask(__name__)


@app.before_request
def validar_montos_enteros():
    if request.method != "POST":
        return None
    campos = ("monto", "monto_pago", "sub_monto", "parte_monto", "parte_monto_fijo")
    for campo in campos:
        for valor in request.form.getlist(campo):
            if not valor.strip():
                continue
            try:
                monto = Decimal(valor.strip())
                if not monto.is_finite() or monto != monto.to_integral_value():
                    raise InvalidOperation
            except (InvalidOperation, ValueError):
                html = app.jinja_env.get_template("monto_invalido.html").render()
                return Response(html, status=400, mimetype="text/html")
    return None


def cache_lectura(func):
    """Reutiliza lecturas en una solicitud, sin compartir datos entre usuarios."""
    @wraps(func)
    def leer(*args, **kwargs):
        if not has_request_context():
            return func(*args, **kwargs)
        cache = g.setdefault("cache_lecturas", {})
        clave = (func.__name__, args, tuple(sorted(kwargs.items())))
        if clave not in cache:
            cache[clave] = func(*args, **kwargs)
        return deepcopy(cache[clave])
    return leer


def invalida_lecturas(func):
    @wraps(func)
    def escribir(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        finally:
            if has_request_context():
                g.pop("cache_lecturas", None)
    return escribir

ZONA_HORARIA_CHILE = ZoneInfo("America/Santiago")

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CSV_PATH = DATA_DIR / "finanzas.csv"
AUTOMATIZACIONES_PATH = DATA_DIR / "automatizaciones.csv"
DEUDAS_PATH = DATA_DIR / "deudas.csv"
PLANIFICACION_PATH = DATA_DIR / "planificacion.csv"
METAS_PATH = DATA_DIR / "metas.csv"
MACRO_CATEGORIAS_PATH = DATA_DIR / "macro_categorias.csv"
CATEGORIAS_PATH = DATA_DIR / "categorias.csv"
SUBGASTOS_EFECTIVO_PATH = DATA_DIR / "subgastos_efectivo.csv"
ENV_PATH = BASE_DIR / ".env"
LINK_PATH = BASE_DIR / "link.txt"
DB_LISTA = False
LOCK_DEVOLUCIONES_CSV = Lock()
LOCK_CONFIRMACIONES_FIJAS = Lock()
LOCK_CUENTAS_LOCAL = Lock()
COLUMNAS = [
    "fecha", "tipo", "categoria", "descripcion", "monto", "ticket_deuda",
    "origen_deuda", "periodo_forzado", "ticket_movimiento", "ticket_fijo", "grupo_segmentacion",
    "ticket_gasto_devuelto", "desglose_categorias", "cuenta", "periodo_cmr",
]
AUTOMATIZACION_COLUMNAS = [
    "tipo",
    "categoria",
    "descripcion",
    "monto",
    "dia_mes",
    "activo",
    "ultimo_confirmado",
    "ticket_ultimo",
    "ultimo_anulado",
    "razon_anulado",
    "vigencia_meses",
    "meses_pagados",
    "vigencia_desde",
    "ticket_fijo",
    "segmento_padre",
    "segmentacion",
    "cuenta",
]
DEUDA_COLUMNAS = [
    "fecha",
    "tipo",
    "persona",
    "categoria",
    "descripcion",
    "monto",
    "estado",
    "fecha_pago",
    "modalidad",
    "cuotas_total",
    "cuotas_pagadas",
    "monto_pagado",
    "ticket_deuda",
    "ticket_gasto_asociado",
]
PLANIFICACION_COLUMNAS = ["fecha", "tipo", "categoria", "descripcion", "monto"]
META_COLUMNAS = ["macro", "porcentaje"]
MACRO_CATEGORIA_COLUMNAS = ["tipo", "categoria", "macro"]
CATEGORIA_COLUMNAS = ["tipo", "categoria"]
CATEGORIA_SIN_ASIGNAR = "Sin categoría"
CATEGORIA_EFECTIVO = "Efectivo"
CATEGORIA_AHORRO_FLEXIBLE = "Ahorro flexible"
SUBGASTO_COLUMNAS = ["ticket_movimiento", "fecha", "categoria", "descripcion", "monto"]
MACROS_ASIGNABLES = [
    "Ahorro principal",
    "Alimentacion",
    "Transporte",
    "Salidas y ocio",
    "Compras personales",
    "Fondo imprevistos",
]
METAS_PREDEFINIDAS = [
    ("Gastos fijos", 35),
    ("Ahorro principal", 15),
    ("Alimentacion", 15),
    ("Transporte", 10),
    ("Salidas y ocio", 10),
    ("Compras personales", 5),
    ("Fondo imprevistos", 5),
    ("Libre", 5),
]
TIPOS_VALIDOS = {"Ingreso", "Gasto", "Ahorro"}
TIPOS_AUTOMATIZACION = {"Gasto", "Ahorro"}
TIPOS_DEUDA = {"Me deben", "Debo"}
CATEGORIAS_PREDEFINIDAS = {
    "Ingreso": ["Sueldo", "Devolución de Impuestos", "Balance"],
    "Gasto": [
        "Deuda",
        "Comida",
        "Arriendo",
        "Salud e imagen",
        "Familia",
        "Entretenimiento",
        "Ropa",
        "Mascotas",
        "Regalo",
        "Giro",
        "Prestamo",
        "Educación",
        "Balance",
        "Transporte",
    ],
    "Ahorro": ["Ahorro", "Inversión", "Fondo de emergencia", "Balance"],
    "Me deben": ["Cuenta por cobrar", "Adelanto"],
    "Debo": ["Deuda", "Tarjeta", "Adelanto"],
}
MESES = [
    "Enero",
    "Febrero",
    "Marzo",
    "Abril",
    "Mayo",
    "Junio",
    "Julio",
    "Agosto",
    "Septiembre",
    "Octubre",
    "Noviembre",
    "Diciembre",
]


def cargar_entorno_local():
    if ENV_PATH.exists():
        for linea in ENV_PATH.read_text(encoding="utf-8").splitlines():
            linea = linea.strip()
            if not linea or linea.startswith("#") or "=" not in linea:
                continue
            clave, valor = linea.split("=", 1)
            os.environ.setdefault(clave.strip(), valor.strip().strip('"').strip("'"))
    if not os.getenv("DATABASE_URL") and LINK_PATH.exists():
        os.environ["DATABASE_URL"] = LINK_PATH.read_text(encoding="utf-8").strip()


cargar_entorno_local()


def database_url():
    url = os.getenv("DATABASE_URL", "").strip()
    if url and "sslmode=" not in url:
        separador = "&" if "?" in url else "?"
        url = f"{url}{separador}sslmode=require"
    return url


def usar_base_datos():
    return bool(database_url() and psycopg)


@cache
def pool_db(pid, url):
    # Each Gunicorn worker creates its own connections after it starts.
    return ConnectionPool(
        url, kwargs={"row_factory": dict_row}, min_size=0, max_size=6,
        timeout=10, max_idle=60, open=True,
    )


def conectar_db():
    if ConnectionPool is None:
        return psycopg.connect(database_url(), row_factory=dict_row)
    return pool_db(os.getpid(), database_url()).connection()


def error_base_datos(error):
    app.logger.error("La base de datos no esta disponible: %s", error)
    template = app.jinja_env.get_template("base_datos_no_disponible.html")
    return template.render(), 503


if psycopg:
    app.register_error_handler(psycopg.Error, error_base_datos)


def asegurar_db():
    global DB_LISTA
    if not usar_base_datos():
        return
    if DB_LISTA:
        return
    with conectar_db() as conexion:
        with conexion.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS movimientos (
                    id BIGSERIAL PRIMARY KEY,
                    fecha TEXT NOT NULL DEFAULT '',
                    tipo TEXT NOT NULL DEFAULT '',
                    categoria TEXT NOT NULL DEFAULT '',
                    descripcion TEXT NOT NULL DEFAULT '',
                    monto DOUBLE PRECISION NOT NULL DEFAULT 0,
                    ticket_deuda TEXT NOT NULL DEFAULT '',
                    origen_deuda TEXT NOT NULL DEFAULT '',
                    periodo_forzado TEXT NOT NULL DEFAULT '',
                    ticket_movimiento TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS macro_categorias (
                    tipo TEXT NOT NULL DEFAULT '',
                    categoria TEXT NOT NULL DEFAULT '',
                    macro TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (tipo, categoria)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS categorias (
                    tipo TEXT NOT NULL DEFAULT '',
                    categoria TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (tipo, categoria)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS subgastos_efectivo (
                    id BIGSERIAL PRIMARY KEY,
                    ticket_movimiento TEXT NOT NULL DEFAULT '',
                    fecha TEXT NOT NULL DEFAULT '',
                    categoria TEXT NOT NULL DEFAULT '',
                    descripcion TEXT NOT NULL DEFAULT '',
                    monto DOUBLE PRECISION NOT NULL DEFAULT 0
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS automatizaciones (
                    id BIGSERIAL PRIMARY KEY,
                    tipo TEXT NOT NULL DEFAULT '',
                    categoria TEXT NOT NULL DEFAULT '',
                    descripcion TEXT NOT NULL DEFAULT '',
                    monto DOUBLE PRECISION NOT NULL DEFAULT 0,
                    dia_mes INTEGER NOT NULL DEFAULT 1,
                    activo BOOLEAN NOT NULL DEFAULT TRUE,
                    ultimo_confirmado TEXT NOT NULL DEFAULT '',
                    ticket_ultimo TEXT NOT NULL DEFAULT '',
                    ultimo_anulado TEXT NOT NULL DEFAULT '',
                    razon_anulado TEXT NOT NULL DEFAULT '',
                    vigencia_meses INTEGER NOT NULL DEFAULT 0,
                    meses_pagados INTEGER NOT NULL DEFAULT 0,
                    vigencia_desde TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cursor.execute("ALTER TABLE automatizaciones ADD COLUMN IF NOT EXISTS vigencia_meses INTEGER NOT NULL DEFAULT 0")
            cursor.execute("ALTER TABLE automatizaciones ADD COLUMN IF NOT EXISTS meses_pagados INTEGER NOT NULL DEFAULT 0")
            cursor.execute("ALTER TABLE automatizaciones ADD COLUMN IF NOT EXISTS vigencia_desde TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE automatizaciones ADD COLUMN IF NOT EXISTS ticket_fijo TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE automatizaciones ADD COLUMN IF NOT EXISTS segmento_padre TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE automatizaciones ADD COLUMN IF NOT EXISTS segmentacion TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE automatizaciones ADD COLUMN IF NOT EXISTS cuenta TEXT NOT NULL DEFAULT ''")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS deudas (
                    id BIGSERIAL PRIMARY KEY,
                    fecha TEXT NOT NULL DEFAULT '',
                    tipo TEXT NOT NULL DEFAULT '',
                    persona TEXT NOT NULL DEFAULT '',
                    categoria TEXT NOT NULL DEFAULT '',
                    descripcion TEXT NOT NULL DEFAULT '',
                    monto DOUBLE PRECISION NOT NULL DEFAULT 0,
                    estado TEXT NOT NULL DEFAULT '',
                    fecha_pago TEXT NOT NULL DEFAULT '',
                    modalidad TEXT NOT NULL DEFAULT '',
                    cuotas_total INTEGER NOT NULL DEFAULT 1,
                    cuotas_pagadas INTEGER NOT NULL DEFAULT 0,
                    monto_pagado DOUBLE PRECISION NOT NULL DEFAULT 0,
                    ticket_deuda TEXT NOT NULL DEFAULT ''
                    ,ticket_gasto_asociado TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS planificacion (
                    id BIGSERIAL PRIMARY KEY,
                    fecha TEXT NOT NULL DEFAULT '',
                    tipo TEXT NOT NULL DEFAULT '',
                    categoria TEXT NOT NULL DEFAULT '',
                    descripcion TEXT NOT NULL DEFAULT '',
                    monto DOUBLE PRECISION NOT NULL DEFAULT 0
                )
                """
            )
            cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS ticket_deuda TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS origen_deuda TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS periodo_forzado TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS ticket_movimiento TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS ticket_fijo TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS grupo_segmentacion TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS ticket_gasto_devuelto TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS desglose_categorias TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS cuenta TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS periodo_cmr TEXT NOT NULL DEFAULT ''")
            cursor.execute("CREATE TABLE IF NOT EXISTS saldos_iniciales_cuenta (cuenta TEXT PRIMARY KEY, saldo DOUBLE PRECISION NOT NULL DEFAULT 0)")
            cursor.execute("CREATE TABLE IF NOT EXISTS traspasos_cuenta (id BIGSERIAL PRIMARY KEY, fecha TEXT NOT NULL, origen TEXT NOT NULL, destino TEXT NOT NULL, monto DOUBLE PRECISION NOT NULL CHECK (monto > 0), descripcion TEXT NOT NULL DEFAULT '', operacion TEXT NOT NULL UNIQUE)")
            cursor.execute("ALTER TABLE traspasos_cuenta ADD COLUMN IF NOT EXISTS factura_cmr TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE traspasos_cuenta ADD COLUMN IF NOT EXISTS reserva_objetivo DOUBLE PRECISION")
            cursor.execute("CREATE TABLE IF NOT EXISTS conciliaciones_mp (id BIGSERIAL PRIMARY KEY, fecha TEXT NOT NULL, saldo BIGINT NOT NULL, calculado BIGINT NOT NULL, nota TEXT NOT NULL DEFAULT '', operacion TEXT NOT NULL UNIQUE, registrado TIMESTAMPTZ NOT NULL DEFAULT NOW())")
            cursor.execute("ALTER TABLE conciliaciones_mp ENABLE ROW LEVEL SECURITY")
            cursor.execute("CREATE TABLE IF NOT EXISTS ajustes_facturas_cmr (inicio TEXT PRIMARY KEY, ajuste DOUBLE PRECISION NOT NULL DEFAULT 0)")
            cursor.execute("ALTER TABLE ajustes_facturas_cmr ENABLE ROW LEVEL SECURITY")
            cursor.execute("CREATE TABLE IF NOT EXISTS operaciones_reserva_cmr (operacion TEXT PRIMARY KEY)")
            cursor.execute("ALTER TABLE operaciones_reserva_cmr ENABLE ROW LEVEL SECURITY")
            cursor.execute("ALTER TABLE saldos_iniciales_cuenta ENABLE ROW LEVEL SECURITY")
            cursor.execute("ALTER TABLE traspasos_cuenta ENABLE ROW LEVEL SECURITY")
            cursor.execute("ALTER TABLE subgastos_efectivo ADD COLUMN IF NOT EXISTS fecha TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE deudas ADD COLUMN IF NOT EXISTS modalidad TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE deudas ADD COLUMN IF NOT EXISTS cuotas_total INTEGER NOT NULL DEFAULT 1")
            cursor.execute("ALTER TABLE deudas ADD COLUMN IF NOT EXISTS cuotas_pagadas INTEGER NOT NULL DEFAULT 0")
            cursor.execute("ALTER TABLE deudas ADD COLUMN IF NOT EXISTS monto_pagado DOUBLE PRECISION NOT NULL DEFAULT 0")
            cursor.execute("ALTER TABLE deudas ADD COLUMN IF NOT EXISTS ticket_deuda TEXT NOT NULL DEFAULT ''")
            cursor.execute("ALTER TABLE deudas ADD COLUMN IF NOT EXISTS ticket_gasto_asociado TEXT NOT NULL DEFAULT ''")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS metas (
                    macro TEXT PRIMARY KEY,
                    porcentaje DOUBLE PRECISION NOT NULL DEFAULT 0
                )
                """
            )
            cursor.execute("SELECT COUNT(*) AS total FROM categorias")
            if cursor.fetchone()["total"] == 0:
                cursor.executemany(
                    "INSERT INTO categorias (tipo, categoria) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    [
                        (tipo, categoria)
                        for tipo in TIPOS_VALIDOS
                        for categoria in CATEGORIAS_PREDEFINIDAS.get(tipo, [])
                    ],
                )
            cursor.executemany(
                "INSERT INTO categorias (tipo, categoria) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                [(tipo, CATEGORIA_SIN_ASIGNAR) for tipo in TIPOS_VALIDOS]
                + [("Gasto", CATEGORIA_EFECTIVO), ("Ahorro", CATEGORIA_AHORRO_FLEXIBLE)],
            )
            cursor.execute(
                """
                INSERT INTO categorias (tipo, categoria)
                SELECT DISTINCT tipo, categoria FROM movimientos
                WHERE tipo IN ('Ingreso', 'Gasto', 'Ahorro') AND BTRIM(categoria) <> ''
                ON CONFLICT DO NOTHING
                """
            )
    DB_LISTA = True


def asegurar_columnas_csv(path, columnas):
    if not path.exists():
        return
    with path.open(newline="", encoding="utf-8") as archivo:
        reader = csv.DictReader(archivo)
        if reader.fieldnames == columnas:
            return
        filas = list(reader)
    with path.open("w", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=columnas)
        writer.writeheader()
        for fila in filas:
            writer.writerow({columna: fila.get(columna, "") for columna in columnas})


def asegurar_csv():
    if has_request_context() and g.get("csv_inicializado"):
        return
    DATA_DIR.mkdir(exist_ok=True)
    if not CSV_PATH.exists():
        with CSV_PATH.open("w", newline="", encoding="utf-8") as archivo:
            writer = csv.DictWriter(archivo, fieldnames=COLUMNAS)
            writer.writeheader()
    if not AUTOMATIZACIONES_PATH.exists():
        with AUTOMATIZACIONES_PATH.open("w", newline="", encoding="utf-8") as archivo:
            writer = csv.DictWriter(archivo, fieldnames=AUTOMATIZACION_COLUMNAS)
            writer.writeheader()
    if not DEUDAS_PATH.exists():
        with DEUDAS_PATH.open("w", newline="", encoding="utf-8") as archivo:
            writer = csv.DictWriter(archivo, fieldnames=DEUDA_COLUMNAS)
            writer.writeheader()
    if not PLANIFICACION_PATH.exists():
        with PLANIFICACION_PATH.open("w", newline="", encoding="utf-8") as archivo:
            writer = csv.DictWriter(archivo, fieldnames=PLANIFICACION_COLUMNAS)
            writer.writeheader()
    if not METAS_PATH.exists():
        with METAS_PATH.open("w", newline="", encoding="utf-8") as archivo:
            writer = csv.DictWriter(archivo, fieldnames=META_COLUMNAS)
            writer.writeheader()
            for macro, porcentaje in METAS_PREDEFINIDAS:
                writer.writerow({"macro": macro, "porcentaje": porcentaje})
    if not MACRO_CATEGORIAS_PATH.exists():
        with MACRO_CATEGORIAS_PATH.open("w", newline="", encoding="utf-8") as archivo:
            writer = csv.DictWriter(archivo, fieldnames=MACRO_CATEGORIA_COLUMNAS)
            writer.writeheader()
    if not CATEGORIAS_PATH.exists():
        categorias_iniciales = []
        for tipo in TIPOS_VALIDOS:
            for categoria in [*CATEGORIAS_PREDEFINIDAS.get(tipo, []), CATEGORIA_SIN_ASIGNAR]:
                categorias_iniciales.append({"tipo": tipo, "categoria": categoria})
        if CSV_PATH.exists():
            with CSV_PATH.open(newline="", encoding="utf-8") as archivo:
                for fila in csv.DictReader(archivo):
                    if fila.get("tipo") in TIPOS_VALIDOS and fila.get("categoria", "").strip():
                        categorias_iniciales.append(
                            {"tipo": fila["tipo"], "categoria": fila["categoria"].strip()}
                        )
        unicas = {
            (item["tipo"], item["categoria"].lower()): item
            for item in categorias_iniciales
        }
        with CATEGORIAS_PATH.open("w", newline="", encoding="utf-8") as archivo:
            writer = csv.DictWriter(archivo, fieldnames=CATEGORIA_COLUMNAS)
            writer.writeheader()
            writer.writerows(unicas.values())
    if not SUBGASTOS_EFECTIVO_PATH.exists():
        with SUBGASTOS_EFECTIVO_PATH.open("w", newline="", encoding="utf-8") as archivo:
            writer = csv.DictWriter(archivo, fieldnames=SUBGASTO_COLUMNAS)
            writer.writeheader()
    if CATEGORIAS_PATH.exists():
        with CATEGORIAS_PATH.open(newline="", encoding="utf-8") as archivo:
            categorias_guardadas = list(csv.DictReader(archivo))
        if not any(
            item.get("tipo") == "Gasto"
            and item.get("categoria", "").strip().lower() == CATEGORIA_EFECTIVO.lower()
            for item in categorias_guardadas
        ):
            categorias_guardadas.append({"tipo": "Gasto", "categoria": CATEGORIA_EFECTIVO})
            with CATEGORIAS_PATH.open("w", newline="", encoding="utf-8") as archivo:
                writer = csv.DictWriter(archivo, fieldnames=CATEGORIA_COLUMNAS)
                writer.writeheader()
                writer.writerows(categorias_guardadas)
        if not any(
            item.get("tipo") == "Ahorro"
            and item.get("categoria", "").strip().lower() == CATEGORIA_AHORRO_FLEXIBLE.lower()
            for item in categorias_guardadas
        ):
            categorias_guardadas.append(
                {"tipo": "Ahorro", "categoria": CATEGORIA_AHORRO_FLEXIBLE}
            )
            with CATEGORIAS_PATH.open("w", newline="", encoding="utf-8") as archivo:
                writer = csv.DictWriter(archivo, fieldnames=CATEGORIA_COLUMNAS)
                writer.writeheader()
                writer.writerows(categorias_guardadas)
    asegurar_columnas_csv(CSV_PATH, COLUMNAS)
    asegurar_columnas_csv(DEUDAS_PATH, DEUDA_COLUMNAS)
    asegurar_columnas_csv(AUTOMATIZACIONES_PATH, AUTOMATIZACION_COLUMNAS)
    if has_request_context():
        g.csv_inicializado = True


@cache_lectura
def leer_movimientos():
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    "SELECT fecha, tipo, categoria, descripcion, monto, ticket_deuda, origen_deuda, periodo_forzado, ticket_movimiento, ticket_fijo, grupo_segmentacion, ticket_gasto_devuelto, desglose_categorias, cuenta, periodo_cmr FROM movimientos ORDER BY id"
                )
                movimientos = []
                for indice, fila in enumerate(cursor.fetchall()):
                    movimiento = {columna: fila.get(columna) or "" for columna in COLUMNAS}
                    movimiento["monto"] = float(movimiento["monto"] or 0)
                    movimiento["id"] = indice
                    movimientos.append(movimiento)
                return clasificar_movimientos_cobrar(movimientos)

    asegurar_csv()
    with CSV_PATH.open(newline="", encoding="utf-8") as archivo:
        reader = csv.DictReader(archivo)
        movimientos = []
        for indice, fila in enumerate(reader):
            movimiento = {columna: fila.get(columna, "") for columna in COLUMNAS}
            try:
                movimiento["monto"] = float(movimiento["monto"] or 0)
            except ValueError:
                movimiento["monto"] = 0
            movimiento["id"] = indice
            movimientos.append(movimiento)
    return clasificar_movimientos_cobrar(movimientos)


def clasificar_movimientos_cobrar(movimientos):
    """Reconoce los movimientos antiguos ligados a prestamos otorgados."""
    tickets = {
        deuda.get("ticket_deuda")
        for deuda in leer_deudas()
        if deuda.get("ticket_deuda") and deuda.get("tipo") == "Me deben"
        and not es_reembolso_de_gasto(deuda)
    }
    for movimiento in movimientos:
        if movimiento.get("ticket_deuda") not in tickets:
            continue
        if movimiento.get("tipo") == "Ahorro":
            continue
        if movimiento.get("origen_deuda") == "origen":
            movimiento["tipo"] = "Cuenta por cobrar"
            movimiento["categoria"] = "Cuenta por cobrar"
        elif movimiento.get("origen_deuda") == "pago":
            movimiento["tipo"] = "Restitución"
            movimiento["categoria"] = "Restitución"
    return movimientos


def flujo_cuentas_por_cobrar(movimientos):
    return sum(
        float(item.get("monto") or 0)
        * (1 if item.get("tipo") == "Restitución" or item.get("tipo") == "Ahorro" else -1)
        for item in movimientos
        if item.get("origen_deuda") != "aporte_cuenta" and (
            item.get("tipo") in {"Cuenta por cobrar", "Restitución"}
            or (item.get("tipo") == "Ahorro" and item.get("ticket_deuda") and item.get("origen_deuda") == "pago")
        )
    )


def saldo_cuentas_por_cobrar(deudas):
    return sum(
        max(float(item.get("monto") or 0) - float(item.get("monto_pagado") or 0), 0)
        for item in deudas if item.get("tipo") == "Me deben" and item.get("estado") != "Pagada"
    )


@invalida_lecturas
def escribir_movimientos(movimientos):
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("TRUNCATE movimientos RESTART IDENTITY")
                cursor.executemany(
                    """
                    INSERT INTO movimientos (fecha, tipo, categoria, descripcion, monto, ticket_deuda, origen_deuda, periodo_forzado, ticket_movimiento, ticket_fijo, grupo_segmentacion, ticket_gasto_devuelto, desglose_categorias, cuenta, periodo_cmr)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            movimiento.get("fecha", ""),
                            movimiento.get("tipo", ""),
                            movimiento.get("categoria", ""),
                            movimiento.get("descripcion", ""),
                            float(movimiento.get("monto") or 0),
                            movimiento.get("ticket_deuda", ""),
                            movimiento.get("origen_deuda", ""),
                            movimiento.get("periodo_forzado", ""),
                            movimiento.get("ticket_movimiento", ""),
                            movimiento.get("ticket_fijo", ""),
                            movimiento.get("grupo_segmentacion", ""),
                            movimiento.get("ticket_gasto_devuelto", ""),
                            movimiento.get("desglose_categorias", ""),
                            movimiento.get("cuenta", ""),
                        )
                        for movimiento in movimientos
                    ],
                )
        return

    asegurar_csv()
    with CSV_PATH.open("w", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=COLUMNAS)
        writer.writeheader()
        for movimiento in movimientos:
            writer.writerow({columna: movimiento.get(columna, "") for columna in COLUMNAS})


def insertar_movimiento_db(cursor, movimiento):
    cursor.execute(
        """
        INSERT INTO movimientos (fecha, tipo, categoria, descripcion, monto, ticket_deuda, origen_deuda, periodo_forzado, ticket_movimiento, ticket_fijo, grupo_segmentacion, ticket_gasto_devuelto, desglose_categorias, cuenta, periodo_cmr)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            movimiento.get("fecha", ""),
            movimiento.get("tipo", ""),
            movimiento.get("categoria", ""),
            movimiento.get("descripcion", ""),
            float(movimiento.get("monto") or 0),
            movimiento.get("ticket_deuda", ""),
            movimiento.get("origen_deuda", ""),
            movimiento.get("periodo_forzado", ""),
            movimiento.get("ticket_movimiento", ""),
            movimiento.get("ticket_fijo", ""),
            movimiento.get("grupo_segmentacion", ""),
            movimiento.get("ticket_gasto_devuelto", ""),
            movimiento.get("desglose_categorias", ""),
            movimiento.get("cuenta", ""),
            movimiento.get("periodo_cmr", ""),
        ),
    )


@invalida_lecturas
def guardar_edicion_movimiento(movimientos, movimiento_id, anterior):
    if not usar_base_datos() or anterior.get("ticket_deuda"):
        escribir_movimientos(movimientos)
        return True
    asegurar_db()
    columnas = ", ".join(COLUMNAS)
    with conectar_db() as conexion, conexion.cursor() as cursor:
        cursor.execute(
            f"SELECT id, {columnas} FROM movimientos "
            "WHERE id = (SELECT id FROM movimientos ORDER BY id LIMIT 1 OFFSET %s) FOR UPDATE",
            (movimiento_id,),
        )
        fila = cursor.fetchone()
        if not fila or any((fila.get(c) or "") != (anterior.get(c) or "") for c in COLUMNAS):
            return False
        actual = movimientos[movimiento_id]
        cursor.execute(
            "UPDATE movimientos SET " + ", ".join(f"{c} = %s" for c in COLUMNAS) + " WHERE id = %s",
            [actual.get(c, "") for c in COLUMNAS] + [fila["id"]],
        )
    return True


@invalida_lecturas
def guardar_movimiento(movimiento):
    movimiento.setdefault("ticket_movimiento", uuid.uuid4().hex)
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                insertar_movimiento_db(cursor, movimiento)
        return movimiento["ticket_movimiento"]

    asegurar_csv()
    with CSV_PATH.open("a", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=COLUMNAS)
        writer.writerow(movimiento)
    return movimiento["ticket_movimiento"]


@cache_lectura
def leer_subgastos_efectivo(ticket_movimiento=None):
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                if ticket_movimiento:
                    cursor.execute(
                        "SELECT ticket_movimiento, fecha, categoria, descripcion, monto FROM subgastos_efectivo WHERE ticket_movimiento = %s ORDER BY id",
                        (ticket_movimiento,),
                    )
                else:
                    cursor.execute(
                        "SELECT ticket_movimiento, fecha, categoria, descripcion, monto FROM subgastos_efectivo ORDER BY id"
                    )
                return [
                    {**dict(fila), "monto": float(fila.get("monto") or 0)}
                    for fila in cursor.fetchall()
                ]
    asegurar_csv()
    with SUBGASTOS_EFECTIVO_PATH.open(newline="", encoding="utf-8") as archivo:
        items = []
        for fila in csv.DictReader(archivo):
            if ticket_movimiento and fila.get("ticket_movimiento") != ticket_movimiento:
                continue
            fila["monto"] = float(fila.get("monto") or 0)
            items.append(dict(fila))
        return items


@invalida_lecturas
def escribir_subgastos_movimiento(ticket_movimiento, subgastos):
    subgastos = [
        {
            "ticket_movimiento": ticket_movimiento,
            "fecha": item.get("fecha", ""),
            "categoria": item.get("categoria", "").strip(),
            "descripcion": item.get("descripcion", "").strip(),
            "monto": float(item.get("monto") or 0),
        }
        for item in subgastos
        if item.get("categoria", "").strip() and float(item.get("monto") or 0) > 0
    ]
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM subgastos_efectivo WHERE ticket_movimiento = %s",
                    (ticket_movimiento,),
                )
                cursor.executemany(
                    "INSERT INTO subgastos_efectivo (ticket_movimiento, fecha, categoria, descripcion, monto) VALUES (%s, %s, %s, %s, %s)",
                    [
                        (item["ticket_movimiento"], item["fecha"], item["categoria"], item["descripcion"], item["monto"])
                        for item in subgastos
                    ],
                )
        return
    existentes = [
        item for item in leer_subgastos_efectivo() if item.get("ticket_movimiento") != ticket_movimiento
    ]
    with SUBGASTOS_EFECTIVO_PATH.open("w", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=SUBGASTO_COLUMNAS)
        writer.writeheader()
        writer.writerows(existentes + subgastos)


def subgastos_desde_formulario(fecha_predeterminada=""):
    fechas = request.form.getlist("sub_fecha")
    categorias = request.form.getlist("sub_categoria")
    descripciones = request.form.getlist("sub_descripcion")
    montos = request.form.getlist("sub_monto")
    items = []
    for indice, categoria in enumerate(categorias):
        try:
            monto = float(montos[indice] or 0)
        except (ValueError, IndexError):
            monto = 0
        if categoria.strip() and monto > 0:
            items.append(
                {
                    "fecha": fechas[indice] if indice < len(fechas) and fechas[indice] else fecha_predeterminada,
                    "categoria": categoria.strip(),
                    "descripcion": descripciones[indice].strip() if indice < len(descripciones) else "",
                    "monto": monto,
                }
            )
    return items


@cache_lectura
def leer_automatizaciones():
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT tipo, categoria, descripcion, monto, dia_mes, activo,
                           ultimo_confirmado, ticket_ultimo, ultimo_anulado, razon_anulado,
                           vigencia_meses, meses_pagados, vigencia_desde, ticket_fijo, segmento_padre, segmentacion, cuenta
                    FROM automatizaciones
                    ORDER BY id
                    """
                )
                automatizaciones = []
                for indice, fila in enumerate(cursor.fetchall()):
                    item = {columna: fila.get(columna) or "" for columna in AUTOMATIZACION_COLUMNAS}
                    item["monto"] = float(item["monto"] or 0)
                    item["dia_mes"] = int(item["dia_mes"] or 1)
                    item["vigencia_meses"] = int(item["vigencia_meses"] or 0)
                    item["meses_pagados"] = int(item["meses_pagados"] or 0)
                    item["activo"] = bool(item["activo"])
                    item["id"] = indice
                    automatizaciones.append(item)
                return automatizaciones

    asegurar_csv()
    with AUTOMATIZACIONES_PATH.open(newline="", encoding="utf-8") as archivo:
        reader = csv.DictReader(archivo)
        automatizaciones = []
        for indice, fila in enumerate(reader):
            item = {columna: fila.get(columna, "") for columna in AUTOMATIZACION_COLUMNAS}
            try:
                item["monto"] = float(item["monto"] or 0)
            except ValueError:
                item["monto"] = 0
            try:
                item["dia_mes"] = int(item["dia_mes"] or 1)
            except ValueError:
                item["dia_mes"] = 1
            for columna in ("vigencia_meses", "meses_pagados"):
                try:
                    item[columna] = max(int(item[columna] or 0), 0)
                except ValueError:
                    item[columna] = 0
            item["id"] = indice
            item["activo"] = item["activo"] != "No"
            automatizaciones.append(item)
    return automatizaciones


@invalida_lecturas
def escribir_automatizaciones(automatizaciones):
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("TRUNCATE automatizaciones RESTART IDENTITY")
                cursor.executemany(
                    """
                    INSERT INTO automatizaciones (
                        tipo, categoria, descripcion, monto, dia_mes, activo,
                        ultimo_confirmado, ticket_ultimo, ultimo_anulado, razon_anulado,
                        vigencia_meses, meses_pagados, vigencia_desde, ticket_fijo, segmento_padre, segmentacion, cuenta
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            item.get("tipo", ""),
                            item.get("categoria", ""),
                            item.get("descripcion", ""),
                            float(item.get("monto") or 0),
                            int(item.get("dia_mes") or 1),
                            bool(item.get("activo", True)),
                            item.get("ultimo_confirmado", ""),
                            item.get("ticket_ultimo", ""),
                            item.get("ultimo_anulado", ""),
                            item.get("razon_anulado", ""),
                            max(int(item.get("vigencia_meses") or 0), 0),
                            max(int(item.get("meses_pagados") or 0), 0),
                            item.get("vigencia_desde", ""),
                            item.get("ticket_fijo", ""),
                            item.get("segmento_padre", ""),
                            item.get("segmentacion", ""),
                            item.get("cuenta", ""),
                        )
                        for item in automatizaciones
                    ],
                )
        return

    asegurar_csv()
    with AUTOMATIZACIONES_PATH.open("w", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=AUTOMATIZACION_COLUMNAS)
        writer.writeheader()
        for item in automatizaciones:
            fila = {columna: item.get(columna, "") for columna in AUTOMATIZACION_COLUMNAS}
            fila["activo"] = "Si" if item.get("activo", True) else "No"
            writer.writerow(fila)


@cache_lectura
def leer_deudas():
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT fecha, tipo, persona, categoria, descripcion, monto, estado, fecha_pago,
                           modalidad, cuotas_total, cuotas_pagadas, monto_pagado, ticket_deuda, ticket_gasto_asociado
                    FROM deudas
                    ORDER BY id
                    """
                )
                deudas = []
                for indice, fila in enumerate(cursor.fetchall()):
                    item = {columna: fila.get(columna) or "" for columna in DEUDA_COLUMNAS}
                    item["monto"] = float(item["monto"] or 0)
                    item["cuotas_total"] = int(item["cuotas_total"] or 1)
                    item["cuotas_pagadas"] = int(item["cuotas_pagadas"] or 0)
                    item["monto_pagado"] = float(item["monto_pagado"] or 0)
                    if item["monto_pagado"] == 0 and item["estado"] == "Pagada":
                        item["monto_pagado"] = item["monto"]
                    elif item["monto_pagado"] == 0 and item["modalidad"] == "Cuotas":
                        item["monto_pagado"] = monto_cuota(item) * item["cuotas_pagadas"]
                    if item["categoria"].strip().lower() == "prestamo":
                        item["categoria"] = "Cuenta por cobrar" if item["tipo"] == "Me deben" else "Deuda"
                    item["id"] = indice
                    actualizar_categoria_reembolso(item)
                    deudas.append(item)
                return deudas

    asegurar_csv()
    with DEUDAS_PATH.open(newline="", encoding="utf-8") as archivo:
        reader = csv.DictReader(archivo)
        deudas = []
        for indice, fila in enumerate(reader):
            item = {columna: fila.get(columna, "") for columna in DEUDA_COLUMNAS}
            try:
                item["monto"] = float(item["monto"] or 0)
            except ValueError:
                item["monto"] = 0
            item["id"] = indice
            try:
                item["cuotas_total"] = max(int(item.get("cuotas_total") or 1), 1)
            except ValueError:
                item["cuotas_total"] = 1
            try:
                item["cuotas_pagadas"] = max(int(item.get("cuotas_pagadas") or 0), 0)
            except ValueError:
                item["cuotas_pagadas"] = 0
            try:
                item["monto_pagado"] = max(float(item.get("monto_pagado") or 0), 0)
            except ValueError:
                item["monto_pagado"] = 0
            if item["monto_pagado"] == 0 and item.get("estado") == "Pagada":
                item["monto_pagado"] = item["monto"]
            elif item["monto_pagado"] == 0 and item.get("modalidad") == "Cuotas":
                item["monto_pagado"] = monto_cuota(item) * item["cuotas_pagadas"]
            if (item.get("categoria") or "").strip().lower() == "prestamo":
                item["categoria"] = "Cuenta por cobrar" if item["tipo"] == "Me deben" else "Deuda"
            actualizar_categoria_reembolso(item)
            deudas.append(item)
    return deudas


@cache_lectura
def leer_categorias():
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("SELECT tipo, categoria FROM categorias ORDER BY tipo, LOWER(categoria)")
                return [dict(fila) for fila in cursor.fetchall()]
    asegurar_csv()
    with CATEGORIAS_PATH.open(newline="", encoding="utf-8") as archivo:
        return [dict(fila) for fila in csv.DictReader(archivo)]


@invalida_lecturas
def escribir_categorias(categorias):
    unicas = {}
    for item in categorias:
        tipo = item.get("tipo", "")
        categoria = item.get("categoria", "").strip()
        if tipo in TIPOS_VALIDOS and categoria:
            unicas[(tipo, categoria.lower())] = {"tipo": tipo, "categoria": categoria}
    categorias_limpias = sorted(
        unicas.values(), key=lambda item: (item["tipo"], item["categoria"].lower())
    )
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("TRUNCATE categorias")
                cursor.executemany(
                    "INSERT INTO categorias (tipo, categoria) VALUES (%s, %s)",
                    [(item["tipo"], item["categoria"]) for item in categorias_limpias],
                )
        return
    asegurar_csv()
    with CATEGORIAS_PATH.open("w", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=CATEGORIA_COLUMNAS)
        writer.writeheader()
        writer.writerows(categorias_limpias)


def categorias_existentes():
    categorias = {"Todas": {}}
    tipos = TIPOS_VALIDOS | TIPOS_AUTOMATIZACION | TIPOS_DEUDA
    for tipo in tipos:
        categorias[tipo] = {}

    def agregar_categoria(tipo, categoria):
        categoria = categoria.strip()
        if not categoria:
            return
        categorias.setdefault(tipo, {})
        categorias[tipo].setdefault(categoria.lower(), categoria)
        categorias["Todas"].setdefault(categoria.lower(), categoria)

    for tipo, valores in CATEGORIAS_PREDEFINIDAS.items():
        if tipo in TIPOS_VALIDOS:
            continue
        for categoria in valores:
            agregar_categoria(tipo, categoria)

    for item in leer_categorias():
        agregar_categoria(item.get("tipo", ""), item.get("categoria", ""))
    for coleccion in (leer_movimientos(), leer_automatizaciones(), leer_planificaciones()):
        for item in coleccion:
            agregar_categoria(item.get("tipo", ""), item.get("categoria", ""))
    for item in leer_deudas():
        agregar_categoria(item.get("tipo", ""), item.get("categoria", ""))

    return {
        tipo: sorted(valores.values(), key=str.lower)
        for tipo, valores in categorias.items()
    }


def lista_categoria_para_tipo(tipo):
    ids = {
        "Ingreso": "categorias-ingreso",
        "Gasto": "categorias-gasto",
        "Ahorro": "categorias-ahorro",
        "Me deben": "categorias-me-deben",
        "Debo": "categorias-debo",
    }
    return ids.get(tipo, "categorias-todas")


@app.context_processor
def inyectar_categorias():
    return {
        "categorias_existentes": categorias_existentes(),
        "lista_categoria_para_tipo": lista_categoria_para_tipo,
        "cuentas_disponibles": CUENTAS,
    }
@invalida_lecturas
def escribir_deudas(deudas):
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("TRUNCATE deudas RESTART IDENTITY")
                cursor.executemany(
                    """
                    INSERT INTO deudas (
                        fecha, tipo, persona, categoria, descripcion, monto, estado, fecha_pago,
                        modalidad, cuotas_total, cuotas_pagadas, monto_pagado, ticket_deuda, ticket_gasto_asociado
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            item.get("fecha", ""),
                            item.get("tipo", ""),
                            item.get("persona", ""),
                            item.get("categoria", ""),
                            item.get("descripcion", ""),
                            float(item.get("monto") or 0),
                            item.get("estado", ""),
                            item.get("fecha_pago", ""),
                            item.get("modalidad", ""),
                            int(item.get("cuotas_total") or 1),
                            int(item.get("cuotas_pagadas") or 0),
                            float(item.get("monto_pagado") or 0),
                            item.get("ticket_deuda", ""),
                            item.get("ticket_gasto_asociado", ""),
                        )
                        for item in deudas
                    ],
                )
        return

    asegurar_csv()
    with DEUDAS_PATH.open("w", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=DEUDA_COLUMNAS)
        writer.writeheader()
        for item in deudas:
            writer.writerow({columna: item.get(columna, "") for columna in DEUDA_COLUMNAS})


@cache_lectura
def leer_planificaciones():
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    "SELECT fecha, tipo, categoria, descripcion, monto FROM planificacion ORDER BY id"
                )
                planificaciones = []
                for indice, fila in enumerate(cursor.fetchall()):
                    item = {columna: fila.get(columna) or "" for columna in PLANIFICACION_COLUMNAS}
                    item["monto"] = float(item["monto"] or 0)
                    item["id"] = indice
                    planificaciones.append(item)
                return planificaciones

    asegurar_csv()
    with PLANIFICACION_PATH.open(newline="", encoding="utf-8") as archivo:
        reader = csv.DictReader(archivo)
        planificaciones = []
        for indice, fila in enumerate(reader):
            item = {columna: fila.get(columna, "") for columna in PLANIFICACION_COLUMNAS}
            try:
                item["monto"] = float(item["monto"] or 0)
            except ValueError:
                item["monto"] = 0
            item["id"] = indice
            planificaciones.append(item)
    return planificaciones


@invalida_lecturas
def escribir_planificaciones(planificaciones):
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("TRUNCATE planificacion RESTART IDENTITY")
                cursor.executemany(
                    """
                    INSERT INTO planificacion (fecha, tipo, categoria, descripcion, monto)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            item.get("fecha", ""),
                            item.get("tipo", ""),
                            item.get("categoria", ""),
                            item.get("descripcion", ""),
                            float(item.get("monto") or 0),
                        )
                        for item in planificaciones
                    ],
                )
        return

    asegurar_csv()
    with PLANIFICACION_PATH.open("w", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=PLANIFICACION_COLUMNAS)
        writer.writeheader()
        for item in planificaciones:
            writer.writerow({columna: item.get(columna, "") for columna in PLANIFICACION_COLUMNAS})


@invalida_lecturas
def guardar_planificacion(item):
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO planificacion (fecha, tipo, categoria, descripcion, monto)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        item.get("fecha", ""),
                        item.get("tipo", ""),
                        item.get("categoria", ""),
                        item.get("descripcion", ""),
                        float(item.get("monto") or 0),
                    ),
                )
        return

    asegurar_csv()
    with PLANIFICACION_PATH.open("a", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=PLANIFICACION_COLUMNAS)
        writer.writerow(item)


@cache_lectura
def leer_metas():
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("SELECT macro, porcentaje FROM metas")
                guardadas = {fila["macro"]: float(fila["porcentaje"] or 0) for fila in cursor.fetchall()}
    else:
        asegurar_csv()
        with METAS_PATH.open(newline="", encoding="utf-8") as archivo:
            guardadas = {
                fila.get("macro", ""): float(fila.get("porcentaje") or 0)
                for fila in csv.DictReader(archivo)
            }
    return [
        {"macro": macro, "porcentaje": guardadas.get(macro, porcentaje)}
        for macro, porcentaje in METAS_PREDEFINIDAS
    ]


@invalida_lecturas
def escribir_metas(metas):
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("TRUNCATE metas")
                cursor.executemany(
                    "INSERT INTO metas (macro, porcentaje) VALUES (%s, %s)",
                    [(item["macro"], float(item["porcentaje"])) for item in metas],
                )
        return
    asegurar_csv()
    with METAS_PATH.open("w", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=META_COLUMNAS)
        writer.writeheader()
        writer.writerows(metas)


@cache_lectura
def leer_macro_categorias():
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("SELECT tipo, categoria, macro FROM macro_categorias")
                return [dict(fila) for fila in cursor.fetchall()]
    asegurar_csv()
    with MACRO_CATEGORIAS_PATH.open(newline="", encoding="utf-8") as archivo:
        return [dict(fila) for fila in csv.DictReader(archivo)]


@invalida_lecturas
def escribir_macro_categorias(asignaciones):
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("TRUNCATE macro_categorias")
                cursor.executemany(
                    "INSERT INTO macro_categorias (tipo, categoria, macro) VALUES (%s, %s, %s)",
                    [(item["tipo"], item["categoria"], item["macro"]) for item in asignaciones],
                )
        return
    asegurar_csv()
    with MACRO_CATEGORIAS_PATH.open("w", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=MACRO_CATEGORIA_COLUMNAS)
        writer.writeheader()
        writer.writerows(asignaciones)


def asignaciones_macro_dict():
    return {
        (item["tipo"], item["categoria"].strip().lower()): item["macro"]
        for item in leer_macro_categorias()
        if item.get("macro") in MACROS_ASIGNABLES
    }


def fecha_hoy_chile():
    return datetime.now(ZONA_HORARIA_CHILE).date()


def fecha_es_futura(valor):
    fecha = fecha_movimiento(valor)
    return bool(fecha and fecha > fecha_hoy_chile())


def periodo_actual():
    return clave_ciclo(fecha_hoy_chile())


def proxima_fecha_mensual(dia_mes):
    hoy = fecha_hoy_chile()
    ultimo_dia = calendar.monthrange(hoy.year, hoy.month)[1]
    dia = min(max(int(dia_mes), 1), ultimo_dia)
    return date(hoy.year, hoy.month, dia).isoformat()


def penultimo_dia_habil_mes(hoy=None):
    hoy = hoy or fecha_hoy_chile()
    ultimo_dia = calendar.monthrange(hoy.year, hoy.month)[1]
    dias_habiles = [
        date(hoy.year, hoy.month, dia)
        for dia in range(1, ultimo_dia + 1)
        if date(hoy.year, hoy.month, dia).weekday() < 5
    ]
    if len(dias_habiles) >= 2:
        return dias_habiles[-2].isoformat()
    return dias_habiles[-1].isoformat()


def fecha_sueldo_esperada(hoy=None):
    return fecha_movimiento(penultimo_dia_habil_mes(hoy))


def sumar_meses(fecha, meses):
    mes = fecha.month - 1 + meses
    anio = fecha.year + mes // 12
    mes = mes % 12 + 1
    dia = min(fecha.day, calendar.monthrange(anio, mes)[1])
    return date(anio, mes, dia)


def es_sueldo(movimiento):
    if movimiento["tipo"] != "Ingreso":
        return False
    categoria = movimiento["categoria"].strip().lower()
    descripcion = movimiento["descripcion"].strip().lower()
    return categoria == "sueldo" or descripcion == "sueldo"


def ultimo_sueldo(movimientos):
    sueldos = [
        (fecha, item)
        for item in movimientos
        if es_sueldo(item) and (fecha := fecha_movimiento(item["fecha"]))
    ]
    if not sueldos:
        return None
    return max(sueldos, key=lambda item: item[0])


def ultimo_sueldo_antes_de(movimientos, fecha_limite):
    sueldos = [
        (fecha, item)
        for item in movimientos
        if es_sueldo(item)
        and (fecha := fecha_movimiento(item["fecha"]))
        and fecha < fecha_limite
    ]
    if not sueldos:
        return None
    return max(sueldos, key=lambda item: item[0])


def clave_ciclo(fecha, movimientos=None):
    movimientos = movimientos if movimientos is not None else leer_movimientos()
    sueldos = [
        fecha_sueldo
        for item in movimientos
        if es_sueldo(item)
        and (fecha_sueldo := fecha_movimiento(item.get("fecha", "")))
        and fecha_sueldo <= fecha
    ]
    if sueldos:
        return max(sueldos).isoformat()
    return f"{fecha.year}-{fecha.month:02d}"


def periodo_movimiento_ciclo(valor, movimientos=None):
    fecha = fecha_movimiento(valor)
    if not fecha:
        return ""
    return clave_ciclo(fecha, movimientos)


def periodo_item_ciclo(movimiento, movimientos=None):
    periodo_forzado = (movimiento.get("periodo_forzado") or "").strip()
    if periodo_forzado:
        fecha_forzada = fecha_movimiento(periodo_forzado)
        if fecha_forzada and movimientos is not None:
            return inicio_ciclo_mes(fecha_forzada, movimientos).isoformat()
        return periodo_forzado
    return periodo_movimiento_ciclo(movimiento.get("fecha", ""), movimientos)


def pago_deuda_genera_movimiento(deuda, fecha_pago, movimientos):
    tiene_movimiento_origen = deuda.get("tipo") == "Me deben" or (
        deuda.get("tipo") == "Debo" and deuda.get("modalidad") == "Prestamo"
    )
    if not tiene_movimiento_origen:
        return True

    fecha_deuda = fecha_movimiento(deuda.get("fecha", ""))
    fecha_pagada = fecha_movimiento(fecha_pago)
    if not fecha_deuda or not fecha_pagada:
        return True

    ciclo_deuda = clave_ciclo(fecha_deuda, movimientos)
    ciclo_pago = clave_ciclo(fecha_pagada, movimientos)
    return ciclo_deuda != ciclo_pago


def monto_cuota(deuda):
    cuotas = max(int(deuda.get("cuotas_total") or 1), 1)
    return float(deuda.get("monto") or 0) / cuotas


def es_reembolso_de_gasto(deuda):
    return (
        deuda.get("tipo") == "Me deben"
        and bool(deuda.get("ticket_gasto_asociado"))
    )


def actualizar_categoria_reembolso(deuda):
    if not es_reembolso_de_gasto(deuda):
        return
    if deuda.get("estado") == "Pagada":
        deuda["categoria"] = "Compra compartida"
    elif (deuda.get("categoria") or "").strip().casefold() == "compra compartida":
        deuda["categoria"] = "Cuenta por cobrar"


def ticket_gasto_por_indice(valor):
    try:
        indice = int(valor)
    except (TypeError, ValueError):
        return ""
    movimientos = leer_movimientos()
    if not any(gasto["id"] == indice for gasto in gastos_asociables()):
        return ""
    ticket = movimientos[indice].get("ticket_movimiento") or uuid.uuid4().hex
    if movimientos[indice].get("ticket_movimiento") != ticket:
        movimientos[indice]["ticket_movimiento"] = ticket
        escribir_movimientos(movimientos)
    return ticket


def gastos_asociables():
    return [
        item
        for item in leer_movimientos()
        if item.get("tipo") == "Gasto"
        and item.get("origen_deuda") != "origen"
        and item.get("categoria", "").strip().lower() != "saldo anterior"
    ]


def descuentos_compras_compartidas(deudas):
    descuentos = {}
    for deuda in deudas:
        if not es_reembolso_de_gasto(deuda):
            continue
        monto_pagado = float(deuda.get("monto_pagado") or 0)
        ticket = deuda.get("ticket_gasto_asociado")
        descuentos[ticket] = descuentos.get(ticket, 0) + monto_pagado
    return descuentos


def deudas_compartidas_por_gasto(deudas):
    asociadas = {}
    for deuda in deudas:
        if deuda.get("tipo") != "Me deben" or not deuda.get("ticket_gasto_asociado"):
            continue
        ticket = deuda.get("ticket_gasto_asociado", "")
        asociadas.setdefault(ticket, []).append(deuda)
    return asociadas


def monto_efectivo_movimiento(movimiento, descuentos, subgastos_agrupados=None):
    monto = float(movimiento.get("monto") or 0)
    if movimiento.get("tipo") != "Gasto":
        return monto
    if (
        movimiento.get("categoria", "").strip().lower() == CATEGORIA_EFECTIVO.lower()
        and subgastos_agrupados is not None
    ):
        return min(
            sum(
                float(item.get("monto") or 0)
                for item in subgastos_agrupados.get(movimiento.get("ticket_movimiento", ""), [])
            ),
            monto,
        )
    return max(monto - descuentos.get(movimiento.get("ticket_movimiento", ""), 0), 0)


def subgastos_por_movimiento():
    agrupados = {}
    for item in leer_subgastos_efectivo():
        agrupados.setdefault(item.get("ticket_movimiento", ""), []).append(item)
    return agrupados


def es_movimiento_detallable(movimiento):
    tipo = movimiento.get("tipo")
    categoria = movimiento.get("categoria", "").strip().lower()
    return (
        tipo == "Gasto" and categoria == CATEGORIA_EFECTIVO.lower()
    ) or (
        tipo == "Ahorro" and categoria == CATEGORIA_AHORRO_FLEXIBLE.lower()
    )


def total_detalles_movimiento(movimiento, subgastos_agrupados):
    if (movimiento.get("tipo") == "Ahorro" and movimiento.get("ticket_deuda")
            and movimiento.get("origen_deuda") == "origen"):
        return 0
    return min(
        sum(
            float(item.get("monto") or 0)
            for item in subgastos_agrupados.get(movimiento.get("ticket_movimiento", ""), [])
        ),
        float(movimiento.get("monto") or 0),
    )


def monto_ahorro_neto(movimiento, subgastos_agrupados):
    monto = float(movimiento.get("monto") or 0)
    if (movimiento.get("tipo") == "Ahorro" and movimiento.get("ticket_deuda")
            and movimiento.get("origen_deuda") == "origen"):
        return -monto
    if not (
        movimiento.get("tipo") == "Ahorro"
        and movimiento.get("categoria", "").strip().lower() == CATEGORIA_AHORRO_FLEXIBLE.lower()
    ):
        return monto
    return max(monto - total_detalles_movimiento(movimiento, subgastos_agrupados), 0)


def ahorros_acumulados_por_categoria(movimientos, subgastos_agrupados):
    acumulados = {}
    for item in movimientos:
        if item.get("tipo") != "Ahorro":
            continue
        categoria = item.get("categoria") or CATEGORIA_SIN_ASIGNAR
        acumulados[categoria] = acumulados.get(categoria, 0) + monto_ahorro_neto(
            item, subgastos_agrupados
        )
    return [
        {"categoria": categoria, "monto": monto}
        for categoria, monto in sorted(acumulados.items(), key=lambda par: (-par[1], par[0].lower()))
    ]


def desglose_movimiento(movimiento):
    return json.loads(movimiento.get("desglose_categorias") or "[]")


app.jinja_env.globals["desglose_movimiento"] = desglose_movimiento


def guardar_desglose_formulario(movimiento):
    categorias = request.form.getlist("desglose_categoria")
    valores = request.form.getlist("desglose_valor")
    modo = request.form.get("desglose_modo", "monto")
    if not any(valor.strip() for valor in categorias + valores):
        return
    mensaje = "Ingresa categorías distintas y valores positivos para repartir todo el gasto."
    if movimiento["tipo"] != "Gasto" or modo not in {"monto", "porcentaje"} or len(categorias) != len(valores):
        raise ValueError(mensaje)
    partes = []
    total = Decimal(str(movimiento["monto"]))
    disponibles = {categoria.casefold(): categoria for categoria in categorias_existentes()["Gasto"]}
    usadas = set()
    acumulado = Decimal(0)
    for categoria, valor in zip(categorias, valores):
        clave = categoria.strip().casefold()
        if not clave and not valor.strip():
            continue
        try:
            cantidad = Decimal(valor)
        except InvalidOperation:
            raise ValueError(mensaje) from None
        if (clave in usadas or clave not in disponibles or clave == CATEGORIA_EFECTIVO.casefold()
                or not cantidad.is_finite() or not 0 < cantidad <= (100 if modo == "porcentaje" else total)):
            raise ValueError(mensaje)
        usadas.add(clave)
        acumulado += cantidad
        partes.append((disponibles[clave], cantidad))
    if len(partes) < 2 or acumulado != (100 if modo == "porcentaje" else total):
        raise ValueError(mensaje)
    importes = [total * cantidad / 100 if modo == "porcentaje" else cantidad for _, cantidad in partes]
    if any(importe != importe.to_integral_value() or importe <= 0 for importe in importes):
        raise ValueError("El desglose debe asignar pesos enteros y positivos a cada categoría.")
    movimiento["categoria"] = partes[0][0]
    movimiento["desglose_categorias"] = json.dumps(
        [(categoria, int(importe)) for (categoria, _), importe in zip(partes, importes)],
        ensure_ascii=False,
    )


def categorias_efectivas_movimiento(movimiento, monto_efectivo, subgastos_agrupados):
    desglose = desglose_movimiento(movimiento)
    if desglose:
        factor = monto_efectivo / movimiento["monto"]
        return [(categoria, monto * factor) for categoria, monto in desglose]
    if not (
        movimiento.get("tipo") == "Gasto"
        and movimiento.get("categoria", "").strip().lower() == CATEGORIA_EFECTIVO.lower()
    ):
        return [(movimiento.get("categoria") or CATEGORIA_SIN_ASIGNAR, monto_efectivo)]
    detalles = subgastos_agrupados.get(movimiento.get("ticket_movimiento", ""), [])
    if not detalles:
        return []
    resultado = []
    restante = monto_efectivo
    for detalle in detalles:
        monto = min(float(detalle.get("monto") or 0), restante)
        if monto > 0:
            resultado.append((detalle.get("categoria") or CATEGORIA_SIN_ASIGNAR, monto))
            restante -= monto
    return resultado


def totales_efectivos_por_categoria(movimientos, descuentos, subgastos_agrupados):
    totales = {}
    for item in movimientos:
        if item.get("origen_deuda") == "aporte_cuenta":
            continue  # already deducted from the linked gross expense
        monto = monto_efectivo_movimiento(item, descuentos, subgastos_agrupados)
        if item["tipo"] == "Gasto":
            for categoria, monto_categoria in categorias_efectivas_movimiento(
                item, monto, subgastos_agrupados
            ):
                clave = (item["tipo"], categoria)
                totales[clave] = totales.get(clave, 0) + monto_categoria
        elif (
            item["tipo"] == "Ahorro"
            and item.get("categoria", "").strip().lower()
            == CATEGORIA_AHORRO_FLEXIBLE.lower()
        ):
            clave = ("Ahorro", item["categoria"])
            totales[clave] = totales.get(clave, 0) + monto_ahorro_neto(
                item, subgastos_agrupados
            )
            for detalle in subgastos_agrupados.get(item.get("ticket_movimiento", ""), []):
                clave_gasto = ("Gasto", detalle.get("categoria") or CATEGORIA_SIN_ASIGNAR)
                totales[clave_gasto] = totales.get(clave_gasto, 0) + float(
                    detalle.get("monto") or 0
                )
        else:
            clave = (item["tipo"], item["categoria"])
            totales[clave] = totales.get(clave, 0) + monto
    return totales


def eliminar_movimientos_deuda(ticket, origen=None):
    if not ticket:
        return
    movimientos = leer_movimientos()
    filtrados = [
        item
        for item in movimientos
        if not (
            item.get("ticket_deuda") == ticket
            and (origen is None or item.get("origen_deuda") == origen)
        )
    ]
    if len(filtrados) != len(movimientos):
        escribir_movimientos(filtrados)


def inicio_ciclo_mes(mes, movimientos):
    """Usa la fecha real del sueldo del mes o su fecha prevista si falta."""
    fechas = [
        fecha for item in movimientos
        if es_sueldo(item)
        and (fecha := fecha_movimiento(item.get("fecha", "")))
        and (fecha.year, fecha.month) == (mes.year, mes.month)
    ]
    return min(fechas) if fechas else fecha_movimiento(penultimo_dia_habil_mes(mes))


def saldo_ciclo_anterior(movimientos, fecha_inicio):
    mes_anterior = sumar_meses(date(fecha_inicio.year, fecha_inicio.month, 1), -1)
    inicio_anterior = inicio_ciclo_mes(mes_anterior, movimientos)
    return disponible_ciclo_desde_inicio(movimientos, inicio_anterior)


def disponible_ciclo_desde_inicio(movimientos, inicio, cache=None):
    """Calcula el disponible de un ciclo con la misma lógica del resumen."""
    cache = cache if cache is not None else {}
    clave = inicio.isoformat()
    if clave in cache:
        return cache[clave]

    proximo_mes = sumar_meses(inicio, 1)
    fin = inicio_ciclo_mes(proximo_mes, movimientos) - timedelta(days=1)
    items = [
        item
        for item in movimientos
        if (
            (item.get("periodo_forzado") and periodo_item_ciclo(item, movimientos) == inicio.isoformat())
            or (
                not item.get("periodo_forzado")
                and (fecha := fecha_movimiento(item.get("fecha", "")))
                and inicio <= fecha <= fin
            )
        )
    ]
    # Estos registros son arrastres guardados por versiones anteriores. El
    # arrastre válido se agrega abajo usando el disponible del ciclo previo.
    items = [
        item
        for item in items
        if item.get("categoria", "").strip().lower() != "saldo anterior"
    ]
    if not items:
        cache[clave] = 0
        return 0

    mes_mas_antiguo = sumar_meses(date(inicio.year, inicio.month, 1), -1)
    inicio_anterior = inicio_ciclo_mes(mes_mas_antiguo, movimientos)
    saldo_anterior = disponible_ciclo_desde_inicio(movimientos, inicio_anterior, cache)
    descuentos_compartidos = descuentos_compras_compartidas(leer_deudas())
    subgastos_agrupados = subgastos_por_movimiento()
    ingresos = sum(item["monto"] for item in items if item["tipo"] == "Ingreso")
    gastos = sum(
        monto_efectivo_movimiento(item, descuentos_compartidos, subgastos_agrupados)
        for item in items
        if item["tipo"] == "Gasto"
    )
    gastos += sum(
        total_detalles_movimiento(item, subgastos_agrupados)
        for item in items
        if item.get("tipo") == "Ahorro"
        and item.get("categoria", "").strip().lower() == CATEGORIA_AHORRO_FLEXIBLE.lower()
    )
    ahorros = sum(
        monto_ahorro_neto(item, subgastos_agrupados)
        for item in items
        if item["tipo"] == "Ahorro"
    )
    disponible = saldo_anterior + ingresos - gastos - ahorros + flujo_cuentas_por_cobrar(items)
    cache[clave] = disponible
    return disponible


def ciclo_anterior_tiene_informacion(movimientos, inicio):
    mes_anterior = sumar_meses(date(inicio.year, inicio.month, 1), -1)
    inicio_anterior = inicio_ciclo_mes(mes_anterior, movimientos)
    fin_anterior = inicio - timedelta(days=1)
    return any(
        (fecha := fecha_movimiento(item.get("fecha", "")))
        and inicio_anterior <= fecha <= fin_anterior
        for item in movimientos
    )


def etiqueta_ciclo(clave):
    fecha = fecha_movimiento(clave)
    if fecha:
        proximo_mes = sumar_meses(fecha, 1)
        fecha_fin = fecha_movimiento(penultimo_dia_habil_mes(proximo_mes)) - timedelta(days=1)
        mes, anio = mes_dominante(fecha, fecha_fin)
        return f"Ciclo {MESES[mes - 1]} {anio}"
    try:
        anio, mes = clave.split("-")[:2]
        return f"Ciclo {MESES[int(mes) - 1]} {anio}"
    except (ValueError, IndexError):
        return "Ciclo actual"


def fecha_corta(valor):
    if hasattr(valor, "strftime"):
        return valor.strftime("%d-%m-%Y")
    fecha = fecha_movimiento(str(valor))
    if fecha:
        return fecha.strftime("%d-%m-%Y")
    return ""


def periodo_legible(valor):
    valor = str(valor or "")
    fecha = fecha_movimiento(valor)
    if fecha:
        return fecha_corta(fecha)
    if re.fullmatch(r"\d{4}-\d{2}", valor):
        return f"{valor[5:7]}-{valor[:4]}"
    return valor


def mes_dominante(inicio, fin):
    dias_por_mes = {}
    actual = inicio
    while actual <= fin:
        clave = (actual.year, actual.month)
        dias_por_mes[clave] = dias_por_mes.get(clave, 0) + 1
        actual += timedelta(days=1)
    anio, mes = max(dias_por_mes, key=lambda clave: dias_por_mes[clave])
    return mes, anio


def rango_ciclo(clave, movimientos):
    fecha_inicio = fecha_movimiento(clave)
    if fecha_inicio:
        proximo_mes = sumar_meses(fecha_inicio, 1)
        fecha_fin = inicio_ciclo_mes(proximo_mes, movimientos)
        return fecha_inicio, fecha_fin - timedelta(days=1)

    try:
        anio, mes = [int(parte) for parte in clave.split("-")[:2]]
    except (ValueError, IndexError):
        return rango_dashboard(fecha_hoy_chile(), movimientos)

    inicio = date(anio, mes, 1)
    fin = date(anio, mes, calendar.monthrange(anio, mes)[1])
    return inicio, fin


def opciones_ciclos(movimientos):
    claves = {
        fecha.isoformat()
        for item in movimientos
        if es_sueldo(item) and (fecha := fecha_movimiento(item.get("fecha", "")))
    }
    claves.add(clave_ciclo(fecha_hoy_chile(), movimientos))

    # Include missing salary periods so months without activity remain visible.
    fechas_ciclo = sorted(fecha_movimiento(clave) for clave in claves if fecha_movimiento(clave))
    if fechas_ciclo:
        cursor = date(fechas_ciclo[0].year, fechas_ciclo[0].month, 1)
        ultimo = date(fechas_ciclo[-1].year, fechas_ciclo[-1].month, 1)
        while cursor <= ultimo:
            claves.add(inicio_ciclo_mes(cursor, movimientos).isoformat())
            cursor = sumar_meses(cursor, 1)

    if not claves:
        claves = {
            f"{fecha.year}-{fecha.month:02d}"
            for item in movimientos
            if (fecha := fecha_movimiento(item.get("fecha", "")))
        }

    claves.update(periodo_item_ciclo(item, movimientos) for item in movimientos if item.get("periodo_forzado"))
    opciones = []
    for clave in sorted(claves, reverse=True):
        inicio, fin = rango_ciclo(clave, movimientos)
        tiene_informacion = any(
            (
                periodo_item_ciclo(item, movimientos) == clave
                if item.get("periodo_forzado")
                else (fecha := fecha_movimiento(item.get("fecha", ""))) and inicio <= fecha <= fin
            )
            for item in movimientos
        )
        etiqueta = etiqueta_ciclo(clave)
        if not tiene_informacion:
            etiqueta = f"{etiqueta} - Sin informacion"
        opciones.append(
            {
                "valor": clave,
                "etiqueta": etiqueta,
                "tiene_informacion": tiene_informacion,
            }
        )
    return opciones


def movimientos_de_ciclo(movimientos, clave):
    inicio, fin = rango_ciclo(clave, movimientos)
    items = [
        item
        for item in movimientos
        if (
            periodo_item_ciclo(item, movimientos) == clave
            if item.get("periodo_forzado")
            else (fecha := fecha_movimiento(item.get("fecha", ""))) and inicio <= fecha <= fin
        )
    ]
    # Los arrastres antiguos no se muestran como movimientos independientes:
    # el único arrastre válido es el disponible recalculado del ciclo previo.
    items = [
        item
        for item in items
        if item.get("categoria", "").strip().lower() != "saldo anterior"
    ]
    saldo_anterior = (
        saldo_ciclo_anterior(movimientos, inicio)
        if ciclo_anterior_tiene_informacion(movimientos, inicio)
        else 0
    )
    if abs(saldo_anterior) >= 0.01:
        items.append(
            {
                "fecha": inicio.isoformat(),
                "tipo": "Ingreso" if saldo_anterior > 0 else "Gasto",
                "categoria": "Saldo anterior",
                "descripcion": "Arrastre del ciclo anterior",
                "monto": abs(saldo_anterior),
                "id": "",
            }
        )
    return sorted(items, key=lambda item: item["fecha"], reverse=True), inicio, fin


def asegurar_sueldo_automatico(hoy=None):
    hoy = hoy or fecha_hoy_chile()
    fecha_sueldo = fecha_sueldo_esperada(hoy)
    if not fecha_sueldo or hoy < fecha_sueldo:
        return False

    movimientos = leer_movimientos()
    # Un pago real adelantado ya cubre el sueldo de ese mes.
    if any(
        es_sueldo(item)
        and (fecha_registrada := fecha_movimiento(item.get("fecha", "")))
        and (fecha_registrada.year, fecha_registrada.month)
        == (fecha_sueldo.year, fecha_sueldo.month)
        for item in movimientos
    ):
        return False

    sueldo_anterior = ultimo_sueldo_antes_de(movimientos, fecha_sueldo)
    if not sueldo_anterior:
        return False

    guardar_movimiento(
        {
            "fecha": fecha_sueldo.isoformat(),
            "tipo": "Ingreso",
            "categoria": "Sueldo",
            "descripcion": "Sueldo",
            "monto": sueldo_anterior[1]["monto"],
            "cuenta": "Mercado Pago",
        }
    )
    return True


def moneda(valor):
    return f"${valor:,.0f}".replace(",", ".")


app.jinja_env.filters["moneda"] = moneda
app.jinja_env.filters["fecha_corta"] = fecha_corta
app.jinja_env.filters["etiqueta_ciclo"] = etiqueta_ciclo
app.jinja_env.filters["periodo_legible"] = periodo_legible


def tooltip_operaciones(items, titulo):
    if not items:
        return f"{titulo}: {moneda(0)}"
    total = sum(item["monto"] for item in items)
    lineas = [f"{titulo}: {moneda(total)}"]
    for item in items[:6]:
        nombre = item.get("descripcion") or item.get("categoria") or item.get("persona") or "Sin detalle"
        lineas.append(f"{fecha_corta(item.get('fecha', ''))} · {nombre}: {moneda(item['monto'])}")
    if len(items) > 6:
        lineas.append(f"+{len(items) - 6} mas")
    return "\n".join(lineas)


app.jinja_env.filters["tooltip_operaciones"] = tooltip_operaciones


def operaciones_json(items, titulo):
    total = sum(item["monto"] for item in items)
    return json.dumps(
        {
            "titulo": titulo,
            "total": moneda(total),
            "items": [
                {
                    "fecha": fecha_corta(item.get("fecha", "")),
                    "nombre": item.get("descripcion")
                    or item.get("categoria")
                    or item.get("persona")
                    or "Sin detalle",
                    "monto": moneda(item["monto"]),
                }
                for item in items
            ],
        },
        ensure_ascii=False,
    )


app.jinja_env.filters["operaciones_json"] = operaciones_json


def color_categoria(indice):
    colores = [
        "#1f6feb",
        "#c2410c",
        "#15803d",
        "#7c3aed",
        "#b45309",
        "#0f766e",
        "#be123c",
        "#4338ca",
    ]
    return colores[indice % len(colores)]


def preparar_segmentos(items):
    total = sum(item["monto"] for item in items)
    inicio = 0
    segmentos = []
    for indice, item in enumerate(items):
        porcentaje = item["monto"] / total * 100 if total else 0
        fin = inicio + porcentaje
        item["color"] = item.get("color") or color_categoria(indice)
        item["porcentaje"] = porcentaje
        item["offset"] = -inicio
        angulo = (inicio + porcentaje / 2) / 100 * 360 - 90
        radio = 37
        item["label_x"] = 60 + radio * math.cos(math.radians(angulo))
        item["label_y"] = 60 + radio * math.sin(math.radians(angulo))
        item["mostrar_label"] = porcentaje >= 7
        segmentos.append(f"{item['color']} {inicio:.2f}% {fin:.2f}%")
        inicio = fin
    return items, ", ".join(segmentos) if segmentos else "#e5e7eb 0% 100%", total


def calcular_semanas_restantes(hoy=None, fecha_fin=None):
    hoy = hoy or fecha_hoy_chile()
    if fecha_fin is None:
        ultimo_dia = calendar.monthrange(hoy.year, hoy.month)[1]
        fecha_fin = date(hoy.year, hoy.month, ultimo_dia)
    dias_restantes = max((fecha_fin - hoy).days + 1, 1)
    semanas = max(1, ceil(dias_restantes / 7))
    return semanas, dias_restantes, hoy


def rango_dashboard(hoy=None, movimientos=None):
    hoy = hoy or fecha_hoy_chile()
    movimientos = movimientos or []
    sueldo = ultimo_sueldo(movimientos)
    if sueldo:
        inicio = sueldo[0]
        proximo_mes = sumar_meses(inicio, 1)
        proximo_sueldo = fecha_movimiento(penultimo_dia_habil_mes(proximo_mes))
        fin = proximo_sueldo - timedelta(days=1)
        return inicio, fin

    inicio_mes = date(hoy.year, hoy.month, 1)
    inicio = inicio_mes - timedelta(days=7)
    ultimo_dia = calendar.monthrange(hoy.year, hoy.month)[1]
    fin = date(hoy.year, hoy.month, ultimo_dia)
    return inicio, fin


@lru_cache(maxsize=4096)
def fecha_movimiento(valor):
    try:
        return datetime.strptime(valor, "%Y-%m-%d").date()
    except ValueError:
        return None


def periodo_movimiento(valor):
    fecha = fecha_movimiento(valor)
    if not fecha:
        return ""
    return f"{fecha.year}-{fecha.month:02d}"


def descripcion_automatizacion(item):
    return item["descripcion"] or item["categoria"]


def mismo_texto(valor, otro):
    return (valor or "").strip().lower() == (otro or "").strip().lower()


def movimiento_coincide_automatizacion(movimiento, automatizacion):
    if movimiento.get("ticket_fijo"):
        return movimiento["ticket_fijo"] == automatizacion.get("ticket_fijo")
    descripcion = automatizacion.get("descripcion", "").strip()
    descripcion_coincide = (
        not descripcion
        or mismo_texto(movimiento.get("descripcion"), descripcion_automatizacion(automatizacion))
    )
    return (
        movimiento.get("tipo") == automatizacion.get("tipo")
        and mismo_texto(movimiento.get("categoria"), automatizacion.get("categoria"))
        and descripcion_coincide
        and abs(float(movimiento.get("monto") or 0) - float(automatizacion.get("monto") or 0)) < 0.01
    )


def periodos_movimiento_automatizacion(automatizacion, movimientos, periodos_ciclo=None):
    if periodos_ciclo is None:
        periodos_ciclo = periodos_movimientos_ciclos(movimientos)
    return sorted(
        {
            periodo
            for movimiento, periodo in zip(movimientos, periodos_ciclo)
            if movimiento_coincide_automatizacion(movimiento, automatizacion)
            and periodo
        }
    )


def periodos_movimientos_ciclos(movimientos):
    sueldos = sorted(
        fecha
        for movimiento in movimientos
        if es_sueldo(movimiento) and (fecha := fecha_movimiento(movimiento.get("fecha", "")))
    )
    periodos = []
    for movimiento in movimientos:
        forzado = (movimiento.get("periodo_forzado") or "").strip()
        fecha = fecha_movimiento(movimiento.get("fecha", ""))
        if forzado:
            periodos.append(forzado)
        elif not fecha:
            periodos.append("")
        else:
            indice_sueldo = bisect_right(sueldos, fecha) - 1
            if indice_sueldo >= 0:
                periodos.append(sueldos[indice_sueldo].isoformat())
            else:
                periodos.append(f"{fecha.year}-{fecha.month:02d}")
    return periodos


def movimiento_coincide_anteriores(movimiento, automatizacion):
    if movimiento.get("ticket_fijo"):
        return movimiento["ticket_fijo"] == automatizacion.get("ticket_fijo")
    if (
        movimiento.get("tipo") != automatizacion.get("tipo")
        or not mismo_texto(movimiento.get("categoria"), automatizacion.get("categoria"))
    ):
        return False
    descripcion = automatizacion.get("descripcion", "").strip()
    descripcion_coincide = descripcion and mismo_texto(
        movimiento.get("descripcion"), descripcion
    )
    monto_coincide = abs(
        float(movimiento.get("monto") or 0) - float(automatizacion.get("monto") or 0)
    ) < 0.01
    return bool(descripcion_coincide or monto_coincide)


def candidatos_recuperar_automatizaciones(movimientos, automatizaciones):
    grupos = {}
    periodos_ciclo = periodos_movimientos_ciclos(movimientos)
    for movimiento, periodo in zip(movimientos, periodos_ciclo):
        if movimiento.get("tipo") not in TIPOS_AUTOMATIZACION:
            continue
        if not periodo:
            continue
        tipo = movimiento.get("tipo", "")
        categoria = (movimiento.get("categoria") or "").strip()
        descripcion = (movimiento.get("descripcion") or "").strip()
        monto = round(float(movimiento.get("monto") or 0), 2)
        if descripcion:
            clave_grupo = (tipo, categoria.lower(), descripcion.lower())
        else:
            clave_grupo = (tipo, categoria.lower(), monto)
        grupo = grupos.setdefault(
            clave_grupo,
            {"tipo": tipo, "categoria": categoria, "descripcion": descripcion, "periodos": {}},
        )
        actual = grupo["periodos"].get(periodo)
        if actual is None or movimiento.get("fecha", "") > actual.get("fecha", ""):
            grupo["periodos"][periodo] = movimiento

    candidatos = []
    for clave_grupo, grupo in grupos.items():
        periodos = sorted(grupo["periodos"])
        if len(periodos) < 2:
            continue
        ultimo_movimiento = grupo["periodos"][periodos[-1]]
        candidato = {
            "tipo": grupo["tipo"],
            "categoria": grupo["categoria"],
            "descripcion": grupo["descripcion"],
            "monto": round(float(ultimo_movimiento.get("monto") or 0), 2),
            "dia_mes": (fecha_movimiento(ultimo_movimiento.get("fecha", "")) or fecha_hoy_chile()).day,
            "meses_pagados": len(periodos),
            "ultimo_periodo": periodos[-1],
            "ultima_fecha": ultimo_movimiento.get("fecha", ""),
        }
        if candidato["descripcion"]:
            vigencia_match = re.search(
                r"(?:x|por)\s*(\d+)\s*mes(?:es)?\b",
                candidato["descripcion"],
                flags=re.IGNORECASE,
            )
        else:
            vigencia_match = None
        candidato["vigencia_meses"] = int(vigencia_match.group(1)) if vigencia_match else 0
        candidato["clave"] = json.dumps(clave_grupo, ensure_ascii=False, separators=(",", ":"))
        ya_guardado = any(
            item.get("tipo") == candidato["tipo"]
            and mismo_texto(item.get("categoria"), candidato["categoria"])
            and (
                mismo_texto(item.get("descripcion"), candidato["descripcion"])
                if candidato["descripcion"]
                else not item.get("descripcion", "").strip()
                and abs(float(item.get("monto") or 0) - candidato["monto"]) < 0.01
            )
            for item in automatizaciones
        )
        if not ya_guardado:
            candidatos.append(candidato)
    return sorted(
        candidatos,
        key=lambda item: (item["ultima_fecha"], item["descripcion"].lower()),
        reverse=True,
    )


def estado_vigencia_automatizacion(automatizacion, movimientos, periodos=None):
    vigencia = max(int(automatizacion.get("vigencia_meses") or 0), 0)
    meses_base = max(int(automatizacion.get("meses_pagados") or 0), 0)
    desde = automatizacion.get("vigencia_desde", "")
    if periodos is None:
        periodos = periodos_movimiento_automatizacion(automatizacion, movimientos)
    posteriores = [mes for mes in periodos if desde and mes >= desde]
    meses_pagados = meses_base + len(posteriores)
    vencida = bool(vigencia and meses_pagados >= vigencia)
    return meses_pagados, vencida


def finalizada_en_periodo(automatizacion, movimientos, periodo, periodos=None, periodos_ciclo=None):
    """La última cuota cuenta en el ciclo en que se registró."""
    vigencia = max(int(automatizacion.get("vigencia_meses") or 0), 0)
    if not vigencia or not periodo:
        return False
    if periodos is None:
        periodos = periodos_movimiento_automatizacion(automatizacion, movimientos, periodos_ciclo)
    base = max(int(automatizacion.get("meses_pagados") or 0), 0)
    desde = automatizacion.get("vigencia_desde") or ""
    if periodo not in periodos and desde and periodo < desde and base == vigencia:
        periodos = sorted({
            ciclo for movimiento, ciclo in zip(movimientos, periodos_ciclo if periodos_ciclo is not None else periodos_movimientos_ciclos(movimientos))
            if ciclo and movimiento_coincide_anteriores(movimiento, automatizacion)
        })
    if periodo not in periodos:
        return False
    if desde and periodo >= desde:
        anteriores = base + sum(desde <= registrado < periodo for registrado in periodos)
        if desde == periodo and base == vigencia:
            return sum(registrado < periodo for registrado in periodos) < vigencia
        return anteriores < vigencia <= anteriores + 1
    # Al considerar movimientos anteriores, la base puede incluir este ciclo.
    if desde and periodo < desde and base == vigencia:
        return sum(registrado < periodo for registrado in periodos) < vigencia
    return False


def cuenta_automatizacion_en_periodo(automatizacion, movimientos, periodo, periodos=None, periodos_ciclo=None, vencida=None):
    if automatizacion.get("segmentacion"):
        return False
    if esta_anulada(automatizacion, periodo):
        return False
    if periodos is None:
        periodos = periodos_movimiento_automatizacion(automatizacion, movimientos, periodos_ciclo)
    if vencida is None:
        _, vencida = estado_vigencia_automatizacion(automatizacion, movimientos, periodos)
    if vencida:
        return finalizada_en_periodo(automatizacion, movimientos, periodo, periodos, periodos_ciclo)
    return bool(automatizacion.get("activo"))


def padres_de_segmentacion(automatizaciones):
    padres = {}
    for item in automatizaciones:
        try:
            plan = json.loads(item.get("segmentacion") or "{}")
            clave = plan.get("clave") if isinstance(plan, dict) else None
        except (ValueError, TypeError):
            clave = None
        if clave:
            padres[clave] = item
    return padres


def cubierto_por_pago_original(item, padres, movimientos, periodos_ciclo, periodo):
    if esta_anulada(item, periodo):
        return False
    padre = padres.get(item.get("segmento_padre"))
    if not padre:
        return False
    existe = any(
        ciclo == periodo and movimiento_coincide_automatizacion(movimiento, padre)
        for movimiento, ciclo in zip(movimientos, periodos_ciclo)
    )
    final_guardado = plan_segmentacion(padre).get("cuota_final_periodo") == periodo
    return bool(existe and (item.get("activo") or final_guardado or finalizada_en_periodo(padre, movimientos, periodo, periodos_ciclo=periodos_ciclo)))


def siguiente_periodo_ciclo(periodo):
    fecha = fecha_movimiento(periodo)
    formato_fecha_completa = fecha is not None
    if not fecha:
        try:
            anio, mes = [int(parte) for parte in periodo.split("-")[:2]]
            fecha = date(anio, mes, 1)
        except (TypeError, ValueError):
            return periodo
    siguiente = sumar_meses(fecha, 1)
    if formato_fecha_completa:
        return siguiente.isoformat()
    return f"{siguiente.year}-{siguiente.month:02d}"


def proximo_ciclo_presupuestario(hoy, movimientos):
    esperado = fecha_sueldo_esperada(hoy)
    if esperado <= hoy:
        esperado = fecha_sueldo_esperada(sumar_meses(hoy, 1))
    fin_mes_esperado = esperado.replace(day=calendar.monthrange(esperado.year, esperado.month)[1])
    fechas_programadas = [
        fecha for item in movimientos
        if es_sueldo(item)
        and (fecha := fecha_movimiento(item.get("fecha", "")))
        and hoy < fecha <= fin_mes_esperado
    ]
    return min(fechas_programadas, default=esperado).isoformat()


def actualizar_automatizaciones_por_movimiento(movimiento, movimientos_actuales):
    periodo = periodo_item_ciclo(movimiento, movimientos_actuales)
    if not periodo:
        return

    automatizaciones = leer_automatizaciones()
    hubo_cambios = False
    periodos_ciclo = None
    for item in automatizaciones:
        if item.get("ultimo_confirmado") != periodo:
            continue
        if not movimiento_coincide_automatizacion(movimiento, item):
            continue
        if periodos_ciclo is None:
            periodos_ciclo = periodos_movimientos_ciclos(movimientos_actuales)
        existe_movimiento = any(
            ciclo == periodo and movimiento_coincide_automatizacion(actual, item)
            for actual, ciclo in zip(movimientos_actuales, periodos_ciclo)
        )
        if not existe_movimiento:
            item["ultimo_confirmado"] = ""
            item["ticket_ultimo"] = ""
            hubo_cambios = True

    if hubo_cambios:
        escribir_automatizaciones(automatizaciones)


def sincronizar_automatizaciones_confirmadas():
    asegurar_sueldo_automatico()
    automatizaciones = leer_automatizaciones()
    movimientos = leer_movimientos()
    periodo = periodo_actual()
    inicio_periodo, _ = rango_ciclo(periodo, movimientos)
    inicio_ventana = inicio_periodo - timedelta(days=7)
    hubo_cambios = False
    hubo_cambios_movimientos = False
    periodos_ciclo = periodos_movimientos_ciclos(movimientos)

    for item in automatizaciones:
        if item.get("segmentacion"):
            continue
        if int(item.get("vigencia_meses") or 0) <= 0 or item.get("vigencia_desde"):
            continue
        periodos_previos = [
            mes for mes in periodos_movimiento_automatizacion(item, movimientos, periodos_ciclo)
            if mes < periodo
        ]
        item["meses_pagados"] = max(
            int(item.get("meses_pagados") or 0), len(periodos_previos)
        )
        item["vigencia_desde"] = periodo
        hubo_cambios = True

    for item in automatizaciones:
        if item.get("segmentacion"):
            continue
        if esta_anulada(item, periodo):
            continue

        existe_en_periodo_actual = False
        for indice, movimiento in enumerate(movimientos):
            if not movimiento_coincide_automatizacion(movimiento, item):
                continue
            fecha = fecha_movimiento(movimiento.get("fecha", ""))
            if periodos_ciclo[indice] == periodo:
                existe_en_periodo_actual = True
                break
            if (
                item.get("tipo") == "Gasto"
                and movimiento.get("tipo") == "Gasto"
                and fecha
                and inicio_ventana <= fecha < inicio_periodo
                and not movimiento.get("periodo_forzado")
            ):
                movimiento["periodo_forzado"] = periodo
                periodos_ciclo[indice] = periodo
                existe_en_periodo_actual = True
                hubo_cambios_movimientos = True
                break
        if existe_en_periodo_actual and item.get("ultimo_confirmado") != periodo:
            item["ultimo_confirmado"] = periodo
            item["ticket_ultimo"] = ""
            hubo_cambios = True
            continue

        periodo_confirmado = item.get("ultimo_confirmado", "")
        if not periodo_confirmado:
            continue
        existe_movimiento = any(
            ciclo == periodo_confirmado and movimiento_coincide_automatizacion(movimiento, item)
            for movimiento, ciclo in zip(movimientos, periodos_ciclo)
        )
        if not existe_movimiento:
            item["ultimo_confirmado"] = ""
            item["ticket_ultimo"] = ""
            hubo_cambios = True

    for item in automatizaciones:
        periodos = [
            ciclo for ciclo in periodos_movimiento_automatizacion(item, movimientos, periodos_ciclo)
            if ciclo <= periodo
        ]
        meses_pagados, vencida = estado_vigencia_automatizacion(item, movimientos, periodos)
        item["meses_pagados_actuales"] = meses_pagados
        item["vigencia_vencida"] = vencida
        item["cuenta_en_periodo"] = cuenta_automatizacion_en_periodo(item, movimientos, periodo, periodos, periodos_ciclo, vencida)
        if vencida and item.get("activo"):
            item["activo"] = False
            hubo_cambios = True

    padres = padres_de_segmentacion(automatizaciones)
    for item in automatizaciones:
        if item.get("ultimo_confirmado") != periodo:
            item["cubierto_por_original"] = cubierto_por_pago_original(item, padres, movimientos, periodos_ciclo, periodo)
            if item["cubierto_por_original"]:
                item["cuenta_en_periodo"] = True

    if hubo_cambios:
        escribir_automatizaciones(automatizaciones)
    if hubo_cambios_movimientos:
        escribir_movimientos(movimientos)

    return automatizaciones


def plan_segmentacion(item):
    try:
        plan = json.loads(item.get("segmentacion") or "{}")
        return plan if isinstance(plan, dict) else {}
    except (ValueError, TypeError):
        return {}


@invalida_lecturas
def guardar_cambio_registro_fijo(movimientos, automatizaciones, movimiento_id, automatizacion_id,
                                original_movimiento, original_fijo, nuevas_partes, nuevos_fijos):
    """Guarda el registro y sus gastos fijos en una sola transacción en PostgreSQL."""
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion:
            with conexion.cursor() as cursor:
                cursor.execute("LOCK TABLE movimientos, automatizaciones IN EXCLUSIVE MODE")
                cursor.execute("SELECT id, fecha, tipo, categoria, descripcion, monto, ticket_deuda, origen_deuda, periodo_forzado, ticket_movimiento, ticket_fijo, grupo_segmentacion, ticket_gasto_devuelto, desglose_categorias, cuenta, periodo_cmr FROM movimientos ORDER BY id LIMIT 1 OFFSET %s FOR UPDATE", (movimiento_id,))
                fila_mov = cursor.fetchone()
                cursor.execute("SELECT id, tipo, categoria, descripcion, monto, ticket_fijo, segmentacion, cuenta FROM automatizaciones ORDER BY id LIMIT 1 OFFSET %s FOR UPDATE", (automatizacion_id,))
                fila_fijo = cursor.fetchone()
                def coincide(fila, original, campos):
                    return fila and all((fila.get(campo) or "") == (original.get(campo) or "") for campo in campos)
                if not coincide(fila_mov, original_movimiento, tuple(COLUMNAS)) or not coincide(fila_fijo, original_fijo, ("tipo", "categoria", "descripcion", "monto", "ticket_fijo", "segmentacion", "cuenta")):
                    raise ValueError("El registro cambió mientras lo editabas. Vuelve a abrirlo.")

                def valores_movimiento(item):
                    return [float(item.get(columna) or 0) if columna == "monto" else item.get(columna, "") for columna in COLUMNAS]
                def valores_fijo(item):
                    return [float(item.get(columna) or 0) if columna == "monto" else int(item.get(columna) or (1 if columna == "dia_mes" else 0)) if columna in {"dia_mes", "vigencia_meses", "meses_pagados"} else bool(item.get(columna, True)) if columna == "activo" else item.get(columna, "") for columna in AUTOMATIZACION_COLUMNAS]
                cursor.execute("UPDATE movimientos SET " + ", ".join(f"{c} = %s" for c in COLUMNAS) + " WHERE id = %s", valores_movimiento(movimientos[movimiento_id]) + [fila_mov["id"]])
                if nuevas_partes:
                    cursor.executemany("INSERT INTO movimientos (" + ", ".join(COLUMNAS) + ") VALUES (" + ", ".join(["%s"] * len(COLUMNAS)) + ")", [valores_movimiento(item) for item in nuevas_partes])
                cursor.execute("UPDATE automatizaciones SET " + ", ".join(f"{c} = %s" for c in AUTOMATIZACION_COLUMNAS) + " WHERE id = %s", valores_fijo(automatizaciones[automatizacion_id]) + [fila_fijo["id"]])
                if nuevos_fijos:
                    cursor.executemany("INSERT INTO automatizaciones (" + ", ".join(AUTOMATIZACION_COLUMNAS) + ") VALUES (" + ", ".join(["%s"] * len(AUTOMATIZACION_COLUMNAS)) + ")", [valores_fijo(item) for item in nuevos_fijos])
        return
    asegurar_csv()
    respaldo_movimientos = CSV_PATH.read_bytes()
    respaldo_fijos = AUTOMATIZACIONES_PATH.read_bytes()
    try:
        escribir_movimientos(movimientos + nuevas_partes)
        escribir_automatizaciones(automatizaciones + nuevos_fijos)
    except Exception:
        CSV_PATH.write_bytes(respaldo_movimientos)
        AUTOMATIZACIONES_PATH.write_bytes(respaldo_fijos)
        raise


def esta_anulada(item, periodo=None):
    periodo = periodo or periodo_actual()
    return item.get("ultimo_anulado") == periodo


def clave_periodo(fecha, vista):
    if vista == "diaria":
        return fecha.isoformat()
    if vista == "semanal":
        anio, semana, _ = fecha.isocalendar()
        return f"{anio}-S{semana:02d}"
    return f"{fecha.year}-{fecha.month:02d}"


def etiqueta_periodo(fecha, vista):
    if vista == "diaria":
        return fecha.strftime("%d-%m-%Y")
    if vista == "semanal":
        return f"{fecha.isocalendar().year}-S{fecha.isocalendar().week:02d}"
    return fecha.strftime("%m-%Y")


def rango_historico(vista, fechas):
    if vista == "diaria":
        fin = max(fechas)
        ventana_inicio = fin - timedelta(days=31)
        fechas_relevantes = [fecha for fecha in fechas if ventana_inicio <= fecha <= fin]
        inicio = min(fechas_relevantes) if fechas_relevantes else ventana_inicio
        return inicio, fin
    if vista == "semanal":
        fin = max(fechas)
        fin = fin - timedelta(days=fin.weekday())
        ventana_inicio = fin - timedelta(weeks=11)
        fechas_relevantes = [fecha for fecha in fechas if ventana_inicio <= fecha <= fin]
        primer_dato = min(fechas_relevantes) if fechas_relevantes else ventana_inicio
        inicio_datos = primer_dato - timedelta(days=primer_dato.weekday())
        inicio = max(inicio_datos, ventana_inicio)
        return inicio, fin
    fin = max(fechas)
    fin = date(fin.year, fin.month, 1)
    mes = fin.month - 11
    anio = fin.year
    while mes <= 0:
        mes += 12
        anio -= 1
    ventana_inicio = date(anio, mes, 1)
    fechas_relevantes = [fecha for fecha in fechas if ventana_inicio <= fecha <= fin]
    primer_dato = min(fechas_relevantes) if fechas_relevantes else ventana_inicio
    inicio_datos = date(primer_dato.year, primer_dato.month, 1)
    inicio = max(inicio_datos, ventana_inicio)
    return inicio, fin


def marcas_eje_y(maximo):
    if maximo <= 0:
        return [0]
    return [maximo * paso / 4 for paso in range(4, -1, -1)]


def construir_periodos(vista, fechas, desde=None, hasta=None):
    periodos = {}
    if not fechas:
        return {}

    def nuevo_periodo(fecha):
        clave = clave_periodo(fecha, vista)
        periodos.setdefault(
            clave,
            {
                "periodo": clave,
                "etiqueta": etiqueta_periodo(fecha, vista),
                "ingresos": 0,
                "gastos": 0,
                "ahorros": 0,
                "me_deben": 0,
                "debo": 0,
                "balance": 0,
                "detalle_ingresos": [],
                "detalle_gastos": [],
                "detalle_ahorros": [],
                "detalle_me_deben": [],
                "detalle_debo": [],
                "flujo_cuentas": 0,
            },
        )

    if desde or hasta:
        inicio, fin = desde or min(fechas), hasta or max(fechas)
    else:
        inicio, fin = rango_historico(vista, fechas)
    if vista == "diaria":
        actual = inicio
        while actual <= fin:
            nuevo_periodo(actual)
            actual += timedelta(days=1)
    elif vista == "semanal":
        actual = inicio - timedelta(days=inicio.weekday())
        while actual <= fin:
            nuevo_periodo(actual)
            actual += timedelta(days=7)
    else:
        actual = date(inicio.year, inicio.month, 1)
        while actual <= fin:
            nuevo_periodo(actual)
            if actual.month == 12:
                actual = date(actual.year + 1, 1, 1)
            else:
                actual = date(actual.year, actual.month + 1, 1)

    return periodos


def resumen_historico(vista, desde=None, hasta=None):
    # Los datos completos comienzan en el Ciclo Agosto 2026, iniciado el
    # penultimo dia habil de julio. Los ciclos Mayo, Junio y Julio se omiten.
    historico_desde = fecha_movimiento(penultimo_dia_habil_mes(date(2026, 7, 1)))
    movimientos_guardados = leer_movimientos()
    movimientos = list(movimientos_guardados)
    inicios_ciclo = set()
    for ciclo in opciones_ciclos(movimientos_guardados):
        if not ciclo.get("tiene_informacion"):
            continue
        inicio, _ = rango_ciclo(ciclo["valor"], movimientos_guardados)
        inicios_ciclo.add(inicio)
        saldo_ya_registrado = any(
            item.get("categoria", "").strip().lower() == "saldo anterior"
            and fecha_movimiento(item.get("fecha", "")) == inicio
            for item in movimientos_guardados
        )
        if saldo_ya_registrado or not ciclo_anterior_tiene_informacion(
            movimientos_guardados, inicio
        ):
            continue
        saldo_anterior = saldo_ciclo_anterior(movimientos_guardados, inicio)
        if abs(saldo_anterior) < 0.01:
            continue
        movimientos.append(
            {
                "fecha": inicio.isoformat(),
                "tipo": "Ingreso" if saldo_anterior > 0 else "Gasto",
                "categoria": "Saldo anterior",
                "descripcion": "Arrastre del ciclo anterior",
                "monto": abs(saldo_anterior),
                "ticket_deuda": "",
                "origen_deuda": "",
                "periodo_forzado": "",
                "ticket_movimiento": "",
                "id": "",
            }
        )
    todos_los_movimientos = movimientos
    todas_las_deudas = leer_deudas()
    movimientos = [
        item
        for item in todos_los_movimientos
        if (fecha := fecha_movimiento(item.get("fecha", ""))) and fecha >= historico_desde
        and fecha <= fecha_hoy_chile()
        and (desde is None or fecha >= desde) and (hasta is None or fecha <= hasta)
    ]
    deudas_lista = [
        item
        for item in todas_las_deudas
        if (fecha := fecha_movimiento(item.get("fecha", ""))) and fecha >= historico_desde
        and fecha <= fecha_hoy_chile()
        and (desde is None or fecha >= desde) and (hasta is None or fecha <= hasta)
    ]
    descuentos_compartidos = descuentos_compras_compartidas(todas_las_deudas)
    subgastos_agrupados = subgastos_por_movimiento()
    fechas_movimientos = []
    fechas_deudas = []

    for item in movimientos:
        fecha = fecha_movimiento(item["fecha"])
        if fecha:
            fechas_movimientos.append(fecha)
    for item in deudas_lista:
        fecha = fecha_movimiento(item["fecha"])
        if fecha:
            fechas_deudas.append(fecha)

    fechas_todas = fechas_movimientos + fechas_deudas
    periodos = construir_periodos(vista, fechas_todas, desde, hasta)
    periodos_deudas = construir_periodos(vista, fechas_deudas, desde, hasta)

    for item in movimientos:
        fecha = fecha_movimiento(item["fecha"])
        if not fecha:
            continue
        clave = clave_periodo(fecha, vista)
        if clave not in periodos:
            continue
        periodo = periodos[clave]
        if item["tipo"] == "Ingreso":
            periodo["ingresos"] += item["monto"]
            periodo["detalle_ingresos"].append(item)
        elif item["tipo"] == "Gasto":
            periodo["gastos"] += monto_efectivo_movimiento(
                item, descuentos_compartidos, subgastos_agrupados
            )
            periodo["detalle_gastos"].append(item)
        elif item["tipo"] == "Ahorro":
            periodo["ahorros"] += monto_ahorro_neto(item, subgastos_agrupados)
            periodo["flujo_cuentas"] += flujo_cuentas_por_cobrar([item])
            if item.get("categoria", "").strip().lower() == CATEGORIA_AHORRO_FLEXIBLE.lower():
                periodo["gastos"] += total_detalles_movimiento(item, subgastos_agrupados)
            periodo["detalle_ahorros"].append(item)
        elif item["tipo"] in {"Cuenta por cobrar", "Restitución"}:
            periodo["flujo_cuentas"] += flujo_cuentas_por_cobrar([item])

    for item in deudas_lista:
        fecha = fecha_movimiento(item["fecha"])
        if not fecha:
            continue
        clave = clave_periodo(fecha, vista)
        if clave not in periodos_deudas:
            continue
        periodo = periodos_deudas[clave]
        if item["tipo"] == "Me deben":
            periodo["me_deben"] += item["monto"]
            periodo["detalle_me_deben"].append(item)
        elif item["tipo"] == "Debo":
            periodo["debo"] += item["monto"]
            periodo["detalle_debo"].append(item)
        if clave in periodos:
            periodos[clave]["me_deben"] = periodo["me_deben"]
            periodos[clave]["debo"] = periodo["debo"]

    filas = [periodos[clave] for clave in sorted(periodos)]
    filas_deudas = [periodos_deudas[clave] for clave in sorted(periodos_deudas)]
    for fila in filas:
        fila["balance"] = fila["ingresos"] - fila["gastos"] - fila["ahorros"] + fila["flujo_cuentas"]

    if filas:
        inicio_visible = (desde or min(fechas_todas)) if (desde or hasta) else rango_historico(vista, fechas_todas)[0]
        fin_visible = (hasta or max(fechas_todas)) if (desde or hasta) else max(fechas_todas)
        inicios_previos = [inicio for inicio in inicios_ciclo if inicio <= inicio_visible]
        inicio_calculo = max(inicios_previos) if inicios_previos else inicio_visible
        variacion_por_fecha = {}
        for item in todos_los_movimientos:
            fecha = fecha_movimiento(item.get("fecha", ""))
            if not fecha or fecha < inicio_calculo or fecha > fin_visible:
                continue
            if item.get("tipo") == "Ingreso":
                variacion = float(item.get("monto") or 0)
            elif item.get("tipo") == "Gasto":
                variacion = -monto_efectivo_movimiento(
                    item, descuentos_compartidos, subgastos_agrupados
                )
            elif item.get("tipo") == "Ahorro":
                variacion = -monto_ahorro_neto(item, subgastos_agrupados)
                variacion += flujo_cuentas_por_cobrar([item])
                if item.get("categoria", "").strip().lower() == CATEGORIA_AHORRO_FLEXIBLE.lower():
                    variacion -= total_detalles_movimiento(item, subgastos_agrupados)
            elif item.get("tipo") in {"Cuenta por cobrar", "Restitución"}:
                variacion = flujo_cuentas_por_cobrar([item])
            else:
                continue
            variacion_por_fecha[fecha] = variacion_por_fecha.get(fecha, 0) + variacion

        disponible_del_ciclo = 0
        disponible_por_periodo = {}
        actual = inicio_calculo
        while actual <= fin_visible:
            if actual in inicios_ciclo:
                disponible_del_ciclo = 0
            disponible_del_ciclo += variacion_por_fecha.get(actual, 0)
            clave = clave_periodo(actual, vista)
            if clave in periodos:
                disponible_por_periodo[clave] = disponible_del_ciclo
            actual += timedelta(days=1)
        for fila in filas:
            fila["disponible"] = disponible_por_periodo.get(fila["periodo"], 0)
    for fila in filas_deudas:
        fila["balance"] = fila["me_deben"] - fila["debo"]

    maximo = max(
        [
            valor
            for fila in filas
            for valor in [
                fila["ingresos"],
                fila["gastos"],
                fila["ahorros"],
                fila["me_deben"],
                fila["debo"],
            ]
        ]
        or [1]
    )
    maximo_deudas = max(
        [valor for fila in filas_deudas for valor in [fila["me_deben"], fila["debo"]]]
        or [1]
    )
    return filas, maximo, marcas_eje_y(maximo), filas_deudas, maximo_deudas, marcas_eje_y(maximo_deudas)


def calcular_dashboard(filtrar_periodo=False):
    hoy = fecha_hoy_chile()
    asegurar_sueldo_automatico(hoy)
    movimientos = leer_movimientos()
    todos_movimientos_dashboard = movimientos
    subgastos_agrupados = subgastos_por_movimiento()
    ahorros_acumulados_categoria = ahorros_acumulados_por_categoria(
        todos_movimientos_dashboard, subgastos_agrupados
    )
    ahorros_acumulados = sum(item["monto"] for item in ahorros_acumulados_categoria)
    periodo_inicio = None
    periodo_fin = None
    saldo_anterior = 0
    if filtrar_periodo:
        periodo_inicio, periodo_fin = rango_dashboard(hoy, movimientos)
        saldo_anterior = (
            saldo_ciclo_anterior(movimientos, periodo_inicio)
            if ciclo_anterior_tiene_informacion(movimientos, periodo_inicio)
            else 0
        )
        movimientos = [
            item
            for item in movimientos
            if (
                (item.get("periodo_forzado") and periodo_item_ciclo(item, todos_movimientos_dashboard) == periodo_inicio.isoformat())
                or (
                    not item.get("periodo_forzado")
                    and (fecha := fecha_movimiento(item["fecha"]))
                    and periodo_inicio <= fecha <= periodo_fin
                )
            )
        ]
        if abs(saldo_anterior) >= 0.01:
            movimientos.append(
                {
                    "fecha": periodo_inicio.isoformat(),
                    "tipo": "Ingreso" if saldo_anterior > 0 else "Gasto",
                    "categoria": "Saldo anterior",
                    "descripcion": "Arrastre del ciclo anterior",
                    "monto": abs(saldo_anterior),
                    "id": "",
                }
            )
    semanas, dias_restantes, hoy = calcular_semanas_restantes(hoy, periodo_fin)
    movimientos = sorted(movimientos, key=lambda item: item["fecha"], reverse=True)
    ingresos_lista = [item for item in movimientos if item["tipo"] == "Ingreso"]
    deudas_lista = [
        item
        for item in movimientos
        if item["tipo"] == "Gasto" and item.get("categoria", "").strip().lower() == "deuda"
    ]
    gastos_calculo_lista = [
        item
        for item in movimientos
        if item["tipo"] == "Gasto" and item not in deudas_lista
    ]
    gastos_lista = [
        item
        for item in gastos_calculo_lista
        if item.get("categoria", "").strip().lower() != CATEGORIA_EFECTIVO.lower()
    ]
    ahorros_lista = [item for item in movimientos if item["tipo"] == "Ahorro"]
    deudas_actuales = leer_deudas()
    descuentos_compartidos = descuentos_compras_compartidas(deudas_actuales)
    ingresos = sum(item["monto"] for item in ingresos_lista)
    gastos = sum(
        monto_efectivo_movimiento(item, descuentos_compartidos, subgastos_agrupados)
        for item in gastos_calculo_lista
    )
    gastos += sum(
        total_detalles_movimiento(item, subgastos_agrupados)
        for item in ahorros_lista
        if item.get("categoria", "").strip().lower() == CATEGORIA_AHORRO_FLEXIBLE.lower()
    )
    deuda = sum(
        monto_efectivo_movimiento(item, descuentos_compartidos, subgastos_agrupados)
        for item in deudas_lista
    )
    ahorros = sum(monto_ahorro_neto(item, subgastos_agrupados) for item in ahorros_lista)
    flujo_cuentas = flujo_cuentas_por_cobrar(movimientos)
    disponible = ingresos - gastos - deuda - ahorros + flujo_cuentas
    cuota_semanal = disponible / semanas if semanas > 0 else 0
    return {
        "movimientos": movimientos,
        "ingresos_lista": ingresos_lista,
        "gastos_lista": gastos_lista,
        "deudas_lista": deudas_lista,
        "ahorros_lista": ahorros_lista,
        "ingresos": ingresos,
        "total_devoluciones": sum(item["monto"] for item in ingresos_lista if es_devolucion(item)),
        "gastos": gastos,
        "deuda": deuda,
        "ahorros": ahorros,
        "ahorros_acumulados": ahorros_acumulados,
        "ahorros_acumulados_categoria": ahorros_acumulados_categoria,
        "balance": ingresos - gastos - deuda + flujo_cuentas,
        "disponible": disponible,
        "flujo_cuentas": flujo_cuentas,
        "cuentas_por_cobrar": saldo_cuentas_por_cobrar(deudas_actuales),
        "semanas": semanas,
        "dias_restantes": dias_restantes,
        "fecha_calculo": hoy,
        "periodo_inicio": periodo_inicio,
        "periodo_fin": periodo_fin,
        "cuota_semanal": cuota_semanal,
    }


def datos_gastos_variables(datos_dashboard, vista="diaria"):
    if vista not in {"diaria", "semanal"}:
        vista = "diaria"
    inicio = datos_dashboard["periodo_inicio"]
    fin = datos_dashboard["periodo_fin"]
    hoy = datos_dashboard["fecha_calculo"]
    fin_visible = min(hoy, fin)
    todos_movimientos = leer_movimientos()
    periodo = clave_ciclo(hoy, todos_movimientos)
    todas_las_automatizaciones = leer_automatizaciones()
    periodos_ciclo = periodos_movimientos_ciclos(todos_movimientos)
    padres = padres_de_segmentacion(todas_las_automatizaciones)
    automatizaciones_del_periodo = [
        item for item in todas_las_automatizaciones
        if cuenta_automatizacion_en_periodo(item, todos_movimientos, periodo, periodos_ciclo=periodos_ciclo)
        or cubierto_por_pago_original(item, padres, todos_movimientos, periodos_ciclo, periodo)
    ]
    automatizaciones_gasto = [
        item
        for item in automatizaciones_del_periodo
        if item.get("tipo") == "Gasto"
    ]
    automatizaciones_gasto.extend(
        item for item in todas_las_automatizaciones
        if item.get("segmentacion") and item.get("tipo") == "Gasto"
    )
    compromiso_mensual = sum(
        float(item.get("monto") or 0)
        for item in automatizaciones_del_periodo
    )
    ingresos_periodo = sum(
        float(item.get("monto") or 0)
        for item in datos_dashboard["movimientos"]
        if item.get("tipo") == "Ingreso"
        and item.get("categoria", "").strip().lower() != "saldo anterior"
    )
    dias_periodo = max((fin - inicio).days + 1, 1)
    cantidad_periodos = dias_periodo if vista == "diaria" else max(ceil(dias_periodo / 7), 1)
    flujo_cuentas = flujo_cuentas_por_cobrar(datos_dashboard["movimientos"])
    meta_diaria = (ingresos_periodo - compromiso_mensual + flujo_cuentas) / dias_periodo
    meta = meta_diaria if vista == "diaria" else (ingresos_periodo - compromiso_mensual + flujo_cuentas) / cantidad_periodos

    descuentos = descuentos_compras_compartidas(leer_deudas())
    subgastos = subgastos_por_movimiento()
    gastos_por_fecha = {}
    detalles_por_fecha = {}

    def registrar_gasto(fecha, categoria, descripcion, monto):
        if not fecha or not (inicio <= fecha <= fin_visible) or monto <= 0:
            return
        gastos_por_fecha[fecha] = gastos_por_fecha.get(fecha, 0) + monto
        detalles_por_fecha.setdefault(fecha, []).append(
            {
                "fecha": fecha.strftime("%d-%m-%Y"),
                "categoria": categoria or CATEGORIA_SIN_ASIGNAR,
                "descripcion": descripcion or categoria or "Sin descripción",
                "monto": monto,
            }
        )

    def resumen_categorias(detalles):
        categorias = {}
        for detalle in detalles:
            categoria = detalle["categoria"]
            categorias[categoria] = categorias.get(categoria, 0) + detalle["monto"]
        return [
            {"categoria": categoria, "monto": monto}
            for categoria, monto in sorted(categorias.items(), key=lambda item: (-item[1], item[0].lower()))
        ]

    for movimiento in datos_dashboard["movimientos"]:
        if movimiento.get("tipo") != "Gasto":
            continue
        if movimiento.get("categoria", "").strip().lower() == "saldo anterior":
            continue
        if any(
            movimiento_coincide_automatizacion(movimiento, automatizacion)
            for automatizacion in automatizaciones_gasto
        ):
            continue
        fecha = fecha_movimiento(movimiento.get("fecha", ""))
        if movimiento.get("categoria", "").strip().lower() == CATEGORIA_EFECTIVO.lower():
            restante = float(movimiento.get("monto") or 0)
            for detalle in subgastos.get(movimiento.get("ticket_movimiento", ""), []):
                monto = min(float(detalle.get("monto") or 0), restante)
                fecha_detalle = fecha_movimiento(detalle.get("fecha", "")) or fecha
                registrar_gasto(
                    fecha_detalle,
                    detalle.get("categoria"),
                    detalle.get("descripcion"),
                    monto,
                )
                restante -= monto
                if restante <= 0:
                    break
            continue
        registrar_gasto(
            fecha,
            movimiento.get("categoria"),
            movimiento.get("descripcion"),
            monto_efectivo_movimiento(movimiento, descuentos, subgastos),
        )

    filas = []
    if vista == "diaria":
        actual = inicio
        while actual <= fin_visible:
            detalles = detalles_por_fecha.get(actual, [])
            filas.append(
                {
                    "etiqueta": actual.strftime("%d-%m-%Y"),
                    "monto": gastos_por_fecha.get(actual, 0),
                    "detalles": detalles,
                    "categorias": resumen_categorias(detalles),
                }
            )
            actual += timedelta(days=1)
    else:
        cantidad_visible = max(((fin_visible - inicio).days // 7) + 1, 0)
        for indice in range(cantidad_visible):
            semana_inicio = inicio + timedelta(days=indice * 7)
            semana_fin = min(semana_inicio + timedelta(days=6), fin)
            monto = sum(
                valor
                for fecha, valor in gastos_por_fecha.items()
                if semana_inicio <= fecha <= semana_fin
            )
            detalles = [
                detalle
                for fecha, items in detalles_por_fecha.items()
                if semana_inicio <= fecha <= semana_fin
                for detalle in items
            ]
            filas.append(
                {
                    "etiqueta": f"{semana_inicio.strftime('%d-%m-%Y')} al {semana_fin.strftime('%d-%m-%Y')}",
                    "monto": monto,
                    "detalles": detalles,
                    "categorias": resumen_categorias(detalles),
                }
            )
    dias_transcurridos = max((fin_visible - inicio).days + 1, 1)
    gasto_total_visible = sum(gastos_por_fecha.values())
    gasto_promedio = gasto_total_visible / dias_transcurridos
    montos_diarios = [
        gastos_por_fecha.get(inicio + timedelta(days=indice), 0)
        for indice in range(dias_transcurridos)
    ]
    upperstock = sum(max(monto - meta_diaria, 0) for monto in montos_diarios)
    understock = sum(max(meta_diaria - monto, 0) for monto in montos_diarios)
    dias_sobre_meta = sum(monto > meta_diaria for monto in montos_diarios)
    dias_bajo_meta = sum(monto < meta_diaria for monto in montos_diarios)

    return {
        "vista": vista,
        "meta": meta,
        "meta_diaria": meta_diaria,
        "ingresos": ingresos_periodo,
        "compromiso": compromiso_mensual,
        "flujo_cuentas": flujo_cuentas,
        "filas": filas,
        "gasto_promedio": gasto_promedio,
        "upperstock": upperstock,
        "understock": understock,
        "dias_sobre_meta": dias_sobre_meta,
        "dias_bajo_meta": dias_bajo_meta,
        "dias_transcurridos": dias_transcurridos,
    }


def recomendaciones_dashboard(datos, variables):
    recomendaciones = []
    if datos["ingresos"] > 0:
        tasa_ahorro = datos["ahorros"] / datos["ingresos"] * 100
        recomendaciones.append({
            "tono": "warning" if tasa_ahorro < 10 else "good",
            "titulo": "Refuerza tu ahorro" if tasa_ahorro < 10 else "Buen ritmo de ahorro",
            "texto": (
                f"Llevas un {tasa_ahorro:.0f}% de tus ingresos en ahorros. Si tu presupuesto lo permite, fija una transferencia peque\u00f1a al inicio del ciclo."
                if tasa_ahorro < 10
                else "Ya est\u00e1s destinando una parte de tus ingresos al ahorro. Mant\u00e9n ese monto dentro de tu presupuesto del ciclo."
            ),
            "dato": f"Meta orientativa: 10% \u00b7 actual {tasa_ahorro:.0f}%",
        })
    if variables["meta_diaria"] > 0 and variables["dias_transcurridos"] > 0:
        diferencia = variables["gasto_promedio"] - variables["meta_diaria"]
        recomendaciones.append({
            "tono": "warning" if diferencia > 0 else "good",
            "titulo": "Gasto diario sobre la meta" if diferencia > 0 else "Gasto diario dentro de la meta",
            "texto": (
                f"Tu promedio diario supera la meta en {moneda(diferencia)}. Considera bajar el gasto variable durante los pr\u00f3ximos d\u00edas."
                if diferencia > 0
                else "Tu promedio diario se mantiene dentro del margen calculado despu\u00e9s de los compromisos mensuales."
            ),
            "dato": "Revisa los d\u00edas y categor\u00edas con mayor gasto." if diferencia > 0 else f"Promedio {moneda(variables['gasto_promedio'])} \u00b7 meta {moneda(variables['meta_diaria'])}",
        })
    categorias_gasto = {}
    for movimiento in datos["gastos_lista"]:
        categoria = movimiento.get("categoria") or "Sin categor\u00eda"
        partes = desglose_movimiento(movimiento) or [(categoria, float(movimiento.get("monto") or 0))]
        for categoria, monto in partes:
            categorias_gasto[categoria] = categorias_gasto.get(categoria, 0) + monto
    if categorias_gasto:
        categoria, monto_categoria = max(categorias_gasto.items(), key=lambda par: par[1])
        total_gastos = sum(categorias_gasto.values())
        proporcion = monto_categoria / total_gastos * 100 if total_gastos else 0
        recomendaciones.append({
            "tono": "neutral", "titulo": f"Mayor categor\u00eda: {categoria}",
            "texto": "Es la categor\u00eda con m\u00e1s gasto registrado en el ciclo. Comp\u00e1rala con tu presupuesto y revisa sus movimientos recientes.",
            "dato": f"{moneda(monto_categoria)} \u00b7 {proporcion:.0f}% de los gastos",
        })
    if datos["disponible"] < 0:
        recomendaciones.append({
            "tono": "danger", "titulo": "El ciclo va en d\u00e9ficit",
            "texto": "El remanente presupuestario del periodo es negativo despu\u00e9s de gastos, ahorros y movimientos de cuentas por cobrar. Revisa tus compromisos y gasto variable.",
            "dato": f"Diferencia {moneda(datos['disponible'])}",
        })
    elif datos["cuota_semanal"] >= 0:
        recomendaciones.append({
            "tono": "neutral", "titulo": "L\u00edmite semanal sugerido",
            "texto": "Usa este monto como referencia para mantener el margen presupuestario hasta el pr\u00f3ximo ciclo.",
            "dato": f"{moneda(datos['cuota_semanal'])} por semana",
        })
    return recomendaciones[:3]


def calcular_planificacion():
    datos = calcular_dashboard(filtrar_periodo=True)
    periodo_inicio = datos["periodo_inicio"]
    periodo_fin = datos["periodo_fin"]
    periodo = periodo_actual()
    movimientos = datos["movimientos"]

    automatizaciones = sincronizar_automatizaciones_confirmadas()
    fijos_pendientes = []
    for item in automatizaciones:
        if not item["activo"] or esta_anulada(item, periodo):
            continue
        if item.get("ultimo_confirmado") == periodo or item.get("cubierto_por_original"):
            continue
        existe_movimiento = any(
            (fecha := fecha_movimiento(movimiento.get("fecha", "")))
            and periodo_inicio <= fecha <= periodo_fin
            and movimiento_coincide_automatizacion(movimiento, item)
            for movimiento in movimientos
        )
        if not existe_movimiento:
            fijos_pendientes.append(item)

    planificaciones = []
    for item in leer_planificaciones():
        fecha = fecha_movimiento(item.get("fecha", ""))
        if fecha and periodo_inicio <= fecha <= periodo_fin:
            planificaciones.append(item)

    fijos_gastos = sum(item["monto"] for item in fijos_pendientes if item["tipo"] == "Gasto")
    fijos_ahorros = sum(item["monto"] for item in fijos_pendientes if item["tipo"] == "Ahorro")
    deudas_cuotas = [
        item
        for item in leer_deudas()
        if item.get("tipo") == "Debo"
        and item.get("modalidad") == "Cuotas"
        and item.get("estado") != "Pagada"
    ]
    cuotas_mes = sum(monto_cuota(item) for item in deudas_cuotas)
    fijos_gastos += cuotas_mes
    gastos_fijos_ciclo = sum(
        item["monto"]
        for item in automatizaciones
        if item.get("cuenta_en_periodo") and item.get("tipo") == "Gasto"
    ) + cuotas_mes
    plan_ingresos = sum(item["monto"] for item in planificaciones if item["tipo"] == "Ingreso")
    plan_gastos = sum(item["monto"] for item in planificaciones if item["tipo"] == "Gasto")
    plan_ahorros = sum(item["monto"] for item in planificaciones if item["tipo"] == "Ahorro")

    ingresos = datos["ingresos"] + plan_ingresos
    gastos = datos["gastos"] + datos["deuda"] + fijos_gastos + plan_gastos
    ahorros = datos["ahorros"] + fijos_ahorros + plan_ahorros
    disponible = ingresos - gastos - ahorros + datos["flujo_cuentas"]

    asignaciones = asignaciones_macro_dict()
    variables = {macro: 0.0 for macro in MACROS_ASIGNABLES}
    for item in movimientos + planificaciones:
        tipo = item.get("tipo")
        if tipo not in {"Gasto", "Ahorro"}:
            continue
        categoria = (item.get("categoria") or "").strip().lower()
        es_fijo = tipo == "Gasto" and any(
            (automatizacion.get("cuenta_en_periodo") or automatizacion.get("segmentacion"))
            and movimiento_coincide_automatizacion(item, automatizacion)
            for automatizacion in automatizaciones
        )
        if es_fijo:
            continue
        macro = asignaciones.get((tipo, categoria))
        if macro:
            variables[macro] += float(item.get("monto") or 0)

    valores_macro = {
        "Gastos fijos": gastos_fijos_ciclo,
        **variables,
    }
    valores_macro["Libre"] = max(disponible, 0)
    metas = leer_metas()
    for meta in metas:
        meta["objetivo"] = ingresos * meta["porcentaje"] / 100
        meta["actual"] = valores_macro.get(meta["macro"], 0)
        objetivo = meta["objetivo"]
        meta["avance"] = min(meta["actual"] / objetivo * 100, 100) if objetivo > 0 else 0
        meta["excedida"] = objetivo > 0 and meta["actual"] > objetivo

    return {
        "periodo_inicio": periodo_inicio,
        "periodo_fin": periodo_fin,
        "ingresos_base": datos["ingresos"],
        "gastos_base": datos["gastos"] + datos["deuda"],
        "ahorros_base": datos["ahorros"],
        "fijos_pendientes": fijos_pendientes,
        "fijos_gastos": fijos_gastos,
        "fijos_ahorros": fijos_ahorros,
        "deudas_cuotas": deudas_cuotas,
        "cuotas_mes": cuotas_mes,
        "gastos_fijos_ciclo": gastos_fijos_ciclo,
        "planificaciones": planificaciones,
        "plan_ingresos": plan_ingresos,
        "plan_gastos": plan_gastos,
        "plan_ahorros": plan_ahorros,
        "ingresos": ingresos,
        "gastos": gastos,
        "ahorros": ahorros,
        "disponible": disponible,
        "metas": metas,
        "metas_total": sum(item["porcentaje"] for item in metas),
    }


def preparar_sueldo_nuevo(movimiento):
    """Only new salaries inherit Mercado Pago; explicit accounts and history stay intact."""
    if not es_sueldo(movimiento):
        return
    fecha = fecha_movimiento(movimiento["fecha"])
    if not fecha:
        raise ValueError("Fecha de sueldo no válida.")
    if any(es_sueldo(item)
           and (registrada := fecha_movimiento(item.get("fecha", "")))
           and (registrada.year, registrada.month) == (fecha.year, fecha.month)
           for item in leer_movimientos()):
        raise ValueError("Ya existe un sueldo registrado para ese mes. Edita el movimiento existente.")
    if not movimiento.get("cuenta"):
        movimiento["cuenta"] = "Mercado Pago"


def cuenta_formulario(actual=""):
    cuenta = request.form.get("cuenta", actual).strip()
    if cuenta not in ("", "No aplica", *CUENTAS):
        raise ValueError("Cuenta no válida")
    return cuenta


def leer_datos_cuentas():
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            cursor.execute("SELECT cuenta, saldo FROM saldos_iniciales_cuenta")
            iniciales = {r["cuenta"]: float(r["saldo"]) for r in cursor.fetchall()}
            cursor.execute("SELECT id, fecha, origen, destino, monto, descripcion, operacion, factura_cmr, reserva_objetivo FROM traspasos_cuenta ORDER BY fecha DESC, id DESC")
            traspasos = [dict(r) for r in cursor.fetchall()]
        return iniciales, traspasos
    archivo = DATA_DIR / "cuentas.json"
    if archivo.exists():
        datos = json.loads(archivo.read_text(encoding="utf-8"))
        return datos.get("iniciales", {}), datos.get("traspasos", [])
    return {}, []


def escribir_datos_cuentas_local(iniciales, traspasos):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    archivo = DATA_DIR / "cuentas.json"
    temporal = DATA_DIR / ("cuentas-" + uuid.uuid4().hex + ".tmp")
    temporal.write_text(json.dumps({"iniciales": iniciales, "traspasos": traspasos}, ensure_ascii=False), encoding="utf-8")
    temporal.replace(archivo)


def leer_conciliaciones_mp():
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            cursor.execute("SELECT fecha, saldo, calculado, nota, operacion FROM conciliaciones_mp ORDER BY fecha DESC, id DESC")
            return [dict(r) for r in cursor.fetchall()]
    archivo = DATA_DIR / "conciliaciones_mp.json"
    registros = json.loads(archivo.read_text(encoding="utf-8")) if archivo.exists() else []
    return sorted(reversed(registros), key=lambda r: r["fecha"], reverse=True)


def saldo_mp_conciliado(iniciales, movimientos, traspasos, hoy, conciliaciones, subgastos=None):
    """Latest observed closing balance absorbs backdated corrections up to its date."""
    saldos, disponible, pendientes = calcular_saldos_cuentas(iniciales, movimientos, traspasos, hoy, subgastos)
    vigente = next((r for r in conciliaciones if r["fecha"] <= hoy), None)
    diferencia = 0
    if vigente:
        al_corte, _, _ = calcular_saldos_cuentas(iniciales, movimientos, traspasos, vigente["fecha"], subgastos)
        diferencia = int(vigente["saldo"]) - al_corte[MERCADO_PAGO]
        saldos[MERCADO_PAGO] += diferencia
        disponible += diferencia
    return saldos, disponible, pendientes, vigente, diferencia


def liquidez_actual_cuentas(movimientos=None, subgastos=None):
    """Same liquid balance as Cuentas; never subtract CMR debt a second time."""
    hoy = fecha_hoy_chile().isoformat()
    movimientos = leer_movimientos() if movimientos is None else movimientos
    subgastos = subgastos_por_movimiento() if subgastos is None else subgastos
    iniciales, traspasos = leer_datos_cuentas()
    _, disponible_total, pendientes, _, _ = saldo_mp_conciliado(
        iniciales, movimientos, traspasos, hoy, leer_conciliaciones_mp(), subgastos
    )
    reserva, reserva_inicializada, _ = calcular_reserva_creditos(iniciales, traspasos, hoy)
    return {"saldo": disponible_total - max(0, reserva),
            "parcial": bool(pendientes) or not reserva_inicializada}


@app.route("/cuentas/conciliar-mp", methods=["POST"])
def conciliar_saldo_mp():
    fecha = request.form.get("fecha", "")
    operacion = request.form.get("operacion", "")
    nota = request.form.get("nota", "").strip()[:500]
    try:
        saldo = Decimal(request.form.get("saldo", ""))
        if not fecha_movimiento(fecha) or not INICIO_CUENTAS <= fecha <= fecha_hoy_chile().isoformat() or not re.fullmatch(r"[0-9a-f]{32}", operacion) or not saldo.is_finite() or saldo != saldo.to_integral_value() or saldo < 0 or saldo > 10**12:
            raise ValueError()
    except (ValueError, InvalidOperation):
        return Response("Ingresa una fecha y un saldo entero válido.", status=400)
    iniciales, traspasos = leer_datos_cuentas()
    base, _, _ = calcular_saldos_cuentas(iniciales, leer_movimientos(), traspasos, fecha, subgastos_por_movimiento())
    registro = {"fecha": fecha, "saldo": int(saldo), "calculado": int(base[MERCADO_PAGO]), "nota": nota, "operacion": operacion}
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            cursor.execute("INSERT INTO conciliaciones_mp (fecha, saldo, calculado, nota, operacion) VALUES (%(fecha)s, %(saldo)s, %(calculado)s, %(nota)s, %(operacion)s) ON CONFLICT (operacion) DO NOTHING", registro)
    else:
        with LOCK_CUENTAS_LOCAL:
            archivo = DATA_DIR / "conciliaciones_mp.json"
            registros = json.loads(archivo.read_text(encoding="utf-8")) if archivo.exists() else []
            if not any(r["operacion"] == operacion for r in registros):
                temporal = DATA_DIR / ("conciliaciones-mp-" + uuid.uuid4().hex + ".tmp")
                temporal.write_text(json.dumps(registros + [registro], ensure_ascii=False), encoding="utf-8")
                temporal.replace(archivo)
    return redirect(url_for("cuentas") + "#conciliar-mp")


def huella_cuenta_movimiento(item):
    campos = ("fecha", "tipo", "categoria", "descripcion", "monto", "ticket_movimiento", "cuenta", "periodo_cmr")
    return hashlib.sha256(json.dumps([item.get(c, "") for c in campos], ensure_ascii=False).encode()).hexdigest()


def leer_ajustes_facturas_cmr():
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            cursor.execute("SELECT inicio, ajuste FROM ajustes_facturas_cmr")
            return {r["inicio"]: float(r["ajuste"]) for r in cursor.fetchall()}
    archivo = DATA_DIR / "ajustes_facturas_cmr.json"
    return json.loads(archivo.read_text(encoding="utf-8")) if archivo.exists() else {}


def periodo_cmr_valido(periodo, fecha):
    try:
        inicio = date.fromisoformat(periodo)
        return inicio.day == 15 and inicio_facturacion(INICIO_CUENTAS) <= inicio <= inicio_facturacion(fecha)
    except (TypeError, ValueError):
        return False


@app.route("/cuentas")
def cuentas():
    movimientos = leer_movimientos()
    iniciales, traspasos = leer_datos_cuentas()
    hoy = fecha_hoy_chile().isoformat()
    conciliaciones_mp = leer_conciliaciones_mp()
    saldos, disponible_total, pendientes, conciliacion_mp, diferencia_mp = saldo_mp_conciliado(iniciales, movimientos, traspasos, hoy, conciliaciones_mp, subgastos_por_movimiento())
    reserva, reserva_inicializada, historial_reserva = calcular_reserva_creditos(iniciales, traspasos, hoy)
    cmr = calcular_facturaciones_cmr(iniciales, movimientos, traspasos, leer_ajustes_facturas_cmr(), hoy, reserva)
    saldos["CMR"] = cmr["deuda_total"]
    visibles = [m for m in movimientos if INICIO_CUENTAS <= m.get("fecha", "") <= hoy]
    mp_movimientos = [m for m in visibles if m.get("cuenta") == MERCADO_PAGO]
    mp_traspasos = [t for t in traspasos if not es_traspaso_reserva(t) and INICIO_CUENTAS <= t.get("fecha", "") <= hoy and MERCADO_PAGO in (t.get("origen"), t.get("destino"))]
    return render_template("cuentas.html", cuentas=CUENTAS, iniciales=iniciales, saldos=saldos,
                           disponible=disponible_total-max(0, reserva), disponible_total=disponible_total,
                           disponible_mp=saldos[MERCADO_PAGO]-max(0, reserva),
                           cantidad_mp=len(mp_movimientos), cantidad_traspasos_mp=len(mp_traspasos),
                           conciliaciones_mp=conciliaciones_mp, conciliacion_mp=conciliacion_mp, diferencia_mp=diferencia_mp, operacion_mp=uuid.uuid4().hex,
                           reserva=reserva, reserva_inicializada=reserva_inicializada,
                           historial_reserva=historial_reserva, cmr=cmr,
                           pendientes=pendientes, movimientos=sorted(visibles, key=lambda m: (m["fecha"], m["id"]), reverse=True),
                           traspasos=[t for t in traspasos if not es_traspaso_reserva(t)], inicio=INICIO_CUENTAS,
                           hoy=hoy, operacion=uuid.uuid4().hex, operacion_reserva=uuid.uuid4().hex,
                           huella_cuenta_movimiento=huella_cuenta_movimiento)


@app.route("/cuentas/cmr/movimiento/<int:movimiento_id>", methods=["POST"])
@invalida_lecturas
def asignar_periodo_movimiento_cmr(movimiento_id):
    """Reclasifica únicamente el corte CMR de un movimiento, nunca su fecha."""
    movimientos = leer_movimientos()
    hoy = fecha_hoy_chile().isoformat()
    if not 0 <= movimiento_id < len(movimientos):
        return Response("Movimiento no encontrado.", status=404)
    item = movimientos[movimiento_id]
    if request.form.get("huella") != huella_cuenta_movimiento(item):
        return Response("El movimiento cambió; recarga la página.", status=409)
    if (item.get("cuenta") != "CMR" or not INICIO_CUENTAS <= item.get("fecha", "") <= hoy
            or item.get("tipo") not in ("Gasto", "Ahorro", "Cuenta por cobrar", "Ingreso", "Restitución")):
        return Response("Solo se pueden reasignar movimientos CMR registrados.", status=400)
    periodo = request.form.get("periodo", "")
    # El valor vacío vuelve a usar la fecha efectiva del cargo.
    if periodo and not periodo_cmr_valido(periodo, hoy):
        return Response("Facturación no válida.", status=400)
    if usar_base_datos():
        asegurar_db()
        columnas = ", ".join(COLUMNAS)
        with conectar_db() as conexion, conexion.cursor() as cursor:
            cursor.execute(f"SELECT id, {columnas} FROM movimientos WHERE id = (SELECT id FROM movimientos ORDER BY id LIMIT 1 OFFSET %s) FOR UPDATE", (movimiento_id,))
            fila = cursor.fetchone()
            campos = [c for c in COLUMNAS if c not in ("tipo", "categoria")] if item.get("tipo") in {"Cuenta por cobrar", "Restitución"} else COLUMNAS
            if not fila or any((fila.get(c) or "") != (item.get(c) or "") for c in campos):
                return Response("El movimiento cambió; recarga la página.", status=409)
            cursor.execute("UPDATE movimientos SET periodo_cmr = %s WHERE id = %s", (periodo, fila["id"]))
    else:
        with LOCK_CUENTAS_LOCAL:
            asegurar_csv()
            with CSV_PATH.open(newline="", encoding="utf-8") as archivo:
                filas = list(csv.DictReader(archivo))
            if movimiento_id >= len(filas):
                return Response("El movimiento cambió; recarga la página.", status=409)
            original = filas[movimiento_id]
            campos = [c for c in COLUMNAS if c not in ("tipo", "categoria", "monto")] if item.get("tipo") in {"Cuenta por cobrar", "Restitución"} else [c for c in COLUMNAS if c != "monto"]
            if float(original.get("monto") or 0) != float(item.get("monto") or 0) or any((original.get(c) or "") != (item.get(c) or "") for c in campos):
                return Response("El movimiento cambió; recarga la página.", status=409)
            original["periodo_cmr"] = periodo
            temporal = CSV_PATH.with_name("cmr-periodo-" + uuid.uuid4().hex + ".tmp")
            with temporal.open("w", newline="", encoding="utf-8") as archivo:
                escritor = csv.DictWriter(archivo, fieldnames=COLUMNAS)
                escritor.writeheader()
                escritor.writerows(filas)
            temporal.replace(CSV_PATH)
    return redirect(url_for("cuentas") + "#cmr")


@app.route("/cuentas/cmr/ajuste", methods=["POST"])
def guardar_ajuste_cmr():
    periodo = request.form.get("periodo", "")
    if not periodo_cmr_valido(periodo, fecha_hoy_chile().isoformat()):
        return Response("Facturación no válida.", status=400)
    modo = request.form.get("modo", "ajuste")
    try:
        ajuste = Decimal(request.form.get("ajuste", ""))
        if (modo not in ("ajuste", "saldo_real") or not ajuste.is_finite() or ajuste != ajuste.to_integral_value()
                or (modo == "saldo_real" and ajuste < 0)):
            raise ValueError()
        if modo == "saldo_real":
            # Conciliar con el saldo real observado sin inventar un pago ni
            # alterar la contabilidad por sueldo. Los próximos cargos se suman.
            iniciales, traspasos = leer_datos_cuentas()
            ajustes = leer_ajustes_facturas_cmr()
            control = calcular_facturaciones_cmr(iniciales, leer_movimientos(), traspasos, ajustes, fecha_hoy_chile().isoformat(), 0)
            factura = next(f for f in control["facturas"] if f["inicio"] == periodo)
            ajuste += Decimal(str(factura["ajuste"])) - Decimal(str(factura["saldo"]))
    except (ValueError, InvalidOperation):
        return Response("Ingresa un ajuste entero válido.", status=400)
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            cursor.execute("INSERT INTO ajustes_facturas_cmr (inicio, ajuste) VALUES (%s, %s) ON CONFLICT (inicio) DO UPDATE SET ajuste = EXCLUDED.ajuste", (periodo, int(ajuste)))
    else:
        with LOCK_CUENTAS_LOCAL:
            ajustes = leer_ajustes_facturas_cmr()
            ajustes[periodo] = int(ajuste)
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            temporal = DATA_DIR / ("cmr-" + uuid.uuid4().hex + ".tmp")
            temporal.write_text(json.dumps(ajustes), encoding="utf-8")
            temporal.replace(DATA_DIR / "ajustes_facturas_cmr.json")
    return redirect(url_for("cuentas") + "#cmr")


def obtener_cuentas_bloqueadas(cursor):
    """Serializa los cambios de la reserva, pagos y traspasos en producción."""
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (2027010115,))
    cursor.execute("SELECT cuenta, saldo FROM saldos_iniciales_cuenta")
    iniciales = {r["cuenta"]: float(r["saldo"]) for r in cursor.fetchall()}
    cursor.execute("SELECT id, fecha, origen, destino, monto, descripcion, operacion, factura_cmr, reserva_objetivo FROM traspasos_cuenta ORDER BY fecha DESC, id DESC")
    return iniciales, [dict(r) for r in cursor.fetchall()]


def guardar_cambio_reserva(iniciales, traspasos, modo, monto, hoy, operacion):
    """Prepara una modificación de apartado, sin alterar el saldo bancario."""
    if any(t.get("operacion") == operacion for t in traspasos):
        return None
    actual, _, _ = calcular_reserva_creditos(iniciales, traspasos, hoy)
    if modo == "saldo":
        delta = monto - int(actual)
    elif modo == "apartar":
        delta = monto
    else:
        delta = -monto
    if actual + delta < 0:
        raise ValueError("No puedes liberar más de lo que hay reservado.")
    if delta == 0:
        return None
    return {
        "fecha": hoy,
        "origen": MERCADO_PAGO if delta > 0 else RESERVA_CREDITOS,
        "destino": RESERVA_CREDITOS if delta > 0 else MERCADO_PAGO,
        "monto": abs(delta),
        "descripcion": "Ajuste de saldo real Créditos" if modo == "saldo" else (
            "Apartar para CMR" if delta > 0 else "Liberar reserva Créditos"),
        "operacion": operacion, "factura_cmr": "",
        "reserva_objetivo": monto if modo == "saldo" else None,
    }


@app.route("/cuentas/reserva-creditos", methods=["POST"])
def modificar_reserva_creditos():
    modo = request.form.get("modo", "")
    operacion = request.form.get("operacion", "")
    try:
        monto = Decimal(request.form.get("monto", ""))
        if (modo not in ("saldo", "apartar", "liberar") or not re.fullmatch(r"[0-9a-f]{32}", operacion)
                or not monto.is_finite() or monto != monto.to_integral_value() or monto < 0
                or (modo != "saldo" and monto == 0)):
            raise ValueError("Ingresa un monto válido.")
        hoy = fecha_hoy_chile().isoformat()
        if usar_base_datos():
            asegurar_db()
            with conectar_db() as conexion, conexion.cursor() as cursor:
                iniciales, traspasos = obtener_cuentas_bloqueadas(cursor)
                cursor.execute("SELECT operacion FROM operaciones_reserva_cmr WHERE operacion = %s", (operacion,))
                if cursor.fetchone():
                    return redirect(url_for("cuentas") + "#reserva-creditos")
                item = guardar_cambio_reserva(iniciales, traspasos, modo, int(monto), hoy, operacion)
                # Permite confirmar expresamente que la reserva real es cero.
                cursor.execute("INSERT INTO saldos_iniciales_cuenta (cuenta, saldo) VALUES (%s, 0) ON CONFLICT DO NOTHING", (RESERVA_CREDITOS,))
                cursor.execute("INSERT INTO operaciones_reserva_cmr (operacion) VALUES (%s) ON CONFLICT DO NOTHING", (operacion,))
                if item:
                    cursor.execute("INSERT INTO traspasos_cuenta (fecha, origen, destino, monto, descripcion, operacion, reserva_objetivo) VALUES (%(fecha)s, %(origen)s, %(destino)s, %(monto)s, %(descripcion)s, %(operacion)s, %(reserva_objetivo)s) ON CONFLICT (operacion) DO NOTHING", item)
        else:
            with LOCK_CUENTAS_LOCAL:
                iniciales, traspasos = leer_datos_cuentas()
                operaciones = DATA_DIR / "operaciones_reserva_cmr.json"
                usadas = json.loads(operaciones.read_text(encoding="utf-8")) if operaciones.exists() else []
                if operacion in usadas:
                    return redirect(url_for("cuentas") + "#reserva-creditos")
                item = guardar_cambio_reserva(iniciales, traspasos, modo, int(monto), hoy, operacion)
                iniciales.setdefault(RESERVA_CREDITOS, 0)
                if item:
                    traspasos.append({**item, "id": uuid.uuid4().hex})
                escribir_datos_cuentas_local(iniciales, traspasos)
                temporal = DATA_DIR / ("reserva-operacion-" + uuid.uuid4().hex + ".tmp")
                temporal.write_text(json.dumps(usadas + [operacion]), encoding="utf-8")
                temporal.replace(operaciones)
    except (ValueError, InvalidOperation) as error:
        return Response(str(error) or "Ingresa un monto válido.", status=400)
    return redirect(url_for("cuentas") + "#reserva-creditos")


@app.route("/cuentas/saldo-inicial", methods=["POST"])
def guardar_saldo_inicial_cuenta():
    cuenta = request.form.get("cuenta", "")
    try:
        saldo = Decimal(request.form.get("saldo", ""))
        if cuenta not in CUENTAS or not saldo.is_finite() or saldo != saldo.to_integral_value():
            raise ValueError()
    except (ValueError, InvalidOperation):
        return Response("Ingresa una cuenta y un saldo entero válido.", status=400)
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            cursor.execute("INSERT INTO saldos_iniciales_cuenta (cuenta, saldo) VALUES (%s, %s) ON CONFLICT (cuenta) DO UPDATE SET saldo = EXCLUDED.saldo", (cuenta, int(saldo)))
    else:
        iniciales, traspasos = leer_datos_cuentas()
        iniciales[cuenta] = int(saldo)
        escribir_datos_cuentas_local(iniciales, traspasos)
    return redirect(url_for("cuentas"))


def guardar_asignaciones_cuentas(cambios):
    """Validate the complete batch before updating any row."""
    movimientos = leer_movimientos()
    if not isinstance(cambios, list) or not cambios or len(cambios) > len(movimientos):
        return Response("No hay cambios válidos para guardar.", status=400)
    vistos = set()
    filas_cambio = []
    for cambio in cambios:
        if not isinstance(cambio, dict):
            return Response("Cambio no válido.", status=400)
        identificador = cambio.get("id")
        cuenta = cambio.get("cuenta")
        if type(identificador) is not int or not 0 <= identificador < len(movimientos) or identificador in vistos:
            return Response("Movimiento no válido o repetido.", status=400)
        if cuenta not in ("", "No aplica", *CUENTAS):
            return Response("Cuenta no válida.", status=400)
        vistos.add(identificador)
        item = movimientos[identificador]
        if cambio.get("huella") != huella_cuenta_movimiento(item):
            return Response("Un movimiento cambió. No se guardó ningún cambio; recarga y vuelve a intentarlo.", status=409)
        if cuenta != item.get("cuenta", ""):
            filas_cambio.append((identificador, cuenta, item))
    if not filas_cambio:
        return None
    filas_cambio.sort(key=lambda x: x[0])
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            columnas = ", ".join(COLUMNAS)
            actualizaciones = []
            for identificador, cuenta, item in filas_cambio:
                cursor.execute(f"SELECT id, {columnas} FROM movimientos WHERE id = (SELECT id FROM movimientos ORDER BY id LIMIT 1 OFFSET %s) FOR UPDATE", (identificador,))
                fila = cursor.fetchone()
                campos = [c for c in COLUMNAS if c not in ("tipo", "categoria")] if item.get("tipo") in {"Cuenta por cobrar", "Restitución"} else COLUMNAS
                if not fila or any((fila.get(c) or "") != (item.get(c) or "") for c in campos):
                    return Response("Un movimiento cambió. No se guardó ningún cambio; recarga la página.", status=409)
                actualizaciones.append((cuenta, item.get("periodo_cmr", "") if cuenta == "CMR" else "", fila["id"]))
            cursor.executemany("UPDATE movimientos SET cuenta = %s, periodo_cmr = %s WHERE id = %s", actualizaciones)
    else:
        with LOCK_CUENTAS_LOCAL:
            asegurar_csv()
            with CSV_PATH.open(newline="", encoding="utf-8") as archivo:
                filas = list(csv.DictReader(archivo))
            for identificador, cuenta, item in filas_cambio:
                if identificador >= len(filas):
                    return Response("Un movimiento cambió. No se guardó ningún cambio.", status=409)
                fila = filas[identificador]
                campos = [c for c in COLUMNAS if c not in ("tipo", "categoria", "monto")] if item.get("tipo") in {"Cuenta por cobrar", "Restitución"} else [c for c in COLUMNAS if c != "monto"]
                if float(fila.get("monto") or 0) != float(item.get("monto") or 0) or any((fila.get(c) or "") != (item.get(c) or "") for c in campos):
                    return Response("Un movimiento cambió. No se guardó ningún cambio.", status=409)
            for identificador, cuenta, item in filas_cambio:
                filas[identificador]["cuenta"] = cuenta
                if cuenta != "CMR":
                    filas[identificador]["periodo_cmr"] = ""
            temporal = CSV_PATH.with_name("asignar-" + uuid.uuid4().hex + ".tmp")
            with temporal.open("w", newline="", encoding="utf-8") as archivo:
                escritor = csv.DictWriter(archivo, fieldnames=COLUMNAS)
                escritor.writeheader()
                escritor.writerows(filas)
            temporal.replace(CSV_PATH)
    return None


@app.route("/cuentas/asignar/<int:movimiento_id>", methods=["POST"])
@invalida_lecturas
def asignar_cuenta(movimiento_id):
    try:
        cuenta = cuenta_formulario()
    except ValueError:
        return Response("Cuenta no válida.", status=400)
    error = guardar_asignaciones_cuentas([{"id": movimiento_id, "cuenta": cuenta, "huella": request.form.get("huella")}])
    return error if error is not None else redirect(url_for("cuentas") + "#movimientos")


@app.route("/cuentas/asignar-lote", methods=["POST"])
@invalida_lecturas
def asignar_cuentas_lote():
    try:
        cambios = json.loads(request.form.get("cambios", ""))
    except (ValueError, TypeError):
        return Response("Cambios no válidos.", status=400)
    error = guardar_asignaciones_cuentas(cambios)
    return error if error is not None else redirect(url_for("cuentas", q=request.form.get("q", "")[:200], filtro=request.form.get("filtro", "todas"), guardados="1") + "#movimientos")


@app.route("/cuentas/traspaso", methods=["POST"])
def crear_traspaso_cuenta():
    fecha = request.form.get("fecha", "")
    origen = request.form.get("origen", "")
    destino = request.form.get("destino", "")
    operacion = request.form.get("operacion", "")
    try:
        monto = Decimal(request.form.get("monto", ""))
        if (not re.fullmatch(r"[0-9a-f]{32}", operacion) or not fecha_movimiento(fecha) or not INICIO_CUENTAS <= fecha <= fecha_hoy_chile().isoformat()
                or origen not in CUENTAS or destino not in CUENTAS or origen == destino
                or not monto.is_finite() or monto <= 0 or monto != monto.to_integral_value()):
            raise ValueError()
    except (ValueError, InvalidOperation):
        return Response("Revisa la fecha, las cuentas y el monto del traspaso.", status=400)
    descripcion = request.form.get("descripcion", "").strip()
    factura_cmr = request.form.get("factura_cmr", "") if destino == "CMR" else ""
    if destino == "CMR" and not periodo_cmr_valido(factura_cmr, fecha):
        return Response("Selecciona la facturación CMR a la que corresponde el pago.", status=400)
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            iniciales, traspasos = obtener_cuentas_bloqueadas(cursor)
            if destino == "CMR" and not any(t.get("operacion") == operacion for t in traspasos):
                simulados = traspasos + [{"fecha": fecha, "origen": origen, "destino": destino, "monto": int(monto), "id": max([t["id"] for t in traspasos] + [0]) + 1}]
                _, _, historial = calcular_reserva_creditos(iniciales, simulados, fecha_hoy_chile().isoformat())
                if any(t["reserva_despues"] < 0 for t in historial):
                    return Response("El pago retroactivo contradice retiros de reserva ya registrados. Revisa la fecha o concilia la reserva antes de guardarlo.", status=409)
            cursor.execute("INSERT INTO traspasos_cuenta (fecha, origen, destino, monto, descripcion, operacion, factura_cmr) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (operacion) DO NOTHING", (fecha, origen, destino, int(monto), descripcion, operacion, factura_cmr))
    else:
        with LOCK_CUENTAS_LOCAL:
            iniciales, traspasos = leer_datos_cuentas()
            if not any(t.get("operacion") == operacion for t in traspasos):
                traspasos.append({"id": uuid.uuid4().hex, "fecha": fecha, "origen": origen, "destino": destino, "monto": int(monto), "descripcion": descripcion, "operacion": operacion, "factura_cmr": factura_cmr})
                if destino == "CMR":
                    _, _, historial = calcular_reserva_creditos(iniciales, traspasos, fecha_hoy_chile().isoformat())
                    if any(t["reserva_despues"] < 0 for t in historial):
                        return Response("El pago retroactivo contradice retiros de reserva ya registrados. Revisa la fecha o concilia la reserva antes de guardarlo.", status=409)
                escribir_datos_cuentas_local(iniciales, traspasos)
    return redirect(url_for("cuentas") + "#traspasos")


@app.route("/cuentas/traspaso/<identificador>/factura", methods=["POST"])
def asignar_factura_cmr(identificador):
    periodo = request.form.get("factura_cmr", "")
    if usar_base_datos():
        if not identificador.isdecimal():
            return Response("Traspaso no válido.", status=400)
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            _, traspasos = obtener_cuentas_bloqueadas(cursor)
            item = next((t for t in traspasos if str(t["id"]) == identificador), None)
            if not item or item["destino"] != "CMR":
                return Response("Pago CMR no encontrado.", status=404)
            if not periodo_cmr_valido(periodo, item["fecha"]):
                return Response("Facturación no válida para la fecha del pago.", status=400)
            cursor.execute("UPDATE traspasos_cuenta SET factura_cmr = %s WHERE id = %s", (periodo, int(identificador)))
    else:
        with LOCK_CUENTAS_LOCAL:
            iniciales, traspasos = leer_datos_cuentas()
            item = next((t for t in traspasos if str(t["id"]) == identificador), None)
            if not item or item["destino"] != "CMR":
                return Response("Pago CMR no encontrado.", status=404)
            if not periodo_cmr_valido(periodo, item["fecha"]):
                return Response("Facturación no válida para la fecha del pago.", status=400)
            item["factura_cmr"] = periodo
            escribir_datos_cuentas_local(iniciales, traspasos)
    return redirect(url_for("cuentas") + "#cmr")


@app.route("/cuentas/traspaso/<identificador>/eliminar", methods=["POST"])
def eliminar_traspaso_cuenta(identificador):
    if usar_base_datos():
        if not identificador.isdecimal():
            return Response("Traspaso no válido.", status=400)
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            iniciales, traspasos = obtener_cuentas_bloqueadas(cursor)
            restantes = [t for t in traspasos if str(t.get("id")) != identificador]
            _, _, historial = calcular_reserva_creditos(iniciales, restantes, fecha_hoy_chile().isoformat())
            if any(t["reserva_despues"] < 0 for t in historial):
                return Response("No puedes eliminar este apartado: dejaría la reserva en negativo.", status=409)
            cursor.execute("DELETE FROM traspasos_cuenta WHERE id = %s", (int(identificador),))
    else:
        with LOCK_CUENTAS_LOCAL:
            iniciales, traspasos = leer_datos_cuentas()
            restantes = [t for t in traspasos if str(t.get("id")) != identificador]
            _, _, historial = calcular_reserva_creditos(iniciales, restantes, fecha_hoy_chile().isoformat())
            if any(t["reserva_despues"] < 0 for t in historial):
                return Response("No puedes eliminar este apartado: dejaría la reserva en negativo.", status=409)
            escribir_datos_cuentas_local(iniciales, restantes)
    return redirect(url_for("cuentas") + "#traspasos")


@app.route("/")
def index():
    datos = calcular_dashboard(filtrar_periodo=True)
    variables = datos_gastos_variables(datos, request.args.get("gastos_vista", "diaria"))
    recomendaciones = recomendaciones_dashboard(datos, variables)
    return render_template("index.html", **datos, gastos_variables=variables, recomendaciones=recomendaciones, liquidez=liquidez_actual_cuentas())


@app.route("/planificacion", methods=["GET", "POST"])
def planificacion():
    if request.method == "POST":
        if request.form.get("accion") == "guardar_metas":
            metas = []
            for macro, predeterminado in METAS_PREDEFINIDAS:
                try:
                    porcentaje = float(request.form.get(f"meta_{macro}", predeterminado) or 0)
                except ValueError:
                    porcentaje = predeterminado
                metas.append({"macro": macro, "porcentaje": min(max(porcentaje, 0), 100)})
            escribir_metas(metas)
            return redirect(url_for("planificacion", _anchor="metas"))
        tipo = request.form.get("tipo", "Gasto")
        if tipo not in TIPOS_VALIDOS:
            tipo = "Gasto"
        guardar_planificacion(
            {
                "fecha": request.form.get("fecha", ""),
                "tipo": tipo,
                "categoria": request.form.get("categoria", "").strip(),
                "descripcion": request.form.get("descripcion", "").strip(),
                "monto": float(request.form.get("monto", 0) or 0),
            }
        )
        return redirect(url_for("planificacion"))

    return render_template("planificacion.html", **calcular_planificacion())


def categorias_para_macros():
    categorias = {}

    def agregar(tipo, categoria):
        categoria = (categoria or "").strip()
        if tipo not in {"Gasto", "Ahorro"} or not categoria:
            return
        categorias.setdefault((tipo, categoria.lower()), categoria)

    for item in leer_categorias():
        agregar(item.get("tipo", ""), item.get("categoria", ""))
    for coleccion in (leer_movimientos(), leer_automatizaciones(), leer_planificaciones()):
        for item in coleccion:
            agregar(item.get("tipo", ""), item.get("categoria", ""))

    guardadas = asignaciones_macro_dict()
    return [
        {
            "tipo": tipo,
            "categoria": categoria,
            "macro": guardadas.get((tipo, clave), ""),
        }
        for (tipo, clave), categoria in sorted(
            categorias.items(), key=lambda item: (item[0][0], item[1].lower())
        )
    ]


def categorias_administrables():
    categorias = {}
    for item in leer_categorias():
        tipo = item.get("tipo", "")
        categoria = item.get("categoria", "").strip()
        if tipo in TIPOS_VALIDOS and categoria:
            categorias[(tipo, categoria.lower())] = {"tipo": tipo, "categoria": categoria}
    for coleccion in (leer_movimientos(), leer_automatizaciones(), leer_planificaciones()):
        for item in coleccion:
            tipo = item.get("tipo", "")
            categoria = item.get("categoria", "").strip()
            if tipo in TIPOS_VALIDOS and categoria:
                categorias.setdefault(
                    (tipo, categoria.lower()), {"tipo": tipo, "categoria": categoria}
                )
    return sorted(categorias.values(), key=lambda item: (item["tipo"], item["categoria"].lower()))


def reemplazar_categoria_eliminada(tipo, categoria):
    categoria_clave = categoria.strip().lower()
    colecciones = [
        (leer_movimientos, escribir_movimientos),
        (leer_automatizaciones, escribir_automatizaciones),
        (leer_planificaciones, escribir_planificaciones),
    ]
    for leer, escribir in colecciones:
        items = leer()
        hubo_cambios = False
        for item in items:
            if (
                item.get("tipo") == tipo
                and item.get("categoria", "").strip().lower() == categoria_clave
            ):
                item["categoria"] = CATEGORIA_SIN_ASIGNAR
                hubo_cambios = True
            partes = desglose_movimiento(item)
            if item.get("tipo") == tipo and any(nombre.lower() == categoria_clave for nombre, _ in partes):
                importes = {}
                for nombre, monto in partes:
                    destino = CATEGORIA_SIN_ASIGNAR if nombre.lower() == categoria_clave else nombre
                    importes[destino] = importes.get(destino, 0) + monto
                item["categoria"] = next(iter(importes))
                item["desglose_categorias"] = (
                    json.dumps(list(importes.items()), ensure_ascii=False) if len(importes) > 1 else ""
                )
                hubo_cambios = True
        if hubo_cambios:
            escribir(items)


@app.route("/macrocategorias/categorias/agregar", methods=["POST"])
def agregar_categoria():
    tipo = request.form.get("tipo", "")
    categoria = request.form.get("categoria", "").strip()
    if tipo in TIPOS_VALIDOS and categoria:
        categorias = leer_categorias()
        if not any(
            item.get("tipo") == tipo
            and item.get("categoria", "").strip().lower() == categoria.lower()
            for item in categorias
        ):
            categorias.append({"tipo": tipo, "categoria": categoria})
            escribir_categorias(categorias)
    return redirect(url_for("macrocategorias", _anchor="categorias"))


@app.route("/macrocategorias/categorias/eliminar", methods=["POST"])
def eliminar_categoria():
    tipo = request.form.get("tipo", "")
    categoria = request.form.get("categoria", "").strip()
    if (
        tipo in TIPOS_VALIDOS
        and categoria
        and categoria.lower() != CATEGORIA_SIN_ASIGNAR.lower()
        and not (tipo == "Gasto" and categoria.lower() == CATEGORIA_EFECTIVO.lower())
        and not (
            tipo == "Ahorro" and categoria.lower() == CATEGORIA_AHORRO_FLEXIBLE.lower()
        )
    ):
        reemplazar_categoria_eliminada(tipo, categoria)
        escribir_categorias(
            [
                item
                for item in leer_categorias()
                if not (
                    item.get("tipo") == tipo
                    and item.get("categoria", "").strip().lower() == categoria.lower()
                )
            ]
        )
        escribir_macro_categorias(
            [
                item
                for item in leer_macro_categorias()
                if not (
                    item.get("tipo") == tipo
                    and item.get("categoria", "").strip().lower() == categoria.lower()
                )
            ]
        )
    return redirect(url_for("macrocategorias", _anchor="categorias"))


@app.route("/macrocategorias", methods=["GET", "POST"])
def macrocategorias():
    categorias = categorias_para_macros()
    if request.method == "POST":
        asignaciones = []
        for indice, item in enumerate(categorias):
            macro = request.form.get(f"macro_{indice}", "")
            if macro in MACROS_ASIGNABLES:
                asignaciones.append({**item, "macro": macro})
        escribir_macro_categorias(asignaciones)
        return redirect(url_for("macrocategorias"))

    movimientos_fijos = leer_movimientos()
    periodo_fijos = periodo_actual()
    periodos_fijos = periodos_movimientos_ciclos(movimientos_fijos)
    automatizaciones_fijos = leer_automatizaciones()
    padres_fijos = padres_de_segmentacion(automatizaciones_fijos)
    gastos_fijos = [
        item
        for item in automatizaciones_fijos
        if item.get("tipo") == "Gasto" and (cuenta_automatizacion_en_periodo(item, movimientos_fijos, periodo_fijos, periodos_ciclo=periodos_fijos) or cubierto_por_pago_original(item, padres_fijos, movimientos_fijos, periodos_fijos, periodo_fijos))
    ]
    return render_template(
        "macrocategorias.html",
        categorias=categorias,
        categorias_administrables=categorias_administrables(),
        macros=MACROS_ASIGNABLES,
        gastos_fijos=gastos_fijos,
    )


@app.route("/planificacion/eliminar/<int:planificacion_id>", methods=["POST"])
def eliminar_planificacion(planificacion_id):
    planificaciones = leer_planificaciones()
    if 0 <= planificacion_id < len(planificaciones):
        planificaciones.pop(planificacion_id)
        escribir_planificaciones(planificaciones)
    return redirect(url_for("planificacion"))


@app.route("/agregar", methods=["GET", "POST"])
def agregar():
    if request.method == "POST":
        if fecha_es_futura(request.form.get("fecha", "")):
            return Response("La fecha no puede ser futura.", status=400)
        movimiento = {
            "fecha": request.form.get("fecha", ""),
            "tipo": request.form.get("tipo", "Gasto")
            if request.form.get("tipo", "Gasto") in TIPOS_VALIDOS
            else "Gasto",
            "categoria": request.form.get("categoria", "").strip(),
            "descripcion": request.form.get("descripcion", "").strip(),
            "monto": float(request.form.get("monto", 0) or 0),
            "cuenta": cuenta_formulario(),
        }
        try:
            preparar_sueldo_nuevo(movimiento)
            guardar_desglose_formulario(movimiento)
        except ValueError as error:
            return Response(str(error), status=400)
        subgastos = subgastos_desde_formulario(movimiento["fecha"])
        if sum(item["monto"] for item in subgastos) > movimiento["monto"]:
            return Response("Los subgastos no pueden superar el monto del gasto.", status=400)
        ticket = guardar_movimiento(movimiento)
        if es_movimiento_detallable(movimiento):
            escribir_subgastos_movimiento(ticket, subgastos)
        return redirect(url_for("index"))

    return render_template("agregar.html", fecha_hoy_chile=fecha_hoy_chile().isoformat())


@app.route("/agregar/<tipo>", methods=["GET", "POST"])
def agregar_por_tipo(tipo):
    tipos = {
        "ingreso": ("Ingreso", "Agregar ingreso", "Sueldo, venta, bono..."),
        "gasto": ("Gasto", "Agregar gasto", "Comida, transporte, arriendo..."),
        "ahorro": ("Ahorro", "Agregar ahorro", "Emergencia, viaje, inversion..."),
    }
    if tipo not in tipos:
        return redirect(url_for("agregar"))

    tipo_movimiento, titulo, ayuda_categoria = tipos[tipo]
    if request.method == "POST":
        if fecha_es_futura(request.form.get("fecha", "")):
            return Response("La fecha no puede ser futura.", status=400)
        movimiento = {
            "fecha": request.form.get("fecha", ""),
            "tipo": tipo_movimiento,
            "categoria": request.form.get("categoria", "").strip(),
            "descripcion": request.form.get("descripcion", "").strip(),
            "monto": float(request.form.get("monto", 0) or 0),
            "cuenta": cuenta_formulario(),
        }
        try:
            preparar_sueldo_nuevo(movimiento)
            guardar_desglose_formulario(movimiento)
        except ValueError as error:
            return Response(str(error), status=400)
        subgastos = subgastos_desde_formulario(movimiento["fecha"])
        if sum(item["monto"] for item in subgastos) > movimiento["monto"]:
            return Response("Los subgastos no pueden superar el monto del gasto.", status=400)
        ticket = guardar_movimiento(movimiento)
        if es_movimiento_detallable(movimiento):
            escribir_subgastos_movimiento(ticket, subgastos)
        return redirect(url_for("index"))

    return render_template(
        "agregar.html",
        tipo=tipo_movimiento,
        titulo=titulo,
        ayuda_categoria=ayuda_categoria,
        sueldo_fecha=penultimo_dia_habil_mes() if tipo_movimiento == "Ingreso" else "",
        fecha_hoy_chile=fecha_hoy_chile().isoformat(),
    )


@app.route("/agregar/sueldo", methods=["POST"])
def agregar_sueldo():
    movimiento = {
        "fecha": penultimo_dia_habil_mes(),
        "tipo": "Ingreso",
        "categoria": "Sueldo",
        "descripcion": "Sueldo",
        "monto": float(request.form.get("monto", 0) or 0),
        "cuenta": cuenta_formulario(),
    }
    try:
        preparar_sueldo_nuevo(movimiento)
    except ValueError as error:
        return Response(str(error), status=400)
    guardar_movimiento(movimiento)
    return redirect(url_for("index"))


def es_devolucion(movimiento):
    return (
        movimiento.get("tipo") == "Ingreso"
        and movimiento.get("categoria", "").strip().casefold() in {"devolución", "devolucion"}
    )


def devoluciones_del_gasto(gasto, movimientos):
    ticket = gasto.get("ticket_movimiento")
    return [
        item for item in movimientos
        if ticket and item.get("ticket_gasto_devuelto") == ticket and es_devolucion(item)
    ]


def devolucion_aplicable(gasto, devolucion, movimientos):
    fecha_gasto = fecha_movimiento(gasto["fecha"])
    fecha_devolucion = fecha_movimiento(devolucion["fecha"])
    disponible = gasto["monto"] - sum(
        item["monto"] for item in devoluciones_del_gasto(gasto, movimientos)
        if item is not devolucion
    )
    return (
        gasto.get("tipo") == "Gasto"
        and es_devolucion(devolucion)
        and fecha_gasto and fecha_devolucion
        and fecha_gasto <= fecha_devolucion <= fecha_hoy_chile()
        and 0 < devolucion["monto"] <= disponible
    )


@app.post("/editar/<int:movimiento_id>/devolucion")
@invalida_lecturas
def registrar_devolucion(movimiento_id):
    if usar_base_datos():
        asegurar_db()
        with conectar_db() as conexion, conexion.cursor() as cursor:
            cursor.execute("LOCK TABLE movimientos IN EXCLUSIVE MODE")
            return aplicar_devolucion(movimiento_id, cursor)
    with LOCK_DEVOLUCIONES_CSV:
        return aplicar_devolucion(movimiento_id)


def aplicar_devolucion(movimiento_id, cursor=None):
    movimientos = leer_movimientos()
    if movimiento_id >= len(movimientos):
        return Response("No se encontró el gasto.", status=404)
    gasto = movimientos[movimiento_id]
    clave = request.form.get("operacion", "")
    if not request.form.get("devolucion_existente") and re.fullmatch(r"[0-9a-f]{32}", clave):
        if any(item.get("ticket_movimiento") == clave for item in devoluciones_del_gasto(gasto, movimientos)):
            return redirect(url_for("editar", movimiento_id=movimiento_id))
    huella = huella_gasto_devolucion(gasto)
    if request.form.get("gasto") != huella or gasto["tipo"] != "Gasto":
        return Response("El gasto cambió. Vuelve a abrirlo antes de registrar la devolución.", status=409)

    destino = url_for("editar", movimiento_id=movimiento_id, **{
        campo: request.form[campo] for campo in ("volver_ciclo", "volver_q", "volver_tipo")
        if request.form.get(campo)
    })
    ticket = gasto.get("ticket_movimiento") or uuid.uuid4().hex
    opcion = request.form.get("devolucion_existente", "")
    if opcion:
        matches = [item for item in movimientos if huella_gasto_devolucion(item) == opcion]
        if len(matches) != 1 or matches[0].get("ticket_gasto_devuelto"):
            return Response("La devolución ya está vinculada o cambió. Vuelve a abrir el gasto.", status=409)
        devolucion = matches[0]
    else:
        monto = request.form.get("monto", "").strip()
        if not re.fullmatch(r"[0-9]{1,15}", monto):
            return Response("Ingresa un monto válido en pesos enteros.", status=400)
        if not re.fullmatch(r"[0-9a-f]{32}", clave):
            return Response("Vuelve a abrir el gasto para registrar la devolución.", status=400)
        if any(item.get("ticket_movimiento") == clave for item in movimientos):
            return Response("La operación ya se usó. Vuelve a abrir el gasto.", status=409)
        devolucion = {
            "tipo": "Ingreso",
            "categoria": "Devolución",
            "fecha": request.form.get("fecha", ""),
            "monto": int(monto),
            "descripcion": request.form.get("descripcion", "").strip() or f"Devolución · {gasto['descripcion'] or gasto['categoria']}",
            "ticket_movimiento": clave,
        }

    if not devolucion_aplicable(gasto, devolucion, movimientos):
        return Response("La devolución debe estar dentro del saldo pendiente y entre la fecha de compra y hoy.", status=400)
    gasto["ticket_movimiento"] = ticket
    devolucion["ticket_gasto_devuelto"] = ticket
    if cursor is None:
        if not opcion:
            movimientos.append(devolucion)
        escribir_movimientos(movimientos)
    else:
        cursor.execute("SELECT id FROM movimientos ORDER BY id")
        ids = [item["id"] for item in cursor.fetchall()]
        cursor.execute("UPDATE movimientos SET ticket_movimiento = %s WHERE id = %s", (ticket, ids[movimiento_id]))
        if opcion:
            cursor.execute(
                "UPDATE movimientos SET ticket_gasto_devuelto = %s WHERE id = %s",
                (ticket, ids[devolucion["id"]]),
            )
        else:
            cursor.execute(
                """INSERT INTO movimientos
                    (fecha, tipo, categoria, descripcion, monto, ticket_movimiento, ticket_gasto_devuelto)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                tuple(devolucion[campo] for campo in (
                    "fecha", "tipo", "categoria", "descripcion", "monto",
                    "ticket_movimiento", "ticket_gasto_devuelto",
                )),
            )
    return redirect(destino)


def huella_gasto_devolucion(movimiento):
    campos = ("id", "ticket_movimiento", "fecha", "tipo", "categoria", "descripcion", "monto")
    datos = json.dumps([movimiento.get(campo) for campo in campos], ensure_ascii=False)
    return hashlib.sha256(datos.encode()).hexdigest()


@app.route("/editar/<int:movimiento_id>", methods=["GET", "POST"])
def editar(movimiento_id):
    volver_ciclo = request.values.get("volver_ciclo", "").strip()
    volver_busqueda = request.values.get("volver_q", "").strip()
    volver_tipo = request.values.get("volver_tipo", "Todos")
    parametros_resumen = {}
    if volver_ciclo:
        parametros_resumen["ciclo"] = volver_ciclo
    if volver_busqueda:
        parametros_resumen["q"] = volver_busqueda
    if volver_tipo in TIPOS_VALIDOS:
        parametros_resumen["tipo"] = volver_tipo
    volver_a = f"{url_for('resumen', **parametros_resumen)}#movimientos"

    movimientos = leer_movimientos()
    if movimiento_id < 0 or movimiento_id >= len(movimientos):
        return redirect(volver_a)

    movimiento = movimientos[movimiento_id]
    if movimiento.get("tipo") in {"Cuenta por cobrar", "Restitución"}:
        return redirect(url_for("deudas"))
    deudas_compartidas = deudas_compartidas_por_gasto(leer_deudas()).get(
        movimiento.get("ticket_movimiento", ""), []
    )
    for deuda in deudas_compartidas:
        deuda["cuentas_aportes"] = [
            {"cuenta": m.get("cuenta"), "monto": m["monto"], "fecha": m["fecha"]}
            for m in movimientos if m.get("ticket_deuda") == deuda.get("ticket_deuda")
            and m.get("origen_deuda") == "aporte_cuenta"
        ]
    if not volver_ciclo:
        volver_ciclo = periodo_item_ciclo(movimiento, movimientos)
        if volver_ciclo:
            parametros_resumen["ciclo"] = volver_ciclo
            volver_a = f"{url_for('resumen', **parametros_resumen)}#movimientos"
    if request.method == "POST":
        if fecha_es_futura(request.form.get("fecha", "")):
            return Response("La fecha no puede ser futura.", status=400)
        tipo = request.form.get("tipo", movimiento["tipo"])
        movimiento_anterior = movimiento.copy()
        ticket_movimiento = movimiento.get("ticket_movimiento") or uuid.uuid4().hex
        movimientos[movimiento_id] = {
            "fecha": request.form.get("fecha", ""),
            "tipo": tipo if tipo in TIPOS_VALIDOS else movimiento["tipo"],
            "categoria": request.form.get("categoria", "").strip(),
            "descripcion": request.form.get("descripcion", "").strip(),
            "monto": float(request.form.get("monto", 0) or 0),
            "periodo_forzado": movimiento.get("periodo_forzado", ""),
            "ticket_movimiento": ticket_movimiento,
            "ticket_deuda": movimiento.get("ticket_deuda", ""),
            "origen_deuda": movimiento.get("origen_deuda", ""),
                "ticket_fijo": movimiento.get("ticket_fijo", ""),
            "grupo_segmentacion": movimiento.get("grupo_segmentacion", ""),
            "ticket_gasto_devuelto": movimiento.get("ticket_gasto_devuelto", ""),
            "cuenta": cuenta_formulario(movimiento.get("cuenta", "")),
            "periodo_cmr": movimiento.get("periodo_cmr", ""),
        }
        if movimientos[movimiento_id]["cuenta"] != "CMR":
            movimientos[movimiento_id]["periodo_cmr"] = ""
        actualizado = movimientos[movimiento_id]
        try:
            guardar_desglose_formulario(actualizado)
        except ValueError as error:
            return Response(str(error), status=400)
        vinculadas = devoluciones_del_gasto(movimiento_anterior, movimientos)
        if vinculadas and any(not devolucion_aplicable(actualizado, item, movimientos) for item in vinculadas):
            return Response("El cambio dejaría devoluciones fuera de la fecha o monto de la compra.", status=400)
        ticket_gasto = actualizado["ticket_gasto_devuelto"]
        if ticket_gasto:
            gasto = next((item for item in movimientos if item.get("ticket_movimiento") == ticket_gasto), None)
            if not gasto or not devolucion_aplicable(gasto, actualizado, movimientos):
                return Response("El cambio no es compatible con el gasto vinculado.", status=400)
        subgastos = subgastos_desde_formulario(movimientos[movimiento_id]["fecha"])
        if sum(item["monto"] for item in subgastos) > movimientos[movimiento_id]["monto"]:
            return Response("Los subgastos no pueden superar el monto del gasto.", status=400)
        if not guardar_edicion_movimiento(movimientos, movimiento_id, movimiento_anterior):
            return Response("El movimiento cambió. Vuelve a abrirlo antes de editar.", status=409)
        if es_movimiento_detallable(movimientos[movimiento_id]):
            escribir_subgastos_movimiento(ticket_movimiento, subgastos)
        else:
            escribir_subgastos_movimiento(ticket_movimiento, [])
        actualizar_automatizaciones_por_movimiento(movimiento_anterior, movimientos)
        return redirect(volver_a)

    devoluciones = devoluciones_del_gasto(movimiento, movimientos)
    devoluciones_disponibles = [
        (huella_gasto_devolucion(item), item) for item in movimientos
        if not item.get("ticket_gasto_devuelto") and devolucion_aplicable(movimiento, item, movimientos)
    ] if movimiento["tipo"] == "Gasto" else []
    gasto_original = next((
        item for item in movimientos
        if movimiento.get("ticket_gasto_devuelto")
        and item.get("ticket_movimiento") == movimiento["ticket_gasto_devuelto"]
    ), None)

    return render_template(
        "agregar.html",
        devoluciones=devoluciones,
        devoluciones_disponibles=devoluciones_disponibles,
        monto_devuelto=sum(item["monto"] for item in devoluciones),
        huella_devolucion=huella_gasto_devolucion(movimiento),
        operacion_devolucion=uuid.uuid4().hex,
        gasto_original=gasto_original,
        es_abono_devolucion=es_devolucion(movimiento),
        fecha_devolucion=fecha_hoy_chile().isoformat(),
        titulo="Editar movimiento",
        tipo=None,
        movimiento=movimiento,
        ayuda_categoria="Categoria del movimiento",
        volver_a=volver_a,
        volver_ciclo=volver_ciclo,
        volver_busqueda=volver_busqueda,
        volver_tipo=volver_tipo,
        subgastos=(
            leer_subgastos_efectivo(movimiento.get("ticket_movimiento"))
            if movimiento.get("ticket_movimiento")
            and es_movimiento_detallable(movimiento)
            else []
        ),
        deudas_compartidas=deudas_compartidas,
    )


@app.route("/eliminar/<int:movimiento_id>", methods=["POST"])
def eliminar(movimiento_id):
    volver_ciclo = request.form.get("volver_ciclo", "").strip()
    volver_busqueda = request.form.get("volver_q", "").strip()
    volver_tipo = request.form.get("volver_tipo", "Todos")
    parametros_resumen = {}
    if volver_ciclo:
        parametros_resumen["ciclo"] = volver_ciclo
    if volver_busqueda:
        parametros_resumen["q"] = volver_busqueda
    if volver_tipo in TIPOS_VALIDOS:
        parametros_resumen["tipo"] = volver_tipo

    movimientos = leer_movimientos()
    if 0 <= movimiento_id < len(movimientos):
        movimiento_eliminado = movimientos.pop(movimiento_id)
        for devolucion in devoluciones_del_gasto(movimiento_eliminado, movimientos):
            devolucion["ticket_gasto_devuelto"] = ""
        if movimiento_eliminado.get("ticket_movimiento"):
            escribir_subgastos_movimiento(movimiento_eliminado["ticket_movimiento"], [])
        escribir_movimientos(movimientos)
        actualizar_automatizaciones_por_movimiento(movimiento_eliminado, movimientos)
    return redirect(f"{url_for('resumen', **parametros_resumen)}#movimientos")


@app.route("/resumen/agregar", methods=["POST"])
def agregar_desde_resumen():
    if fecha_es_futura(request.form.get("fecha", "")):
        return Response("La fecha no puede ser futura.", status=400)
    tipo = request.form.get("tipo", "Gasto")
    if tipo not in TIPOS_VALIDOS:
        tipo = "Gasto"
    guardar_movimiento(
        {
            "fecha": request.form.get("fecha", ""),
            "tipo": tipo,
            "categoria": request.form.get("categoria", "").strip(),
            "descripcion": request.form.get("descripcion", "").strip(),
            "monto": float(request.form.get("monto", 0) or 0),
        }
    )
    parametros_resumen = {}
    ciclo = request.form.get("volver_ciclo", "").strip()
    busqueda = request.form.get("volver_q", "").strip()
    filtro_tipo = request.form.get("volver_tipo", "Todos")
    if ciclo:
        parametros_resumen["ciclo"] = ciclo
    if busqueda:
        parametros_resumen["q"] = busqueda
    if filtro_tipo in TIPOS_VALIDOS | {"Cuenta por cobrar", "Restitución"}:
        parametros_resumen["tipo"] = filtro_tipo
    parametros_resumen["agregar"] = "1"
    # Mantener la fecha ingresada para que sea cómoda la carga consecutiva
    # de varios movimientos del mismo día.
    fecha_agregar = request.form.get("fecha", "").strip()
    if fecha_agregar:
        parametros_resumen["agregar_fecha"] = fecha_agregar
    return redirect(f"{url_for('resumen', **parametros_resumen)}#movimientos")


@app.route("/gastos-fijos", methods=["GET", "POST"])
@app.route("/automatizacion", methods=["GET", "POST"])
def automatizacion():
    if request.method == "POST":
        tipo = request.form.get("tipo", "Gasto")
        if tipo not in TIPOS_AUTOMATIZACION:
            tipo = "Gasto"
        try:
            dia_mes = int(request.form.get("dia_mes", 1) or 1)
        except ValueError:
            dia_mes = 1
        try:
            vigencia_meses = max(int(request.form.get("vigencia_meses", 0) or 0), 0)
        except ValueError:
            vigencia_meses = 0
        try:
            meses_pagados = max(int(request.form.get("meses_pagados", 0) or 0), 0)
        except ValueError:
            meses_pagados = 0
        periodo = periodo_actual()
        movimientos = leer_movimientos()
        borrador = {
            "tipo": tipo,
            "categoria": request.form.get("categoria", "").strip(),
            "descripcion": request.form.get("descripcion", "").strip(),
            "monto": float(request.form.get("monto", 0) or 0),
            "cuenta": cuenta_formulario(),
        }
        periodos_previos = [
            mes for mes in periodos_movimiento_automatizacion(borrador, movimientos)
            if mes < periodo
        ]
        periodos_coincidentes = periodos_movimiento_automatizacion(borrador, movimientos)
        meses_base = max(meses_pagados, len(periodos_previos))
        vigencia_desde = periodo if vigencia_meses else ""
        if (
            vigencia_meses
            and periodo in periodos_coincidentes
            and meses_base >= len(periodos_previos) + 1
        ):
            vigencia_desde = siguiente_periodo_ciclo(periodo)
        automatizaciones = leer_automatizaciones()
        automatizaciones.append(
            {
                **borrador,
                "dia_mes": min(max(dia_mes, 1), 31),
                "activo": True,
                "ultimo_confirmado": "",
                "ticket_ultimo": "",
                "ultimo_anulado": "",
                "razon_anulado": "",
                "vigencia_meses": vigencia_meses,
                "meses_pagados": meses_base,
                "vigencia_desde": vigencia_desde,
            }
        )
        escribir_automatizaciones(automatizaciones)
        return redirect(url_for("automatizacion"))

    automatizaciones = sorted(
        sincronizar_automatizaciones_confirmadas(),
        key=lambda item: (
            item["categoria"].lower(),
            item["descripcion"].lower(),
            item["tipo"].lower(),
        ),
    )
    periodo = periodo_actual()
    segmentados = [item for item in automatizaciones if item.get("segmentacion")]
    vigentes = [item for item in automatizaciones if not item.get("segmentacion") and not item.get("vigencia_vencida")]
    vencidas = [item for item in automatizaciones if not item.get("segmentacion") and item.get("vigencia_vencida")]
    pendientes = [
        item
        for item in vigentes
        if item["activo"]
        and item.get("ultimo_confirmado") != periodo
        and not item.get("cubierto_por_original")
        and not esta_anulada(item, periodo)
    ]
    confirmadas = [
        item
        for item in vigentes
        if item["activo"] and (item.get("ultimo_confirmado") == periodo or item.get("cubierto_por_original"))
    ]
    anuladas = [
        item
        for item in vigentes
        if item["activo"] and esta_anulada(item, periodo)
    ]
    total_gastos_fijos = sum(
        item["monto"]
        for item in automatizaciones
        if item.get("cuenta_en_periodo") and item["tipo"] == "Gasto"
    )
    total_gastos_fijos_sin_aporte = sum(
        item["monto"]
        for item in automatizaciones
        if item.get("cuenta_en_periodo")
        and item["tipo"] == "Gasto"
        and not esta_anulada(item, periodo)
        and "aporte al hogar" not in f"{item['categoria']} {item['descripcion']}".lower()
    )
    total_ahorros_planificados = sum(
        item["monto"]
        for item in automatizaciones
        if item.get("cuenta_en_periodo") and item["tipo"] == "Ahorro"
    )
    compromiso_mensual = total_gastos_fijos + total_ahorros_planificados
    movimientos_pagina = leer_movimientos()
    proximo_periodo = proximo_ciclo_presupuestario(fecha_hoy_chile(), movimientos_pagina)
    periodos_registrados = periodos_movimientos_ciclos(movimientos_pagina)
    anticipadas = {
        item["id"] for item in confirmadas
        if proximo_periodo in periodos_movimiento_automatizacion(item, movimientos_pagina, periodos_registrados)
    }
    sueldo = ultimo_sueldo(movimientos_pagina)
    sueldo_monto = sueldo[1]["monto"] if sueldo else 0
    candidatos_recuperar = candidatos_recuperar_automatizaciones(
        movimientos_pagina, automatizaciones
    )
    return render_template(
        "automatizacion.html",
        automatizaciones=automatizaciones,
        vigentes=vigentes,
        vencidas=vencidas,
        segmentados=segmentados,
        candidatos_recuperar=candidatos_recuperar,
        pendientes=pendientes,
        confirmadas=confirmadas,
        anticipadas=anticipadas,
        proximo_periodo=proximo_periodo,
        inicio_periodo=rango_ciclo(periodo, movimientos_pagina)[0].isoformat(),
        hoy=fecha_hoy_chile().isoformat(),
        anuladas=anuladas,
        periodo=periodo,
        total_gastos_fijos=total_gastos_fijos,
        total_gastos_fijos_sin_aporte=total_gastos_fijos_sin_aporte,
        total_ahorros_planificados=total_ahorros_planificados,
        compromiso_mensual=compromiso_mensual,
        sueldo_menos_compromisos=sueldo_monto - compromiso_mensual,
    )


@app.route("/automatizacion/recuperar", methods=["POST"])
def recuperar_automatizacion():
    automatizaciones = leer_automatizaciones()
    candidatos = candidatos_recuperar_automatizaciones(leer_movimientos(), automatizaciones)
    clave = request.form.get("clave", "")
    candidato = next((item for item in candidatos if item["clave"] == clave), None)
    if not candidato:
        return redirect(url_for("automatizacion"))
    try:
        vigencia_meses = max(int(request.form.get("vigencia_meses", 0) or 0), 0)
    except ValueError:
        vigencia_meses = candidato["vigencia_meses"]
    try:
        meses_pagados = max(int(request.form.get("meses_pagados", 0) or 0), candidato["meses_pagados"])
    except ValueError:
        meses_pagados = candidato["meses_pagados"]
    automatizaciones.append(
        {
            "tipo": candidato["tipo"],
            "categoria": candidato["categoria"],
            "descripcion": candidato["descripcion"],
            "monto": candidato["monto"],
            "dia_mes": candidato["dia_mes"],
            "activo": not vigencia_meses or meses_pagados < vigencia_meses,
            "ultimo_confirmado": "",
            "ticket_ultimo": "",
            "ultimo_anulado": "",
            "razon_anulado": "",
            "vigencia_meses": vigencia_meses,
            "meses_pagados": meses_pagados,
            "vigencia_desde": (
                siguiente_periodo_ciclo(candidato["ultimo_periodo"])
                if vigencia_meses
                else ""
            ),
        }
    )
    escribir_automatizaciones(automatizaciones)
    return redirect(url_for("automatizacion"))


@invalida_lecturas
def guardar_cambio_automatizacion(automatizaciones, indice, anterior, movimiento=None, periodo_confirmado=None):
    if not usar_base_datos():
        if movimiento is not None:
            guardar_movimiento(movimiento)
        if automatizaciones[indice] != anterior:
            escribir_automatizaciones(automatizaciones)
        return True
    asegurar_db()
    with conectar_db() as conexion, conexion.cursor() as cursor:
        # Keep the same table order as the fixed-payment segmentation transaction.
        if movimiento is not None:
            cursor.execute("LOCK TABLE movimientos, automatizaciones IN ROW EXCLUSIVE MODE")
        columnas = ", ".join(AUTOMATIZACION_COLUMNAS)
        cursor.execute(
            f"SELECT id, {columnas} FROM automatizaciones "
            "WHERE id = (SELECT id FROM automatizaciones ORDER BY id LIMIT 1 OFFSET %s) FOR UPDATE",
            (indice,),
        )
        fila = cursor.fetchone()
        if not fila or any((fila.get(c) or "") != (anterior.get(c) or "") for c in AUTOMATIZACION_COLUMNAS):
            return False
        actual = automatizaciones[indice]
        cambios = [c for c in AUTOMATIZACION_COLUMNAS if actual.get(c) != anterior.get(c)]
        if movimiento is not None:
            if periodo_confirmado:
                cursor.execute("SELECT fecha, tipo, categoria, descripcion, monto, periodo_forzado, ticket_fijo FROM movimientos")
                if periodo_confirmado in periodos_movimiento_automatizacion(actual, cursor.fetchall()):
                    return False
            movimiento.setdefault("ticket_movimiento", uuid.uuid4().hex)
            insertar_movimiento_db(cursor, movimiento)
        if cambios:
            cursor.execute(
                "UPDATE automatizaciones SET " + ", ".join(f"{c} = %s" for c in cambios) + " WHERE id = %s",
                [actual[c] for c in cambios] + [fila["id"]],
            )
    return True


@app.route("/automatizacion/confirmar/<int:automatizacion_id>", methods=["POST"])
def confirmar_automatizacion(automatizacion_id):
    with LOCK_CONFIRMACIONES_FIJAS:
        return confirmar_gasto_fijo(automatizacion_id)


def confirmar_gasto_fijo(automatizacion_id):
    automatizaciones = leer_automatizaciones()
    if automatizacion_id < 0 or automatizacion_id >= len(automatizaciones):
        return redirect(url_for("automatizacion"))

    item = automatizaciones[automatizacion_id]
    anterior = item.copy()
    descripcion = item["descripcion"] or item["categoria"]
    fecha = request.form.get("fecha") or proxima_fecha_mensual(item["dia_mes"])
    movimientos = leer_movimientos()
    periodo = periodo_actual()
    inicio_periodo, _ = rango_ciclo(periodo, movimientos)
    fecha_confirmada = fecha_movimiento(fecha)
    periodo_forzado = ""
    if (
        item.get("tipo") == "Gasto"
        and fecha_confirmada
        and inicio_periodo - timedelta(days=7) <= fecha_confirmada < inicio_periodo
    ):
        periodo_forzado = periodo
    periodo_solicitado = request.form.get("periodo_destino")
    if periodo_solicitado is not None:
        hoy = fecha_hoy_chile()
        proximo_periodo = proximo_ciclo_presupuestario(hoy, movimientos)
        periodos = periodos_movimiento_automatizacion(item, movimientos)
        if periodo_solicitado in periodos:
            return redirect(url_for("automatizacion"))
        if (
            periodo_solicitado != proximo_periodo
            or item["tipo"] != "Gasto"
            or not item["activo"]
            or item.get("segmentacion")
            or esta_anulada(item, proximo_periodo)
            or estado_vigencia_automatizacion(item, movimientos, periodos)[1]
            or (
                periodo not in periodos
                and not cubierto_por_pago_original(
                    item, padres_de_segmentacion(automatizaciones), movimientos,
                    periodos_movimientos_ciclos(movimientos), periodo,
                )
            )
        ):
            return Response("El próximo ciclo ya no está disponible para este gasto.", status=409)
        if (
            not request.form.get("fecha")
            or not fecha_confirmada
            or not inicio_periodo <= fecha_confirmada <= hoy
            or fecha_confirmada >= fecha_movimiento(proximo_periodo)
        ):
            return Response("Ingresa una fecha de cobro del ciclo actual que ya haya ocurrido.", status=400)
        periodo_forzado = proximo_periodo
    movimiento = {
        "fecha": fecha,
        "tipo": item["tipo"],
        "categoria": item["categoria"],
        "descripcion": descripcion,
        "monto": item["monto"],
        "periodo_forzado": periodo_forzado,
        "ticket_fijo": item.get("ticket_fijo", ""),
        "cuenta": item.get("cuenta", ""),
    }
    periodo_confirmado = periodo_forzado or periodo_movimiento_ciclo(fecha, movimientos) or periodo
    if periodo_confirmado in periodos_movimiento_automatizacion(item, movimientos):
        return redirect(url_for("automatizacion"))
    if periodo_solicitado is not None:
        if not guardar_cambio_automatizacion(automatizaciones, automatizacion_id, anterior, movimiento, periodo_confirmado):
            return Response("El gasto fijo cambió. Vuelve a abrirlo antes de confirmar.", status=409)
        return redirect(url_for("automatizacion"))
    if item.get("ultimo_confirmado") == periodo_confirmado:
        return redirect(url_for("automatizacion"))
    item["ultimo_confirmado"] = periodo_confirmado
    item["ticket_ultimo"] = ""
    item["ultimo_anulado"] = ""
    item["razon_anulado"] = ""
    automatizaciones[automatizacion_id] = item
    if not guardar_cambio_automatizacion(automatizaciones, automatizacion_id, anterior, movimiento, periodo_confirmado):
        return Response("El gasto fijo cambió. Vuelve a abrirlo antes de confirmar.", status=409)
    return redirect(url_for("automatizacion"))


@app.route("/automatizacion/anular/<int:automatizacion_id>", methods=["POST"])
def anular_automatizacion(automatizacion_id):
    automatizaciones = leer_automatizaciones()
    if automatizacion_id < 0 or automatizacion_id >= len(automatizaciones):
        return redirect(url_for("automatizacion"))

    razon = request.form.get("razon_anulado", "").strip()
    if not razon:
        return redirect(url_for("automatizacion"))

    item = automatizaciones[automatizacion_id]
    item["ultimo_anulado"] = periodo_actual()
    item["razon_anulado"] = razon
    item["ultimo_confirmado"] = ""
    item["ticket_ultimo"] = ""
    automatizaciones[automatizacion_id] = item
    escribir_automatizaciones(automatizaciones)
    return redirect(url_for("automatizacion"))


@app.route("/automatizacion/desanular/<int:automatizacion_id>", methods=["POST"])
def desanular_automatizacion(automatizacion_id):
    automatizaciones = leer_automatizaciones()
    if automatizacion_id < 0 or automatizacion_id >= len(automatizaciones):
        return redirect(url_for("automatizacion"))

    item = automatizaciones[automatizacion_id]
    if esta_anulada(item):
        item["ultimo_anulado"] = ""
        item["razon_anulado"] = ""
        automatizaciones[automatizacion_id] = item
        escribir_automatizaciones(automatizaciones)
    return redirect(url_for("automatizacion"))


def cuenta_para_exportar(item):
    """Account as recorded; synthetic payroll carryover isn't a bank movement."""
    if item.get("id") == "" and item.get("categoria", "").strip().lower() == "saldo anterior":
        return "No aplica"
    return item.get("cuenta") or "Pendiente"


@app.route("/gastos-fijos/descargar")
def descargar_gastos_fijos():
    periodo = periodo_actual()
    salida = []
    salida.append(
        [
            "Periodo",
            "Tipo",
            "Descripcion",
            "Categoria",
            "Dia del mes",
            "Monto",
            "Estado",
            "Cuenta",
        ]
    )
    for item in sorted(
        sincronizar_automatizaciones_confirmadas(),
        key=lambda fila: (
            fila["descripcion"].lower(),
            fila["categoria"].lower(),
            fila["tipo"].lower(),
        ),
    ):
        if item.get("ultimo_confirmado") == periodo:
            estado = "Confirmado"
        elif esta_anulada(item, periodo):
            estado = f"Anulado: {item.get('razon_anulado', '')}"
        else:
            estado = "Pendiente"
        salida.append(
            [
                periodo_legible(periodo),
                item["tipo"],
                item["descripcion"] or "Sin descripcion",
                item["categoria"] or "Sin categoria",
                item["dia_mes"],
                int(item["monto"]) if item["monto"].is_integer() else item["monto"],
                estado,
                cuenta_para_exportar(item),
            ]
        )

    contenido = "\ufeff" + "\n".join(
        ";".join(str(valor).replace(";", ",") for valor in fila) for fila in salida
    )
    return Response(
        contenido,
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=gastos_fijos_{periodo_legible(periodo)}.csv"
        },
    )


@app.route("/automatizacion/editar/<int:automatizacion_id>", methods=["GET", "POST"])
def editar_automatizacion(automatizacion_id):
    automatizaciones = sincronizar_automatizaciones_confirmadas()
    if automatizacion_id < 0 or automatizacion_id >= len(automatizaciones):
        return redirect(url_for("automatizacion"))

    item = automatizaciones[automatizacion_id]
    if request.method == "POST":
        anterior = item.copy()
        tipo = request.form.get("tipo", item["tipo"])
        if tipo not in TIPOS_AUTOMATIZACION:
            tipo = item["tipo"]
        try:
            dia_mes = int(request.form.get("dia_mes", item["dia_mes"]) or item["dia_mes"])
        except ValueError:
            dia_mes = item["dia_mes"]
        try:
            vigencia_meses = max(int(request.form.get("vigencia_meses", 0) or 0), 0)
        except ValueError:
            vigencia_meses = max(int(item.get("vigencia_meses") or 0), 0)
        try:
            meses_pagados = max(int(request.form.get("meses_pagados", 0) or 0), 0)
        except ValueError:
            meses_pagados = max(int(item.get("meses_pagados_actuales") or 0), 0)
        periodo_inicio_vigencia = periodo_actual()
        if vigencia_meses:
            movimientos = leer_movimientos()
            if periodo_inicio_vigencia in periodos_movimiento_automatizacion(item, movimientos):
                periodo_inicio_vigencia = siguiente_periodo_ciclo(periodo_inicio_vigencia)
        item.update(
            {
                "tipo": tipo,
                "categoria": request.form.get("categoria", "").strip(),
                "descripcion": request.form.get("descripcion", "").strip(),
                "monto": float(request.form.get("monto", 0) or 0),
                "cuenta": cuenta_formulario(item.get("cuenta", "")),
                "dia_mes": min(max(dia_mes, 1), 31),
                "vigencia_meses": vigencia_meses,
                "meses_pagados": meses_pagados,
                "vigencia_desde": periodo_inicio_vigencia if vigencia_meses else "",
                "activo": not vigencia_meses or meses_pagados < vigencia_meses,
            }
        )
        if request.form.get("accion") == "considerar_anteriores":
            movimientos = leer_movimientos()
            periodos_anteriores = sorted(
                {
                    periodo_item_ciclo(movimiento, movimientos)
                    for movimiento in movimientos
                    if movimiento_coincide_anteriores(movimiento, item)
                    and periodo_item_ciclo(movimiento, movimientos)
                }
            )
            item["meses_pagados"] = max(meses_pagados, len(periodos_anteriores))
            if vigencia_meses and periodos_anteriores:
                item["vigencia_desde"] = siguiente_periodo_ciclo(periodos_anteriores[-1])
            elif vigencia_meses:
                item["vigencia_desde"] = periodo_actual()
            item["activo"] = (
                not vigencia_meses
                or item["meses_pagados"] < vigencia_meses
                or periodo_actual() in periodos_anteriores
            )
        automatizaciones[automatizacion_id] = item
        if not guardar_cambio_automatizacion(automatizaciones, automatizacion_id, anterior):
            return Response("El gasto fijo cambió. Vuelve a abrirlo antes de editar.", status=409)
        if request.form.get("accion") == "considerar_anteriores":
            return redirect(
                url_for("editar_automatizacion", automatizacion_id=automatizacion_id)
            )
        return redirect(url_for("automatizacion"))

    item["meses_pagados"] = item.get("meses_pagados_actuales", item.get("meses_pagados", 0))
    movimientos = leer_movimientos()
    plan = plan_segmentacion(item)
    hijos = {fijo.get("ticket_fijo"): fijo for fijo in automatizaciones if fijo.get("segmento_padre") == plan.get("clave") and fijo.get("ticket_fijo")}
    registros = [
        {
            **movimiento,
            "periodo_registro": periodo_item_ciclo(movimiento, movimientos),
            "fijo_registro_id": hijos[movimiento["ticket_fijo"]]["id"] if movimiento.get("grupo_segmentacion") == plan.get("clave") and movimiento.get("ticket_fijo") in hijos else automatizacion_id,
            "segmentado": bool(plan.get("clave") and movimiento.get("grupo_segmentacion") == plan.get("clave")),
        }
        for movimiento in movimientos
        if movimiento_coincide_anteriores(movimiento, item)
        or (plan.get("clave") and movimiento.get("grupo_segmentacion") == plan["clave"])
    ]
    registros.sort(key=lambda movimiento: movimiento.get("fecha", ""), reverse=True)
    periodos_registrados = {registro["periodo_registro"] for registro in registros}
    return render_template(
        "editar_automatizacion.html",
        item=item,
        registros=registros,
        cantidad_registros=len(registros),
        cantidad_periodos=len(periodos_registrados),
        plan_segmentacion=plan,
        firma_registro_fijo=firma_registro_fijo,
    )


def firma_registro_fijo(movimiento):
    campos = [movimiento.get(nombre, "") for nombre in COLUMNAS]
    return hashlib.sha256(json.dumps(campos, ensure_ascii=False).encode("utf-8")).hexdigest()


def monto_registro(valor):
    try:
        monto = Decimal(str(valor))
        if not monto.is_finite() or monto <= 0 or monto != monto.to_integral_value():
            return None
        return monto
    except (InvalidOperation, ValueError):
        return None


@app.route("/automatizacion/<int:automatizacion_id>/registro/<int:movimiento_id>", methods=["GET", "POST"])
def editar_registro_fijo(automatizacion_id, movimiento_id):
    automatizaciones = sincronizar_automatizaciones_confirmadas()
    movimientos = leer_movimientos()
    if not (0 <= automatizacion_id < len(automatizaciones) and 0 <= movimiento_id < len(movimientos)):
        return redirect(url_for("automatizacion"))
    fijo = automatizaciones[automatizacion_id]
    movimiento = movimientos[movimiento_id]
    if request.args.get("version") and request.args["version"] != firma_registro_fijo(movimiento):
        return Response("Este registro cambió. Vuelve a abrir el historial antes de editarlo.", status=409)
    volver_id = request.values.get("volver_fijo", automatizacion_id, type=int)
    if not (0 <= volver_id < len(automatizaciones)):
        volver_id = automatizacion_id
    plan = plan_segmentacion(fijo)
    huerfano = bool(
        plan.get("clave") and movimiento.get("grupo_segmentacion") == plan["clave"]
        and not any(item.get("ticket_fijo") == movimiento.get("ticket_fijo") for item in automatizaciones if item.get("ticket_fijo"))
    )
    if not movimiento_coincide_anteriores(movimiento, fijo) and not huerfano:
        return Response("Este movimiento ya no corresponde al gasto fijo. Vuelve a abrir el historial.", status=409)
    periodo = periodo_item_ciclo(movimiento, movimientos)
    if not periodo:
        return Response("El movimiento no tiene una fecha válida para identificar su periodo.", status=400)
    modo = request.values.get("modo", "editar")
    if modo not in {"editar", "segmentar"}:
        modo = "editar"
    if modo == "segmentar" and movimiento.get("grupo_segmentacion"):
        return Response("Esta parte ya está segmentada. Puedes editarla individualmente.", status=400)

    partes = plan.get("partes", []) if isinstance(plan.get("partes"), list) else []
    sugerencias = [{"descripcion": parte.get("descripcion", ""), "monto": parte.get("monto", ""), "ticket_fijo": parte.get("ticket_fijo", "")} for parte in partes]
    if not sugerencias:
        sugerencias = [{"descripcion": "", "monto": "", "ticket_fijo": ""}, {"descripcion": "", "monto": "", "ticket_fijo": ""}]
    error = None
    if request.method == "POST":
        if request.form.get("firma") != firma_registro_fijo(movimiento):
            return Response("Este registro cambió. Vuelve a abrirlo antes de guardar.", status=409)
        if devoluciones_del_gasto(movimiento, movimientos):
            return Response("Edita este gasto desde Resumen para conservar sus devoluciones vinculadas.", status=409)
        original_fijo = fijo.copy()
        original_movimiento = movimiento.copy()
        nuevos_fijos = []
        nuevas_partes = []
        fijo["ticket_fijo"] = fijo.get("ticket_fijo") or uuid.uuid4().hex
        if modo == "editar":
            monto = monto_registro(request.form.get("monto", ""))
            fecha = request.form.get("fecha", "").strip()
            categoria = request.form.get("categoria", "").strip()
            descripcion = request.form.get("descripcion", "").strip()
            if not monto or not fecha_movimiento(fecha) or not categoria:
                error = "Ingresa una fecha válida, una categoría y un monto positivo."
            elif movimiento.get("ticket_deuda"):
                error = "Este movimiento está vinculado a una deuda; edítalo desde la sección Deudas."
            else:
                ticket = movimiento.get("ticket_movimiento") or uuid.uuid4().hex
                detalles = leer_subgastos_efectivo(ticket)
                if sum(Decimal(str(detalle["monto"])) for detalle in detalles) > monto:
                    error = "El monto no puede ser menor que el total de los subgastos registrados."
                elif detalles and categoria.casefold() != (movimiento.get("categoria") or "").casefold():
                    error = "Conserva la categoría para mantener los subgastos existentes."
                else:
                    movimiento.update({"fecha": fecha, "categoria": categoria, "descripcion": descripcion, "monto": float(monto), "ticket_movimiento": ticket, "ticket_fijo": movimiento.get("ticket_fijo", "") if huerfano else fijo["ticket_fijo"], "periodo_forzado": periodo})
        else:
            nombres = request.form.getlist("parte_descripcion")
            montos = request.form.getlist("parte_monto")
            fijos_montos = request.form.getlist("parte_monto_fijo")
            tickets = request.form.getlist("parte_ticket")
            sugerencias = [{"descripcion": nombre.strip(), "monto": montos[i] if i < len(montos) else "", "ticket_fijo": tickets[i] if i < len(tickets) else "", "monto_fijo": fijos_montos[i] if i < len(fijos_montos) else ""} for i, nombre in enumerate(nombres)]
            partes_validas = [(parte, monto_registro(parte["monto"])) for parte in sugerencias]
            tiene_subgastos = bool(leer_subgastos_efectivo(movimiento["ticket_movimiento"])) if movimiento.get("ticket_movimiento") else False
            if not 2 <= len(partes_validas) <= 10 or any(not parte["descripcion"] or monto is None for parte, monto in partes_validas):
                error = "Agrega entre dos y diez partes, cada una con nombre y monto positivo."
            elif len({parte["descripcion"].casefold() for parte, _ in partes_validas}) != len(partes_validas):
                error = "Cada parte debe tener un nombre distinto."
            elif sum(monto for _, monto in partes_validas) != Decimal(str(movimiento["monto"])):
                error = "La suma de las partes debe ser igual al monto original del movimiento."
            elif movimiento.get("ticket_deuda") or tiene_subgastos:
                error = "Este movimiento tiene una deuda o subgastos vinculados y no se puede segmentar aquí."
            elif movimiento.get("ticket_movimiento") and any(deuda.get("ticket_gasto_asociado") == movimiento["ticket_movimiento"] for deuda in leer_deudas()):
                error = "Este movimiento tiene una compra compartida vinculada y no se puede segmentar aquí."
            elif plan and ([parte["ticket_fijo"] for parte, _ in partes_validas] != [parte.get("ticket_fijo") for parte in partes] or any(not any(hijo.get("ticket_fijo") == parte["ticket_fijo"] and hijo.get("segmento_padre") == plan.get("clave") for hijo in automatizaciones) for parte, _ in partes_validas)):
                error = "La separación guardada cambió o falta uno de sus gastos fijos. Vuelve al historial para revisarla."
            elif not plan and any(monto_registro(parte["monto_fijo"]) is None for parte, _ in partes_validas):
                error = "Indica un monto mensual positivo para cada nuevo gasto fijo."
            elif not plan and any(any(mismo_texto(existente.get("descripcion"), parte["descripcion"]) and mismo_texto(existente.get("categoria"), fijo["categoria"]) and existente.get("tipo") == fijo["tipo"] for existente in automatizaciones) for parte, _ in partes_validas):
                error = "Ya existe un gasto fijo con uno de esos nombres y categoría. Usa nombres distintos para evitar duplicados."
            else:
                clave = plan.get("clave") or uuid.uuid4().hex
                if not plan:
                    partes = []
                    for parte, monto in partes_validas:
                        ticket_fijo = uuid.uuid4().hex
                        partes.append({"ticket_fijo": ticket_fijo, "descripcion": parte["descripcion"], "monto": str(monto)})
                        vigencia = int(fijo.get("vigencia_meses") or 0)
                        nuevos_fijos.append({"tipo": fijo["tipo"], "categoria": fijo["categoria"], "descripcion": parte["descripcion"], "monto": float(monto_registro(parte["monto_fijo"])), "dia_mes": fijo["dia_mes"], "activo": bool(fijo.get("activo")), "ultimo_confirmado": "", "ticket_ultimo": "", "ultimo_anulado": "", "razon_anulado": "", "vigencia_meses": vigencia, "meses_pagados": int(fijo.get("meses_pagados_actuales") or fijo.get("meses_pagados") or 0), "vigencia_desde": siguiente_periodo_ciclo(periodo_actual()) if vigencia else "", "ticket_fijo": ticket_fijo, "segmento_padre": clave, "segmentacion": ""})
                        nuevos_fijos[-1]["cuenta"] = fijo.get("cuenta", "")
                else:
                    partes = [{**parte_guardada, "monto": str(monto)} for parte_guardada, (_, monto) in zip(partes, partes_validas)]
                plan_guardado = {**plan, "clave": clave, "partes": partes}
                if not plan and fijo.get("vigencia_vencida") and fijo.get("cuenta_en_periodo"):
                    plan_guardado["cuota_final_periodo"] = periodo_actual()
                fijo["segmentacion"] = json.dumps(plan_guardado, ensure_ascii=False)
                fijo["activo"] = False
                for indice, ((parte, monto), vinculada) in enumerate(zip(partes_validas, partes)):
                    fragmento = {columna: movimiento.get(columna, "") for columna in COLUMNAS}
                    fragmento.update({"descripcion": parte["descripcion"], "monto": float(monto), "periodo_forzado": periodo, "ticket_fijo": vinculada["ticket_fijo"], "grupo_segmentacion": clave, "ticket_movimiento": (movimiento.get("ticket_movimiento") or uuid.uuid4().hex) if indice == 0 else uuid.uuid4().hex})
                    if indice == 0:
                        movimientos[movimiento_id] = fragmento
                    else:
                        nuevas_partes.append(fragmento)
        if not error:
            if modo == "editar":
                movimientos[movimiento_id] = movimiento
            automatizaciones[automatizacion_id] = fijo
            try:
                guardar_cambio_registro_fijo(movimientos, automatizaciones, movimiento_id, automatizacion_id, original_movimiento, original_fijo, nuevas_partes, nuevos_fijos)
            except ValueError as exc:
                return Response(str(exc), status=409)
            return redirect(url_for("editar_automatizacion", automatizacion_id=volver_id, _anchor="registros"))
    return render_template("editar_registro_fijo.html", fijo=fijo, movimiento=movimiento, periodo=periodo, modo=modo, sugerencias=sugerencias, tiene_plan=bool(plan), firma=firma_registro_fijo(movimiento), volver_id=volver_id, error=error), (400 if error else 200)


@app.route("/automatizacion/eliminar/<int:automatizacion_id>", methods=["POST"])
def eliminar_automatizacion(automatizacion_id):
    automatizaciones = leer_automatizaciones()
    if 0 <= automatizacion_id < len(automatizaciones):
        automatizaciones.pop(automatizacion_id)
        escribir_automatizaciones(automatizaciones)
    return redirect(url_for("automatizacion"))


def filtro_fechas(desde_nombre, hasta_nombre):
    desde_texto = request.args.get(desde_nombre, "").strip()
    hasta_texto = request.args.get(hasta_nombre, "").strip()
    desde = fecha_movimiento(desde_texto) if desde_texto else None
    hasta = fecha_movimiento(hasta_texto) if hasta_texto else None
    error = bool((desde_texto and not desde) or (hasta_texto and not hasta) or (desde and hasta and desde > hasta))
    return desde_texto, hasta_texto, desde, hasta, error


@app.route("/deudas", methods=["GET", "POST"])
def deudas():
    if request.method == "POST":
        if fecha_es_futura(request.form.get("fecha", "")):
            return Response("La fecha no puede ser futura.", status=400)
        tipo = request.form.get("tipo", "Me deben")
        if tipo not in TIPOS_DEUDA:
            tipo = "Me deben"
        categoria = request.form.get("categoria", "").strip()
        if categoria.lower() in {"prestamo", "préstamo", "prestamo recibido", "préstamo recibido"}:
            categoria = "Cuenta por cobrar" if tipo == "Me deben" else "Deuda"
        modalidad = request.form.get("modalidad", "Simple") if tipo == "Debo" else "Simple"
        vincular_gasto = tipo == "Me deben" and request.form.get("gasto_ya_registrado") == "1"
        origen_ahorro = tipo == "Me deben" and not vincular_gasto and request.form.get("origen_ahorro") == "1"
        if origen_ahorro:
            modalidad = "Ahorro"
        if modalidad not in {"Simple", "Cuotas", "Prestamo", "Ahorro"}:
            modalidad = "Simple"
        if tipo == "Debo" and modalidad == "Prestamo":
            categoria = "Deuda"
        try:
            cuotas_total = max(int(request.form.get("cuotas_total", 1) or 1), 1)
        except ValueError:
            cuotas_total = 1
        ticket_deuda = uuid.uuid4().hex
        ticket_gasto_asociado = ""
        if vincular_gasto:
            ticket_gasto_asociado = ticket_gasto_por_indice(request.form.get("gasto_asociado_id"))
            if not ticket_gasto_asociado:
                return Response("Selecciona un gasto registrado para vincular este reembolso.", status=400)
        item = {
            "fecha": request.form.get("fecha", ""),
            "tipo": tipo,
            "persona": request.form.get("persona", "").strip(),
            "categoria": categoria,
            "descripcion": request.form.get("descripcion", "").strip(),
            "monto": float(request.form.get("monto", 0) or 0),
            "estado": "Pendiente",
            "fecha_pago": "",
            "modalidad": modalidad,
            "cuotas_total": cuotas_total if modalidad == "Cuotas" else 1,
            "cuotas_pagadas": 0,
            "monto_pagado": 0,
            "ticket_deuda": ticket_deuda,
            "ticket_gasto_asociado": ticket_gasto_asociado,
        }
        deudas_lista = leer_deudas()
        actualizar_categoria_reembolso(item)
        deudas_lista.append(item)
        escribir_deudas(deudas_lista)
        tipo_origen = None
        if tipo == "Me deben" and not es_reembolso_de_gasto(item):
            tipo_origen = "Cuenta por cobrar"
        elif tipo == "Debo" and modalidad == "Prestamo":
            tipo_origen = "Ingreso"
        if tipo_origen:
            guardar_movimiento(
                {
                    "fecha": item["fecha"],
                    "tipo": tipo_origen,
                    "categoria": "Cuenta por cobrar" if tipo_origen == "Cuenta por cobrar" else "Deuda",
                    "descripcion": item["descripcion"] or item["persona"],
                    "monto": item["monto"],
                    "ticket_deuda": ticket_deuda,
                    "origen_deuda": "origen",
                }
            )
        if origen_ahorro:
            ahorro_ticket = guardar_movimiento({
                "fecha": item["fecha"], "tipo": "Ahorro", "categoria": "Ahorro flexible",
                "descripcion": f"Préstamo desde ahorro - {item['persona']}", "monto": item["monto"],
                "ticket_deuda": ticket_deuda, "origen_deuda": "origen",
            })
            escribir_subgastos_movimiento(ahorro_ticket, [{
                "fecha": item["fecha"], "categoria": "Préstamo", "descripcion": item["persona"], "monto": item["monto"]
            }])
        return redirect(url_for("deudas"))

    deudas_lista = leer_deudas()
    for item in deudas_lista:
        item["saldo"] = max(round(float(item.get("monto") or 0) - float(item.get("monto_pagado") or 0), 2), 0)
        if item.get("modalidad") == "Cuotas" and item["saldo"] > 0:
            cuotas = max(int(item.get("cuotas_total") or 1), 1)
            siguiente_cuota = min(int(item.get("cuotas_pagadas") or 0) + 1, cuotas)
            limite = math.ceil(float(item.get("monto") or 0) * siguiente_cuota / cuotas)
            item["abono_sugerido"] = min(item["saldo"], max(1, limite - float(item.get("monto_pagado") or 0)))
        else:
            item["abono_sugerido"] = item["saldo"]
    pendientes = [item for item in deudas_lista if item["estado"] != "Pagada"]
    pagadas = sorted(
        (item for item in deudas_lista if item["estado"] == "Pagada"),
        key=lambda item: (item.get("fecha_pago") or item.get("fecha") or "", item["id"]),
        reverse=True,
    )
    me_deben = [item for item in pendientes if item["tipo"] == "Me deben"]
    debo = [item for item in pendientes if item["tipo"] == "Debo"]
    total_me_deben = sum(item["saldo"] for item in me_deben)
    total_debo = sum(item["saldo"] for item in debo)
    g_desde, g_hasta, grafico_desde, grafico_hasta, error_grafico = filtro_fechas("g_desde", "g_hasta")
    h_desde, h_hasta, historial_desde, historial_hasta, error_historial = filtro_fechas("h_desde", "h_hasta")
    g_persona = request.args.get("g_persona", "").strip()
    h_persona = request.args.get("h_persona", "").strip()
    h_tipo = request.args.get("h_tipo", "Todos")
    if h_tipo not in TIPOS_DEUDA | {"Todos"}:
        h_tipo = "Todos"
    g_modo = request.args.get("g_modo", "pendientes")
    if g_modo not in {"pendientes", "historico"}:
        g_modo = "pendientes"
    deudas_grafico = pendientes if g_modo == "pendientes" else deudas_lista
    personas = sorted({item.get("persona", "").strip() for item in deudas_grafico if item.get("persona", "").strip()}, key=str.casefold)
    por_persona = {}
    for item in deudas_grafico:
        fecha = fecha_movimiento(item.get("fecha") or "")
        persona = item.get("persona", "").strip() or "Sin persona"
        if error_grafico or (g_persona and persona.casefold() != g_persona.casefold()):
            continue
        if (grafico_desde or grafico_hasta) and (not fecha or (grafico_desde and fecha < grafico_desde) or (grafico_hasta and fecha > grafico_hasta)):
            continue
        clave = persona.casefold()
        fila = por_persona.setdefault(clave, {
            "persona": persona, "me_deben": 0, "debo": 0, "abonado": 0,
            "detalles_me_deben": [], "detalles_debo": [],
        })
        lado = "me_deben" if item["tipo"] == "Me deben" else "debo"
        monto_barra = item["saldo"] if g_modo == "pendientes" else float(item.get("monto") or 0)
        fila[lado] += monto_barra
        fila[f"detalles_{lado}"].append({
            "fecha": fecha_corta(item.get("fecha", "")),
            "categoria": item.get("categoria") or "Sin categoría",
            "descripcion": item.get("descripcion") or "Sin descripción",
            "monto": monto_barra,
            "monto_original": float(item.get("monto") or 0),
            "abonado": float(item.get("monto_pagado") or 0),
            "saldo": item["saldo"],
            "estado": item.get("estado") or "Pendiente",
        })
        fila["abonado"] += float(item.get("monto_pagado") or 0)
    grafico_personas = sorted(por_persona.values(), key=lambda fila: fila["persona"].casefold())
    grafico_personas_data = {
        "labels": [fila["persona"] for fila in grafico_personas],
        "me_deben": [fila["me_deben"] for fila in grafico_personas],
        "debo": [fila["debo"] for fila in grafico_personas],
        "detalles_me_deben": [fila["detalles_me_deben"] for fila in grafico_personas],
        "detalles_debo": [fila["detalles_debo"] for fila in grafico_personas],
        "modo": g_modo,
    }
    historial_filtrado = []
    for item in pagadas:
        fecha = fecha_movimiento(item.get("fecha_pago") or "")
        if error_historial or (h_persona and h_persona.casefold() not in item.get("persona", "").casefold()):
            continue
        if h_tipo != "Todos" and item.get("tipo") != h_tipo:
            continue
        if (historial_desde or historial_hasta) and (not fecha or (historial_desde and fecha < historial_desde) or (historial_hasta and fecha > historial_hasta)):
            continue
        historial_filtrado.append(item)
    return render_template(
        "deudas.html",
        deudas=deudas_lista,
        pendientes=pendientes,
        pagadas=pagadas,
        me_deben=me_deben,
        debo=debo,
        total_me_deben=total_me_deben,
        total_debo=total_debo,
        balance_deudas=total_me_deben - total_debo,
        gastos_asociables=gastos_asociables(),
        grafico_personas=grafico_personas, grafico_personas_data=grafico_personas_data, personas=personas,
        g_persona=g_persona, g_desde=g_desde, g_hasta=g_hasta, g_modo=g_modo, error_grafico=error_grafico,
        historial_filtrado=historial_filtrado, h_persona=h_persona, h_tipo=h_tipo,
        h_desde=h_desde, h_hasta=h_hasta, error_historial=error_historial,
        historial_abierto=bool(request.args.get("historial")),
        fecha_hoy_chile=fecha_hoy_chile().isoformat(),
    )


@app.route("/deudas/pagar/<int:deuda_id>", methods=["POST"])
def pagar_deuda(deuda_id):
    deudas_lista = leer_deudas()
    if deuda_id < 0 or deuda_id >= len(deudas_lista):
        return redirect(url_for("deudas"))

    item = deudas_lista[deuda_id]
    if item["estado"] != "Pagada":
        fecha_pago = request.form.get("fecha_pago") or fecha_hoy_chile().isoformat()
        if fecha_es_futura(fecha_pago):
            return Response("La fecha de pago no puede ser futura.", status=400)
        saldo_actual = max(float(item.get("monto") or 0) - float(item.get("monto_pagado") or 0), 0)
        try:
            abono = float(request.form.get("monto_pago") or saldo_actual)
        except ValueError:
            abono = 0
        if not math.isfinite(abono) or not abono.is_integer():
            html = app.jinja_env.get_template("monto_invalido.html").render()
            return Response(html, status=400, mimetype="text/html")
        if abono <= 0 or abono > saldo_actual + 0.009:
            return redirect(url_for("deudas"))
        abono = round(min(abono, saldo_actual), 2)
        if not es_reembolso_de_gasto(item):
            tipo_movimiento = "Ahorro" if item["tipo"] == "Me deben" and item.get("modalidad") == "Ahorro" else "Restitución" if item["tipo"] == "Me deben" else "Gasto"
            guardar_movimiento(
                {
                    "fecha": fecha_pago,
                    "tipo": tipo_movimiento,
                    "categoria": "Ahorro flexible" if tipo_movimiento == "Ahorro" else "Restitución" if item["tipo"] == "Me deben" else item["categoria"] or "Deudas",
                    "descripcion": f"{item['tipo']} - {item['persona']} | {item['descripcion']}",
                    "monto": abono,
                    "ticket_deuda": item.get("ticket_deuda", ""),
                    "origen_deuda": "pago",
                }
            )
        elif request.form.get("cuenta_abono"):
            cuenta_abono = request.form.get("cuenta_abono")
            if cuenta_abono not in ("Banco de Chile", MERCADO_PAGO, "Efectivo"):
                return Response("La cuenta del aporte no es válida.", status=400)
            # The reimbursement already lowers budget spending through the linked debt.
            # This receipt supplies only the real inflow for account balances.
            guardar_movimiento({
                "fecha": fecha_pago, "tipo": "Restitución", "categoria": "Aporte de compra compartida",
                "descripcion": f"Aporte recibido de {item['persona']} | {item['descripcion']}",
                "monto": abono, "cuenta": cuenta_abono,
                "ticket_deuda": item.get("ticket_deuda", ""), "origen_deuda": "aporte_cuenta",
            })
        item["monto_pagado"] = round(float(item.get("monto_pagado") or 0) + abono, 2)
        item["estado"] = "Pagada" if item["monto_pagado"] >= float(item.get("monto") or 0) - 0.009 else "Pendiente"
        if item.get("modalidad") == "Cuotas":
            item["cuotas_pagadas"] = min(int(item["monto_pagado"] / max(monto_cuota(item), 0.01)), int(item.get("cuotas_total") or 1))
        item["fecha_pago"] = fecha_pago
        actualizar_categoria_reembolso(item)
        deudas_lista[deuda_id] = item
        escribir_deudas(deudas_lista)
    return redirect(url_for("deudas"))


@app.route("/deudas/editar/<int:deuda_id>", methods=["GET", "POST"])
def editar_deuda(deuda_id):
    deudas_lista = leer_deudas()
    if deuda_id < 0 or deuda_id >= len(deudas_lista):
        return redirect(url_for("deudas"))

    item = deudas_lista[deuda_id]
    if request.method == "POST":
        if fecha_es_futura(request.form.get("fecha", item["fecha"])):
            return Response("La fecha no puede ser futura.", status=400)
        tipo = request.form.get("tipo", item["tipo"])
        if tipo not in TIPOS_DEUDA:
            tipo = item["tipo"]
        categoria = request.form.get("categoria", "").strip()
        if categoria.lower() in {"prestamo", "préstamo", "prestamo recibido", "préstamo recibido"}:
            categoria = "Cuenta por cobrar" if tipo == "Me deben" else "Deuda"
        modalidad = request.form.get("modalidad", "Simple") if tipo == "Debo" else ("Ahorro" if item.get("modalidad") == "Ahorro" else "Simple")
        if modalidad not in {"Simple", "Cuotas", "Prestamo", "Ahorro"}:
            modalidad = "Simple"
        if tipo == "Debo" and modalidad == "Prestamo":
            categoria = "Deuda"
        try:
            cuotas_total = max(int(request.form.get("cuotas_total", 1) or 1), 1)
        except ValueError:
            cuotas_total = 1
        cuotas_pagadas = int(item.get("cuotas_pagadas") or 0)
        if modalidad == "Cuotas":
            cuotas_total = max(cuotas_total, cuotas_pagadas, 1)
        else:
            cuotas_total = 1

        try:
            monto_nuevo = float(request.form.get("monto", 0) or 0)
        except ValueError:
            monto_nuevo = -1
        monto_pagado = float(item.get("monto_pagado") or 0)
        vincular_gasto = tipo == "Me deben" and request.form.get("gasto_ya_registrado") == "1"
        gasto_elegido = next((gasto for gasto in gastos_asociables()
                             if str(gasto["id"]) == request.form.get("gasto_asociado_id")), None) if vincular_gasto else None
        error = None
        if not math.isfinite(monto_nuevo) or monto_nuevo <= 0 or monto_nuevo < monto_pagado - 0.009:
            error = "El monto debe ser positivo y no puede ser menor que los abonos ya registrados."
        elif monto_pagado > 0 and tipo != item["tipo"]:
            error = "No se puede cambiar el tipo de una deuda que ya tiene abonos."
        elif vincular_gasto and modalidad == "Ahorro":
            error = "Un préstamo desde ahorros no se puede convertir en un reembolso de gasto."
        elif vincular_gasto and gasto_elegido is None:
            error = "Selecciona un gasto registrado para vincular este reembolso."
        elif monto_pagado > 0 and (
            es_reembolso_de_gasto(item) != vincular_gasto or
            (vincular_gasto and gasto_elegido.get("ticket_movimiento") != item.get("ticket_gasto_asociado"))
        ):
            error = "No se puede cambiar el gasto asociado después de registrar abonos."
        if error:
            return render_template("editar_deuda.html", item=item, gastos_asociables=gastos_asociables(), error=error), 400

        ticket = item.get("ticket_deuda", "")
        tiene_origen = bool(ticket) and any(
            movimiento.get("ticket_deuda") == ticket and movimiento.get("origen_deuda") == "origen"
            for movimiento in leer_movimientos()
        )

        item.update(
            {
                "fecha": request.form.get("fecha", item["fecha"]),
                "tipo": tipo,
                "persona": request.form.get("persona", "").strip(),
                "categoria": categoria,
                "descripcion": request.form.get("descripcion", "").strip(),
                "monto": monto_nuevo,
                "modalidad": modalidad,
                "cuotas_total": cuotas_total,
                "ticket_gasto_asociado": (
                    ticket_gasto_por_indice(request.form.get("gasto_asociado_id"))
                    if vincular_gasto
                    else ""
                ),
            }
        )
        item["estado"] = "Pagada" if item["monto_pagado"] >= float(item["monto"]) - 0.009 else "Pendiente"
        actualizar_categoria_reembolso(item)
        if item.get("modalidad") == "Cuotas" and float(item["monto"]) > 0:
            item["cuotas_pagadas"] = min(int(item["monto_pagado"] / monto_cuota(item)), cuotas_total)
        deudas_lista[deuda_id] = item
        escribir_deudas(deudas_lista)

        actualizar_origen = monto_pagado == 0 or tiene_origen
        if actualizar_origen:
            eliminar_movimientos_deuda(ticket, "origen")
        tipo_origen = None
        if tipo == "Me deben" and not es_reembolso_de_gasto(item):
            tipo_origen = "Cuenta por cobrar"
        elif tipo == "Debo" and modalidad == "Prestamo":
            tipo_origen = "Ingreso"
        if tipo_origen and actualizar_origen:
            ticket_origen = guardar_movimiento(
                {
                    "fecha": item["fecha"],
                    "tipo": tipo_origen,
                    "categoria": "Cuenta por cobrar" if tipo_origen == "Cuenta por cobrar" else "Deuda",
                    "descripcion": item["descripcion"] or item["persona"],
                    "monto": item["monto"],
                    "ticket_deuda": ticket,
                    "origen_deuda": "origen",
                }
            )
            if modalidad == "Ahorro":
                ticket_ahorro = guardar_movimiento({
                    "fecha": item["fecha"], "tipo": "Ahorro", "categoria": "Ahorro flexible",
                    "descripcion": f"Préstamo desde ahorro - {item['persona']}", "monto": item["monto"],
                    "ticket_deuda": ticket, "origen_deuda": "origen",
                })
                escribir_subgastos_movimiento(ticket_ahorro, [{
                    "fecha": item["fecha"], "categoria": "Préstamo",
                    "descripcion": item["persona"], "monto": item["monto"],
                }])
        if request.args.get("volver_historial"):
            filtros = {nombre: request.args.get(nombre, "") for nombre in ("h_persona", "h_tipo", "h_desde", "h_hasta", "g_modo", "g_persona", "g_desde", "g_hasta")}
            return redirect(url_for("deudas", historial=1, _anchor="historial-deudas", **filtros))
        return redirect(url_for("deudas"))

    return render_template("editar_deuda.html", item=item, gastos_asociables=gastos_asociables())


@app.route("/deudas/eliminar/<int:deuda_id>", methods=["POST"])
def eliminar_deuda(deuda_id):
    deudas_lista = leer_deudas()
    if 0 <= deuda_id < len(deudas_lista):
        item = deudas_lista.pop(deuda_id)
        eliminar_movimientos_deuda(item.get("ticket_deuda", ""))
        escribir_deudas(deudas_lista)
    return redirect(url_for("deudas"))


@app.route("/historico")
def historico():
    vista = request.args.get("vista", "diaria")
    if vista not in {"diaria", "semanal", "mensual"}:
        vista = "diaria"
    filtro_tipo = request.args.get("tipo", "Todos")
    if filtro_tipo not in TIPOS_VALIDOS | {"Todos"}:
        filtro_tipo = "Todos"
    desde_texto, hasta_texto, desde, hasta, error_fechas = filtro_fechas("desde", "hasta")
    if error_fechas:
        filas, maximo, eje_y, filas_deudas, maximo_deudas, eje_y_deudas = [], 0, [0], [], 0, [0]
    else:
        filas, maximo, eje_y, filas_deudas, maximo_deudas, eje_y_deudas = resumen_historico(vista, desde, hasta)
    totales = {
        "ingresos": sum(fila["ingresos"] for fila in filas),
        "gastos": sum(fila["gastos"] for fila in filas),
        "ahorros": sum(fila["ahorros"] for fila in filas),
        "me_deben": sum(fila["me_deben"] for fila in filas),
        "debo": sum(fila["debo"] for fila in filas),
    }
    datasets_por_tipo = {
        "Ingreso": {
            "label": "Ingresos",
            "values": [fila["ingresos"] for fila in filas],
            "color": "#15803d",
            "details": [operaciones_json(fila["detalle_ingresos"], "Ingresos") for fila in filas],
        },
        "Gasto": {
            "label": "Gastos",
            "values": [fila["gastos"] for fila in filas],
            "color": "#c2410c",
            "details": [operaciones_json(fila["detalle_gastos"], "Gastos") for fila in filas],
        },
        "Ahorro": {
            "label": "Ahorros",
            "values": [fila["ahorros"] for fila in filas],
            "color": "#7c3aed",
            "details": [operaciones_json(fila["detalle_ahorros"], "Ahorros") for fila in filas],
        },
    }
    datasets_movimientos = (
        list(datasets_por_tipo.values())
        if filtro_tipo == "Todos"
        else [datasets_por_tipo[filtro_tipo]]
    )
    return render_template(
        "historico.html",
        vista=vista,
        filtro_tipo=filtro_tipo,
        desde=desde_texto, hasta=hasta_texto, error_fechas=error_fechas,
        filas=filas,
        datasets_movimientos=datasets_movimientos,
        maximo=maximo,
        eje_y=eje_y,
        filas_deudas=filas_deudas,
        maximo_deudas=maximo_deudas,
        eje_y_deudas=eje_y_deudas,
        totales=totales,
    )


def filtrar_movimientos_resumen(movimientos, busqueda, filtro_tipo):
    if filtro_tipo in TIPOS_VALIDOS | {"Cuenta por cobrar", "Restitución"}:
        movimientos = [item for item in movimientos if item["tipo"] == filtro_tipo]
    if busqueda:
        texto = busqueda.casefold()
        movimientos = [item for item in movimientos if texto in " ".join([
            item.get("fecha", ""), fecha_corta(item.get("fecha", "")),
            item.get("tipo", ""), item.get("categoria", ""),
            item.get("descripcion", ""), str(item.get("monto", "")),
            *(categoria for categoria, _ in desglose_movimiento(item)),
        ]).casefold()]
    return movimientos


def preparar_filas_resumen(movimientos, deudas, todos_movimientos):
    asociadas = deudas_compartidas_por_gasto(deudas)
    compras_compartidas = {
        ticket for ticket, vinculadas in asociadas.items()
        if all(deuda.get("estado") == "Pagada" for deuda in vinculadas)
    }
    por_ticket = {item.get("ticket_deuda"): item["id"] for item in deudas if item.get("ticket_deuda")}
    devoluciones_por_gasto = {}
    for item in todos_movimientos:
        ticket = item.get("ticket_gasto_devuelto")
        if ticket and es_devolucion(item):
            devoluciones_por_gasto[ticket] = devoluciones_por_gasto.get(ticket, 0) + item["monto"]
    return [{
        **item,
        "monto_devuelto": devoluciones_por_gasto.get(item.get("ticket_movimiento"), 0) if item["tipo"] == "Gasto" else 0,
        "cobrado_antes_del_ciclo": bool(
            item.get("periodo_forzado")
            and (fecha_cobro := fecha_movimiento(item.get("fecha", "")))
            and fecha_cobro < rango_ciclo(item["periodo_forzado"], todos_movimientos)[0]
        ),
        "es_devolucion": es_devolucion(item),
        "deuda_id": por_ticket.get(item.get("ticket_deuda")),
        "es_compra_compartida": item.get("ticket_movimiento") in compras_compartidas,
        "reembolso_pendiente": item.get("ticket_movimiento") in asociadas
        and item.get("ticket_movimiento") not in compras_compartidas,
    } for item in movimientos]


@app.route("/resumen/movimientos-fecha")
def movimientos_resumen_fecha():
    fecha_texto = request.args.get("fecha", "").strip()
    movimientos = leer_movimientos()
    ciclo = request.args.get("ciclo", "").strip()
    busqueda = request.args.get("q", "").strip()
    tipo = request.args.get("tipo", "Todos")
    if fecha_texto:
        if not fecha_movimiento(fecha_texto):
            return Response("Fecha inválida.", status=400)
        seleccion = [item for item in movimientos if item.get("fecha") == fecha_texto]
        mensaje = "No hay movimientos registrados en esta fecha."
    else:
        ciclos = opciones_ciclos(movimientos)
        if ciclo not in {item["valor"] for item in ciclos}:
            ciclo = ciclos[0]["valor"] if ciclos else clave_ciclo(fecha_hoy_chile(), movimientos)
        seleccion = filtrar_movimientos_resumen(movimientos_de_ciclo(movimientos, ciclo)[0], busqueda, tipo)
        mensaje = "No hay movimientos que coincidan con la búsqueda."
    filas = preparar_filas_resumen(seleccion, leer_deudas(), movimientos)
    html = app.jinja_env.get_template("_resumen_filas_movimientos.html").render(
        movimientos_filtrados=filas, ciclo_seleccionado=ciclo, busqueda=busqueda,
        filtro_tipo=tipo, mensaje_sin_movimientos=mensaje,
    )
    return Response(html, mimetype="text/html", headers={"X-Movimientos-Count": str(len(filas)), "Cache-Control": "no-store"})


@app.route("/resumen")
def resumen():
    todos_movimientos = leer_movimientos()
    ciclos = opciones_ciclos(todos_movimientos)
    ciclo_seleccionado = request.args.get("ciclo") or clave_ciclo(fecha_hoy_chile(), todos_movimientos)
    if ciclos and ciclo_seleccionado not in {item["valor"] for item in ciclos}:
        ciclo_seleccionado = ciclos[0]["valor"]
    ciclo_etiqueta = next(
        (item["etiqueta"] for item in ciclos if item["valor"] == ciclo_seleccionado),
        etiqueta_ciclo(ciclo_seleccionado),
    )
    ciclo_tiene_informacion = next(
        (
            item["tiene_informacion"]
            for item in ciclos
            if item["valor"] == ciclo_seleccionado
        ),
        True,
    )
    movimientos, periodo_inicio, periodo_fin = movimientos_de_ciclo(
        todos_movimientos, ciclo_seleccionado
    )
    busqueda = request.args.get("q", "").strip()
    filtro_tipo = request.args.get("tipo", "Todos")
    agregar_rapido = request.args.get("agregar") == "1"
    fecha_agregar = request.args.get("agregar_fecha", "").strip() or fecha_hoy_chile().isoformat()
    if not fecha_movimiento(fecha_agregar):
        fecha_agregar = fecha_hoy_chile().isoformat()
    semanas, _, _ = calcular_semanas_restantes(fecha_hoy_chile(), periodo_fin)
    deudas_actuales = leer_deudas()
    descuentos_compartidos = descuentos_compras_compartidas(deudas_actuales)
    subgastos_agrupados = subgastos_por_movimiento()
    ingresos = sum(item["monto"] for item in movimientos if item["tipo"] == "Ingreso")
    gastos = sum(
        monto_efectivo_movimiento(item, descuentos_compartidos, subgastos_agrupados)
        for item in movimientos
        if item["tipo"] == "Gasto"
    )
    gastos += sum(
        total_detalles_movimiento(item, subgastos_agrupados)
        for item in movimientos
        if item.get("tipo") == "Ahorro"
        and item.get("categoria", "").strip().lower() == CATEGORIA_AHORRO_FLEXIBLE.lower()
    )
    ahorros = sum(
        monto_ahorro_neto(item, subgastos_agrupados)
        for item in movimientos
        if item["tipo"] == "Ahorro"
    )
    flujo_cuentas = flujo_cuentas_por_cobrar(movimientos)
    disponible = ingresos - gastos - ahorros + flujo_cuentas
    cuota_semanal = disponible / semanas if semanas > 0 else 0
    es_ciclo_actual = ciclo_seleccionado == clave_ciclo(fecha_hoy_chile(), todos_movimientos)
    liquidez = liquidez_actual_cuentas(todos_movimientos, subgastos_agrupados) if es_ciclo_actual else None
    totales = totales_efectivos_por_categoria(
        movimientos, descuentos_compartidos, subgastos_agrupados
    )
    indice_ciclo = next(
        (indice for indice, ciclo in enumerate(ciclos) if ciclo["valor"] == ciclo_seleccionado),
        -1,
    )
    ciclo_anterior = ciclos[indice_ciclo + 1] if 0 <= indice_ciclo < len(ciclos) - 1 else None
    movimientos_anteriores = (
        movimientos_de_ciclo(todos_movimientos, ciclo_anterior["valor"])[0]
        if ciclo_anterior
        else []
    )
    totales_anteriores = totales_efectivos_por_categoria(
        movimientos_anteriores, descuentos_compartidos, subgastos_agrupados
    )
    claves_categorias = set(totales) | set(totales_anteriores)
    por_categoria = [
        {
            "tipo": tipo,
            "categoria": categoria,
            "monto": totales.get((tipo, categoria), 0),
            "variacion": (
                totales.get((tipo, categoria), 0)
                - totales_anteriores.get((tipo, categoria), 0)
                if ciclo_anterior
                else None
            ),
        }
        for tipo, categoria in claves_categorias
    ]
    por_categoria.sort(key=lambda item: (item["tipo"], -item["monto"]))

    gastos_por_categoria_base = [
        item for item in por_categoria if item["tipo"] == "Gasto" and item["monto"] > 0
    ]
    gastos_por_categoria = gastos_por_categoria_base[:7]
    otros_gastos = gastos_por_categoria_base[7:]
    otros_gastos_detalle = [
        {"categoria": item["categoria"], "monto": item["monto"]}
        for item in otros_gastos
    ]
    if otros_gastos:
        gastos_por_categoria.append(
            {
                "tipo": "Gasto",
                "categoria": "Otros",
                "monto": sum(item["monto"] for item in otros_gastos),
            }
        )
    gastos_por_categoria, torta_gastos, total_gastos_categoria = preparar_segmentos(
        gastos_por_categoria
    )

    deuda = sum(
        monto_efectivo_movimiento(item, descuentos_compartidos, subgastos_agrupados)
        for item in movimientos
        if item.get("tipo") == "Gasto" and "deuda" in (item.get("categoria") or "").lower()
    )
    costos_sin_deuda = max(gastos - deuda, 0)
    disponible_ingresos = max(disponible, 0)
    distribucion_ingresos = [
        {"categoria": "Gastos", "monto": costos_sin_deuda, "color": "#1f6feb"},
        {"categoria": "Deuda", "monto": deuda, "color": "#c2410c"},
        {"categoria": "Ahorro", "monto": ahorros, "color": "#7c3aed"},
        {"categoria": "Préstamos otorgados netos", "monto": max(-flujo_cuentas, 0), "color": "#4669b2"},
        {"categoria": "Remanente presupuestario", "monto": disponible_ingresos, "color": "#15803d"},
    ]
    distribucion_ingresos = [item for item in distribucion_ingresos if item["monto"] > 0]
    distribucion_ingresos, torta_ingresos, total_distribucion_ingresos = preparar_segmentos(
        distribucion_ingresos
    )

    gastos_variables = datos_gastos_variables(
        {
            "periodo_inicio": periodo_inicio,
            "periodo_fin": periodo_fin,
            "fecha_calculo": min(fecha_hoy_chile(), periodo_fin),
            "movimientos": movimientos,
        },
        request.args.get("gastos_vista", "diaria"),
    )
    if agregar_rapido:
        seleccion = [item for item in todos_movimientos if item.get("fecha") == fecha_agregar]
    else:
        seleccion = filtrar_movimientos_resumen(movimientos, busqueda, filtro_tipo)
    movimientos_filtrados = preparar_filas_resumen(seleccion, deudas_actuales, todos_movimientos)

    return render_template(
        "resumen.html",
        ingresos=ingresos,
        total_devoluciones=sum(item["monto"] for item in movimientos if es_devolucion(item)),
        cuentas_por_cobrar=saldo_cuentas_por_cobrar(deudas_actuales),
        flujo_cuentas=flujo_cuentas,
        gastos=gastos,
        ahorros=ahorros,
        balance=ingresos - gastos,
        disponible=disponible,
        liquidez=liquidez,
        cuota_semanal=cuota_semanal,
        periodo_inicio=periodo_inicio,
        periodo_fin=periodo_fin,
        ciclos=ciclos,
        ciclo_seleccionado=ciclo_seleccionado,
        ciclo_etiqueta=ciclo_etiqueta,
        ciclo_tiene_informacion=ciclo_tiene_informacion,
        por_categoria=por_categoria,
        gastos_por_categoria=gastos_por_categoria,
        otros_gastos=otros_gastos_detalle,
        torta_gastos=torta_gastos,
        total_gastos_categoria=total_gastos_categoria,
        distribucion_ingresos=distribucion_ingresos,
        torta_ingresos=torta_ingresos,
        total_distribucion_ingresos=total_distribucion_ingresos,
        movimientos=movimientos,
        movimientos_filtrados=movimientos_filtrados,
        mensaje_sin_movimientos=("No hay movimientos registrados en esta fecha." if agregar_rapido else "No hay movimientos que coincidan con la búsqueda."),
        busqueda=busqueda,
        filtro_tipo=filtro_tipo,
        agregar_rapido=agregar_rapido,
        fecha_agregar=fecha_agregar,
        gastos_variables=gastos_variables,
        ciclo_anterior_etiqueta=(ciclo_anterior["etiqueta"] if ciclo_anterior else "Sin ciclo anterior"),
        fecha_hoy_chile=fecha_hoy_chile().isoformat(),
        ahorros_acumulados_categoria=ahorros_acumulados_por_categoria(
            todos_movimientos, subgastos_agrupados
        ),
    )


@app.route("/resumen/exportar.xlsx")
def exportar_movimientos_ciclo():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment

    todos_movimientos = leer_movimientos()
    ciclo = request.args.get("ciclo", "").strip()
    ciclos_validos = {item["valor"] for item in opciones_ciclos(todos_movimientos)}
    if ciclo not in ciclos_validos:
        ciclo = clave_ciclo(fecha_hoy_chile(), todos_movimientos)
    movimientos, inicio, fin = movimientos_de_ciclo(todos_movimientos, ciclo)

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Movimientos"
    encabezados = ["Fecha", "Tipo", "Categoría", "Descripción", "Monto", "Cuenta", "Desglose asociado"]
    hoja.append(encabezados)
    for celda in hoja[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="1F6FEB")

    todos_detalles = leer_subgastos_efectivo()
    detalles_por_ticket = {}
    for detalle in todos_detalles:
        detalles_por_ticket.setdefault(detalle.get("ticket_movimiento", ""), []).append(detalle)

    for item in sorted(movimientos, key=lambda movimiento: movimiento.get("fecha", "")):
        fecha = fecha_movimiento(item.get("fecha", ""))
        hoja.append(
            [
                fecha,
                item.get("tipo", ""),
                item.get("categoria", "") or CATEGORIA_SIN_ASIGNAR,
                item.get("descripcion", ""),
                float(item.get("monto") or 0),
                cuenta_para_exportar(item),
                "\n".join(
                    f"{fecha_corta(detalle.get('fecha') or item.get('fecha'))} · {detalle.get('categoria') or 'Sin categoría'} · {detalle.get('descripcion') or 'Sin descripción'} · {moneda(float(detalle.get('monto') or 0))}"
                    for detalle in detalles_por_ticket.get(item.get("ticket_movimiento"), [])
                ),
            ]
        )
    for celda in hoja["A"][1:]:
        celda.number_format = "dd-mm-yyyy"
    for celda in hoja["E"][1:]:
        celda.number_format = '$' + '#,##0.00'
    for celda in hoja["G"][1:]:
        celda.alignment = Alignment(wrap_text=True, vertical="top")
        if celda.value:
            hoja.row_dimensions[celda.row].height = min(180, 18 * (str(celda.value).count("\n") + 1))
    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = hoja.dimensions
    for columna, ancho in {"A": 14, "B": 14, "C": 24, "D": 38, "E": 18, "F": 20, "G": 72}.items():
        hoja.column_dimensions[columna].width = ancho

    movimientos_por_ticket = {
        item.get("ticket_movimiento"): item
        for item in movimientos
        if item.get("ticket_movimiento")
    }

    hoja_flexible = libro.create_sheet("Ahorro flexible")
    encabezados_flexible = [
        "Fecha del ahorro", "Fecha del retiro", "Ahorro original", "Monto ahorrado",
        "Categoría del retiro", "Descripción del retiro", "Monto retirado", "Saldo restante", "Cuenta del ahorro original",
    ]
    hoja_flexible.append(encabezados_flexible)
    for celda in hoja_flexible[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="7C3AED")
    for movimiento in movimientos:
        if not (
            movimiento.get("tipo") == "Ahorro"
            and movimiento.get("categoria", "").strip().lower()
            == CATEGORIA_AHORRO_FLEXIBLE.lower()
        ):
            continue
        detalles = detalles_por_ticket.get(movimiento.get("ticket_movimiento", ""), [])
        saldo_restante = monto_ahorro_neto(movimiento, detalles_por_ticket)
        for detalle in detalles:
            hoja_flexible.append(
                [
                    fecha_movimiento(movimiento.get("fecha", "")),
                    fecha_movimiento(detalle.get("fecha", ""))
                    or fecha_movimiento(movimiento.get("fecha", "")),
                    movimiento.get("descripcion", "") or CATEGORIA_AHORRO_FLEXIBLE,
                    float(movimiento.get("monto") or 0),
                    detalle.get("categoria", ""),
                    detalle.get("descripcion", ""),
                    float(detalle.get("monto") or 0),
                    saldo_restante,
                    cuenta_para_exportar(movimiento),
                ]
            )
    for columna in ("A", "B"):
        for celda in hoja_flexible[columna][1:]:
            celda.number_format = "dd-mm-yyyy"
    for columna in ("D", "G", "H"):
        for celda in hoja_flexible[columna][1:]:
            celda.number_format = '$' + '#,##0.00'
    hoja_flexible.freeze_panes = "A2"
    hoja_flexible.auto_filter.ref = hoja_flexible.dimensions
    for columna, ancho in {
        "A": 18, "B": 16, "C": 30, "D": 18,
        "E": 24, "F": 34, "G": 18, "H": 18, "I": 26,
    }.items():
        hoja_flexible.column_dimensions[columna].width = ancho

    hoja_compartidas = libro.create_sheet("Compras compartidas")
    encabezados_compartidas = [
        "Fecha del gasto", "Gasto asociado", "Categoría", "Monto original",
        "Persona", "Monto por cobrar", "Estado", "Fecha de pago", "Monto descontado", "Cuenta del gasto original", "Cuenta del aporte recibido",
    ]
    hoja_compartidas.append(encabezados_compartidas)
    for celda in hoja_compartidas[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="C2410C")
    for deuda in leer_deudas():
        if not es_reembolso_de_gasto(deuda) or deuda.get("estado") != "Pagada":
            continue
        movimiento = movimientos_por_ticket.get(deuda.get("ticket_gasto_asociado"))
        if not movimiento:
            continue
        monto_descontado = (
            float(deuda.get("monto") or 0)
            if deuda.get("estado") == "Pagada"
            else monto_cuota(deuda) * int(deuda.get("cuotas_pagadas") or 0)
            if deuda.get("modalidad") == "Cuotas"
            else 0
        )
        hoja_compartidas.append(
            [
                fecha_movimiento(movimiento.get("fecha", "")),
                movimiento.get("descripcion", "") or "Sin descripción",
                movimiento.get("categoria", "") or CATEGORIA_SIN_ASIGNAR,
                float(movimiento.get("monto") or 0),
                deuda.get("persona", ""),
                float(deuda.get("monto") or 0),
                deuda.get("estado", ""),
                fecha_movimiento(deuda.get("fecha_pago", "")),
                monto_descontado,
                cuenta_para_exportar(movimiento),
                " · ".join(f"{m.get('cuenta') or 'Pendiente'}: {moneda(m['monto'])}"
                            for m in todos_movimientos if m.get("ticket_deuda") == deuda.get("ticket_deuda")
                            and m.get("origen_deuda") == "aporte_cuenta"),
            ]
        )
    for columna in ("A", "H"):
        for celda in hoja_compartidas[columna][1:]:
            celda.number_format = "dd-mm-yyyy"
    for columna in ("D", "F", "I"):
        for celda in hoja_compartidas[columna][1:]:
            celda.number_format = '$' + '#,##0.00'
    hoja_compartidas.freeze_panes = "A2"
    hoja_compartidas.auto_filter.ref = hoja_compartidas.dimensions
    for columna, ancho in {
        "A": 16, "B": 30, "C": 22, "D": 18, "E": 22,
        "F": 18, "G": 14, "H": 16, "I": 18, "J": 26, "K": 30,
    }.items():
        hoja_compartidas.column_dimensions[columna].width = ancho

    salida = BytesIO()
    libro.save(salida)
    salida.seek(0)
    nombre = f"movimientos_{fecha_corta(inicio)}_{fecha_corta(fin)}.xlsx"
    return send_file(
        salida,
        as_attachment=True,
        download_name=nombre,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


if __name__ == "__main__":
    asegurar_csv()
    app.run(debug=True)


