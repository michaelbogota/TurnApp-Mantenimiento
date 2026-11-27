"""Pruebas de la API de TurnApp. Levanta el servidor con una base temporal.

Ejecutar (servidor local, base temporal):
    python3 -m unittest tests.test_api -v
Ejecutar contra el sitio desplegado en AWS (usa correos y fechas unicos por corrida):
    TURNAPP_URL=https://xxxx.lambda-url.us-east-1.on.aws TURNAPP_BARBER_PASSWORD=... \
        python3 -m unittest tests.test_api -v
"""
import json
import os
import random
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8765
REMOTE = bool(os.environ.get("TURNAPP_URL"))
URL = os.environ["TURNAPP_URL"].rstrip("/") if REMOTE else f"http://127.0.0.1:{PORT}"
RUN = secrets.token_hex(3) if REMOTE else ""  # evita choques en una base persistente
BARBER_PW = os.environ.get("TURNAPP_BARBER_PASSWORD", "Demo1234")


def call(method, path, body=None, token=None):
    req = urllib.request.Request(URL + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def new_client(tag):
    email = f"{tag}{RUN}@test.co"
    call("POST", "/api/register", {"name": f"Cliente {tag}", "email": email, "password": "Clave1234"})
    return call("POST", "/api/login", {"email": email, "password": "Clave1234"})[1]["token"]


class HorarioConfigurable(unittest.TestCase):
    """HU-03: el horario de atencion se configura sin tocar el codigo."""

    def setUp(self):
        sys.path.insert(0, ROOT)
        import server
        self.server = server

    def test_horario_por_defecto(self):
        slots = self.server.build_slots(9, 18)
        self.assertEqual((slots[0], slots[-1], len(slots)), ("09:00", "17:30", 18))

    def test_horario_personalizado(self):
        slots = self.server.build_slots(8, 12)
        self.assertEqual((slots[0], slots[-1], len(slots)), ("08:00", "11:30", 8))

    def test_horario_invalido(self):
        for apertura, cierre in ((12, 8), (9, 9), (-1, 10), (9, 25)):
            with self.assertRaises(ValueError):
                self.server.build_slots(apertura, cierre)


class LimpiezaDeSesiones(unittest.TestCase):
    """HU-02: las sesiones vencidas se eliminan y las vigentes se conservan."""

    def test_purga_sesiones_vencidas(self):
        sys.path.insert(0, ROOT)
        import server
        with tempfile.TemporaryDirectory() as tmp:
            server.DB = os.path.join(tmp, "sesiones.db")
            server.init_db()
            with server.db() as c:
                uid = c.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
                c.execute("INSERT INTO sessions VALUES ('vencida', ?, ?)", (uid, time.time() - 10))
                c.execute("INSERT INTO sessions VALUES ('vigente', ?, ?)", (uid, time.time() + 3600))
                self.assertEqual(server.purge_expired_sessions(c), 1)
                restantes = [r["token_hash"] for r in c.execute("SELECT token_hash FROM sessions")]
            self.assertEqual(restantes, ["vigente"])


class TurnAppApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc = cls.tmp = None
        if not REMOTE:
            cls.tmp = tempfile.TemporaryDirectory()
            env = dict(os.environ, TURNAPP_DB=os.path.join(cls.tmp.name, "t.db"), TURNAPP_PORT=str(PORT))
            cls.proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py")], env=env,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                urllib.request.urlopen(URL + "/api/shops")
                break
            except Exception:
                time.sleep(0.2)
        offset = random.randint(3, 28) if REMOTE else 2
        cls.day = (date.today() + timedelta(days=offset)).isoformat()

    @classmethod
    def tearDownClass(cls):
        if cls.proc:
            cls.proc.terminate()
            cls.proc.wait()
            cls.tmp.cleanup()

    def test_01_registro_y_login(self):
        s, _ = call("POST", "/api/register", {"name": "Ana", "email": f"ana{RUN}@test.co", "password": "Clave1234"})
        self.assertEqual(s, 201)
        s, _ = call("POST", "/api/register", {"name": "Ana", "email": f"ana{RUN}@test.co", "password": "Clave1234"})
        self.assertEqual(s, 409)  # correo duplicado
        s, _ = call("POST", "/api/register", {"name": "Bo", "email": "bo@test.co", "password": "corta"})
        self.assertEqual(s, 400)  # contraseña débil
        s, r = call("POST", "/api/login", {"email": f"ana{RUN}@test.co", "password": "Clave1234"})
        self.assertEqual(s, 200)
        self.assertEqual(r["user"]["role"], "cliente")

    def test_02_login_incorrecto_y_bloqueo(self):
        for _ in range(5):
            s, _ = call("POST", "/api/login", {"email": f"ana{RUN}@test.co", "password": "mala"})
            self.assertEqual(s, 401)
        s, _ = call("POST", "/api/login", {"email": f"ana{RUN}@test.co", "password": "Clave1234"})
        self.assertEqual(s, 429)  # bloqueada temporalmente

    def test_03_sin_sesion(self):
        self.assertEqual(call("GET", "/api/turns/mine")[0], 401)
        self.assertEqual(call("POST", "/api/turns", {})[0], 401)

    def test_04_inyeccion_sql_en_login(self):
        s, _ = call("POST", "/api/login", {"email": "' OR '1'='1' --@x.co", "password": "x"})
        self.assertIn(s, (400, 401))

    def test_05_reservar_y_ver(self):
        tk = new_client("reserva")
        s, r = call("POST", "/api/turns", {"barber_id": 1, "service_id": 1, "date": self.day, "time": "10:00"}, tk)
        self.assertEqual(s, 201)
        s, lst = call("GET", "/api/turns/mine", token=tk)
        self.assertEqual((s, len(lst), lst[0]["status"]), (200, 1, "pendiente"))

    def test_06_servicio_de_otra_barberia(self):
        tk = new_client("cruce")
        s, _ = call("POST", "/api/turns", {"barber_id": 1, "service_id": 5, "date": self.day, "time": "11:00"}, tk)
        self.assertEqual(s, 400)

    def test_07_fecha_hora_invalidas(self):
        tk = new_client("fechas")
        ayer = (date.today() - timedelta(days=1)).isoformat()
        for payload in ({"date": ayer, "time": "10:00"}, {"date": self.day, "time": "03:00"},
                        {"date": "2026-13-45", "time": "10:00"}):
            s, _ = call("POST", "/api/turns", {"barber_id": 1, "service_id": 1, **payload}, tk)
            self.assertEqual(s, 400)

    def test_08_doble_reserva_simultanea(self):
        tokens = [new_client(f"carrera{i}") for i in range(6)]
        results = []

        def go(tk):
            results.append(call("POST", "/api/turns", {"barber_id": 2, "service_id": 1, "date": self.day, "time": "14:00"}, tk)[0])

        threads = [threading.Thread(target=go, args=(tk,)) for tk in tokens]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), [201] + [409] * 5)  # solo una reserva gana

    def test_09_cancelar_libera_horario(self):
        tk = new_client("cancela")
        s, r = call("POST", "/api/turns", {"barber_id": 1, "service_id": 1, "date": self.day, "time": "15:00"}, tk)
        self.assertEqual(s, 201)
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/cancel", token=tk)[0], 200)
        slot = [x for x in call("GET", f"/api/slots?barber_id=1&date={self.day}")[1] if x["time"] == "15:00"][0]
        self.assertTrue(slot["available"])

    def test_10_no_cancelar_turno_ajeno(self):
        a, b = new_client("duenio"), new_client("intruso")
        _, r = call("POST", "/api/turns", {"barber_id": 1, "service_id": 1, "date": self.day, "time": "16:00"}, a)
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/cancel", token=b)[0], 404)

    def test_11_limite_de_turnos_activos(self):
        tk = new_client("limite")
        codes = [call("POST", "/api/turns", {"barber_id": 5, "service_id": 9, "date": self.day, "time": h}, tk)[0]
                 for h in ("09:00", "09:30", "10:00", "10:30")]
        self.assertEqual(codes, [201, 201, 201, 409])

    def test_12_panel_barbero_y_permisos(self):
        tk = new_client("paraatender")
        _, r = call("POST", "/api/turns", {"barber_id": 1, "service_id": 1, "date": self.day, "time": "17:00"}, tk)
        self.assertEqual(call("GET", "/api/barber/agenda", token=tk)[0], 403)  # un cliente no ve agenda
        bt = call("POST", "/api/login", {"email": "barbero1@turnapp.test", "password": BARBER_PW})[1]["token"]
        s, agenda = call("GET", f"/api/barber/agenda?date={self.day}", token=bt)
        self.assertEqual(s, 200)
        self.assertTrue(any(t["id"] == r["id"] for t in agenda))
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/status", {"status": "atendido"}, bt)[0], 200)
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/status", {"status": "atendido"}, bt)[0], 409)

    def test_13_barbero_ajeno_no_modifica(self):
        tk = new_client("otrabarberia")
        _, r = call("POST", "/api/turns", {"barber_id": 5, "service_id": 9, "date": self.day, "time": "12:00"}, tk)
        bt = call("POST", "/api/login", {"email": "barbero1@turnapp.test", "password": BARBER_PW})[1]["token"]
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/status", {"status": "atendido"}, bt)[0], 404)

    def test_14_no_path_traversal_ni_json_roto(self):
        req = urllib.request.Request(URL + "/..%2f..%2fserver.py")
        try:
            urllib.request.urlopen(req)
            self.fail("debió rechazar la ruta")
        except urllib.error.HTTPError as e:
            # 404 en el servidor local; 400 si el borde de AWS rechaza la ruta antes de llegar a Lambda
            self.assertIn(e.code, (400, 404))
        req = urllib.request.Request(URL + "/api/login", data=b"{no es json", method="POST")
        try:
            urllib.request.urlopen(req)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)

    def test_15_reprogramar_turno(self):
        tk = new_client("reprograma")
        _, r = call("POST", "/api/turns", {"barber_id": 3, "service_id": 5, "date": self.day, "time": "10:00"}, tk)
        s, _ = call("POST", f"/api/turns/{r['id']}/reschedule", {"date": self.day, "time": "10:30"}, tk)
        self.assertEqual(s, 200)
        slots = {x["time"]: x["available"] for x in call("GET", f"/api/slots?barber_id=3&date={self.day}")[1]}
        self.assertTrue(slots["10:00"])       # el horario anterior queda libre
        self.assertFalse(slots["10:30"])      # el nuevo queda ocupado
        mine = call("GET", "/api/turns/mine", token=tk)[1]
        self.assertEqual(mine[0]["time"], "10:30")

    def test_16_reprogramar_a_horario_ocupado(self):
        a, b = new_client("repro_a"), new_client("repro_b")
        call("POST", "/api/turns", {"barber_id": 3, "service_id": 5, "date": self.day, "time": "12:00"}, b)
        _, r = call("POST", "/api/turns", {"barber_id": 3, "service_id": 5, "date": self.day, "time": "12:30"}, a)
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/reschedule", {"date": self.day, "time": "12:00"}, a)[0], 409)

    def test_17_reprogramar_turno_ajeno_o_invalido(self):
        a, b = new_client("repro_duenio"), new_client("repro_intruso")
        _, r = call("POST", "/api/turns", {"barber_id": 3, "service_id": 5, "date": self.day, "time": "13:00"}, a)
        url = f"/api/turns/{r['id']}/reschedule"
        self.assertEqual(call("POST", url, {"date": self.day, "time": "13:30"}, b)[0], 404)  # turno ajeno
        ayer = (date.today() - timedelta(days=1)).isoformat()
        self.assertEqual(call("POST", url, {"date": ayer, "time": "13:30"}, a)[0], 400)      # fecha pasada
        self.assertEqual(call("POST", url, {"date": self.day, "time": "13:00"}, a)[0], 400)  # mismo horario

    def test_18_resumen_del_dia_del_barbero(self):
        bt = call("POST", "/api/login", {"email": "barbero2@turnapp.test", "password": BARBER_PW})[1]["token"]
        dia = (date.today() + timedelta(days=21)).isoformat()
        antes = call("GET", f"/api/barber/summary?date={dia}", token=bt)[1]
        a, b = new_client("resumen_a"), new_client("resumen_b")
        _, r1 = call("POST", "/api/turns", {"barber_id": 3, "service_id": 5, "date": dia, "time": "09:00"}, a)
        call("POST", "/api/turns", {"barber_id": 3, "service_id": 5, "date": dia, "time": "09:30"}, b)
        self.assertEqual(call("POST", f"/api/turns/{r1['id']}/status", {"status": "atendido"}, bt)[0], 200)
        despues = call("GET", f"/api/barber/summary?date={dia}", token=bt)[1]
        self.assertEqual(despues["pendiente"] - antes["pendiente"], 1)
        self.assertEqual(despues["atendido"] - antes["atendido"], 1)
        self.assertEqual(despues["income"] - antes["income"], 18000)  # corte clasico

    def test_19_resumen_solo_para_barberos(self):
        tk = new_client("resumen_cliente")
        self.assertEqual(call("GET", "/api/barber/summary", token=tk)[0], 403)
        self.assertEqual(call("GET", "/api/barber/summary")[0], 401)
        bt = call("POST", "/api/login", {"email": "barbero2@turnapp.test", "password": BARBER_PW})[1]["token"]
        self.assertEqual(call("GET", "/api/barber/summary?date=2026-13-45", token=bt)[0], 400)

    def test_20_horarios_de_barbero_inexistente(self):
        s, r = call("GET", f"/api/slots?barber_id=99999&date={self.day}")
        self.assertEqual((s, r["error"]), (404, "Barbero no encontrado"))
        self.assertEqual(call("GET", f"/api/slots?barber_id=1&date={self.day}")[0], 200)  # un barbero real sigue funcionando

    @unittest.skipUnless(REMOTE, "el límite por IP solo existe en la versión desplegada en AWS")
    def test_99_limite_de_solicitudes_por_ip(self):
        """Una inundación de intentos de ingreso desde una IP recibe 429 sin ejecutar el hash de contraseñas.
        Va al final: deja esa IP limitada hasta por un minuto."""
        codes = [call("POST", "/api/login", {"email": f"inunda{i}{RUN}@test.co", "password": "x"})[0] for i in range(75)]
        self.assertIn(429, codes)
        self.assertEqual(codes[0], 401)  # al comienzo todavía se atiende normalmente


if __name__ == "__main__":
    unittest.main()
