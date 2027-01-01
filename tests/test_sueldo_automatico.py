import unittest
from datetime import date
from unittest.mock import patch

import app


def sueldo(fecha, monto=1150000, descripcion="Sueldo"):
    return {"fecha": fecha, "tipo": "Ingreso", "categoria": "Sueldo",
            "descripcion": descripcion, "monto": monto}


class SueldoAutomaticoTest(unittest.TestCase):
    def comprobar(self, movimientos, hoy, esperado):
        with patch.object(app, "leer_movimientos", return_value=movimientos), \
             patch.object(app, "guardar_movimiento", side_effect=movimientos.append) as guardar:
            self.assertEqual(app.asegurar_sueldo_automatico(hoy), esperado)
            self.assertEqual(guardar.call_count, int(esperado))

    def test_pago_anticipado_no_genera_segundo_ciclo(self):
        movimientos = [sueldo("2026-11-27"), sueldo("2026-12-29", 1381066, "Sueldo de diciembre, incluye bonos")]
        self.comprobar(movimientos, date(2026, 12, 30), False)
        self.comprobar(movimientos, date(2026, 12, 31), False)
        self.assertEqual(app.clave_ciclo(date(2026, 12, 31), movimientos), "2026-12-29")
        self.assertEqual(len(movimientos), 2)

    def test_sueldo_fecha_prevista_no_se_duplica(self):
        self.comprobar([sueldo("2026-12-30")], date(2026, 12, 31), False)

    def test_sueldo_posterior_ya_registrado_no_se_duplica(self):
        self.comprobar([sueldo("2026-12-31")], date(2026, 12, 31), False)

    def test_pago_anterior_no_impide_automatizacion_nuevo_mes(self):
        movimientos = [sueldo("2026-11-27")]
        self.comprobar(movimientos, date(2026, 12, 30), True)
        self.assertEqual(movimientos[-1]["fecha"], "2026-12-30")
        self.assertEqual(movimientos[-1]["cuenta"], "Mercado Pago")
        self.comprobar(movimientos, date(2026, 12, 31), False)

    def test_nuevo_sueldo_default_y_explicito(self):
        with patch.object(app, "leer_movimientos", return_value=[]):
            for cuenta, esperada in [("", "Mercado Pago"), ("Banco de Chile", "Banco de Chile"), ("No aplica", "No aplica")]:
                mov = sueldo("2026-12-29")
                mov["cuenta"] = cuenta
                app.preparar_sueldo_nuevo(mov)
                self.assertEqual(mov["cuenta"], esperada)
            otro = dict(sueldo("2026-12-29"), categoria="Venta", descripcion="Venta")
            app.preparar_sueldo_nuevo(otro)
            self.assertNotIn("cuenta", otro)

    def test_nuevo_sueldo_duplicado_rechazado(self):
        with patch.object(app, "leer_movimientos", return_value=[sueldo("2026-12-29")]):
            with self.assertRaisesRegex(ValueError, "Ya existe un sueldo"):
                app.preparar_sueldo_nuevo(sueldo("2026-12-30"))

    def test_formularios_sueldo_y_no_duplicacion(self):
        client = app.app.test_client()
        for ruta in ["/agregar", "/agregar/ingreso", "/agregar/sueldo"]:
            movimientos = []
            with patch.object(app, "leer_movimientos", return_value=movimientos), \
                 patch.object(app, "guardar_movimiento", side_effect=lambda m: movimientos.append(m) or "id"), \
                 patch.object(app, "penultimo_dia_habil_mes", return_value="2026-12-30"), \
                 patch.object(app, "fecha_hoy_chile", return_value=date(2026, 12, 30)):
                data = dict(fecha="2026-12-29", tipo="Ingreso", categoria="Sueldo", descripcion="Sueldo", monto="1000000")
                self.assertEqual(client.post(ruta, data=data).status_code, 302)
                self.assertEqual(movimientos[0]["cuenta"], "Mercado Pago")
                self.assertEqual(client.post(ruta, data=data).status_code, 400)
                self.assertEqual(len(movimientos), 1)
                movimientos.clear()
                data["cuenta"] = "Banco de Chile"
                self.assertEqual(client.post(ruta, data=data).status_code, 302)
                self.assertEqual(movimientos[0]["cuenta"], "Banco de Chile")

    def test_otro_ingreso_no_impide_sueldo(self):
        movimientos = [sueldo("2026-11-27"), {"fecha": "2026-12-15", "tipo":"Ingreso", "categoria":"Otros", "descripcion":"Venta", "monto":500}]
        self.comprobar(movimientos, date(2026, 12, 30), True)

    def test_antes_de_fecha_prevista_no_genera_sueldo(self):
        self.comprobar([sueldo("2026-11-27")], date(2026, 12, 29), False)

    def test_diciembre_anterior_no_bloquea_otro_anio(self):
        self.comprobar([sueldo("2025-12-30")], date(2026, 12, 30), True)


if __name__ == "__main__":
    unittest.main()
