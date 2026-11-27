#!/usr/bin/env python3
"""TurnApp MVP: servidor HTTP + API JSON + SQLite (solo biblioteca estandar).

Uso:  python3 server.py        ->  http://127.0.0.1:8000
Variables opcionales: TURNAPP_DB (ruta de la base), TURNAPP_PORT,
TURNAPP_OPEN_HOUR y TURNAPP_CLOSE_HOUR (horario de atencion, por defecto 9 y 18).
"""
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")
DB = os.environ.get("TURNAPP_DB", os.path.join(BASE, "turnapp.db"))
HOST = "127.0.0.1"  # solo local: el MVP no esta pensado para exponerse a internet
PORT = int(os.environ.get("TURNAPP_PORT", "8000"))



def build_slots(open_hour, close_hour):
    """Horas de atencion cada 30 minutos entre la apertura (inclusive) y el cierre (exclusive)."""
    if not (isinstance(open_hour, int) and isinstance(close_hour, int) and 0 <= open_hour < close_hour <= 24):
        raise ValueError("Horario inválido: TURNAPP_OPEN_HOUR debe ser menor que TURNAPP_CLOSE_HOUR (0 a 24)")
    return [f"{h:02d}:{m:02d}" for h in range(open_hour, close_hour) for m in (0, 30)]


OPEN_HOUR = int(os.environ.get("TURNAPP_OPEN_HOUR", "9"))
CLOSE_HOUR = int(os.environ.get("TURNAPP_CLOSE_HOUR", "18"))
SLOTS = build_slots(OPEN_HOUR, CLOSE_HOUR)
SESSION_TTL = 8 * 3600
MAX_BODY = 10_000
MAX_ACTIVE_TURNS = 3
CANCEL_MIN_MINUTES = 30
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FAILED = {}  # email -> (intentos, bloqueado_hasta)

SCHEMA = """
CREATE TABLE IF NOT EXISTS shops (id INTEGER PRIMARY KEY, name TEXT NOT NULL, zone TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS barbers (id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS services (id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id),
  name TEXT NOT NULL, price INTEGER NOT NULL, minutes INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
  pw TEXT NOT NULL, role TEXT NOT NULL CHECK (role IN ('cliente','barbero')), barber_id INTEGER REFERENCES barbers(id));
CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  barber_id INTEGER NOT NULL REFERENCES barbers(id), service_id INTEGER NOT NULL REFERENCES services(id),
  date TEXT NOT NULL, time TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pendiente' CHECK (status IN ('pendiente','atendido','cancelado')),
  created_at TEXT NOT NULL);
-- Evita la doble reserva (condicion de carrera) a nivel de base de datos.
CREATE UNIQUE INDEX IF NOT EXISTS ux_turn_slot ON turns(barber_id, date, time) WHERE status <> 'cancelado';
"""


