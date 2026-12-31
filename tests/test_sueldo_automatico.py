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
        self.comprobar(movimientos, date(2026, 12, 31), False)

    def test_otro_ingreso_no_impide_sueldo(self):
        movimientos = [sueldo("2026-11-27"), {"fecha": "2026-12-15", "tipo":"Ingreso", "categoria":"Otros", "descripcion":"Venta", "monto":500}]
        self.comprobar(movimientos, date(2026, 12, 30), True)

    def test_antes_de_fecha_prevista_no_genera_sueldo(self):
        self.comprobar([sueldo("2026-11-27")], date(2026, 12, 29), False)

    def test_diciembre_anterior_no_bloquea_otro_anio(self):
        self.comprobar([sueldo("2025-12-30")], date(2026, 12, 30), True)


if __name__ == "__main__":
    unittest.main()
