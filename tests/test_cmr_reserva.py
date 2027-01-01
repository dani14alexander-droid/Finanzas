import json
import tempfile
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from datetime import date
import app as finanzas
from cuentas import calcular_reserva_creditos, calcular_facturaciones_cmr, calcular_saldos_cuentas, inicio_facturacion, vencimiento_facturacion

class CmrLogicTest(unittest.TestCase):
    def test_fechas_de_corte_y_cambio_de_anio(self):
        for fecha, inicio, vence in [
            ("2026-12-14", "2026-11-15", "2026-12-15"),
            ("2026-12-15", "2026-12-15", "2027-01-15"),
            ("2027-01-14", "2026-12-15", "2027-01-15"),
            ("2027-01-15", "2027-01-15", "2027-02-15"),
            ("2028-02-29", "2028-02-15", "2028-03-15"),
        ]:
            self.assertEqual(inicio_facturacion(fecha).isoformat(), inicio)
            self.assertEqual(vencimiento_facturacion(inicio).isoformat(), vence)

    def test_facturaciones_gastos_creditos_y_pagos(self):
        iniciales = {"CMR": 0, "Mercado Pago": 200000, "Créditos": 0}
        movimientos = [
            {"fecha": "2026-12-14", "cuenta": "CMR", "tipo": "Gasto", "monto": 20000},
            {"fecha": "2026-12-15", "cuenta": "CMR", "tipo": "Gasto", "monto": 40000},
            {"fecha": "2027-01-01", "cuenta": "CMR", "tipo": "Ingreso", "monto": 5000},
            {"fecha": "2027-01-01", "cuenta": "Mercado Pago", "tipo": "Gasto", "monto": 10000},
            {"fecha": "2027-01-01", "cuenta": "", "tipo": "Gasto", "monto": 9000},
            {"fecha": "2027-01-15", "cuenta": "CMR", "tipo": "Gasto", "monto": 50000},
        ]
        traspasos = [
            {"fecha": "2026-12-14", "origen": "Mercado Pago", "destino": "Créditos", "monto": 50000},
            {"fecha": "2026-12-15", "origen": "Mercado Pago", "destino": "CMR", "monto": 20000, "factura_cmr": "2026-11-15"},
            {"fecha": "2027-01-01", "origen": "Créditos", "destino": "Mercado Pago", "monto": 5000},
        ]
        reserva, inicializada, _ = calcular_reserva_creditos(iniciales, traspasos, "2027-01-01")
        self.assertEqual(reserva, 25000)
        self.assertTrue(inicializada)
        r = calcular_facturaciones_cmr(iniciales, movimientos, traspasos, {}, "2027-01-01", reserva)
        self.assertEqual(r["deuda_total"], 35000)
        self.assertEqual(r["actual"]["faltante"], 10000)
        self.assertEqual(r["facturas"][0]["por_pagar"], 0)
        self.assertEqual(r["actual"]["vence"], "2027-01-15")
        saldos, disponible, _ = calcular_saldos_cuentas(iniciales, movimientos, traspasos, "2027-01-01")
        self.assertEqual(saldos["Mercado Pago"], 170000)
        self.assertEqual(disponible - reserva, 145000)

    def test_pagos_anteriores_sin_factura_y_ajustes(self):
        traspasos = [{"fecha": "2026-12-20", "origen": "Mercado Pago", "destino": "CMR", "monto": 2000}]
        f = calcular_facturaciones_cmr({}, [], traspasos, {"2026-12-15": 9000}, "2027-01-01", 5000)
        self.assertEqual(f["sin_factura"], 2000)
        self.assertEqual(f["deuda_total"], 7000)
        self.assertEqual(f["actual"]["faltante"], 4000)
        self.assertEqual(f["faltante_total"], 2000)

class CmrRoutesTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(finanzas, "usar_base_datos", return_value=False))
        stack.enter_context(patch.object(finanzas, "fecha_hoy_chile", return_value=date(2027, 1, 1)))
        for key, value in vars(finanzas).copy().items():
            if isinstance(value, Path) and value.parent == finanzas.DATA_DIR:
                stack.enter_context(patch.object(finanzas, key, root / value.name))
        stack.enter_context(patch.object(finanzas, "DATA_DIR", root))
        self.client = finanzas.app.test_client()

    def test_asignaciones_lote_atomico(self):
        for nombre, cuenta in [("Uno", ""), ("Dos", "CMR"), ("Tres", "Efectivo")]:
            finanzas.guardar_movimiento({"fecha": "2026-12-20", "tipo": "Gasto", "categoria": "Alimento",
                "descripcion": nombre, "monto": 1234, "cuenta": cuenta,
                "periodo_cmr": "2026-11-15" if cuenta == "CMR" else ""})
        antes = finanzas.leer_movimientos()
        cambios = [{"id": i, "cuenta": destino, "huella": finanzas.huella_cuenta_movimiento(antes[i])}
                   for i, destino in [(0, "CMR"), (1, "Mercado Pago")]]
        def enviar(cambios):
            return self.client.post("/cuentas/asignar-lote", data={"cambios":json.dumps(cambios), "q":"Uno", "filtro":""})
        self.assertEqual(enviar([cambios[0], dict(cambios[1], huella="obsoleta")]).status_code, 409)
        self.assertEqual(finanzas.leer_movimientos(), antes)
        self.assertEqual(enviar([cambios[0], dict(cambios[1], cuenta="Inválida")]).status_code, 400)
        self.assertEqual(finanzas.leer_movimientos(), antes)
        self.assertEqual(enviar([cambios[0], cambios[0]]).status_code, 400)
        self.assertEqual(finanzas.leer_movimientos(), antes)
        respuesta = enviar(cambios)
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn("q=Uno", respuesta.location)
        despues = finanzas.leer_movimientos()
        self.assertEqual([m["cuenta"] for m in despues], ["CMR", "Mercado Pago", "Efectivo"])
        self.assertEqual(despues[1]["periodo_cmr"], "")
        self.assertEqual(despues[2], antes[2])
        for original, nuevo in zip(antes, despues):
            for campo in ("fecha", "monto", "descripcion", "categoria", "ticket_movimiento"):
                self.assertEqual(original[campo], nuevo[campo])
        self.assertEqual(enviar(cambios).status_code, 409)
        html = self.client.get("/cuentas").get_data(as_text=True)
        self.assertIn("Guardar cambios", html)
        self.assertIn("Sin cambios pendientes", html)
        self.assertIn("data-id=", html)
        self.assertIn("<b>1</b> movimientos asignados", html)
        self.assertIn("· 1 movimientos</summary>", html)
        self.assertIn("cantidad-resultados", html)

    def test_conciliar_mercado_pago_conserva_historial_y_presupuesto(self):
        finanzas.guardar_movimiento({"fecha":"2026-12-29", "tipo":"Ingreso","categoria":"Sueldo","descripcion":"Sueldo","monto":1000083,"cuenta":"Mercado Pago"})
        iniciales_antes, traspasos_antes = finanzas.leer_datos_cuentas()
        movimientos_antes = finanzas.leer_movimientos()
        operacion = uuid.uuid4().hex
        datos = {"fecha":"2027-01-01","saldo":"880150","nota":"Saldo real informado","operacion":operacion}
        self.assertEqual(self.client.post("/cuentas/conciliar-mp",data=datos).status_code,302)
        self.assertEqual(self.client.post("/cuentas/conciliar-mp",data=datos).status_code,302)
        conciliaciones = finanzas.leer_conciliaciones_mp()
        self.assertEqual(len(conciliaciones),1)
        self.assertEqual(conciliaciones[0]["calculado"],1000083)
        self.assertEqual(finanzas.leer_movimientos(), movimientos_antes)
        self.assertEqual(finanzas.leer_datos_cuentas(), (iniciales_antes, traspasos_antes))
        saldos, disponible, _, vigente, ajuste = finanzas.saldo_mp_conciliado({}, movimientos_antes, [], "2027-01-01", conciliaciones)
        self.assertEqual(saldos["Mercado Pago"],880150)
        self.assertEqual(ajuste,-119933)
        # Corrections before the cut don't duplicate the historical difference.
        mov = movimientos_antes + [{"fecha":"2026-12-31","tipo":"Gasto","monto":1000,"cuenta":"Mercado Pago"}]
        saldos, _, _, _, ajuste = finanzas.saldo_mp_conciliado({},mov,[],"2027-01-02",conciliaciones)
        self.assertEqual(saldos["Mercado Pago"],880150)
        self.assertEqual(ajuste,-118933)
        mov.append({"fecha":"2027-01-02","tipo":"Gasto","monto":2200,"cuenta":"Mercado Pago"})
        saldos, _, _, _, _ = finanzas.saldo_mp_conciliado({},mov,[],"2027-01-02",conciliaciones)
        self.assertEqual(saldos["Mercado Pago"],877950)
        self.assertEqual(self.client.post("/cuentas/conciliar-mp",data=dict(datos,fecha="2027-01-02")).status_code,400)
        self.assertIn("Saldo real informado",self.client.get("/cuentas").get_data(as_text=True))

    def test_panel_resumen_y_cuentas_misma_liquidez(self):
        for fecha, monto, categoria in [("2026-11-27", 1150694, "Sueldo"), ("2026-12-29", 1000083, "Sueldo")]:
            finanzas.guardar_movimiento({"fecha":fecha,"tipo":"Ingreso","categoria":categoria,"descripcion":categoria,"monto":monto,"cuenta":"Mercado Pago"})
        finanzas.guardar_movimiento({"fecha":"2026-12-20","tipo":"Gasto","categoria":"Alimento","descripcion":"Compra","monto":544143,"cuenta":"CMR"})
        finanzas.guardar_movimiento({"fecha":"2026-12-20","tipo":"Ingreso","categoria":"Otros","descripcion":"Efectivo","monto":2000,"cuenta":"Efectivo"})
        self.assertEqual(self.post_reserva("saldo",544519).status_code,302)
        self.assertEqual(self.client.post("/cuentas/conciliar-mp",data={"fecha":"2027-01-01","saldo":"880150","operacion":uuid.uuid4().hex}).status_code,302)
        self.assertEqual(finanzas.liquidez_actual_cuentas()["saldo"],337631)
        for ruta in ["/", "/resumen", "/cuentas"]:
            html=self.client.get(ruta).get_data(as_text=True)
            self.assertIn("$337.631",html,ruta)
        hist=self.client.get("/resumen?ciclo=2026-11-27").get_data(as_text=True)
        self.assertIn("Remanente presupuestario del ciclo", hist)
        self.assertNotIn("Disponible líquido actual",hist)
        self.assertNotIn("$337.631",hist)
        actual=self.client.get("/resumen").get_data(as_text=True)
        self.assertIn("Remanente presupuestario",actual)

    def test_cuentas_orden_fecha_real_descendente_antes_de_paginar(self):
        import re
        for fecha, nombre, cuenta in [("2026-12-31","Primero",""), ("2026-12-01","Antiguo",""), ("2026-12-31","Empate reciente","Mercado Pago"), ("2026-12-15","Medio","")]:
            finanzas.guardar_movimiento({"fecha":fecha,"tipo":"Gasto","categoria":"Alimento","descripcion":nombre,"monto":100,"cuenta":cuenta})
        antes = finanzas.leer_movimientos()
        html = self.client.get("/cuentas").get_data(as_text=True)
        tabla = html.split('id="filas-cuentas"',1)[1].split("</tbody>",1)[0]
        ids = re.findall(r'data-id="(\d+)"', tabla)
        self.assertEqual(ids, ["2","0","3","1"])
        self.assertEqual(finanzas.leer_movimientos(),antes)
        self.assertIn('data-paginate="asignación de movimientos"',tabla)

    def test_descargas_cuenta_y_desglose_sin_hoja_efectivo(self):
        from io import BytesIO
        from openpyxl import load_workbook
        finanzas.guardar_movimiento({"fecha":"2026-12-29","tipo":"Ingreso","categoria":"Sueldo","descripcion":"Sueldo","monto":1000000,"cuenta":"Mercado Pago"})
        for nombre, cuenta in [("Compra tarjeta","CMR"),("Otro pendiente",""),("Excluir","No aplica"),("Efectivo diario","Efectivo")]:
            ticket=finanzas.guardar_movimiento({"fecha":"2026-12-31","tipo":"Gasto","categoria":"Efectivo" if cuenta=="Efectivo" else "Alimento","descripcion":nombre,"monto":10000,"cuenta":cuenta})
            if cuenta == "Efectivo":
                finanzas.escribir_subgastos_movimiento(ticket,[{"fecha":"2026-12-31","categoria":"Transporte","descripcion":"Bip","monto":2000}])
        antes = finanzas.leer_movimientos()
        respuesta = self.client.get("/resumen/exportar.xlsx?ciclo=2026-12-29")
        self.assertEqual(respuesta.status_code,200)
        libro = load_workbook(BytesIO(respuesta.data))
        self.assertEqual(libro.sheetnames,["Movimientos","Ahorro flexible","Compras compartidas"])
        hoja = libro["Movimientos"]
        filas = list(hoja.values)
        self.assertEqual(filas[0],("Fecha","Tipo","Categoría","Descripción","Monto","Cuenta","Desglose asociado"))
        por_desc={r[3]:r for r in filas[1:]}
        self.assertEqual([por_desc[n][5] for n in ("Sueldo","Compra tarjeta","Otro pendiente","Excluir","Efectivo diario")],["Mercado Pago","CMR","Pendiente","No aplica","Efectivo"])
        self.assertEqual(por_desc["Efectivo diario"][4],10000)
        self.assertIn("Bip · $2.000",por_desc["Efectivo diario"][6])
        self.assertEqual(hoja.auto_filter.ref,"A1:G6")
        self.assertIn("Cuenta del ahorro original",list(libro["Ahorro flexible"].values)[0])
        self.assertIn("Cuenta del gasto original",list(libro["Compras compartidas"].values)[0])
        self.assertEqual(finanzas.leer_movimientos(),antes)
        reglas=[{"descripcion":"Monitor","categoria":"Deuda","tipo":"Gasto","dia_mes":1,"monto":21265.0,"cuenta":"CMR","ultimo_confirmado":""},
                {"descripcion":"Otro","categoria":"Alimento","tipo":"Gasto","dia_mes":1,"monto":100.0,"cuenta":"","ultimo_confirmado":""}]
        with patch.object(finanzas,"sincronizar_automatizaciones_confirmadas",return_value=reglas):
            csv = self.client.get("/gastos-fijos/descargar").get_data(as_text=True)
        self.assertIn("Estado;Cuenta",csv)
        self.assertIn("21265;Pendiente;CMR",csv)
        self.assertIn("100;Pendiente;Pendiente",csv)

    def test_compra_compartida_aporte_efectivo_sin_doble_presupuesto(self):
        finanzas.guardar_movimiento({"fecha":"2026-12-29","tipo":"Ingreso","categoria":"Sueldo","descripcion":"Sueldo","monto":1000000,"cuenta":"Mercado Pago"})
        finanzas.guardar_movimiento({"fecha":"2026-12-31","tipo":"Gasto","categoria":"Alimento","descripcion":"Pan","monto":720,"cuenta":"Mercado Pago"})
        iniciales={"Mercado Pago":0,"CMR":0}
        transferencias=[{"id":"pan-viejo","fecha":"2026-12-31","origen":"Mercado Pago","destino":"Efectivo","monto":2000}]
        finanzas.escribir_datos_cuentas_local(iniciales,transferencias)
        saldo_original=calcular_saldos_cuentas(iniciales,finanzas.leer_movimientos(),transferencias,"2027-01-01")[0]
        presupuesto_original=finanzas.calcular_dashboard()["disponible"]
        self.assertEqual(self.client.post("/editar/1",data={"fecha":"2026-12-31","tipo":"Gasto","categoria":"Alimento","descripcion":"15 panes","monto":"2720","cuenta":"Mercado Pago"}).status_code,302)
        self.assertEqual(self.client.post("/deudas",data={"fecha":"2026-12-31","tipo":"Me deben","persona":"Papás","categoria":"Compra compartida","descripcion":"Aporte para 15 panes","monto":"2000","gasto_ya_registrado":"1","gasto_asociado_id":"1"}).status_code,302)
        pago={"fecha_pago":"2026-12-31","monto_pago":"2000","cuenta_abono":"Efectivo"}
        self.assertEqual(self.client.post("/deudas/pagar/0",data=pago).status_code,302)
        self.assertEqual(self.client.post("/deudas/pagar/0",data=pago).status_code,302)
        self.assertEqual(self.client.post("/cuentas/traspaso/pan-viejo/eliminar").status_code,302)
        actuales=finanzas.leer_movimientos()
        self.assertEqual(len(actuales),3)
        gastos=[m for m in actuales if m["tipo"]=="Gasto"]
        self.assertEqual(gastos[0]["monto"],2720)
        aporte=next(m for m in actuales if m["origen_deuda"]=="aporte_cuenta")
        self.assertEqual((aporte["monto"],aporte["cuenta"]),(2000,"Efectivo"))
        self.assertEqual(finanzas.flujo_cuentas_por_cobrar(actuales),0)
        self.assertEqual(finanzas.calcular_dashboard()["disponible"],presupuesto_original)
        self.assertEqual(finanzas.saldo_cuentas_por_cobrar(finanzas.leer_deudas()),0)
        self.assertEqual(finanzas.leer_deudas()[0]["categoria"],"Compra compartida")
        i,t=finanzas.leer_datos_cuentas()
        self.assertEqual(calcular_saldos_cuentas(i,actuales,t,"2027-01-01")[0],saldo_original)
        self.assertIn("Recibido en Efectivo",self.client.get("/editar/1").get_data(as_text=True))

    def post_reserva(self, modo, monto, operacion=None):
        return self.client.post("/cuentas/reserva-creditos", data={
            "modo": modo, "monto": str(monto), "operacion": operacion or uuid.uuid4().hex,
        })

    def test_pantalla_y_pago_integral_no_modifican_presupuesto(self):
        respuesta = self.client.get("/cuentas")
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("Sin informar", respuesta.get_data(as_text=True))
        self.assertIn("Facturación CMR", respuesta.get_data(as_text=True))
        self.client.post("/cuentas/saldo-inicial", data={"cuenta": "Mercado Pago", "saldo": "100000"})
        self.client.post("/agregar/gasto", data={
            "fecha": "2026-12-29", "categoria": "Alimento", "descripcion": "Compra prueba", "monto": "40000", "cuenta": "CMR",
        })
        gastos = finanzas.leer_movimientos()
        base = finanzas.calcular_dashboard()["disponible"]
        self.assertEqual(len(gastos), 1)
        self.assertEqual(gastos[0]["cuenta"], "CMR")
        self.assertEqual(self.post_reserva("saldo", 15000).status_code, 302)
        op = uuid.uuid4().hex
        self.assertEqual(self.post_reserva("apartar", 25000, op).status_code, 302)
        self.assertEqual(self.post_reserva("apartar", 25000, op).status_code, 302)
        i, t = finanzas.leer_datos_cuentas()
        self.assertEqual(calcular_reserva_creditos(i, t, "2027-01-01")[0], 40000)
        self.assertEqual(self.post_reserva("liberar", 41000).status_code, 400)
        html = self.client.get("/cuentas").get_data(as_text=True)
        self.assertIn("Falta reservar para esta facturación", html)
        self.assertIn("$40.000", html)
        p = {"fecha": "2027-01-01", "origen": "Mercado Pago", "destino": "CMR", "monto": "40000", "operacion": uuid.uuid4().hex}
        self.assertEqual(self.client.post("/cuentas/traspaso", data=p).status_code, 400)
        self.assertEqual(self.client.post("/cuentas/traspaso", data=p | {"factura_cmr": "2026-12-15"}).status_code, 302)
        self.assertEqual(self.client.post("/cuentas/traspaso", data=p | {"factura_cmr": "2026-12-15"}).status_code, 302)
        i, t = finanzas.leer_datos_cuentas()
        self.assertEqual(len(t), 3)
        self.assertEqual(calcular_reserva_creditos(i, t, "2027-01-01")[0], 0)
        facturas = calcular_facturaciones_cmr(i, gastos, t, {}, "2027-01-01", 0)
        self.assertEqual(facturas["deuda_total"], 0)
        self.assertEqual(facturas["actual"]["faltante"], 0)
        saldos, _, _ = calcular_saldos_cuentas(i, gastos, t, "2027-01-01")
        self.assertEqual(saldos["Mercado Pago"], 60000)
        self.assertEqual(finanzas.leer_movimientos(), gastos)
        self.assertEqual(finanzas.calcular_dashboard()["disponible"], base)
        self.assertEqual(self.client.get("/cuentas").status_code, 200)

    def test_ajuste_no_crea_movimiento_y_reserva_cero_explicita(self):
        self.assertEqual(self.post_reserva("saldo", 0).status_code, 302)
        iniciales, traspasos = finanzas.leer_datos_cuentas()
        self.assertEqual(calcular_reserva_creditos(iniciales, traspasos, "2027-01-01")[:2], (0, True))
        self.assertEqual(self.client.post("/cuentas/cmr/ajuste", data={"periodo":"2026-12-15", "ajuste":"12000"}).status_code, 302)
        self.assertEqual(self.client.post("/cuentas/cmr/ajuste", data={"periodo":"2026-12-16", "ajuste":"12000"}).status_code, 400)
        self.assertEqual(finanzas.leer_ajustes_facturas_cmr(), {"2026-12-15": 12000})
        self.assertEqual(finanzas.leer_movimientos(), [])
        self.assertEqual(self.client.get("/cuentas").status_code, 200)

    def test_conciliar_saldo_real_y_aumentar_por_compra_nueva(self):
        self.assertEqual(self.client.post("/cuentas/cmr/ajuste", data={
            "periodo": "2026-12-15", "modo": "saldo_real", "ajuste": "100000",
        }).status_code, 302)
        self.assertEqual(finanzas.leer_ajustes_facturas_cmr(), {"2026-12-15": 100000})
        self.client.post("/agregar/gasto", data={
            "fecha": "2027-01-01", "categoria": "Alimento", "descripcion": "Compra nueva", "monto": "40000", "cuenta": "CMR",
        })
        iniciales, traspasos = finanzas.leer_datos_cuentas()
        f = calcular_facturaciones_cmr(iniciales, finanzas.leer_movimientos(), traspasos,
            finanzas.leer_ajustes_facturas_cmr(), "2027-01-01", 0)
        self.assertEqual(f["actual"]["por_pagar"], 140000)
        self.assertEqual(f["actual"]["faltante"], 140000)
        self.assertEqual(len(finanzas.leer_movimientos()), 1)

    def test_confirmacion_cero_no_se_repite_luego_de_apartar(self):
        op = uuid.uuid4().hex
        self.assertEqual(self.post_reserva("saldo", 0, op).status_code, 302)
        self.assertEqual(self.post_reserva("apartar", 5000).status_code, 302)
        self.assertEqual(self.post_reserva("saldo", 0, op).status_code, 302)
        i, t = finanzas.leer_datos_cuentas()
        self.assertEqual(calcular_reserva_creditos(i, t, "2027-01-01")[0], 5000)

    def test_pago_historico_no_reduce_saldo_real_posterior(self):
        self.assertEqual(self.post_reserva("saldo", 40000).status_code, 302)
        pago = {"fecha": "2026-12-20", "origen": "Mercado Pago", "destino": "CMR", "monto": "15000",
                "factura_cmr": "2026-11-15", "operacion": uuid.uuid4().hex}
        self.assertEqual(self.client.post("/cuentas/traspaso", data=pago).status_code, 302)
        i, t = finanzas.leer_datos_cuentas()
        self.assertEqual(calcular_reserva_creditos(i,t,"2027-01-01")[0], 40000)

    def test_reasignar_cargos_mantiene_fecha_monto_presupuesto_y_reserva(self):
        for f, descripcion, monto in (("2026-12-13", "Rey de las Micheladas", "47322"),
                                     ("2026-12-14", "Viña Concha y Toro", "4480")):
            self.assertEqual(self.client.post("/agregar/gasto", data={
                "fecha": f, "categoria": "Alimento", "descripcion": descripcion, "monto": monto, "cuenta": "CMR",
            }).status_code, 302)
        originales = finanzas.leer_movimientos()
        base = finanzas.calcular_dashboard()["disponible"]
        self.assertEqual(self.post_reserva("saldo", 10000).status_code, 302)
        iniciales, traspasos = finanzas.leer_datos_cuentas()
        reserva = calcular_reserva_creditos(iniciales, traspasos, "2027-01-01")[0]
        control = calcular_facturaciones_cmr(iniciales, originales, traspasos, {}, "2027-01-01", reserva)
        self.assertEqual(control["actual"]["por_pagar"], 0)
        self.assertEqual(control["facturas"][0]["por_pagar"], 51802)
        self.assertEqual(control["deuda_total"], 51802)
        html = self.client.get("/cuentas").get_data(as_text=True)
        self.assertIn("Cambiar facturación", html)
        self.assertIn('draggable="true"', html)
        for i in range(2):
            huella = finanzas.huella_cuenta_movimiento(finanzas.leer_movimientos()[i])
            self.assertEqual(self.client.post(f"/cuentas/cmr/movimiento/{i}", data={
                "periodo": "2026-12-15", "huella": huella,
            }).status_code, 302)
            self.assertEqual(self.client.post(f"/cuentas/cmr/movimiento/{i}", data={
                "periodo": "2026-11-15", "huella": huella,
            }).status_code, 409)
        movimientos = finanzas.leer_movimientos()
        self.assertEqual([m["periodo_cmr"] for m in movimientos], ["2026-12-15"] * 2)
        for m, anterior in zip(movimientos, originales):
            self.assertEqual({k:v for k,v in m.items() if k != "periodo_cmr"},
                             {k:v for k,v in anterior.items() if k != "periodo_cmr"})
        control2 = calcular_facturaciones_cmr(iniciales, movimientos, traspasos, {}, "2027-01-01", reserva)
        self.assertEqual(control2["actual"]["por_pagar"], 51802)
        self.assertEqual(control2["actual"]["cubierto"], 10000)
        self.assertEqual(control2["actual"]["faltante"], 41802)
        self.assertEqual(control2["deuda_total"], control["deuda_total"])
        self.assertEqual(control2["facturas"][0]["por_pagar"], 0)
        self.assertEqual(finanzas.leer_datos_cuentas(), (iniciales, traspasos))
        self.assertEqual(finanzas.calcular_dashboard()["disponible"], base)
        html = self.client.get("/cuentas").get_data(as_text=True)
        self.assertIn("Reasignado", html)
        self.assertIn("Automático", html)
        huella = finanzas.huella_cuenta_movimiento(movimientos[1])
        self.assertEqual(self.client.post("/cuentas/cmr/movimiento/1", data={
            "periodo": "", "huella": huella,
        }).status_code, 302)
        fin = finanzas.leer_movimientos()
        self.assertEqual(fin[1]["periodo_cmr"], "")
        control3 = calcular_facturaciones_cmr(iniciales, fin, traspasos, {}, "2027-01-01", reserva)
        self.assertEqual(control3["actual"]["por_pagar"], 47322)
        self.assertEqual(control3["facturas"][0]["por_pagar"], 4480)

    def test_reasignacion_limites_no_cmr_y_creditos(self):
        self.client.post("/agregar/gasto", data={
            "fecha":"2026-12-13","categoria":"Alimento","descripcion":"No CMR","monto":"10000","cuenta":"Mercado Pago",
        })
        self.client.post("/agregar/gasto", data={
            "fecha":"2026-12-13","categoria":"Alimento","descripcion":"CMR","monto":"10000","cuenta":"CMR",
        })
        datos = finanzas.leer_movimientos()
        self.assertEqual(self.client.post("/cuentas/cmr/movimiento/0", data={"periodo":"2026-12-15","huella":finanzas.huella_cuenta_movimiento(datos[0])}).status_code,400)
        for periodo in ("2026-10-15","2026-12-14","2027-01-15","no-fecha"):
            self.assertEqual(self.client.post("/cuentas/cmr/movimiento/1", data={"periodo":periodo,"huella":finanzas.huella_cuenta_movimiento(datos[1])}).status_code,400)
        self.assertEqual(finanzas.leer_movimientos(),datos)
        credito = {"fecha":"2026-12-13","cuenta":"CMR","tipo":"Ingreso","monto":3000,"periodo_cmr":"2026-12-15"}
        f=calcular_facturaciones_cmr({},[credito,datos[1]],[],{},"2027-01-01",0)
        self.assertEqual(f["deuda_total"],7000)
        self.assertEqual(f["facturas"][0]["por_pagar"],10000)
        self.assertEqual(f["actual"]["neto"],-3000)