def db():
    conn = sqlite3.connect(DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def hash_pw(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000)
    return f"{salt}${digest.hex()}"


def check_pw(password, stored):
    salt, _ = stored.split("$")
    return hmac.compare_digest(hash_pw(password, salt), stored)


def init_db():
    with db() as c:
        c.executescript(SCHEMA)
        if c.execute("SELECT COUNT(*) FROM shops").fetchone()[0]:
            return
        shops = [("Barbería El Estilo", "Suba"), ("Fade Masters", "Chapinero"), ("BarberKing", "Kennedy")]
        barbers = {1: ["Andrés", "Mauricio"], 2: ["Felipe", "Daniel"], 3: ["Camilo", "Jhon"]}
        services = [("Corte clásico", 18000, 30), ("Corte + barba", 28000, 45),
                    ("Diseño personalizado", 35000, 60), ("Barba", 15000, 20)]
        for sid, (name, zone) in enumerate(shops, 1):
            c.execute("INSERT INTO shops VALUES (?,?,?)", (sid, name, zone))
            for bname in barbers[sid]:
                c.execute("INSERT INTO barbers (shop_id,name) VALUES (?,?)", (sid, bname))
            for sname, price, minutes in services:
                c.execute("INSERT INTO services (shop_id,name,price,minutes) VALUES (?,?,?,?)",
                          (sid, sname, price, minutes))
        # Cuentas de DEMOSTRACION (solo desarrollo): un barbero por barberia.
        for i, bid in enumerate([1, 3, 5], 1):
            c.execute("INSERT INTO users (name,email,pw,role,barber_id) VALUES (?,?,?,?,?)",
                      (f"Barbero Demo {i}", f"barbero{i}@turnapp.test", hash_pw("Demo1234"), "barbero", bid))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def require(cond, status, msg):
    if not cond:
        raise ApiError(status, msg)


def clean_text(value, field, lo, hi):
    require(isinstance(value, str), 400, f"{field} inválido")
    value = value.strip()
    require(lo <= len(value) <= hi, 400, f"{field} debe tener entre {lo} y {hi} caracteres")
    return value


def parse_date(value):
    require(isinstance(value, str) and DATE_RE.match(value), 400, "Fecha inválida (use AAAA-MM-DD)")
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise ApiError(400, "Fecha inválida")


def slot_is_past(d, t):
    return datetime.strptime(f"{d} {t}", "%Y-%m-%d %H:%M") <= datetime.now()


# ---------------------------------------------------------------- endpoints
def register(c, user, body, **_):
    name = clean_text(body.get("name"), "Nombre", 2, 80)
    email = clean_text(body.get("email"), "Correo", 5, 320).lower()
    password = body.get("password")
    require(EMAIL_RE.match(email), 400, "Correo inválido")
    require(isinstance(password, str) and 8 <= len(password) <= 128
            and re.search(r"[A-Za-z]", password) and re.search(r"\d", password),
            400, "La contraseña debe tener 8 o más caracteres, con letras y números")
    try:
        c.execute("INSERT INTO users (name,email,pw,role) VALUES (?,?,?,'cliente')",
                  (name, email, hash_pw(password)))
    except sqlite3.IntegrityError:
        raise ApiError(409, "Ese correo ya está registrado")
    return 201, {"ok": True}


def purge_expired_sessions(c):
    """HU-02: elimina las sesiones vencidas y devuelve cuantas borro."""
    return c.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),)).rowcount


def login(c, user, body, **_):
    email = clean_text(body.get("email"), "Correo", 5, 320).lower()
    password = body.get("password")
    require(isinstance(password, str) and 0 < len(password) <= 128, 400, "Contraseña inválida")
    tries, locked_until = FAILED.get(email, (0, 0))
    require(time.time() >= locked_until, 429, "Demasiados intentos. Espere un minuto e intente de nuevo")
    row = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if not row or not check_pw(password, row["pw"]):
        tries += 1
        FAILED[email] = (tries, time.time() + 60 if tries >= 5 else 0)
        raise ApiError(401, "Correo o contraseña incorrectos")
    FAILED.pop(email, None)
    purge_expired_sessions(c)
    token = secrets.token_urlsafe(32)
    c.execute("INSERT INTO sessions VALUES (?,?,?)",
              (hashlib.sha256(token.encode()).hexdigest(), row["id"], time.time() + SESSION_TTL))
    return 200, {"token": token, "user": {"name": row["name"], "role": row["role"]}}


def logout(c, user, body, token=None, **_):
    if token:
        c.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
    return 200, {"ok": True}


def me(c, user, body, **_):
    require(user, 401, "Sesión no válida")
    return 200, {"name": user["name"], "role": user["role"]}


def shops(c, user, body, **_):
    today = date.today().isoformat()
    out = []
    for s in c.execute("SELECT * FROM shops ORDER BY id"):
        bs = []
        for b in c.execute("SELECT id,name FROM barbers WHERE shop_id=?", (s["id"],)):
            waiting = c.execute("SELECT COUNT(*) FROM turns WHERE barber_id=? AND date=? AND status='pendiente'",
                                (b["id"], today)).fetchone()[0]
            bs.append({"id": b["id"], "name": b["name"], "waiting": waiting})
        sv = [dict(r) for r in c.execute("SELECT id,name,price,minutes FROM services WHERE shop_id=?", (s["id"],))]
        out.append({"id": s["id"], "name": s["name"], "zone": s["zone"], "barbers": bs, "services": sv})
    return 200, out


