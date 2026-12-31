import json
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
from html import unescape
from io import BytesIO
from http.cookiejar import CookieJar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlparse
from urllib.request import HTTPCookieProcessor, Request as URLRequest, build_opener, urlopen

from flask import Flask, jsonify, request, send_file, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "dist"
# FUNDETEC_DATA_DIR permite guardar la base local en un volumen que sobreviva a los despliegues.
SQLITE_PATH = Path(os.environ.get("FUNDETEC_DATA_DIR") or BASE_DIR) / "fundetec-local.db"
SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
DEFAULT_ADMIN_PASSWORD = "admin123"
MIN_PASSWORD_LENGTH = 8
LOGIN_MAX_FAILURES = 10
LOGIN_WINDOW_SECONDS = 15 * 60
ANALYTICS_EVENTS = {
    "visit",
    "category_view",
    "program_view",
    "whatsapp_click",
    "wompi_click",
    "enrollment_intent",
    "session_end",
}
ID_RE = re.compile(r"^(?=.*[A-Za-z])[A-Za-z0-9_-]{8,100}$")
ANALYTICS_VALUE_RE = re.compile(r"^(?=.*[A-Za-z])[A-Za-z0-9_-]{1,160}$")
GOOGLE_FORM_VIEW_URL = "https://docs.google.com/forms/d/e/1FAIpQLSduzwTCUubeL8RoZCp7qVsQPx3SuFpITT_mi-k8Epw51Zcr8w/viewform"
GOOGLE_FORM_RESPONSE_URL = GOOGLE_FORM_VIEW_URL.replace("/viewform", "/formResponse")
APP_VERSION = "2026-12-30-correcciones-1"
GOOGLE_FORM_ENTRIES = {
    "program": "724149052", "modality": "2009440222", "docType": "2114112619",
    "document": "1586605723", "birthDate": "1794056610", "name": "1028476238",
    "phone": "1712633398", "residence": "1946540890", "secondPhone": "1425530065",
    "graduationCity": "233379318", "email": "1944521679", "advisor": "380883157",
    "paymentDate": "1137991183",
}
GOOGLE_FORM_CHOICES = {
    "modality": ["DISTANCIA VIRTUAL (ACOMPAÑAMIENTO)", "MODULOS PDF (CARTILLAS)", "CICLOS EN PDF (MENOR 16 AÑOS)"],
    "docType": ["CEDULA CIUDADANIA (MAYOR DE EDAD)", "TARJETA DE IDENTIDAD (MENOR DE EDAD)", "DOCUMENTO DE PERMANENCIA (EXTRANJEROS)"],
    "paymentDate": ["02 CADA MES", "16 CADA MES"],
    "advisor": ["OMAR FLOREZ"],
    "graduationCity": ["ARAUCA", "BARRANQUILLA", "BARRANCABERMEJA", "BOGOTÁ", "BUCARAMANGA", "CALI", "CARTAGENA", "CHIQUINQUIRÁ", "CÚCUTA", "IBAGUÉ", "MEDELLÍN", "PASTO - NARIÑO", "PEREIRA", "POPAYÁN", "RIO DE ORO (OCAÑA)", "YOPAL", "VILLAVICENCIO (En caso de NO cumplir el mínimo de estudiantes, se redirigirán a Yopal y Bogotá)", "GRADO VIRTUAL (NO ASISTE A GRADO - ENVIO A DIRECCION DE RESIDENCIA)"],
}

GOOGLE_FORM_FIELD_NAMES = {
    "program": "El programa", "modality": "La modalidad", "docType": "El tipo de documento",
    "paymentDate": "La fecha de pago", "advisor": "El asesor", "graduationCity": "La ciudad de grado",
}


def match_choice(value, choices):
    """Return the option exactly as Google Forms spells it, or None if it is not offered."""
    wanted = " ".join(str(value or "").split()).casefold()
    for choice in choices:
        if " ".join(choice.split()).casefold() == wanted:
            return choice
    return None


def parse_google_form(html):
    """Map entry id -> options offered by a public Google Form (empty list for free text).

    Returns None when Google's embedded data cannot be read.
    """
    match = re.search(r"FB_PUBLIC_LOAD_DATA_ = (.*?);\s*</script>", html, re.S)
    if not match:
        return None
    try:
        fields = {}
        for item in json.loads(match.group(1))[1][1]:
            for entry in (item[4] if len(item) > 4 and item[4] else []):
                options = entry[1] if len(entry) > 1 and entry[1] else []
                has_other = any(len(option) > 4 and option[4] for option in options)
                fields[str(entry[0])] = [] if has_other else [str(option[0]) for option in options if option and option[0]]
        return fields
    except (ValueError, TypeError, IndexError, KeyError):
        return None


app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024
if os.environ.get("TRUST_PROXY") == "1":
    # Solo detrás de un proxy propio (Render, Railway, Nginx...): usa la IP real del visitante.
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

_login_failures = {}
_login_lock = threading.Lock()


def login_key(scope):
    return f"{scope}:{request.remote_addr or 'unknown'}"


def login_blocked(key):
    limit = time.monotonic() - LOGIN_WINDOW_SECONDS
    with _login_lock:
        for stored in list(_login_failures):
            recent = [moment for moment in _login_failures[stored] if moment > limit]
            if recent:
                _login_failures[stored] = recent
            else:
                del _login_failures[stored]
        return len(_login_failures.get(key, [])) >= LOGIN_MAX_FAILURES


def login_failed(key):
    with _login_lock:
        _login_failures.setdefault(key, []).append(time.monotonic())


def login_succeeded(key):
    with _login_lock:
        _login_failures.pop(key, None)


def too_many_attempts():
    return jsonify({"error": "Demasiados intentos. Espera 15 minutos y vuelve a intentar."}), 429


def mysql_connection():
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn:
        return None
    import mysql.connector  # type: ignore[import-not-found]

    parsed = urlparse(dsn)
    query = parse_qs(parsed.query)
    options = {
        "host": parsed.hostname,
        "port": parsed.port or 3306,
        "user": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
        "database": parsed.path.lstrip("/"),
        "autocommit": True,
    }
    if query.get("ssl-mode", [""])[0].lower() in {"required", "verify_ca", "verify_identity"}:
        options["ssl_disabled"] = False
    return mysql.connector.connect(**options)


