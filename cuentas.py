"""Cálculo de saldos de cuentas sin inventar el origen de movimientos."""
from datetime import date, timedelta

CUENTAS = ("Banco de Chile", "Mercado Pago", "Efectivo", "CMR")
INICIO_CUENTAS = "2026-11-27"
NO_APLICA = "No aplica"
RESERVA_CREDITOS = "Créditos"
MERCADO_PAGO = "Mercado Pago"


def calcular_saldos_cuentas(iniciales, movimientos, traspasos, hasta, subgastos=None):
    saldos = {cuenta: float(iniciales.get(cuenta, 0)) for cuenta in CUENTAS}
    pendientes = []
    subgastos = subgastos or {}
    for item in movimientos:
        fecha = item.get("fecha", "")
        if not INICIO_CUENTAS <= fecha <= hasta:
            continue
        cuenta = item.get("cuenta", "")
        if not cuenta:
            pendientes.append(item)
            continue
        if cuenta == NO_APLICA:
            # Un retiro excluido se registra como traspaso; sus consumos en
            # efectivo siguen afectando la cuenta en su fecha de realización.
            if item.get("tipo") == "Gasto" and item.get("categoria", "").strip().casefold() == "efectivo":
                for detalle in subgastos.get(item.get("ticket_movimiento", ""), []):
                    fecha_detalle = detalle.get("fecha") or fecha
                    if INICIO_CUENTAS <= fecha_detalle <= hasta:
                        saldos["Efectivo"] -= float(detalle.get("monto") or 0)
            continue
        if cuenta not in saldos:
            pendientes.append(item)
            continue
        tipo = item.get("tipo", "")
        if tipo in ("Ingreso", "Restitución"):
            signo = 1
        elif tipo in ("Gasto", "Ahorro", "Cuenta por cobrar"):
            signo = -1
        else:
            pendientes.append(item)
            continue
        # CMR representa deuda: una compra aumenta el saldo adeudado.
        if cuenta == "CMR":
            signo = -signo
        saldos[cuenta] += signo * float(item.get("monto") or 0)
    for item in traspasos:
        if not INICIO_CUENTAS <= item["fecha"] <= hasta:
            continue
        monto = float(item["monto"])
        origen, destino = item["origen"], item["destino"]
        # Créditos es un apartado en Mercado Pago, no modifica el saldo total.
        if RESERVA_CREDITOS in (origen, destino):
            continue
        saldos[origen] += monto if origen == "CMR" else -monto
        saldos[destino] += -monto if destino == "CMR" else monto
    disponible = sum(saldos[c] for c in CUENTAS if c != "CMR")
    return saldos, disponible, pendientes


def inicio_facturacion(fecha):
    """Inicio del ciclo de consumos CMR, independiente del período de sueldo."""
    if isinstance(fecha, str):
        fecha = date.fromisoformat(fecha)
    return (fecha if fecha.day >= 15 else fecha.replace(day=1) - timedelta(days=1)).replace(day=15)


def vencimiento_facturacion(inicio):
    """Día 15 siguiente (el día 14 anterior es el último día de compras)."""
    if isinstance(inicio, str):
        inicio = date.fromisoformat(inicio)
    return (inicio.replace(day=28) + timedelta(days=4)).replace(day=15)


def es_traspaso_reserva(item):
    return RESERVA_CREDITOS in (item.get("origen"), item.get("destino"))


def calcular_reserva_creditos(iniciales, traspasos, hasta):
    """Reserva registrada, con abonos, retiros y pagos reales de tarjeta.

    Ordenamos por fecha y orden de registro. Los pagos consumen únicamente
    fondos ya reservados; si se pagan con otra cuenta, liberan esa reserva.
    """
    inicializada = RESERVA_CREDITOS in iniciales
    reserva = float(iniciales.get(RESERVA_CREDITOS, 0))
    historial = []
    # La lectura de BD usa fecha e id descendentes; local conserva inserción.
    # El id sirve en BD; local usa orden de inserción explícito si existe.
    ordenados = sorted(enumerate(traspasos), key=lambda par: (
        par[1]["fecha"], par[1].get("orden", par[1].get("id") if isinstance(par[1].get("id"), int) else par[0])
    ))
    for _, item in ordenados:
        if not INICIO_CUENTAS <= item["fecha"] <= hasta:
            continue
        origen, destino = item["origen"], item["destino"]
        monto = float(item["monto"])
        if es_traspaso_reserva(item) and item.get("reserva_objetivo") is not None:
            objetivo = float(item["reserva_objetivo"])
            delta = objetivo - reserva
            reserva = objetivo
            inicializada = True
        elif destino == RESERVA_CREDITOS:
            reserva += monto
            delta = monto
            inicializada = True
        elif origen == RESERVA_CREDITOS:
            reserva -= monto
            delta = -monto
            inicializada = True
        elif destino == "CMR" and reserva > 0:
            delta = -min(monto, reserva)
            reserva += delta
        else:
            continue
        historial.append({**item, "delta": delta, "reserva_despues": reserva})
    return reserva, inicializada, list(reversed(historial))


