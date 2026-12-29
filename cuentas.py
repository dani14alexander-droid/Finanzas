"""Cálculo de saldos de cuentas sin inventar el origen de movimientos."""
from datetime import date

CUENTAS = ("Banco de Chile", "Mercado Pago", "Efectivo", "CMR")
INICIO_CUENTAS = "2026-11-27"
NO_APLICA = "No aplica"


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
        saldos[origen] += monto if origen == "CMR" else -monto
        saldos[destino] += -monto if destino == "CMR" else monto
    disponible = sum(saldos[c] for c in CUENTAS if c != "CMR")
    return saldos, disponible, pendientes
