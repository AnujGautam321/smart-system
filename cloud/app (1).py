# app.py (FULL UPDATED - OpenStack)
# - Receives Pi data: POST /api/ingest
# - Latest: GET /api/latest
# - Full history: GET /api/history (from DB)
# - Minute snapshots: GET /api/minute (1 row per minute)
# - Email alerts (optional via env vars)
# - Persistent storage: SQLite

from flask import Flask, jsonify, render_template, request
from flask_cors import CORS
from collections import deque
from datetime import datetime
import os
import time
import json
import sqlite3
import smtplib
import ssl
from email.message import EmailMessage

app = Flask(__name__)
CORS(app)

# -----------------------
# In-memory cache
# -----------------------
HISTORY_MAX = 2000
history = deque(maxlen=HISTORY_MAX)
latest = None

# -----------------------
# SQLite DB
# -----------------------
DB_PATH = os.environ.get("DB_PATH", "everest.db")


def db_connect():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def db_init():
    conn = db_connect()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ingest_ts TEXT NOT NULL,      -- cloud ingestion timestamp (UTC ISO)
                pi_ts REAL,                   -- payload "ts" from Pi (unix seconds)
                source_ip TEXT,
                payload_json TEXT NOT NULL
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_readings_ingest_ts ON readings(ingest_ts);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_readings_pi_ts ON readings(pi_ts);")

        # NEW: minute snapshots (1 row per minute)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS minute_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                minute_ts INTEGER NOT NULL UNIQUE,   -- unix minute start (e.g., 1700000000)
                payload_json TEXT NOT NULL
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_minute_ts ON minute_snapshots(minute_ts);")

        conn.commit()
    finally:
        conn.close()


def db_insert_reading(payload: dict, ingest_ts_iso: str, source_ip: str):
    conn = db_connect()
    try:
        pi_ts = payload.get("ts")
        payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        conn.execute(
            "INSERT INTO readings (ingest_ts, pi_ts, source_ip, payload_json) VALUES (?, ?, ?, ?)",
            (ingest_ts_iso, float(pi_ts) if isinstance(pi_ts, (int, float)) else None, source_ip, payload_json),
        )
        conn.commit()
    finally:
        conn.close()