def ensure_store():
    conn = mysql_connection()
    if conn is not None:
        cur = conn.cursor()
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fundetec_site_config ("
            "id INT PRIMARY KEY, config_json LONGTEXT NOT NULL, "
            "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP)"
        )
        cur.close()
        return conn, "mysql"

    conn = sqlite3.connect(SQLITE_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS fundetec_site_config ("
        "id INTEGER PRIMARY KEY, config_json TEXT NOT NULL, "
        "updated_at TEXT DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.commit()
    return conn, "sqlite"


def ensure_admin_session_store():
    conn, kind = ensure_store()
    cur = conn.cursor()
    if kind == "mysql":
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fundetec_admin_sessions ("
            "token_hash CHAR(64) PRIMARY KEY, expires_at DATETIME NOT NULL, "
            "INDEX idx_admin_session_expiry (expires_at))"
        )
    else:
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fundetec_admin_sessions ("
            "token_hash TEXT PRIMARY KEY, expires_at TEXT NOT NULL)"
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_admin_session_expiry ON fundetec_admin_sessions(expires_at)")
        conn.commit()
    cur.close()
    return conn, kind


def ensure_commercial_store():
    """Create the isolated commercial-user and session tables idempotently."""
    conn, kind = ensure_store()
    cur = conn.cursor()
    if kind == "mysql":
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fundetec_commercial_users ("
            "id BIGINT AUTO_INCREMENT PRIMARY KEY, slug VARCHAR(90) NOT NULL UNIQUE, "
            "display_name VARCHAR(160) NOT NULL, username VARCHAR(80) NOT NULL UNIQUE, "
            "password_hash VARCHAR(255) NOT NULL, whatsapp VARCHAR(30) NOT NULL, "
            "google_form_view_url VARCHAR(500) NOT NULL, active TINYINT(1) NOT NULL DEFAULT 1, "
            "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, "
            "INDEX idx_commercial_active_slug (active, slug))"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fundetec_commercial_sessions ("
            "token_hash CHAR(64) PRIMARY KEY, user_id BIGINT NOT NULL, expires_at DATETIME NOT NULL, "
            "INDEX idx_commercial_session_expiry (expires_at), INDEX idx_commercial_session_user (user_id))"
        )
    else:
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fundetec_commercial_users ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT NOT NULL UNIQUE, "
            "display_name TEXT NOT NULL, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, "
            "whatsapp TEXT NOT NULL, google_form_view_url TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_commercial_active_slug ON fundetec_commercial_users(active, slug)")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fundetec_commercial_sessions ("
            "token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires_at TEXT NOT NULL)"
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_commercial_session_expiry ON fundetec_commercial_sessions(expires_at)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_commercial_session_user ON fundetec_commercial_sessions(user_id)")
        conn.commit()
    cur.close()
    return conn, kind


def normalize_form_view_url(value):
    value = str(value or "").strip()
    if re.match(r"^https://forms\.gle/[A-Za-z0-9_-]+(?:\?.*)?$", value):
        return value.split("?", 1)[0]
    if not re.match(r"^https://docs\.google\.com/forms/d/e/[A-Za-z0-9_-]+/(?:viewform|formResponse)(?:\?.*)?$", value):
        return None
    return value.split("?", 1)[0].replace("/formResponse", "/viewform")


def resolve_form_view_url(value):
    """Follow a public forms.gle redirect before posting formResponse data."""
    value = normalize_form_view_url(value)
    if not value or not value.startswith("https://forms.gle/"):
        return value
    try:
        opener = build_opener(HTTPCookieProcessor(CookieJar()))
        response = opener.open(URLRequest(value, headers={"User-Agent": "Mozilla/5.0 (FUNDETEC)"}), timeout=12)
        resolved = response.geturl().split("?", 1)[0]
        return normalize_form_view_url(resolved) or value
    except Exception:
        return value


def commercial_public_row(row):
    return {
        "id": int(row[0]), "slug": row[1], "display_name": row[2], "username": row[3],
        "whatsapp": row[4], "google_form_view_url": row[5], "active": bool(row[6]),
        "created_at": str(row[7]), "updated_at": str(row[8]),
    }


def find_commercial_user(slug=None, user_id=None, include_inactive=False):
    conn, kind = ensure_commercial_store()
    try:
        cur = conn.cursor()
        if user_id is not None:
            sql, args = "SELECT id, slug, display_name, username, whatsapp, google_form_view_url, active, created_at, updated_at FROM fundetec_commercial_users WHERE id = ?", (user_id,)
        else:
            sql, args = "SELECT id, slug, display_name, username, whatsapp, google_form_view_url, active, created_at, updated_at FROM fundetec_commercial_users WHERE slug = ?", (slug,)
        if not include_inactive:
            sql += " AND active = 1"
        cur.execute(analytics_query(sql, args, kind), args)
        row = cur.fetchone()
        cur.close()
        return row
    finally:
        conn.close()


def issue_commercial_token(user_id):
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expires = (datetime.now(timezone.utc) + timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S")
    conn, kind = ensure_commercial_store()
    try:
        cur = conn.cursor()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        cur.execute(analytics_query("DELETE FROM fundetec_commercial_sessions WHERE expires_at < ?", (), kind), (now,))
        cur.execute(analytics_query("INSERT INTO fundetec_commercial_sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)", (), kind), (token_hash, user_id, expires))
        if kind == "sqlite": conn.commit()
        cur.close()
        return token
    finally:
        conn.close()


def commercial_authorized():
    token = request.headers.get("X-Advisor-Token", "").strip()
    if not token: return None
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn, kind = ensure_commercial_store()
    try:
        cur = conn.cursor()
        cur.execute(analytics_query("SELECT user_id, expires_at FROM fundetec_commercial_sessions WHERE token_hash = ?", (), kind), (token_hash,))
        session = cur.fetchone()
        cur.close()
        if not session or str(session[1]) < datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"):
            return None
        return find_commercial_user(user_id=session[0])
    finally:
        conn.close()


def ensure_analytics_store():
    conn = mysql_connection()
    if conn is not None:
        cur = conn.cursor()
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fundetec_analytics_events ("
            "id BIGINT AUTO_INCREMENT PRIMARY KEY, "
            "event_name VARCHAR(32) NOT NULL, "
            "visitor_id VARCHAR(100) NOT NULL, "
            "session_id VARCHAR(100) NOT NULL, "
            "category_id VARCHAR(120) NULL, "
            "program_id VARCHAR(160) NULL, "
            "duration_seconds INT NULL, "
            "created_at DATETIME NOT NULL, "
            "INDEX idx_analytics_event_date (event_name, created_at), "
            "INDEX idx_analytics_category_date (category_id, created_at), "
            "INDEX idx_analytics_program_date (program_id, created_at), "
            "INDEX idx_analytics_visitor_date (visitor_id, created_at))"
        )
        cur.close()
        return conn, "mysql"

    conn = sqlite3.connect(SQLITE_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS fundetec_analytics_events ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "event_name TEXT NOT NULL, visitor_id TEXT NOT NULL, session_id TEXT NOT NULL, "
        "category_id TEXT, program_id TEXT, duration_seconds INTEGER, created_at TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_analytics_event_date ON fundetec_analytics_events(event_name, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_analytics_category_date ON fundetec_analytics_events(category_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_analytics_program_date ON fundetec_analytics_events(program_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_analytics_visitor_date ON fundetec_analytics_events(visitor_id, created_at)")
    conn.commit()
    return conn, "sqlite"


def read_config():
    conn, kind = ensure_store()
    try:
        cur = conn.cursor()
        cur.execute("SELECT config_json FROM fundetec_site_config WHERE id = 1")
        row = cur.fetchone()
        cur.close()
        return json.loads(row[0]) if row else None
    finally:
        conn.close()


def write_config(config):
    payload = json.dumps(config, ensure_ascii=False, separators=(",", ":"))
    conn, kind = ensure_store()
    try:
        cur = conn.cursor()
        if kind == "mysql":
            cur.execute(
                "INSERT INTO fundetec_site_config (id, config_json) VALUES (1, %s) "
                "ON DUPLICATE KEY UPDATE config_json = VALUES(config_json)",
                (payload,),
            )
        else:
            cur.execute(
                "INSERT INTO fundetec_site_config (id, config_json) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET config_json = excluded.config_json",
                (payload,),
            )
            conn.commit()
        cur.close()
    finally:
        conn.close()


def admin_authorized():
    token = request.headers.get("X-Admin-Token", "").strip()
    if not token:
        return False
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn, kind = ensure_admin_session_store()
    try:
        cur = conn.cursor()
        cur.execute(analytics_query("SELECT expires_at FROM fundetec_admin_sessions WHERE token_hash = ?", (), kind), (token_hash,))
        row = cur.fetchone()
        cur.close()
        if not row:
            return False
        expiry = row[0]
        if hasattr(expiry, "strftime"):
            expiry = expiry.strftime("%Y-%m-%d %H:%M:%S")
        return str(expiry) >= datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        app.logger.exception("admin token validation failed")
        return False
    finally:
        conn.close()


def public_config(config):
    safe = dict(config or {})
    safe.pop("pass", None)
    safe.pop("admin_password_hash", None)
    safe.pop("advisor_profile", None)
    return safe


def ensure_security_program(config):
    """Add the published security program to older persisted catalogs once."""
    config = config or {}
    program_id = "tec-vigilancia-y-seguridad-privada"
    # Sin catálogo guardado manda el de la página; y no se restaura si el administrador lo eliminó.
    if not config.get("cats") or not config.get("programas") or program_id in (config.get("_deleted") or []):
        return config, False
    programs = config["programas"]
    if any(str(item.get("id")) == program_id for item in programs if isinstance(item, dict)):
        return config, False
    programs.append({
        "id": program_id,
        "cat": "tec",
        "titulo": "Técnico Laboral por Competencias en Vigilancia y Seguridad Privada",
        "resumen": "Formación técnica en vigilancia y seguridad privada, con fundamentos operativos y práctica presencial en polígono autorizado.",
        "modalidad": "MODALIDAD MIXTA · HASTA 40% VIRTUAL Y PRÁCTICA PRESENCIAL",
        "secciones": {
            "Modalidad": [["🛡️", "Modalidad", "Mixta: hasta 40% virtual y práctica presencial en polígono autorizado."]],
            "Costos": [["💰", "Valor total del programa", "$2.800.000"], ["💳", "Plan recomendado", "10 cuotas de $280.000 sin intereses"]],
            "Requisitos": [["📘", "Escolaridad", "Mínimo grado noveno cursado y aprobado"]]
        }
    })
    return config, True


def issue_admin_token():
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expires = (datetime.now(timezone.utc) + timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S")
    conn, kind = ensure_admin_session_store()
    try:
        cur = conn.cursor()
        cur.execute(analytics_query("DELETE FROM fundetec_admin_sessions WHERE expires_at < ?", (), kind), (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),))
        cur.execute(analytics_query("INSERT INTO fundetec_admin_sessions (token_hash, expires_at) VALUES (?, ?)", (), kind), (token_hash, expires))
        if kind == "sqlite":
            conn.commit()
        cur.close()
        return token
    finally:
        conn.close()


def valid_admin_password(config, password):
    stored_hash = (config or {}).get("admin_password_hash")
    if stored_hash:
        return check_password_hash(stored_hash, password)
    expected = str((config or {}).get("pass") or os.environ.get("ADMIN_PASSWORD") or DEFAULT_ADMIN_PASSWORD)
    return hmac.compare_digest(expected.encode("utf-8"), password.encode("utf-8"))


def clean_analytics_id(value, fallback="unknown"):
    value = str(value or "")[:100]
    return value if ID_RE.fullmatch(value) else fallback


def clean_analytics_value(value, limit=120):
    value = str(value or "")[:limit]
    return value if ANALYTICS_VALUE_RE.fullmatch(value) else None


def analytics_query(sql, args, kind):
    return sql.replace("?", "%s") if kind == "mysql" else sql


@app.get("/healthz")
def healthz():
    return jsonify({"ok": True})


@app.get("/api/version")
def api_version():
    response = jsonify({"version": APP_VERSION})
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@app.post("/api/google-form/submit")
def submit_google_form():
    body = request.get_json(silent=True) or {}
    advisor_slug = str(body.get("advisorSlug") or "").strip().lower()
    form_view_url = GOOGLE_FORM_VIEW_URL
    advisor_row = find_commercial_user(slug=advisor_slug) if advisor_slug else None
    if advisor_slug and not advisor_row:
        return jsonify({"error": "El enlace comercial no está activo o no existe."}), 404
    if advisor_row:
        form_view_url = advisor_row[5]
    form_view_url = resolve_form_view_url(form_view_url)
    if not form_view_url or form_view_url.startswith("https://forms.gle/"):
        return jsonify({"error": "No se pudo resolver la URL del formulario de Google Forms."}), 502
    form_response_url = form_view_url.replace("/viewform", "/formResponse")
    required = ["program", "modality", "docType", "document", "birthDate", "name", "phone", "residence", "secondPhone", "graduationCity", "email", "advisor", "paymentDate"]
    values = {key: str(body.get(key) or "").strip() for key in required}
    if advisor_row:
        values["advisor"] = advisor_row[2]
    missing = [key for key in required if not values[key]]
    if missing:
        return jsonify({"error": "Completa todos los campos obligatorios antes de enviar.", "missing": missing}), 400

    for key in ("document", "phone", "secondPhone"):
        if not re.fullmatch(r"\d+", values[key]):
            return jsonify({"error": "Documento y teléfonos deben contener únicamente números.", "field": key}), 400
    values["name"] = values["name"].upper()
    values["email"] = values["email"].lower()
    values["program"] = values["program"].upper()
    values["residence"] = values["residence"].upper()
    if values["program"].startswith("TÉCNICO") and values["modality"] == "CICLOS EN PDF (MENOR 16 AÑOS)":
        return jsonify({"error": "Los programas técnicos solo están disponibles a distancia o por módulos.", "field": "modality"}), 400

    # Google Forms representa las preguntas de fecha como tres respuestas
    # independientes; enviar el valor ISO en entry.<id> deja la pregunta vacía.
    birth_match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", values["birthDate"])
    if not birth_match:
        return jsonify({"error": "La fecha de nacimiento no tiene un formato válido.", "field": "birthDate"}), 400
    year, month, day = birth_match.groups()
    month, day = str(int(month)), str(int(day))
    headers = {
        "User-Agent": "Mozilla/5.0 (Fundetec enrollment)",
        "Accept": "text/html,application/xhtml+xml",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    try:
        opener = build_opener(HTTPCookieProcessor(CookieJar()))
        view_request = URLRequest(form_view_url + "?usp=send_form", headers=headers)
        raw_html = opener.open(view_request, timeout=20).read().decode("utf-8", "ignore")

        # Se valida contra las opciones reales del formulario: Google rechaza cualquier otra.
        fields = parse_google_form(raw_html)
        if fields is not None and any(entry not in fields for entry in GOOGLE_FORM_ENTRIES.values()):
            app.logger.error("google form %s lacks the expected questions", form_view_url)
            return jsonify({"error": "El formulario de Google de este enlace no tiene las mismas preguntas que el institucional. Avisa a tu asesor."}), 502
        for key, entry in GOOGLE_FORM_ENTRIES.items():
            choices = fields[entry] if fields is not None else GOOGLE_FORM_CHOICES.get(key, [])
            if not choices or (fields is None and key == "advisor" and advisor_row):
                continue
            choice = match_choice(values[key], choices)
            if choice is None:
                app.logger.error("google form has no option %r for %s", values[key], key)
                return jsonify({"error": f"{GOOGLE_FORM_FIELD_NAMES.get(key, 'Un dato')} «{values[key]}» no está entre las opciones del formulario de Google. Escríbele a tu asesor para completar la inscripción.", "field": key}), 400
            values[key] = choice

        payload = {f"entry.{entry}": values[key] for key, entry in GOOGLE_FORM_ENTRIES.items() if key != "birthDate"}
        payload[f"entry.{GOOGLE_FORM_ENTRIES['birthDate']}_year"] = year
        payload[f"entry.{GOOGLE_FORM_ENTRIES['birthDate']}_month"] = month
        payload[f"entry.{GOOGLE_FORM_ENTRIES['birthDate']}_day"] = day
        payload.update({"fvv": "1", "pageHistory": "0", "submissionTimestamp": "-1", "submit": "Submit"})
        fbzx = re.search(r'name="fbzx"\s+value="([^"]*)"', unescape(raw_html))
        if fbzx:
            payload["fbzx"] = fbzx.group(1)

        submit_request = URLRequest(form_response_url, data=urlencode(payload).encode("utf-8"), headers=headers, method="POST")
        with opener.open(submit_request, timeout=25) as response:
            result_html = response.read().decode("utf-8", "ignore")
            status_code = response.status
        lowered = result_html.lower()
        # Google puede devolver HTML 200 con textos genéricos de validación en
        # la plantilla. Solo se rechaza ante una señal explícita de cierre.
        rejected = ("no longer accepting responses" in lowered or "ya no acepta respuestas" in lowered)
        if rejected or status_code >= 400:
            return jsonify({"error": "Google Forms no confirmó el envío. Revisa los datos e inténtalo nuevamente."}), 502
        return jsonify({"ok": True, "submitted": True})
    except Exception:
        app.logger.exception("google form submit failed")
        return jsonify({"error": "No se pudo conectar con el formulario institucional. Inténtalo nuevamente."}), 502


def _quote_text(value, limit=600):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _quote_items(values, limit=12):
    if not isinstance(values, list):
        return []
    return [_quote_text(item, 260) for item in values if _quote_text(item, 260)][:limit]


@app.post("/api/program-quote")
def program_quote():
    """Build a public, student-facing quote without persisting personal data."""
    data = request.get_json(silent=True) or {}
    title = _quote_text(data.get("title"), 180)
    if not title:
        return jsonify({"error": "No se recibió el programa para generar la cotización."}), 400

    from base64 import b64decode
    from html import unescape
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import Flowable, Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    def clean_html(value, limit=700):
        text = unescape(re.sub(r"<[^>]+>", " ", str(value or "")))
        return _quote_text(text, limit)

    def money_label(value):
        raw = _quote_text(value, 100)
        return raw or "Consultar con el asesor"

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=12 * mm, leftMargin=12 * mm, topMargin=24 * mm, bottomMargin=11 * mm, title=f"Cotización académica - {title}", author="FUNDETEC")
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="QuoteTitle", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=21, leading=23, textColor=colors.HexColor("#173b72"), alignment=TA_CENTER, spaceAfter=4))
    styles.add(ParagraphStyle(name="QuoteProgram", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=12.5, leading=14, textColor=colors.HexColor("#15803d"), alignment=TA_LEFT, spaceAfter=4))
    styles.add(ParagraphStyle(name="QuoteHeading", parent=styles["Heading3"], fontName="Helvetica-Bold", fontSize=9.5, leading=11, textColor=colors.HexColor("#173b72"), spaceBefore=4, spaceAfter=2))
    styles.add(ParagraphStyle(name="QuoteBody", parent=styles["BodyText"], fontName="Helvetica", fontSize=8, leading=9.5, textColor=colors.HexColor("#374151"), spaceAfter=2))
    styles.add(ParagraphStyle(name="QuoteSmall", parent=styles["BodyText"], fontName="Helvetica", fontSize=6.5, leading=8, textColor=colors.HexColor("#6b7280")))
    styles.add(ParagraphStyle(name="QuoteCard", parent=styles["BodyText"], fontName="Helvetica", fontSize=7.2, leading=8.5, textColor=colors.HexColor("#1f2937"), spaceAfter=0))
    styles.add(ParagraphStyle(name="QuoteNumber", parent=styles["BodyText"], fontName="Helvetica-Bold", fontSize=10, leading=11, textColor=colors.HexColor("#15803d"), alignment=TA_CENTER))

    def P(text, style="QuoteBody"):
        return Paragraph(clean_html(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"), styles[style])

    def data_image(value, width=35 * mm, height=22 * mm):
        raw = str(value or "")
        if not raw.startswith("data:image/") or "," not in raw:
            return None
        try:
            return Image(BytesIO(b64decode(raw.split(",", 1)[1])), width=width, height=height, kind="proportional")
        except Exception:
            return None

    class GraduationIcon(Flowable):
        def __init__(self, width=14 * mm, height=14 * mm):
            Flowable.__init__(self); self.width = width; self.height = height
        def draw(self):
            c = self.canv; c.saveState(); c.setFillColor(colors.HexColor("#fbbf24")); c.setStrokeColor(colors.HexColor("#a16207"));
            c.roundRect(3 * mm, 2 * mm, 8 * mm, 5 * mm, 0.8 * mm, fill=1, stroke=1); c.setFillColor(colors.white); c.rect(4.5 * mm, 5 * mm, 5 * mm, 0.55 * mm, fill=1, stroke=0); c.rect(4.5 * mm, 3.7 * mm, 3.5 * mm, 0.55 * mm, fill=1, stroke=0)
            c.setFillColor(colors.HexColor("#1d4ed8")); c.setStrokeColor(colors.HexColor("#1e3a8a")); path = c.beginPath(); path.moveTo(1 * mm, 10 * mm); path.lineTo(7 * mm, 13 * mm); path.lineTo(13 * mm, 10 * mm); path.lineTo(7 * mm, 7 * mm); path.close(); c.drawPath(path, fill=1, stroke=1); c.setStrokeColor(colors.HexColor("#a16207")); c.line(11.5 * mm, 10 * mm, 11.5 * mm, 5.5 * mm); c.setFillColor(colors.HexColor("#fbbf24")); c.circle(11.5 * mm, 5 * mm, 0.8 * mm, fill=1, stroke=0); c.restoreState()

    logo_raw = str(data.get("logo") or "")
    logo_reader = None
    if logo_raw.startswith("data:image/") and "," in logo_raw:
        try: logo_reader = ImageReader(BytesIO(b64decode(logo_raw.split(",", 1)[1])))
        except Exception: logo_reader = None
    summary = _quote_text(data.get("summary"), 500)
    phone = re.sub(r"\D", "", str(data.get("whatsapp") or ""))
    phone_label = f"+{phone[:2]} {phone[2:5]} {phone[5:8]} {phone[8:]}" if len(phone) >= 10 else "WhatsApp institucional"
    title_cell = [P("COTIZACIÓN ACADÉMICA", "QuoteTitle"), P(title, "QuoteProgram")]
    if summary: title_cell.append(P(summary))
    hero = Table([[title_cell]], colWidths=[175 * mm], hAlign="LEFT")
    hero.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#eff6ff")), ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#bfdbfe")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    contact = Table([[P("WhatsApp institucional", "QuoteSmall"), P(phone_label)]], colWidths=[38 * mm, 137 * mm], hAlign="LEFT")
    contact.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#fef3c7")), ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#fcd34d")), ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#fde68a")), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story = [hero, Spacer(1, 2)]

    overview = [
        [P("Modalidad", "QuoteSmall"), P(_quote_text(data.get("modality"), 180) or "Según oferta vigente")],
        [P("Duración", "QuoteSmall"), P(_quote_text(data.get("duration"), 180) or "Consultar con el asesor")],
        [P("Título o certificación", "QuoteSmall"), P(_quote_text(data.get("titleObtained"), 350) or "Consultar con el asesor")],
    ]
    table = Table(overview, colWidths=[28 * mm, 52 * mm], hAlign="LEFT")
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eff6ff")), ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#bfdbfe")), ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#dbeafe")), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story.extend([table, Spacer(1, 4)])
    if _quote_text(data.get("titleObtained"), 350):
        title_card = Table([[GraduationIcon(), [P("El título que obtienes", "QuoteHeading"), P(data.get("titleObtained"), "QuoteBody")]]], colWidths=[14 * mm, 71 * mm], hAlign="LEFT")
        title_card.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fffbeb")), ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#f59e0b")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
        overview_row = Table([[table, title_card]], colWidths=[86 * mm, 89 * mm], hAlign="LEFT")
        overview_row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        story[-2:] = [overview_row, Spacer(1, 4)]

    story.append(P("Inversión y forma de pago", "QuoteHeading"))
    rows = [[P("Concepto", "QuoteSmall"), P("Valor / detalle", "QuoteSmall")]]
    total = money_label(data.get("total"))
    rows.append([P("Inversión total", "QuoteBody"), P(total)])
    for row in data.get("investmentRows", [])[:10] if isinstance(data.get("investmentRows"), list) else []:
        if isinstance(row, dict):
            label, value = _quote_text(row.get("label"), 100), money_label(row.get("value"))
            if label and value: rows.append([P(label), P(value)])
    amortization = data.get("amortization") or []
    inv_table = Table(rows, colWidths=[65 * mm, 110 * mm], repeatRows=1, hAlign="LEFT")
    inv_table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dbeafe")), ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#ecfdf5")), ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")), ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#e2e8f0")), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story.append(inv_table)
    if isinstance(amortization, list) and amortization:
        amort_rows = [[P("Tabla resumida de financiación", "QuoteSmall")]]
        for row in amortization[:12]:
            if isinstance(row, dict):
                label, value = _quote_text(row.get("label"), 100), money_label(row.get("value"))
                if label and value: amort_rows.append([P(f"{label} · {value}")])
        amort_table = Table(amort_rows, colWidths=[83 * mm], hAlign="LEFT")
        amort_table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dcfce7")), ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#f0fdf4")), ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#86efac")), ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#bbf7d0")), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        note_items = ["Se financia en ocho módulos.", "Aparte se pagan los derechos de grado.", "Módulo cancelado, módulo que se envía.", "Puedes tomar tu tiempo para pagar, pero es mejor fijar fechas de pago."]
        note_table = Table([[P("Aviso de financiación", "QuoteSmall")]] + [[P(f"• {item}", "QuoteCard")] for item in note_items], colWidths=[92 * mm], hAlign="LEFT")
        note_table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#fef3c7")), ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#fffbeb")), ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#fcd34d")), ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#fde68a")), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        finance_row = Table([[amort_table, note_table]], colWidths=[84 * mm, 91 * mm], hAlign="LEFT")
        finance_row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        story.append(KeepTogether([P("Financiación y pagos", "QuoteHeading"), finance_row]))

    def card_section(title_text, values, fill="#eff6ff"):
        items = _quote_items(values, 12)
        if not items: return []
        cards = []
        for index, item in enumerate(items):
            card = Table([[P(str(index + 1), "QuoteNumber"), P(item, "QuoteCard")]], colWidths=[10 * mm, 77 * mm], hAlign="LEFT")
            card.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(fill)), ("BOX", (0, 0), (-1, -1), 0.45, colors.HexColor("#bfdbfe")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
            cards.append(card)
        while len(cards) % 2: cards.append(Spacer(1, 1))
        card_rows = [cards[index:index + 2] for index in range(0, len(cards), 2)]
        grid = Table(card_rows, colWidths=[87 * mm, 87 * mm], hAlign="LEFT")
        grid.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        return [P(title_text, "QuoteHeading"), grid]

    story.extend(card_section("Lo que vas a aprender", data.get("learn"), "#eff6ff"))
    story.extend(card_section("Lo que obtienes", data.get("benefits"), "#ecfdf5"))
    story.extend(card_section("Orientación laboral", data.get("orientation"), "#fff7ed"))
    story.extend(card_section("Requisitos para iniciar", data.get("requirements"), "#f8fafc"))
    steps = data.get("steps") if isinstance(data.get("steps"), list) else []
    if steps:
        story.append(P("Así funciona, paso a paso", "QuoteHeading"))
        step_rows = []
        for index, step in enumerate(steps[:8]):
            if isinstance(step, dict):
                label, detail = _quote_text(step.get("label"), 100), _quote_text(step.get("detail"), 260)
                step_rows.append([P(f"{index + 1}", "QuoteNumber"), [P(label), P(detail)]])
        if step_rows:
            step_table = Table(step_rows, colWidths=[12 * mm, 163 * mm], hAlign="LEFT")
            step_table.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#dcfce7")), ("BACKGROUND", (1, 0), (1, -1), colors.HexColor("#f8fafc")), ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#bbf7d0")), ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#e2e8f0")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
            story.append(step_table)

    story.extend(card_section("Requisitos tecnológicos", data.get("technology"), "#f5f3ff"))
    story.append(Spacer(1, 5))
    story.append(contact)
    story.append(Spacer(1, 7))
    story.append(P("Documento informativo sujeto a oferta vigente y confirmación del asesor académico. No incluye descuentos internos ni condiciones especiales no publicadas.", "QuoteSmall"))

    def draw_brand(canvas, document):
        canvas.saveState()
        canvas.setFillColor(colors.HexColor("#15803d")); canvas.rect(0, letter[1] - 19 * mm, letter[0], 19 * mm, fill=1, stroke=0)
        if logo_reader:
            canvas.drawImage(logo_reader, letter[0] / 2 - 35 * mm, letter[1] - 17 * mm, width=70 * mm, height=15 * mm, preserveAspectRatio=True, mask="auto", anchor="c")
        else:
            canvas.setFillColor(colors.white); canvas.setFont("Helvetica-Bold", 13); canvas.drawCentredString(letter[0] / 2, letter[1] - 9 * mm, "FUNDETEC")
            canvas.setFont("Helvetica", 7); canvas.drawCentredString(letter[0] / 2, letter[1] - 14 * mm, "Con visión universitaria")
        canvas.setStrokeColor(colors.HexColor("#dbeafe")); canvas.line(15 * mm, 12 * mm, letter[0] - 15 * mm, 12 * mm)
        canvas.setFillColor(colors.HexColor("#64748b")); canvas.setFont("Helvetica", 7); canvas.drawString(15 * mm, 7 * mm, f"Generado el {datetime.now().strftime('%d/%m/%Y')}")
        canvas.drawRightString(letter[0] - 15 * mm, 7 * mm, f"Página {document.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=draw_brand, onLaterPages=draw_brand)
    buffer.seek(0)
    safe_name = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:70] or "programa"
    return send_file(buffer, mimetype="application/pdf", as_attachment=True, download_name=f"cotizacion-{safe_name}.pdf")


@app.get("/api/config")
def get_config():
    try:
        config, changed = ensure_security_program(read_config() or {})
        if changed:
            write_config(config)
        safe = public_config(config)
        advisor_slug = str(request.args.get("advisor") or "").strip().lower()
        if advisor_slug:
            row = find_commercial_user(slug=advisor_slug)
            if not row:
                return jsonify({"error": "El perfil comercial no está activo o no existe."}), 404
            safe["advisor_profile"] = {"slug": row[1], "display_name": row[2], "whatsapp": row[4], "google_form_view_url": row[5]}
            safe["whatsapp"] = row[4]
        # Con ETag, quien ya tiene esta configuración recibe un 304 vacío en vez de descargarla otra vez.
        response = jsonify({"config": safe})
        response.set_etag(hashlib.sha256(response.get_data()).hexdigest())
        response.headers["Cache-Control"] = "no-cache"
        return response.make_conditional(request)
    except Exception:
        app.logger.exception("config read failed")
        return jsonify({"error": "No se pudo leer la configuración en línea"}), 503


@app.post("/api/advisor/login")
def advisor_login():
    body = request.get_json(silent=True) or {}
    username = str(body.get("username") or "").strip().lower()
    password = str(body.get("password") or "")
    key = login_key("advisor")
    if login_blocked(key):
        return too_many_attempts()
    conn, kind = ensure_commercial_store()
    try:
        cur = conn.cursor()
        cur.execute(analytics_query("SELECT id, password_hash FROM fundetec_commercial_users WHERE username = ? AND active = 1", (), kind), (username,))
        row = cur.fetchone()
        cur.close()
    finally:
        conn.close()
    if not row or not check_password_hash(row[1], password):
        login_failed(key)
        return jsonify({"error": "Usuario o contraseña incorrectos"}), 401
    login_succeeded(key)
    user = find_commercial_user(user_id=row[0])
    return jsonify({"ok": True, "token": issue_commercial_token(row[0]), "profile": commercial_public_row(user)})


@app.get("/api/admin/commercial-users")
def list_commercial_users():
    if not admin_authorized(): return jsonify({"error": "No autorizado"}), 401
    conn, kind = ensure_commercial_store()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, slug, display_name, username, whatsapp, google_form_view_url, active, created_at, updated_at FROM fundetec_commercial_users ORDER BY display_name" )
        rows = cur.fetchall(); cur.close()
        return jsonify({"users": [commercial_public_row(row) for row in rows]})
    finally:
        conn.close()


@app.post("/api/admin/commercial-users")
def create_commercial_user():
    if not admin_authorized(): return jsonify({"error": "No autorizado"}), 401
    body = request.get_json(silent=True) or {}
    display_name = re.sub(r"\s+", " ", str(body.get("display_name") or "").strip())
    username = str(body.get("username") or "").strip().lower()
    slug = re.sub(r"[^a-z0-9-]", "", str(body.get("slug") or "").strip().lower().replace(" ", "-"))
    password = str(body.get("password") or "")
    whatsapp = re.sub(r"\D", "", str(body.get("whatsapp") or ""))
    form_url = normalize_form_view_url(body.get("google_form_view_url"))
    if not display_name or not re.fullmatch(r"[a-z0-9._-]{3,80}", username) or not re.fullmatch(r"[a-z0-9-]{3,80}", slug):
        return jsonify({"error": "Nombre, usuario o URL personalizada no válidos."}), 400
    if len(password) < 8: return jsonify({"error": "La contraseña debe tener mínimo 8 caracteres."}), 400
    if len(whatsapp) < 10: return jsonify({"error": "El WhatsApp debe incluir indicativo y tener mínimo 10 dígitos."}), 400
    if not form_url: return jsonify({"error": "Usa la URL completa de vista de Google Forms."}), 400
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn, kind = ensure_commercial_store()
    try:
        cur = conn.cursor()
        cur.execute(analytics_query("INSERT INTO fundetec_commercial_users (slug, display_name, username, password_hash, whatsapp, google_form_view_url, active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)", (), kind), (slug, display_name, username, generate_password_hash(password), whatsapp, form_url, now, now))
        if kind == "sqlite": conn.commit()
        user_id = cur.lastrowid; cur.close()
        row = find_commercial_user(user_id=user_id)
        return jsonify({"ok": True, "user": commercial_public_row(row)}), 201
    except Exception as exc:
        if "duplicate" in str(exc).lower() or "unique" in str(exc).lower(): return jsonify({"error": "El usuario o la URL personalizada ya existe."}), 409
        app.logger.exception("commercial user create failed"); return jsonify({"error": "No se pudo crear el usuario comercial."}), 503
    finally:
        conn.close()


@app.put("/api/admin/commercial-users/<int:user_id>")
def update_commercial_user(user_id):
    if not admin_authorized(): return jsonify({"error": "No autorizado"}), 401
    body = request.get_json(silent=True) or {}
    existing = find_commercial_user(user_id=user_id, include_inactive=True)
    if not existing: return jsonify({"error": "Usuario comercial no encontrado."}), 404
    display_name = re.sub(r"\s+", " ", str(body.get("display_name", existing[2])).strip())
    whatsapp = re.sub(r"\D", "", str(body.get("whatsapp", existing[4])))
    form_url = normalize_form_view_url(body.get("google_form_view_url", existing[5]))
    active = 1 if body.get("active", bool(existing[6])) else 0
    if not display_name or len(whatsapp) < 10 or not form_url: return jsonify({"error": "Verifica nombre, WhatsApp y URL de Google Forms."}), 400
    conn, kind = ensure_commercial_store()
    try:
        cur = conn.cursor(); now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        cur.execute(analytics_query("UPDATE fundetec_commercial_users SET display_name = ?, whatsapp = ?, google_form_view_url = ?, active = ?, updated_at = ? WHERE id = ?", (), kind), (display_name, whatsapp, form_url, active, now, user_id))
        if kind == "sqlite": conn.commit()
        cur.close(); row = find_commercial_user(user_id=user_id, include_inactive=True)
        return jsonify({"ok": True, "user": commercial_public_row(row)})
    finally: conn.close()


@app.post("/api/admin/commercial-users/<int:user_id>/password")
def reset_commercial_password(user_id):
    if not admin_authorized(): return jsonify({"error": "No autorizado"}), 401
    password = str((request.get_json(silent=True) or {}).get("password") or "")
    if len(password) < 8: return jsonify({"error": "La contraseña debe tener mínimo 8 caracteres."}), 400
    if not find_commercial_user(user_id=user_id, include_inactive=True): return jsonify({"error": "Usuario comercial no encontrado."}), 404
    conn, kind = ensure_commercial_store()
    try:
        cur = conn.cursor(); cur.execute(analytics_query("UPDATE fundetec_commercial_users SET password_hash = ?, updated_at = ? WHERE id = ?", (), kind), (generate_password_hash(password), datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), user_id))
        # Quien tuviera la clave anterior no debe seguir dentro.
        cur.execute(analytics_query("DELETE FROM fundetec_commercial_sessions WHERE user_id = ?", (), kind), (user_id,))
        if kind == "sqlite": conn.commit()
        cur.close(); return jsonify({"ok": True})
    finally: conn.close()