def slots(c, user, body, query=None, **_):
    barber_id = query.get("barber_id", [""])[0]
    require(barber_id.isdigit(), 400, "barber_id inválido")
    require(c.execute("SELECT 1 FROM barbers WHERE id=?", (barber_id,)).fetchone(), 404, "Barbero no encontrado")
    d = parse_date(query.get("date", [""])[0])
    require(date.today() <= d <= date.today() + timedelta(days=30), 400, "Fecha fuera del rango permitido (30 días)")
    taken = {r["time"] for r in c.execute(
        "SELECT time FROM turns WHERE barber_id=? AND date=? AND status<>'cancelado'", (barber_id, d.isoformat()))}
    return 200, [{"time": t, "available": t not in taken and not slot_is_past(d.isoformat(), t)} for t in SLOTS]


def create_turn(c, user, body, **_):
    require(user and user["role"] == "cliente", 403, "Solo los clientes pueden reservar")
    barber_id, service_id = body.get("barber_id"), body.get("service_id")
    require(isinstance(barber_id, int) and isinstance(service_id, int), 400, "Barbero o servicio inválido")
    d = parse_date(body.get("date"))
    t = body.get("time")
    require(t in SLOTS, 400, "Hora inválida")
    require(date.today() <= d <= date.today() + timedelta(days=30), 400, "Fecha fuera del rango permitido (30 días)")
    require(not slot_is_past(d.isoformat(), t), 400, "Esa hora ya pasó")
    b = c.execute("SELECT shop_id FROM barbers WHERE id=?", (barber_id,)).fetchone()
    s = c.execute("SELECT shop_id FROM services WHERE id=?", (service_id,)).fetchone()
    require(b and s and b["shop_id"] == s["shop_id"], 400, "El barbero y el servicio no pertenecen a la misma barbería")
    active = c.execute("SELECT COUNT(*) FROM turns WHERE user_id=? AND status='pendiente' AND date>=?",
                       (user["id"], date.today().isoformat())).fetchone()[0]
    require(active < MAX_ACTIVE_TURNS, 409, f"Ya tiene {MAX_ACTIVE_TURNS} turnos activos; cancele alguno para reservar otro")
    try:
        cur = c.execute("INSERT INTO turns (user_id,barber_id,service_id,date,time,created_at) VALUES (?,?,?,?,?,?)",
                        (user["id"], barber_id, service_id, d.isoformat(), t, datetime.now().isoformat(timespec="seconds")))
    except sqlite3.IntegrityError:
        raise ApiError(409, "Ese horario acaba de ser tomado. Elija otro")
    return 201, {"id": cur.lastrowid}


def check_slot(date_value, hour):
    """Valida fecha y hora de un turno (rango de 30 dias, hora de atencion, no pasada) y devuelve la fecha."""
    d = parse_date(date_value)
    require(hour in SLOTS, 400, "Hora inválida")
    require(date.today() <= d <= date.today() + timedelta(days=30), 400, "Fecha fuera del rango permitido (30 días)")
    require(not slot_is_past(d.isoformat(), hour), 400, "Esa hora ya pasó")
    return d


def reschedule_turn(c, user, body, turn_id=None, **_):
    """HU-04: el cliente cambia la fecha u hora de un turno pendiente propio."""
    require(user and user["role"] == "cliente", 403, "No autorizado")
    t = c.execute("SELECT * FROM turns WHERE id=? AND user_id=?", (turn_id, user["id"])).fetchone()
    require(t, 404, "Turno no encontrado")
    require(t["status"] == "pendiente", 409, "Solo se pueden reprogramar turnos pendientes")
    starts = datetime.strptime(f"{t['date']} {t['time']}", "%Y-%m-%d %H:%M")
    require(starts - datetime.now() >= timedelta(minutes=CANCEL_MIN_MINUTES), 409,
            f"Solo se puede reprogramar hasta {CANCEL_MIN_MINUTES} minutos antes del turno")
    new_hour = body.get("time")
    d = check_slot(body.get("date"), new_hour)
    require((d.isoformat(), new_hour) != (t["date"], t["time"]), 400, "El nuevo horario es igual al actual")
    try:
        c.execute("UPDATE turns SET date=?, time=? WHERE id=?", (d.isoformat(), new_hour, turn_id))
    except sqlite3.IntegrityError:
        raise ApiError(409, "Ese horario ya está ocupado. Elija otro")
    return 200, {"ok": True}


