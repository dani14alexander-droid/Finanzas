import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import app as finanzas


class ReembolsosDeGastoTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(finanzas, "usar_base_datos", return_value=False))
        for key, value in vars(finanzas).copy().items():
            if isinstance(value, Path) and value.parent == finanzas.DATA_DIR:
                stack.enter_context(patch.object(finanzas, key, root / value.name))
        stack.enter_context(patch.object(finanzas, "DATA_DIR", root))
        self.client = finanzas.app.test_client()
        self.fecha = finanzas.fecha_hoy_chile().isoformat()
        self.client.post("/agregar/gasto", data={
            "fecha": self.fecha, "categoria": "Regalos", "descripcion": "Compra de prueba", "monto": "10000",
        })
        self.gasto = next(x for x in finanzas.gastos_asociables() if x["descripcion"] == "Compra de prueba")
        self.form = {
            "tipo": "Me deben", "persona": "Persona de prueba", "categoria": "Adelanto",
            "fecha": self.fecha, "descripcion": "Reembolso", "monto": "3000",
        }

    def disponible(self):
        return finanzas.calcular_dashboard()["disponible"]

    def vinculo(self):
        return {"gasto_ya_registrado": "1", "gasto_asociado_id": str(self.gasto["id"])}

    def test_vincular_y_cobrar_un_abono(self):
        disponible = self.disponible()
        self.assertIn("El gasto ya está registrado", self.client.get("/deudas").get_data(as_text=True))
        self.assertEqual(self.client.post("/deudas", data=self.form | self.vinculo()).status_code, 302)
        deuda, = finanzas.leer_deudas()
        self.assertEqual(deuda["ticket_gasto_asociado"], self.gasto["ticket_movimiento"])
        self.assertEqual(self.disponible(), disponible)
        self.assertEqual(finanzas.saldo_cuentas_por_cobrar([deuda]), 3000)
        self.assertEqual(self.client.post("/deudas/pagar/0", data={
            "fecha_pago": self.fecha, "monto_pago": "1000",
        }).status_code, 302)
        self.assertEqual(self.disponible(), disponible + 1000)
        self.assertEqual(finanzas.saldo_cuentas_por_cobrar(finanzas.leer_deudas()), 2000)
        self.assertEqual(self.client.post("/deudas/editar/0", data=self.form).status_code, 400)
        self.assertEqual(self.client.post("/deudas/editar/0", data=self.form | self.vinculo()).status_code, 302)
        self.assertEqual(self.disponible(), disponible + 1000)

    def test_compra_compartida_solo_al_pagar_todos_los_reembolsos(self):
        base = self.disponible()
        for persona in ("Primera persona", "Segunda persona"):
            self.assertEqual(self.client.post("/deudas", data=self.form | self.vinculo() | {
                "persona": persona, "categoria": "Compra compartida",
            }).status_code, 302)

        def resumen():
            return self.client.get("/resumen/movimientos-fecha", query_string={
                "fecha": self.fecha,
            }).get_data(as_text=True)

        self.assertEqual([d["categoria"] for d in finanzas.leer_deudas()], ["Cuenta por cobrar"] * 2)
        self.assertIn("Reembolso pendiente", resumen())
        self.assertNotIn("Compra compartida", resumen())
        for deuda_id, importe in ((0, "1000"), (0, "2000"), (1, "3000")):
            self.assertEqual(self.client.post(f"/deudas/pagar/{deuda_id}", data={
                "fecha_pago": self.fecha, "monto_pago": importe,
            }).status_code, 302)
            deudas = finanzas.leer_deudas()
            for deuda in deudas:
                self.assertEqual(deuda["categoria"],
                                 "Compra compartida" if deuda["estado"] == "Pagada" else "Cuenta por cobrar")
            self.assertEqual("Compra compartida" in resumen(), all(d["estado"] == "Pagada" for d in deudas))
        self.assertNotIn("Reembolso pendiente", resumen())
        self.assertEqual(self.disponible(), base + 6000)
        self.assertEqual(len(finanzas.leer_movimientos()), 1)

    def test_prestamo_normal_y_conversion_de_adelanto_pendiente(self):
        disponible = self.disponible()
        self.assertEqual(self.client.post("/deudas", data=self.form).status_code, 302)
        self.assertEqual(self.disponible(), disponible - 3000)
        self.assertEqual(self.client.post("/deudas/editar/0", data=self.form | self.vinculo()).status_code, 302)
        self.assertEqual(self.disponible(), disponible)
        self.assertEqual(finanzas.saldo_cuentas_por_cobrar(finanzas.leer_deudas()), 3000)

    def test_no_guarda_un_reembolso_con_gasto_invalido(self):
        self.assertEqual(self.client.post("/deudas", data=self.form | {
            "gasto_ya_registrado": "1", "gasto_asociado_id": "-1",
        }).status_code, 400)
        self.assertEqual(finanzas.leer_deudas(), [])


if __name__ == "__main__":
    unittest.main()