@app.get("/api/advisor/profile")
def advisor_profile():
    row = commercial_authorized()
    if not row: return jsonify({"error": "No autorizado"}), 401
    return jsonify({"profile": commercial_public_row(row)})


@app.patch("/api/advisor/profile")
def update_advisor_profile():
    row = commercial_authorized()
    if not row: return jsonify({"error": "No autorizado"}), 401
    body = request.get_json(silent=True) or {}
    whatsapp = re.sub(r"\D", "", str(body.get("whatsapp", row[4])))
    form_url = normalize_form_view_url(body.get("google_form_view_url", row[5]))
    if len(whatsapp) < 10 or not form_url: return jsonify({"error": "Verifica WhatsApp y URL de Google Forms."}), 400
    conn, kind = ensure_commercial_store()
    try:
        cur = conn.cursor(); cur.execute(analytics_query("UPDATE fundetec_commercial_users SET whatsapp = ?, google_form_view_url = ?, updated_at = ? WHERE id = ?", (), kind), (whatsapp, form_url, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), row[0]))
        if kind == "sqlite": conn.commit()
        cur.close(); return jsonify({"ok": True, "profile": commercial_public_row(find_commercial_user(user_id=row[0]))})
    finally: conn.close()


@app.post("/api/admin/login")
def admin_login():
    body = request.get_json(silent=True) or {}
    username = str(body.get("username") or "").strip().lower()
    password = str(body.get("password") or "")
    key = login_key("admin")
    if login_blocked(key):
        return too_many_attempts()
    try:
        config = read_config() or {}
        if username != "admin" or not valid_admin_password(config, password):
            login_failed(key)
            return jsonify({"error": "Usuario o contraseña incorrectos"}), 401
        login_succeeded(key)
        new_hash = None
        if password == DEFAULT_ADMIN_PASSWORD:
            # La clave de fábrica solo sirve para crear la propia; nunca abre el panel.
            new_password = str(body.get("new_password") or "")
            if len(new_password) < MIN_PASSWORD_LENGTH or new_password == DEFAULT_ADMIN_PASSWORD:
                return jsonify({"error": "Por seguridad, crea una contraseña nueva de mínimo 8 caracteres para entrar.", "must_change": True}), 403
            new_hash = generate_password_hash(new_password)
        elif not config.get("admin_password_hash"):
            new_hash = generate_password_hash(password)
        if new_hash:
            config["admin_password_hash"] = new_hash
            config.pop("pass", None)
            write_config(config)
        return jsonify({"ok": True, "token": issue_admin_token()})
    except Exception:
        app.logger.exception("admin login failed")
        return jsonify({"error": "No se pudo iniciar sesión"}), 503