TURN_SQL = """SELECT t.id,t.date,t.time,t.status,t.barber_id,sh.name AS shop,b.name AS barber,
  sv.name AS service,sv.price,sv.minutes,u.name AS client
  FROM turns t JOIN barbers b ON b.id=t.barber_id JOIN shops sh ON sh.id=b.shop_id
  JOIN services sv ON sv.id=t.service_id JOIN users u ON u.id=t.user_id """


def my_turns(c, user, body, **_):
    require(user and user["role"] == "cliente", 403, "Solo los clientes tienen turnos propios")
    rows = c.execute(TURN_SQL + "WHERE t.user_id=? ORDER BY t.date DESC, t.time DESC LIMIT 50", (user["id"],)).fetchall()
    today = date.today().isoformat()
    out = []
    for r in rows:
        item = dict(r)
        if r["status"] == "pendiente" and r["date"] == today:
            ahead = c.execute(TURN_SQL + "WHERE t.barber_id=? AND t.date=? AND t.status='pendiente' AND t.time<? ORDER BY t.time",
                              (r["barber_id"], today, r["time"])).fetchall()
            item["position"] = len(ahead) + 1
            item["wait_minutes"] = sum(a["minutes"] for a in ahead)
        out.append(item)
    return 200, out


def cancel_turn(c, user, body, turn_id=None, **_):
    require(user and user["role"] == "cliente", 403, "No autorizado")
    t = c.execute("SELECT * FROM turns WHERE id=? AND user_id=?", (turn_id, user["id"])).fetchone()
    require(t, 404, "Turno no encontrado")
    require(t["status"] == "pendiente", 409, "Solo se pueden cancelar turnos pendientes")
    starts = datetime.strptime(f"{t['date']} {t['time']}", "%Y-%m-%d %H:%M")
    require(starts - datetime.now() >= timedelta(minutes=CANCEL_MIN_MINUTES), 409,
            f"Solo se puede cancelar hasta {CANCEL_MIN_MINUTES} minutos antes del turno")
    c.execute("UPDATE turns SET status='cancelado' WHERE id=?", (turn_id,))
    return 200, {"ok": True}


def barber_agenda(c, user, body, query=None, **_):
    require(user and user["role"] == "barbero", 403, "No autorizado")
    d = parse_date(query.get("date", [date.today().isoformat()])[0])
    rows = c.execute(TURN_SQL + "WHERE t.barber_id=? AND t.date=? ORDER BY t.time",
                     (user["barber_id"], d.isoformat())).fetchall()
    return 200, [dict(r) for r in rows]


def barber_summary(c, user, body, query=None, **_):
    """HU-05: resumen del dia del barbero (turnos por estado e ingreso de los atendidos)."""
    require(user and user["role"] == "barbero", 403, "No autorizado")
    d = parse_date(query.get("date", [date.today().isoformat()])[0])
    out = {"date": d.isoformat(), "pendiente": 0, "atendido": 0, "cancelado": 0, "income": 0}
    rows = c.execute("SELECT t.status, COUNT(*) AS n, COALESCE(SUM(sv.price), 0) AS total FROM turns t "
                     "JOIN services sv ON sv.id=t.service_id WHERE t.barber_id=? AND t.date=? GROUP BY t.status",
                     (user["barber_id"], d.isoformat())).fetchall()
    for r in rows:
        out[r["status"]] = r["n"]
        if r["status"] == "atendido":
            out["income"] = r["total"]
    return 200, out