def calcular_facturaciones_cmr(iniciales, movimientos, traspasos, ajustes, hasta, reserva):
    hoy = date.fromisoformat(hasta)
    primero = inicio_facturacion(INICIO_CUENTAS)
    actual = inicio_facturacion(hoy)
    facturas = {}
    inicio = primero
    while inicio <= actual:
        vence = vencimiento_facturacion(inicio)
        clave = inicio.isoformat()
        facturas[clave] = {
            "inicio": clave, "fin": (vence - timedelta(days=1)).isoformat(),
            "vence": vence.isoformat(), "registrado": 0., "ajuste": float(ajustes.get(clave, 0)),
            "pagos": 0., "movimientos": [], "abonos": [],
        }
        inicio = vence
    if not facturas:
        return {"facturas": [], "actual": None, "vencidas": 0, "deuda_total": 0, "faltante_total": 0, "sin_factura": 0}
    facturas[primero.isoformat()]["registrado"] += float(iniciales.get("CMR", 0))
    for item in movimientos:
        fecha = item.get("fecha", "")
        if item.get("cuenta") != "CMR" or not INICIO_CUENTAS <= fecha <= hasta:
            continue
        if item.get("tipo") in ("Gasto", "Ahorro", "Cuenta por cobrar"):
            signo = 1
        elif item.get("tipo") in ("Ingreso", "Restitución"):
            signo = -1
        else:
            continue
        automatico = inicio_facturacion(fecha).isoformat()
        override = item.get("periodo_cmr", "")
        periodo = override if override in facturas else automatico
        factura = facturas[periodo]
        importe = signo * float(item.get("monto") or 0)
        factura["registrado"] += importe
        factura["movimientos"].append({**item, "importe_cmr": importe, "cmr_automatico": automatico,
                                     "cmr_periodo": periodo, "cmr_manual": bool(override and override in facturas)})
    sin_factura = 0.
    for item in traspasos:
        fecha = item["fecha"]
        if not INICIO_CUENTAS <= fecha <= hasta or es_traspaso_reserva(item):
            continue
        if item["destino"] == "CMR":
            clave = item.get("factura_cmr", "")
            if clave in facturas:
                factura = facturas[clave]
                factura["pagos"] += float(item["monto"])
                factura["abonos"].append(item)
            else:
                sin_factura += float(item["monto"])
        elif item["origen"] == "CMR":
            factura = facturas[inicio_facturacion(fecha).isoformat()]
            factura["registrado"] += float(item["monto"])
            factura["movimientos"].append({**item, "importe_cmr": float(item["monto"])})
    # Distribuir la reserva primero a las obligaciones más antiguas.
    # Un pago no asignado reduce la deuda total, pero no se imputa a una
    # factura al azar. El usuario conserva control sobre a cuál corresponde.
    reserva_restante = max(0., reserva)
    credito = 0.
    for factura in facturas.values():
        factura["neto"] = factura["registrado"] + factura["ajuste"]
        factura["saldo"] = factura["neto"] - factura["pagos"] - credito
        credito = max(0., -factura["saldo"])
        factura["por_pagar"] = max(0., factura["saldo"])
        factura["cubierto"] = min(reserva_restante, factura["por_pagar"])
        reserva_restante -= factura["cubierto"]
        factura["faltante"] = factura["por_pagar"] - factura["cubierto"]
        factura["estado"] = "En curso" if factura["inicio"] == actual.isoformat() else (
            "Saldo pendiente" if factura["por_pagar"] > 0 else "Sin saldo registrado"
        )
    lista = list(facturas.values())
    deuda_total = sum(f["neto"] - f["pagos"] for f in lista) - sin_factura
    return {
        "facturas": lista, "actual": facturas[actual.isoformat()],
        "deuda_total": deuda_total, "sin_factura": sin_factura,
        "vencidas": sum(f["por_pagar"] for f in lista[:-1]),
        "faltante_total": max(0., deuda_total - max(0., reserva)),
        "reserva_no_asignada": reserva_restante,
    }