@app.post("/api/admin/password")
def admin_password():
    if not admin_authorized():
        return jsonify({"error": "No autorizado"}), 401
    body = request.get_json(silent=True) or {}
    password = str(body.get("password") or "")
    if len(password) < MIN_PASSWORD_LENGTH or password == DEFAULT_ADMIN_PASSWORD:
        return jsonify({"error": "Usa una contraseña de mínimo 8 caracteres, distinta de la inicial"}), 400
    try:
        config = read_config() or {}
        config["admin_password_hash"] = generate_password_hash(password)
        config.pop("pass", None)
        write_config(config)
        # Cierra las demás sesiones de administrador y conserva la actual.
        token_hash = hashlib.sha256(request.headers.get("X-Admin-Token", "").strip().encode("utf-8")).hexdigest()
        conn, kind = ensure_admin_session_store()
        try:
            cur = conn.cursor()
            cur.execute(analytics_query("DELETE FROM fundetec_admin_sessions WHERE token_hash <> ?", (), kind), (token_hash,))
            if kind == "sqlite": conn.commit()
            cur.close()
        finally:
            conn.close()
        return jsonify({"ok": True})
    except Exception:
        app.logger.exception("admin password update failed")
        return jsonify({"error": "No se pudo actualizar la contraseña"}), 503


