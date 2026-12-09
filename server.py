import html
import os
import re
import secrets
import sqlite3
import threading
import webbrowser
from datetime import datetime, timedelta, timezone
from functools import wraps

from dotenv import load_dotenv
from flask import (
    Flask, Response, jsonify, redirect, render_template, request, session, url_for,
)
from openai import OpenAI
from werkzeug.security import check_password_hash, generate_password_hash

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "users.db")

client = OpenAI(
    api_key=os.getenv("GROQ_API_KEY"),
    base_url="https://api.groq.com/openai/v1",
)

# Text-only chat model
MODEL = "openai/gpt-oss-20b"
# Image-understanding model (used only when a message has images).
# Check the current list at https://console.groq.com/docs/vision
VISION_MODEL = "qwen/qwen3.8-27b"

MAX_IMAGES = 5
MAX_TEXT_CHARS = 300000
DAILY_UPLOAD_LIMIT = 5
IST = timezone(timedelta(hours=5, minutes=30))
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def get_secret_key():
    """Use SECRET_KEY from .env, else create one once and keep it in secret.key."""
    key = os.getenv("SECRET_KEY")
    if key:
        return key
    path = os.path.join(BASE_DIR, "secret.key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()


app = Flask(__name__)
app.secret_key = get_secret_key()
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024
# Login lakshat thevaycha asel (30 divas), tar khali chi line uncomment kara:
# app.permanent_session_lifetime = timedelta(days=30)


# ---------- database ----------
def db_connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db_connect()
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if cols and "email" not in cols:
        # Old username-based table: keep it as a backup, create a new one
        conn.execute("DROP TABLE IF EXISTS users_old")
        conn.execute("ALTER TABLE users RENAME TO users_old")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS users (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               email TEXT UNIQUE NOT NULL,
               password_hash TEXT NOT NULL
           )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS uploads (
               user_id INTEGER NOT NULL,
               day TEXT NOT NULL,
               count INTEGER NOT NULL DEFAULT 0,
               PRIMARY KEY (user_id, day)
           )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS activity (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               email TEXT,
               action TEXT,
               at TEXT
           )"""
    )
    conn.commit()
    conn.close()


def find_user(email):
    conn = db_connect()
    row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    conn.close()
    return row


def create_user(email, password):
    conn = db_connect()
    try:
        conn.execute(
            "INSERT INTO users (email, password_hash) VALUES (?, ?)",
            (email, generate_password_hash(password)),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def uploads_used(user_id):
    day = datetime.now(IST).date().isoformat()
    conn = db_connect()
    row = conn.execute(
        "SELECT count FROM uploads WHERE user_id = ? AND day = ?", (user_id, day)
    ).fetchone()
    conn.close()
    return row["count"] if row else 0


def add_uploads(user_id, n):
    day = datetime.now(IST).date().isoformat()
    conn = db_connect()
    conn.execute(
        """INSERT INTO uploads (user_id, day, count) VALUES (?, ?, ?)
           ON CONFLICT(user_id, day) DO UPDATE SET count = count + ?""",
        (user_id, day, n, n),
    )
    conn.commit()
    conn.close()


def log_activity(email, action):
    """Record who did what (no message text, no passwords)."""
    try:
        conn = db_connect()
        conn.execute(
            "INSERT INTO activity (email, action, at) VALUES (?, ?, ?)",
            (str(email)[:254], action, datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass  # logging must never break the app


# ---------- auth ----------
def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            if request.method == "POST":
                return jsonify(error="Please log in again."), 401
            return redirect(url_for("login"))
        return f(*args, **kwargs)

    return wrapper


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("auth.html", mode="register")

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    confirm = request.form.get("confirm", "")

    error = None
    if not EMAIL_RE.match(email) or len(email) > 254:
        error = "Please enter a valid email address."
    elif len(password) < 6:
        error = "Password must be at least 6 characters."
    elif password != confirm:
        error = "Passwords do not match."
    elif not create_user(email, password):
        error = "An account with this email already exists."

    if error:
        return render_template("auth.html", mode="register", error=error, email=email)
    log_activity(email, "register")
    return redirect(url_for("login", registered=1))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if "user_id" in session:
            return redirect(url_for("index"))
        info = "Account created. Please log in." if request.args.get("registered") else None
        return render_template("auth.html", mode="login", info=info)

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    user = find_user(email)
    if not user or not check_password_hash(user["password_hash"], password):
        log_activity(email, "login_failed")
        return render_template(
            "auth.html", mode="login", error="Wrong email or password.", email=email
        )

    session.clear()
    session["user_id"] = user["id"]
    session["email"] = user["email"]
    log_activity(user["email"], "login")
    # session.permanent = True   # <- login 30 divas thevaychya asel tar uncomment kara
    return redirect(url_for("index"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- chat ----------
def friendly_error(e):
    text = str(e).lower()
    if "connection" in text or "timed out" in text:
        return "Internet / connection problem. Please check your network and try again."
    if "401" in text or "invalid api key" in text:
        return "API key is wrong. Check GROQ_API_KEY in your .env file."
    if "413" in text or "too large" in text:
        return "File or image is too large. Try a smaller one."
    if "429" in text or "rate" in text:
        return "Free limit reached. Wait a minute and try again."
    if "404" in text or "model" in text:
        return "Model not found. Change MODEL / VISION_MODEL in server.py."
    return f"Something went wrong: {e}"


def build_messages(raw):
    """Convert browser messages into API messages.
    Keeps only the latest MAX_IMAGES images. Returns (messages, has_images)."""
    out = []
    used = 0
    has_images = False
    for m in reversed(raw):
        imgs = m.get("images") or []
        allow = MAX_IMAGES - used
        imgs = imgs[-allow:] if allow > 0 else []
        used += len(imgs)
        text = m.get("content", "") or ""
        if imgs:
            has_images = True
            if not text:
                text = "Please look at the attached image."
            parts = [{"type": "text", "text": text}]
            parts += [{"type": "image_url", "image_url": {"url": u}} for u in imgs]
            out.append({"role": m["role"], "content": parts})
        else:
            out.append({"role": m["role"], "content": text})
    out.reverse()
    return out, has_images


@app.route("/")
@login_required
def index():
    # index.html uses the variable name "username"; it now holds the email
    return render_template(
        "index.html", username=session["email"], uid=session["user_id"]
    )


@app.route("/extract", methods=["POST"])
@login_required
def extract():
    """Extract text from an uploaded PDF."""
    f = request.files.get("file")
    if not f:
        return jsonify(error="No file received."), 400
    if uploads_used(session["user_id"]) >= DAILY_UPLOAD_LIMIT:
        return jsonify(
            error=f"Daily limit reached ({DAILY_UPLOAD_LIMIT} uploads per day). Try again tomorrow."
        ), 400
    try:
        from pypdf import PdfReader

        reader = PdfReader(f.stream)
        text = "\n".join((page.extract_text() or "") for page in reader.pages).strip()
    except Exception as e:
        return jsonify(error=f"Could not read PDF: {e}"), 400
    if not text:
        return jsonify(error="No text found. This PDF may be a scanned image."), 400
    add_uploads(session["user_id"], 1)
    log_activity(session["email"], "pdf_upload")
    return jsonify(text=text[:MAX_TEXT_CHARS])


@app.route("/chat", methods=["POST"])
@login_required
def chat():
    data = request.get_json()
    raw_messages = data.get("messages", [])
    log_activity(session["email"], "chat")

    # Daily upload limit for photos (only the newest message's images count)
    new_imgs = len(raw_messages[-1].get("images") or []) if raw_messages else 0
    if new_imgs:
        left = DAILY_UPLOAD_LIMIT - uploads_used(session["user_id"])
        if new_imgs > left:
            return Response(
                f"⚠️ Daily upload limit reached ({DAILY_UPLOAD_LIMIT} per day). "
                f"You have {max(left, 0)} left today. Try again tomorrow.",
                mimetype="text/plain",
            )
        add_uploads(session["user_id"], new_imgs)
        log_activity(session["email"], f"photo_upload x{new_imgs}")

    api_messages, has_images = build_messages(raw_messages)
    messages = [
        {"role": "system", "content": (
            "You are a helpful assistant. "
            "Always reply in the same language the user writes in. "
            "If the user writes in Marathi or Hinglish, reply in Marathi or Hinglish. "
            "If the message has only an image and no text, reply in English. "
            "Never reply in Chinese unless the user writes in Chinese."
        )}
    ] + api_messages
    model = VISION_MODEL if has_images else MODEL

    def generate():
        try:
            stream = client.chat.completions.create(
                model=model, messages=messages, stream=True
            )
            for chunk in stream:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        except Exception as e:
            yield "\n\n⚠️ " + friendly_error(e)

    return Response(generate(), mimetype="text/plain")


@app.route("/sw.js")
def service_worker():
    return app.send_static_file("sw.js"), 200, {"Content-Type": "application/javascript"}


@app.route("/admin")
def admin():
    """Owner-only page. Open /admin?key=<ADMIN_KEY>. Shows emails and activity, never passwords."""
    key = os.getenv("ADMIN_KEY")
    if not key or request.args.get("key") != key:
        return "Not allowed", 403

    day = datetime.now(IST).date().isoformat()
    conn = db_connect()
    users = conn.execute(
        """SELECT u.email,
                  (SELECT COUNT(*) FROM activity a WHERE a.email = u.email AND a.action = 'chat') AS chats,
                  (SELECT COUNT(*) FROM activity a WHERE a.email = u.email AND a.action LIKE '%upload%') AS uploads,
                  (SELECT MAX(at) FROM activity a WHERE a.email = u.email) AS last_seen
           FROM users u ORDER BY last_seen DESC"""
    ).fetchall()
    acts = conn.execute(
        "SELECT email, action, at FROM activity ORDER BY id DESC LIMIT 300"
    ).fetchall()
    conn.close()

    e = html.escape
    page = "<h2>Users</h2><table border=1 cellpadding=6><tr><th>Email</th><th>Chats</th><th>Uploads</th><th>Last activity (IST)</th></tr>"
    for u in users:
        page += f"<tr><td>{e(u['email'])}</td><td>{u['chats']}</td><td>{u['uploads']}</td><td>{e(u['last_seen'] or '-')}</td></tr>"
    page += f"</table><p>Total users: {len(users)} | Day: {day}</p>"
    page += "<h2>Recent activity (IST)</h2><table border=1 cellpadding=6><tr><th>Time</th><th>Email</th><th>Action</th></tr>"
    for a in acts:
        page += f"<tr><td>{e(a['at'])}</td><td>{e(a['email'] or '-')}</td><td>{e(a['action'])}</td></tr>"
    page += "</table>"
    return page


init_db()

if __name__ == "__main__":
    if os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        threading.Timer(1.0, lambda: webbrowser.open("http://127.0.0.1:5000")).start()
    app.run(debug=True, port=5000)