def set_status(c, user, body, turn_id=None, **_):
    require(user and user["role"] == "barbero", 403, "No autorizado")
    status = body.get("status")
    require(status in ("atendido", "cancelado"), 400, "Estado inválido")
    t = c.execute("SELECT * FROM turns WHERE id=? AND barber_id=?", (turn_id, user["barber_id"])).fetchone()
    require(t, 404, "Turno no encontrado")
    require(t["status"] == "pendiente", 409, "El turno ya fue cerrado")
    c.execute("UPDATE turns SET status=? WHERE id=?", (status, turn_id))
    return 200, {"ok": True}


ROUTES = [
    ("POST", re.compile(r"^/api/register$"), register),
    ("POST", re.compile(r"^/api/login$"), login),
    ("POST", re.compile(r"^/api/logout$"), logout),
    ("GET", re.compile(r"^/api/me$"), me),
    ("GET", re.compile(r"^/api/shops$"), shops),
    ("GET", re.compile(r"^/api/slots$"), slots),
    ("POST", re.compile(r"^/api/turns$"), create_turn),
    ("GET", re.compile(r"^/api/turns/mine$"), my_turns),
    ("POST", re.compile(r"^/api/turns/(?P<turn_id>\d+)/cancel$"), cancel_turn),
    ("POST", re.compile(r"^/api/turns/(?P<turn_id>\d+)/reschedule$"), reschedule_turn),
    ("POST", re.compile(r"^/api/turns/(?P<turn_id>\d+)/status$"), set_status),
    ("GET", re.compile(r"^/api/barber/agenda$"), barber_agenda),
    ("GET", re.compile(r"^/api/barber/summary$"), barber_summary),
]


class Handler(BaseHTTPRequestHandler):
    server_version = "TurnApp"

    def log_message(self, fmt, *args):  # log breve, sin datos sensibles
        print(f"{self.command} {urlparse(self.path).path} -> {args[1] if len(args) > 1 else ''}")

    def send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.security_headers()
        self.end_headers()
        self.wfile.write(data)

    def security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' https://fonts.googleapis.com; "
                         "font-src https://fonts.gstatic.com; img-src 'self' data:; frame-ancestors 'none'")

    def handle_any(self, method):
        url = urlparse(self.path)
        if not url.path.startswith("/api/"):
            return self.serve_static(url.path) if method == "GET" else self.send_json(405, {"error": "Método no permitido"})
        for m, pattern, fn in ROUTES:
            match = pattern.match(url.path)
            if match and m == method:
                break
        else:
            return self.send_json(404, {"error": "Ruta no encontrada"})
        try:
            body = {}
            if method == "POST":
                length = int(self.headers.get("Content-Length") or 0)
                require(length <= MAX_BODY, 413, "Solicitud demasiado grande")
                if length:
                    try:
                        body = json.loads(self.rfile.read(length))
                    except (ValueError, UnicodeDecodeError):
                        raise ApiError(400, "JSON inválido")
                    require(isinstance(body, dict), 400, "JSON inválido")
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.startswith("Bearer ") else None
            conn = db()
            try:
                user = None
                if token:
                    user = conn.execute(
                        "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires>?",
                        (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
                needs_auth = fn not in (register, login, shops, slots, logout)
                require(user or not needs_auth, 401, "Inicie sesión para continuar")
                status, payload = fn(conn, user, body, token=token, query=parse_qs(url.query),
                                     **{k: int(v) for k, v in match.groupdict().items()})
                conn.commit()
            finally:
                conn.close()
            self.send_json(status, payload)
        except ApiError as e:
            self.send_json(e.status, {"error": e.message})
        except Exception as e:  # no filtrar detalles internos al cliente
            print("ERROR interno:", repr(e))
            self.send_json(500, {"error": "Error interno del servidor"})

    def serve_static(self, path):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        full = os.path.realpath(os.path.join(STATIC, rel))
        if not full.startswith(STATIC + os.sep) or not os.path.isfile(full):
            return self.send_json(404, {"error": "No encontrado"})
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8" if ctype.startswith("text") or ctype.endswith("javascript") else ctype)
        self.send_header("Content-Length", str(len(data)))
        self.security_headers()
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")


if __name__ == "__main__":
    init_db()
    print(f"TurnApp MVP en http://{HOST}:{PORT}  (Ctrl+C para detener)")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
