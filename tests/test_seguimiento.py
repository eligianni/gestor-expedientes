"""Seguimiento estilo CRM: comunicaciones (con recordatorio si quedan sin responder), contactos de proveedores, ficha del
proveedor y etapas/instancia del expediente para el resumen de la ficha.
"""
from gestor import db, negocio, util
from tests import ayudas, datos_prueba

EX = "EX-2026-11112222- -INSSJP-GESP#INSSJP"


class PruebaComunicaciones(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)
        self.exp = datos_prueba.armar_expediente_efia(self.con)

    def _ok(self, resp):
        self.assertEqual(resp.estado, 200, resp.texto())
        return resp.json()["datos"]

    def _nueva(self, **cambios):
        datos = {"expediente_id": self.exp["id"], "fecha": "2026-11-28", "via": "Mail", "sentido": "RECIBIDA",
                 "con_quien": "Laura (EFIA)", "asunto": "¿Cuándo se paga la FC?", "detalle": "Consulta por el pago.",
                 "requiere_respuesta": True, "plazo_dias": 3}
        datos.update(cambios)
        return self.servidor.post("/api/comunicaciones", datos)

    def test_pendiente_recuerda_y_se_resuelve(self):
        com = self._ok(self._nueva())
        self.assertEqual((com["estado"], com["sap"]), ("PENDIENTE", self.exp["sap"]))
        alertas = negocio.alertas(self.con, hoy=util.fecha_desde_texto("2026-12-01"))
        consulta = [a for a in alertas if a["tipo"] == "comunicacion_sin_responder"]
        self.assertEqual(len(consulta), 1)
        self.assertIn("hace 3 días", consulta[0]["mensaje"])
        self.assertEqual(consulta[0]["expediente_id"], self.exp["id"])
        antes = negocio.alertas(self.con, hoy=util.fecha_desde_texto("2026-11-30"))
        self.assertFalse([a for a in antes if a["tipo"] == "comunicacion_sin_responder"])
        resuelta = self._ok(self.servidor.post("/api/comunicaciones/%d/resolver" % com["id"],
                                               {"version": com["version"], "resolucion": "Se le respondió por mail."}))
        self.assertEqual(resuelta["estado"], "RESUELTA")
        lista = self._ok(self.servidor.get("/api/comunicaciones?expediente=%d" % self.exp["id"]))
        self.assertEqual([c["estado"] for c in lista], ["RESUELTA"])

    def test_anular_pide_motivo_y_queda_registrado(self):
        com = self._ok(self._nueva(requiere_respuesta=False))
        self.assertEqual(com["estado"], "REGISTRADA")
        self.assertEqual(self.servidor.post("/api/comunicaciones/%d/anular" % com["id"],
                                            {"version": com["version"], "motivo": ""}).estado, 400)
        anulada = self._ok(self.servidor.post("/api/comunicaciones/%d/anular" % com["id"],
                                              {"version": com["version"], "motivo": "Cargada en otro expediente"}))
        self.assertEqual((anulada["estado"], anulada["motivo_anulacion"]), ("ANULADA", "Cargada en otro expediente"))
        eventos = self.con.execute("SELECT accion FROM evento WHERE tabla = 'comunicacion'").fetchall()
        self.assertEqual([e[0] for e in eventos], ["ALTA", "ANULACION"])

    def test_validaciones(self):
        self.assertEqual(self._nueva(via="Paloma").estado, 400)
        self.assertEqual(self._nueva(asunto="").estado, 400)
        self.assertEqual(self._nueva(fecha="31/02/2026").estado, 400)
        # Sin expediente: una consulta general de un proveedor.
        general = self._ok(self._nueva(expediente_id=None, sap=self.exp["sap"]))
        self.assertIsNone(general["expediente_id"])

    def test_ficha_del_expediente_trae_etapas_e_instancia(self):
        self._ok(self._nueva())
        exp = self._ok(self.servidor.get("/api/expedientes/%d" % self.exp["id"]))
        self.assertEqual(exp["instancia"]["texto"], "En proceso")
        etapas = {e["clave"]: e["hecha"] for e in exp["etapas"]}
        self.assertTrue(etapas["remitos"] and etapas["factura"])
        self.assertFalse(etapas["caratulacion"])
        self.assertEqual(exp["comunicaciones_pendientes"], 1)
        exp = negocio.tramitar(self.con, exp["id"], exp["version"], "cv_en_firma", {"hecho": True})
        self.assertEqual(exp["instancia"]["texto"], "A la firma")


class PruebaProveedores(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)
        self.exp = datos_prueba.armar_expediente_efia(self.con)

    def test_ficha_con_contactos_expedientes_y_oc(self):
        sap = self.exp["sap"]
        resp = self.servidor.post("/api/proveedores/%s/contactos" % sap,
                                  {"nombre": "Laura Pérez", "cargo": "Cobranzas", "email": "laura@efia.com.ar", "telefono": "11 5555"})
        self.assertEqual(resp.estado, 200, resp.texto())
        contacto = resp.json()["datos"]
        ficha = self.servidor.get("/api/proveedores/%s" % sap).json()["datos"]
        self.assertEqual(ficha["proveedor"]["sap"], sap)
        self.assertEqual([c["nombre"] for c in ficha["contactos"]], ["Laura Pérez"])
        self.assertEqual([e["id"] for e in ficha["expedientes"]], [self.exp["id"]])
        self.assertTrue(ficha["ocs"])
        # Dar de baja un contacto no lo borra.
        resp = self.servidor.put("/api/contactos/%d" % contacto["id"], {"version": contacto["version"], "activo": False})
        self.assertEqual(resp.status if hasattr(resp, "status") else resp.estado, 200)
        self.assertEqual(self.servidor.get("/api/proveedores/%s" % sap).json()["datos"]["contactos"][0]["activo"], 0)
        lista = self.servidor.get("/api/proveedores").json()["datos"]
        fila = next(p for p in lista if p["sap"] == sap)
        self.assertEqual(fila["expedientes_en_curso"], 1)