@app.put("/api/config")
def put_config():
    body = request.get_json(silent=True) or {}
    config = body.get("config")
    if not isinstance(config, dict) or not config.get("cats") or not config.get("programas"):
        return jsonify({"error": "Configuración incompleta"}), 400

    try:
        existing = read_config()
    except Exception:
        app.logger.exception("config read before write failed")
        return jsonify({"error": "No se pudo validar la configuración en línea"}), 503

    if not admin_authorized():
        return jsonify({"error": "No autorizado"}), 401

    try:
        protected = {key: (existing or {}).get(key) for key in ("admin_password_hash", "pass") if (existing or {}).get(key)}
        config.pop("admin_password_hash", None)
        config.pop("pass", None)
        config.pop("advisor_profile", None)
        config.update(protected)
        write_config(config)
        return jsonify({"ok": True, "updated": True})
    except Exception:
        app.logger.exception("config write failed")
        return jsonify({"error": "No se pudo guardar la configuración en línea"}), 503


@app.post("/api/analytics/event")
def record_analytics_event():
    body = request.get_json(silent=True) or {}
    event_name = str(body.get("event") or body.get("event_name") or "").strip().lower()
    if event_name not in ANALYTICS_EVENTS:
        return jsonify({"error": "Evento no permitido"}), 400

    visitor_id = clean_analytics_id(body.get("visitor_id"))
    session_id = clean_analytics_id(body.get("session_id"))
    category_id = clean_analytics_value(body.get("category_id"), 120)
    program_id = clean_analytics_value(body.get("program_id"), 160)
    duration = body.get("duration_seconds")
    try:
        duration = max(0, min(86400, int(duration))) if duration is not None else None
    except (TypeError, ValueError):
        duration = None
    if event_name != "session_end":
        duration = None

    conn, kind = ensure_analytics_store()
    try:
        cur = conn.cursor()
        cur.execute(
            analytics_query(
                "INSERT INTO fundetec_analytics_events "
                "(event_name, visitor_id, session_id, category_id, program_id, duration_seconds, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (),
                kind,
            ),
            (
                event_name,
                visitor_id,
                session_id,
                category_id,
                program_id,
                duration,
                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        if kind == "sqlite":
            conn.commit()
        cur.close()
        return jsonify({"ok": True})
    except Exception:
        app.logger.exception("analytics event write failed")
        return jsonify({"error": "No se pudo guardar la métrica"}), 503
    finally:
        conn.close()


def analytics_days():
    try:
        return max(1, min(90, int(request.args.get("days", "60"))))
    except (TypeError, ValueError):
        return 60


def analytics_snapshot(days):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    conn, kind = ensure_analytics_store()
    cur = None
    try:
        cur = conn.cursor()

        def scalar(sql, args=(since,)):
            cur.execute(analytics_query(sql, args, kind), args)
            row = cur.fetchone()
            return row[0] if row else 0

        def rows(sql, args=(since,)):
            cur.execute(analytics_query(sql, args, kind), args)
            return cur.fetchall()

        config = read_config() or {}
        program_map = {str(p.get("id")): p for p in config.get("programas", [])}
        category_map = {str(c.get("id")): c for c in config.get("cats", [])}
        categories = [{"id": row[0], "title": category_map.get(str(row[0]), {}).get("titulo", row[0]), "views": int(row[1]), "unique_visitors": int(row[2])} for row in rows("SELECT category_id, COUNT(*), COUNT(DISTINCT visitor_id) FROM fundetec_analytics_events WHERE event_name = 'category_view' AND category_id IS NOT NULL AND created_at >= ? GROUP BY category_id ORDER BY COUNT(*) DESC LIMIT 20")]
        programs = [{"id": row[0], "title": program_map.get(str(row[0]), {}).get("titulo", row[0]), "category_id": program_map.get(str(row[0]), {}).get("cat", ""), "views": int(row[1]), "unique_visitors": int(row[2])} for row in rows("SELECT program_id, COUNT(*), COUNT(DISTINCT visitor_id) FROM fundetec_analytics_events WHERE event_name = 'program_view' AND program_id IS NOT NULL AND created_at >= ? GROUP BY program_id ORDER BY COUNT(*) DESC LIMIT 50")]
        daily_programs = [{"day": row[0], "id": row[1], "title": program_map.get(str(row[1]), {}).get("titulo", row[1]), "views": int(row[2]), "unique_visitors": int(row[3])} for row in rows("SELECT SUBSTR(created_at, 1, 10), program_id, COUNT(*), COUNT(DISTINCT visitor_id) FROM fundetec_analytics_events WHERE event_name = 'program_view' AND program_id IS NOT NULL AND created_at >= ? GROUP BY SUBSTR(created_at, 1, 10), program_id ORDER BY SUBSTR(created_at, 1, 10) DESC, COUNT(*) DESC LIMIT 5000")]
        daily_visits = [{"day": row[0], "visits": int(row[1]), "unique_visitors": int(row[2])} for row in rows("SELECT SUBSTR(created_at, 1, 10), COUNT(*), COUNT(DISTINCT visitor_id) FROM fundetec_analytics_events WHERE event_name = 'visit' AND created_at >= ? GROUP BY SUBSTR(created_at, 1, 10) ORDER BY SUBSTR(created_at, 1, 10) DESC LIMIT 90")]
        return {
            "days": days,
            "visits": int(scalar("SELECT COUNT(*) FROM fundetec_analytics_events WHERE event_name = 'visit' AND created_at >= ?")),
            "unique_visitors": int(scalar("SELECT COUNT(DISTINCT visitor_id) FROM fundetec_analytics_events WHERE event_name = 'visit' AND created_at >= ?")),
            "avg_duration_seconds": round(float(scalar("SELECT COALESCE(AVG(duration_seconds), 0) FROM fundetec_analytics_events WHERE event_name = 'session_end' AND duration_seconds > 0 AND created_at >= ?")), 1),
            "program_views": int(scalar("SELECT COUNT(*) FROM fundetec_analytics_events WHERE event_name = 'program_view' AND created_at >= ?")),
            "category_views": int(scalar("SELECT COUNT(*) FROM fundetec_analytics_events WHERE event_name = 'category_view' AND created_at >= ?")),
            "whatsapp_clicks": int(scalar("SELECT COUNT(*) FROM fundetec_analytics_events WHERE event_name = 'whatsapp_click' AND created_at >= ?")),
            "wompi_clicks": int(scalar("SELECT COUNT(*) FROM fundetec_analytics_events WHERE event_name = 'wompi_click' AND created_at >= ?")),
            "enrollment_intents": int(scalar("SELECT COUNT(*) FROM fundetec_analytics_events WHERE event_name = 'enrollment_intent' AND created_at >= ?")),
            "categories": categories,
            "programs": programs,
            "daily_programs": daily_programs,
            "daily": daily_visits,
        }
    except Exception:
        app.logger.exception("analytics summary failed")
        raise
    finally:
        try:
            if cur is not None:
                cur.close()
        except Exception:
            pass
        conn.close()


@app.get("/api/analytics/summary")
def analytics_summary():
    if not admin_authorized():
        return jsonify({"error": "No autorizado"}), 401
    try:
        return jsonify(analytics_snapshot(analytics_days()))
    except Exception:
        return jsonify({"error": "No se pudieron leer las estadísticas"}), 503


@app.get("/api/analytics/export.xlsx")
def analytics_export():
    if not admin_authorized():
        return jsonify({"error": "No autorizado"}), 401
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill

        days = analytics_days()
        data = analytics_snapshot(days)
        config = read_config() or {}
        category_map = {str(c.get("id")): c.get("titulo", c.get("id", "")) for c in config.get("cats", [])}
        wb = Workbook()
        summary = wb.active or wb.create_sheet()
        summary.title = "Resumen programas"
        header_fill = PatternFill("solid", fgColor="1E3A8A")
        header_font = Font(color="FFFFFF", bold=True)

        def write_sheet(ws, headers, rows_data, widths):
            ws.append(headers)
            for cell in ws[1]:
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            for row in rows_data:
                ws.append(row)
            for column, width in widths.items():
                ws.column_dimensions[column].width = width
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions
            for row in ws.iter_rows():
                for cell in row:
                    cell.alignment = Alignment(vertical="top", wrap_text=True)

        write_sheet(summary, ["Programa", "Categoría", f"Vistas últimos {days} días", "Visitantes únicos"], [[p["title"], category_map.get(str(p["category_id"]), p["category_id"]), p["views"], p["unique_visitors"]] for p in data["programs"]], {"A": 46, "B": 28, "C": 20, "D": 18})
        daily = wb.create_sheet("Conteo diario")
        write_sheet(daily, ["Fecha", "Programa", "Vistas", "Visitantes únicos"], [[p["day"], p["title"], p["views"], p["unique_visitors"]] for p in data["daily_programs"]], {"A": 14, "B": 46, "C": 12, "D": 18})
        sections = wb.create_sheet("Secciones")
        write_sheet(sections, ["Sección", "Vistas", "Visitantes únicos"], [[c["title"], c["views"], c["unique_visitors"]] for c in data["categories"]], {"A": 36, "B": 12, "C": 18})
        visits = wb.create_sheet("Visitas diarias")
        write_sheet(visits, ["Fecha", "Visitas", "Visitantes únicos"], [[v["day"], v["visits"], v["unique_visitors"]] for v in data["daily"]], {"A": 14, "B": 12, "C": 18})
        output = BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, as_attachment=True, download_name=f"fundetec_analitica_{days}_dias.xlsx", mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except ImportError:
        return jsonify({"error": "La exportación de Excel aún no está disponible"}), 503
    except Exception:
        app.logger.exception("analytics export failed")
        return jsonify({"error": "No se pudo generar el Excel"}), 503


@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def static_files(path):
    requested = STATIC_DIR / path
    if path and requested.is_file():
        response = send_from_directory(STATIC_DIR, path)
    elif path.startswith("api/"):
        return jsonify({"error": "No encontrado"}), 404
    elif re.search(r"\.(?:png|jpe?g|webp|gif|svg|ico|css|js|json|map)$", path, re.I):
        return "", 404
    else:
        response = send_from_directory(STATIC_DIR, "index.html")
    if not path or not requested.is_file() or requested.suffix.lower() in {".html", ".htm"}:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "3000"))
    if not os.environ.get("DATABASE_URL", "").strip():
        app.logger.warning("Sin DATABASE_URL: los datos se guardan en %s. Conserva esa carpeta entre despliegues.", SQLITE_PATH)
    try:
        from waitress import serve
    except ImportError:
        app.run(host="0.0.0.0", port=port)
    else:
        serve(app, host="0.0.0.0", port=port, threads=8)