def db_get_latest_payload():
    conn = db_connect()
    try:
        row = conn.execute("SELECT payload_json FROM readings ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        return json.loads(row["payload_json"])
    finally:
        conn.close()


def db_get_history(n: int | None = None):
    limit = int(n) if isinstance(n, int) and n > 0 else 500
    limit = min(limit, 5000)

    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT payload_json FROM readings ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()

        items = [json.loads(r["payload_json"]) for r in rows]
        items.reverse()  # oldest -> newest
        return items
    finally:
        conn.close()


def save_minute_snapshot(payload: dict):
    """
    Save one snapshot per minute (minute_ts is start of minute).
    If the row already exists for this minute, do nothing.
    """
    minute_ts = int(time.time() // 60 * 60)

    conn = db_connect()
    try:
        # INSERT OR IGNORE ensures only 1 per minute
        payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        conn.execute(
            "INSERT OR IGNORE INTO minute_snapshots (minute_ts, payload_json) VALUES (?, ?)",
            (minute_ts, payload_json),
        )
        conn.commit()
    finally:
        conn.close()


def db_get_minute_snapshots(n: int | None = None):
    """
    Returns newest -> oldest (frontend can reverse if needed).
    """
    limit = int(n) if isinstance(n, int) and n > 0 else 10
    limit = min(limit, 1440)  # up to 1 day of minutes

    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT minute_ts, payload_json FROM minute_snapshots ORDER BY minute_ts DESC LIMIT ?",
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            d = json.loads(r["payload_json"])
            d["minute_ts"] = int(r["minute_ts"])
            out.append(d)
        return out
    finally:
        conn.close()


# Init DB on startup
db_init()

# -----------------------
# Optional API key
# -----------------------
API_KEY = os.environ.get("API_KEY", "")  # leave empty to disable


def auth_ok(req) -> bool:
    if not API_KEY:
        return True
    return req.headers.get("X-API-Key", "") == API_KEY


# -----------------------
# Email alerts (optional)
# -----------------------
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
SMTP_FROM = os.environ.get("SMTP_FROM", SMTP_USER)
ALERT_EMAIL_TO = os.environ.get("ALERT_EMAIL_TO", "")  # comma-separated

ALERT_TEMP_HIGH_C = float(os.environ.get("ALERT_TEMP_HIGH_C", "35"))
ALERT_TEMP_LOW_C = float(os.environ.get("ALERT_TEMP_LOW_C", "0"))
ALERT_HUM_HIGH_PCT = float(os.environ.get("ALERT_HUM_HIGH_PCT", "80"))
ALERT_HUM_LOW_PCT = float(os.environ.get("ALERT_HUM_LOW_PCT", "20"))
ALERT_ECO2_HIGH_PPM = float(os.environ.get("ALERT_ECO2_HIGH_PPM", "1500"))
ALERT_IAQ_HIGH = float(os.environ.get("ALERT_IAQ_HIGH", "200"))

ALERT_COOLDOWN_S = int(os.environ.get("ALERT_COOLDOWN_S", "600"))
_last_alert_sent: dict[str, float] = {}


def _email_enabled() -> bool:
    return bool(SMTP_HOST and SMTP_PORT and SMTP_FROM and ALERT_EMAIL_TO)


def send_email_alert(subject: str, body: str) -> bool:
    if not _email_enabled():
        return False

    recipients = [x.strip() for x in ALERT_EMAIL_TO.split(",") if x.strip()]
    if not recipients:
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = SMTP_FROM
    msg["To"] = ", ".join(recipients)
    msg.set_content(body)

    try:
        context = ssl.create_default_context()
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            if SMTP_USER and SMTP_PASS:
                server.login(SMTP_USER, SMTP_PASS)
            server.send_message(msg)
        return True
    except Exception as e:
        print("[ALERT] Email send failed:", e)
        return False


def _cooldown_ok(key: str, now_ts: float) -> bool:
    last = _last_alert_sent.get(key, 0.0)
    return (now_ts - last) >= ALERT_COOLDOWN_S


def check_and_send_alerts(payload: dict):
    if not _email_enabled():
        return

    now_ts = time.time()
    temp = payload.get("aht_temp_c")
    hum = payload.get("humidity_pct")
    eco2 = payload.get("eco2_ppm")
    iaq = payload.get("iaq_index")

    alerts: list[tuple[str, str]] = []

    if isinstance(temp, (int, float)):
        if temp >= ALERT_TEMP_HIGH_C:
            alerts.append(("TEMP_HIGH", f"Temperature HIGH: {temp:.2f} °C (>= {ALERT_TEMP_HIGH_C})"))
        elif temp <= ALERT_TEMP_LOW_C:
            alerts.append(("TEMP_LOW", f"Temperature LOW: {temp:.2f} °C (<= {ALERT_TEMP_LOW_C})"))

    if isinstance(hum, (int, float)):
        if hum >= ALERT_HUM_HIGH_PCT:
            alerts.append(("HUM_HIGH", f"Humidity HIGH: {hum:.1f} % (>= {ALERT_HUM_HIGH_PCT})"))
        elif hum <= ALERT_HUM_LOW_PCT:
            alerts.append(("HUM_LOW", f"Humidity LOW: {hum:.1f} % (<= {ALERT_HUM_LOW_PCT})"))

    if isinstance(eco2, (int, float)) and eco2 >= ALERT_ECO2_HIGH_PPM:
        alerts.append(("ECO2_HIGH", f"eCO₂ HIGH: {eco2:.0f} ppm (>= {ALERT_ECO2_HIGH_PPM})"))

    if isinstance(iaq, (int, float)) and iaq >= ALERT_IAQ_HIGH:
        alerts.append(("IAQ_HIGH", f"IAQ HIGH: {iaq:.0f} (>= {ALERT_IAQ_HIGH})"))

    if not alerts:
        return

    triggered_lines = []
    triggered_keys = []
    for key, line in alerts:
        if _cooldown_ok(key, now_ts):
            triggered_lines.append(line)
            triggered_keys.append(key)

    if not triggered_lines:
        return

    subject = "🚨 Everest Dashboard Alert"
    body = "\n".join([
        "Everest Smart-system detected threshold exceedance:",
        "",
        *[f"- {x}" for x in triggered_lines],
        "",
        f"Cloud time (UTC): {datetime.utcnow().isoformat()}",
        "",
        "Latest payload:",
        json.dumps(payload, indent=2, ensure_ascii=False),
    ])

    if send_email_alert(subject, body):
        for key in triggered_keys:
            _last_alert_sent[key] = now_ts


# -----------------------
# Routes
# -----------------------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/ingest", methods=["POST"])
def api_ingest():
    global latest

    if not auth_ok(request):
        return jsonify({"ok": False, "error": "unauthorized"}), 401

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "invalid_json"}), 400

    ingest_ts_iso = datetime.utcnow().isoformat()
    source_ip = request.remote_addr

    body["cloud_ts"] = ingest_ts_iso
    body["source_ip"] = source_ip

    latest = body
    history.append(body)

    # Persist full reading
    try:
        db_insert_reading(body, ingest_ts_iso, source_ip)
    except Exception as e:
        print("[DB] insert failed:", e)

    # Persist 1-per-minute snapshot (NEW)
    try:
        save_minute_snapshot(body)
    except Exception as e:
        print("[DB] minute snapshot failed:", e)

    # Alerts (optional)
    try:
        check_and_send_alerts(body)
    except Exception as e:
        print("[ALERT] check failed:", e)

    return jsonify({"ok": True})


@app.route("/api/latest")
def api_latest():
    global latest
    if latest is not None:
        return jsonify(latest), 200

    # fallback to DB after restart
    try:
        db_latest = db_get_latest_payload()
        if db_latest is not None:
            latest = db_latest
            return jsonify(db_latest), 200
    except Exception as e:
        print("[DB] latest fetch failed:", e)

    return jsonify({"status": "warming_up"}), 200


@app.route("/api/history")
def api_history():
    n = request.args.get("n", default=None, type=int)
    try:
        return jsonify(db_get_history(n=n)), 200
    except Exception as e:
        print("[DB] history fetch failed:", e)
        data = list(history)
        if n is not None and n > 0:
            data = data[-n:]
        return jsonify(data), 200


# NEW: minute snapshots endpoint
@app.route("/api/minute")
def api_minute():
    n = request.args.get("n", default=10, type=int)
    try:
        return jsonify(db_get_minute_snapshots(n=n)), 200
    except Exception as e:
        print("[DB] minute fetch failed:", e)
        return jsonify([]), 200


@app.route("/api/calibrate", methods=["POST"])
def api_calibrate():
    return jsonify({"ok": False, "error": "calibration_not_supported_on_cloud"}), 400


if __name__ == "__main__":
    db_init()
    app.run(host="0.0.0.0", port=5000, debug=True)
