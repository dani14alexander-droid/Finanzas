import unittest

from cuentas import calcular_saldos_cuentas


class CuentasTest(unittest.TestCase):
    def test_saldos_desde_inicio_y_pendientes(self):
        movimientos = [
            {"fecha": "2026-11-26", "tipo": "Ingreso", "monto": 999, "cuenta": "Efectivo"},
            {"fecha": "2026-11-27", "tipo": "Ingreso", "monto": 100000, "cuenta": "Banco de Chile"},
            {"fecha": "2026-12-01", "tipo": "Gasto", "monto": 20000, "cuenta": "CMR"},
            {"fecha": "2026-12-02", "tipo": "Gasto", "monto": 5000, "cuenta": "Efectivo"},
            {"fecha": "2026-12-03", "tipo": "Gasto", "monto": 5000, "cuenta": "No aplica"},
            {"fecha": "2026-12-04", "tipo": "Gasto", "monto": 5000, "cuenta": ""},
        ]
        traspasos = [
            {"fecha": "2026-12-01", "origen": "Banco de Chile", "destino": "Efectivo", "monto": 10000},
            {"fecha": "2026-12-03", "origen": "Banco de Chile", "destino": "CMR", "monto": 12000},
        ]
        saldos, disponible, pendientes = calcular_saldos_cuentas({}, movimientos, traspasos, "2026-12-29")
        self.assertEqual(saldos, {"Banco de Chile": 78000, "Mercado Pago": 0, "Efectivo": 5000, "CMR": 8000})
        self.assertEqual(disponible, 83000)
        self.assertEqual(len(pendientes), 1)

    def test_saldo_inicial_y_movimientos_futuros(self):
        movimientos = [{"fecha": "2027-01-01", "tipo": "Gasto", "monto": 20, "cuenta": "Mercado Pago"}]
        saldos, disponible, pendientes = calcular_saldos_cuentas({"Mercado Pago": 50, "CMR": 10}, movimientos, [], "2026-12-29")
        self.assertEqual(saldos["Mercado Pago"], 50)
        self.assertEqual(saldos["CMR"], 10)
        self.assertEqual(disponible, 50)
        self.assertFalse(pendientes)

    def test_retiro_excluido_y_consumo_en_efectivo(self):
        retiro = {"fecha": "2026-12-01", "tipo": "Gasto", "categoria": "Efectivo", "monto": 20000, "cuenta": "No aplica", "ticket_movimiento": "t1"}
        detalles = {"t1": [{"fecha": "2026-12-02", "monto": 7000}]}
        transferencias = [{"fecha": "2026-12-01", "origen": "Banco de Chile", "destino": "Efectivo", "monto": 20000}]
        saldos, _, _ = calcular_saldos_cuentas({"Banco de Chile": 50000}, [retiro], transferencias, "2026-12-29", detalles)
        self.assertEqual(saldos["Efectivo"], 13000)
        self.assertEqual(saldos["Banco de Chile"], 30000)


if __name__ == "__main__":
    unittest.main()
