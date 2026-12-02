"""Anotaciones del expediente (solapa al lado del historial): pendientes y recordatorios; las importantes se marcan con «!»."""
from gestor import db
from tests import ayudas, datos_prueba


class PruebaAnotaciones(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)
        self.exp = datos_prueba.armar_expediente_efia(self.con)
        self.ruta = "/api/expedientes/%d/anotaciones" % self.exp["id"]

    def _ok(self, resp):
        self.assertEqual(resp.estado, 200, resp.texto())
        return resp.json()["datos"]

    def _expediente(self):
        return self._ok(self.servidor.get("/api/expedientes/%d" % self.exp["id"]))

    def test_importante_marca_el_expediente_hasta_resolverla(self):
        nota = self._ok(self.servidor.post(self.ruta, {"texto": "Pedir la NC antes de caratular", "importante": True}))
        self._ok(self.servidor.post(self.ruta, {"texto": "Llamar a Laura el lunes"}))
        self.assertEqual((nota["estado"], nota["importante"]), ("ABIERTA", 1))
        exp = self._expediente()
        self.assertEqual((exp["anotaciones_abiertas"], exp["anotaciones_importantes"]), (2, 1))
        fila = next(e for e in self._ok(self.servidor.get("/api/expedientes")) if e["id"] == self.exp["id"])
        self.assertEqual(fila["anotaciones_importantes"], 1)
        # Resolverla la saca del «!»; editarla y reabrirla la vuelve a marcar.
        resuelta = self._ok(self.servidor.put("/api/anotaciones/%d" % nota["id"], {"version": nota["version"], "cambios": {"resuelta": True}}))
        self.assertEqual(resuelta["estado"], "RESUELTA")
        self.assertEqual(self._expediente()["anotaciones_importantes"], 0)
        reabierta = self._ok(self.servidor.put("/api/anotaciones/%d" % nota["id"], {
            "version": resuelta["version"], "cambios": {"resuelta": False, "texto": "Pedir la NC (la mandan el lunes)"}}))
        self.assertEqual((reabierta["estado"], reabierta["texto"]), ("ABIERTA", "Pedir la NC (la mandan el lunes)"))
        self.assertEqual(self._expediente()["anotaciones_importantes"], 1)
        lista = self._ok(self.servidor.get(self.ruta))
        self.assertEqual([a["importante"] for a in lista], [1, 0])  # las importantes primero

    def test_anular_no_borra_y_valida(self):
        self.assertEqual(self.servidor.post(self.ruta, {"texto": " "}).estado, 400)
        nota = self._ok(self.servidor.post(self.ruta, {"texto": "Recordatorio", "importante": True}))
        self.assertEqual(self.servidor.put("/api/anotaciones/%d" % nota["id"], {"version": 99, "cambios": {"texto": "x"}}).estado, 409)
        anulada = self._ok(self.servidor.post("/api/anotaciones/%d/anular" % nota["id"], {"version": nota["version"]}))
        self.assertEqual(anulada["estado"], "ANULADA")
        self.assertEqual(self._expediente()["anotaciones_importantes"], 0)
        self.assertEqual(self._ok(self.servidor.get(self.ruta))[0]["estado"], "ANULADA")
        acciones = [e[0] for e in self.con.execute("SELECT accion FROM evento WHERE tabla = 'anotacion' ORDER BY id")]
        self.assertEqual(acciones, ["ALTA", "ANULACION"])
