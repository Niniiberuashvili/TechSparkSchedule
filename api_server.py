import hashlib
import json
import os
import secrets
import sqlite3
import smtplib
from email.message import EmailMessage
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory, session
from flask_cors import CORS
from werkzeug.security import check_password_hash, generate_password_hash

from timetable_engine import (
    ScheduleError,
    _class_sort_key,
    build_schedule,
    parse_extra_text,
    validate_schedule,
)

BASE_DIR = Path(__file__).parent
ROOT_DIR = BASE_DIR.parent
APP_DB_PATH = BASE_DIR / "smart_schedule_app.db"

for env_candidate in [BASE_DIR / ".env", ROOT_DIR / ".env"]:
    if env_candidate.exists():
        for line in env_candidate.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

app = Flask(__name__, static_folder=str(BASE_DIR))
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-secret-change-in-production")
CORS(app, supports_credentials=True)

DEFAULT_DAYS = ["ორშაბათი", "სამშაბათი", "ოთხშაბათი", "ხუთშაბათი", "პარასკევი"]
DEFAULT_PERIODS = [1, 2, 3, 4, 5, 6, 7]

PLANS = {
    "free": {
        "id": "free",
        "name": "Free",
        "price_gel": 0,
        "max_classes": 999999,
        "max_teachers": 999999,
        "features": [
            "3 გადანაცვლების უფლება",
        ],
    },
    "pro": {
        "id": "pro",
        "name": "Pro",
        "price_gel": 50,
        "max_classes": 999999,
        "max_teachers": 999999,
        "features": [
            "ულიმიტო კლასები",
            "ულიმიტო მასწავლებლები",
            "დინამიკური გადანაცვლება და ჩანაცვლება ულიმიტოდ",
        ],
    },
}


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(APP_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                school_title TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                plan_id TEXT NOT NULL DEFAULT 'free',
                created_at TEXT NOT NULL
            )
            """
        )
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
        if "school_title" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN school_title TEXT NOT NULL DEFAULT ''")
            if "full_name" in cols:
                conn.execute("UPDATE users SET school_title = full_name WHERE school_title = ''")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                plan_id TEXT NOT NULL,
                amount_gel INTEGER NOT NULL,
                card_last4 TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users (id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS contact_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schedules (
                school_id INTEGER PRIMARY KEY,
                rows_json TEXT NOT NULL,
                signature TEXT NOT NULL,
                absences_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                FOREIGN KEY (school_id) REFERENCES user_schools (id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_schools (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                city TEXT NOT NULL DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 0,
                weekdays_csv TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users (id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS grades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                school_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                FOREIGN KEY (school_id) REFERENCES user_schools (id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS teachers (
                id TEXT PRIMARY KEY,
                school_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                subject TEXT NOT NULL,
                FOREIGN KEY (school_id) REFERENCES user_schools (id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lessons (
                id TEXT PRIMARY KEY,
                school_id INTEGER NOT NULL,
                grade_name TEXT NOT NULL,
                subject TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 1,
                teacher_id TEXT NOT NULL,
                preferred_days_csv TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (school_id) REFERENCES user_schools (id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS password_reset_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES users (id)
            )
            """
        )


init_db()


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, email, school_title, plan_id, created_at FROM users WHERE id = ?",
            (uid,),
        ).fetchone()
    return dict(row) if row else None


def create_school_record(conn: sqlite3.Connection, user_id: int, name: str, city: str = "", make_active: bool = True) -> int:
    if make_active:
        conn.execute("UPDATE user_schools SET is_active = 0 WHERE user_id = ?", (user_id,))
    cur = conn.execute(
        """
        INSERT INTO user_schools (user_id, name, city, is_active, weekdays_csv)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, name.strip(), city.strip(), 1 if make_active else 0, ",".join(DEFAULT_DAYS)),
    )
    return cur.lastrowid


def school_signature(school_obj: dict) -> str:
    blob = {
        "days": school_obj.get("weekdays"),
        "grades": school_obj.get("grades"),
        "teachers": [(t["id"], t["name"], t["subject"]) for t in school_obj.get("teachers", [])],
        "lessons": [
            (l["id"], l["gradeName"], l["subject"], l["count"], l["teacherId"], l["preferredDays"])
            for l in school_obj.get("lessons", [])
        ],
    }
    return hashlib.sha1(json.dumps(blob, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def send_reset_email(to_email: str, reset_link: str) -> bool:
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip()
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    sender = os.environ.get("SMTP_FROM", user).strip()

    if not user or not password or not sender:
        return False

    msg = EmailMessage()
    msg["Subject"] = "Smart-Schedule — პაროლის აღდგენა"
    msg["From"] = sender
    msg["To"] = to_email
    msg.set_content(
        f"გამარჯობა,\n\n"
        f"პაროლის აღსადგენად გადადით ბმულზე (მოქმედებს 20 წუთი):\n"
        f"{reset_link}\n\n"
        f"თუ ეს მოთხოვნა თქვენ არ გამოგიგზავნიათ, უგულებელყოფეთ ეს წერილი."
    )

    with smtplib.SMTP(host, port, timeout=15) as server:
        server.starttls()
        server.login(user, password)
        server.send_message(msg)
    return True


def owns_school(conn: sqlite3.Connection, user_id: int, school_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM user_schools WHERE id = ? AND user_id = ?", (school_id, user_id)
    ).fetchone() is not None


def save_schedule(conn: sqlite3.Connection, school_obj: dict, rows: list[dict], absences: list[dict]) -> None:
    conn.execute(
        """
        INSERT INTO schedules (school_id, rows_json, signature, absences_json, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(school_id) DO UPDATE SET
            rows_json = excluded.rows_json,
            signature = excluded.signature,
            absences_json = excluded.absences_json,
            created_at = excluded.created_at
        """,
        (
            school_obj["id"],
            json.dumps(rows, ensure_ascii=False),
            school_signature(school_obj),
            json.dumps(absences, ensure_ascii=False),
            datetime.now(timezone.utc).isoformat(),
        ),
    )


def attach_saved_schedule(conn: sqlite3.Connection, school_obj: dict) -> None:
    row = conn.execute("SELECT * FROM schedules WHERE school_id = ?", (school_obj["id"],)).fetchone()
    if not row:
        school_obj["schedule"] = None
        school_obj["scheduleMeta"] = None
        return
    school_obj["schedule"] = json.loads(row["rows_json"])
    school_obj["scheduleMeta"] = {
        "createdAt": row["created_at"],
        "stale": row["signature"] != school_signature(school_obj),
        "absences": json.loads(row["absences_json"] or "[]"),
    }


def build_user_payload(user: dict) -> dict:
    with get_conn() as conn:
        school_rows = conn.execute(
            "SELECT * FROM user_schools WHERE user_id = ? ORDER BY id ASC",
            (user["id"],),
        ).fetchall()

        schools_out = []
        active_school = None

        for s in school_rows:
            sid = s["id"]
            weekdays = [x for x in (s["weekdays_csv"] or "").split(",") if x] or list(DEFAULT_DAYS)
            grades = sorted(
                [
                    r["name"]
                    for r in conn.execute("SELECT name FROM grades WHERE school_id = ? ORDER BY id ASC", (sid,)).fetchall()
                ],
                key=_class_sort_key,
            )
            teachers = [
                dict(r)
                for r in conn.execute("SELECT id, name, subject FROM teachers WHERE school_id = ? ORDER BY rowid ASC", (sid,)).fetchall()
            ]
            lesson_rows = conn.execute(
                "SELECT id, grade_name, subject, count, teacher_id, preferred_days_csv FROM lessons WHERE school_id = ? ORDER BY rowid ASC",
                (sid,),
            ).fetchall()
            lessons = sorted(
                [
                    {
                        "id": lr["id"],
                        "gradeName": lr["grade_name"],
                        "subject": lr["subject"],
                        "count": lr["count"],
                        "teacherId": lr["teacher_id"],
                        "preferredDays": [d for d in (lr["preferred_days_csv"] or "").split(",") if d],
                    }
                    for lr in lesson_rows
                ],
                key=lambda item: _class_sort_key(item["gradeName"]),
            )

            s_dict = {
                "id": sid,
                "name": s["name"],
                "city": s["city"] or "",
                "weekdays": weekdays,
                "grades": grades,
                "teachers": teachers,
                "lessons": lessons,
            }
            attach_saved_schedule(conn, s_dict)
            schools_out.append(s_dict)
            if s["is_active"] == 1:
                active_school = s_dict

        if not active_school and schools_out:
            active_school = schools_out[0]

        payments = [
            dict(r)
            for r in conn.execute(
                "SELECT id, plan_id, amount_gel, card_last4, status, created_at FROM payments WHERE user_id = ? ORDER BY id DESC LIMIT 10",
                (user["id"],),
            ).fetchall()
        ]

    plan_info = PLANS.get(user["plan_id"], PLANS["free"])
    return {
        "authenticated": True,
        "user": {
            "id": user["id"],
            "email": user["email"],
            "schoolTitle": user["school_title"],
            "planId": user["plan_id"],
            "plan": plan_info,
        },
        "plans": list(PLANS.values()),
        "payments": payments,
        "schools": schools_out,
        "activeSchoolId": active_school["id"] if active_school else None,
        "activeSchool": active_school,
    }


@app.route("/")
def serve_index():
    html_in_folder = BASE_DIR / "index.html"
    if html_in_folder.exists():
        return send_from_directory(str(BASE_DIR), "index.html")
    return send_from_directory(str(ROOT_DIR), "index.html")


@app.post("/api/contact")
def api_contact():
    body = request.get_json(force=True) or {}
    name = (body.get("name") or "").strip()[:120]
    email = (body.get("email") or "").strip()[:160]
    phone = (body.get("phone") or "").strip()[:40]
    message = (body.get("message") or "").strip()[:4000]
    if not name or "@" not in email or not message:
        return jsonify({"error": "შეავსეთ სახელი, სწორი ელფოსტა და შეტყობინება."}), 400
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO contact_messages (name, email, phone, message, created_at) VALUES (?, ?, ?, ?, ?)",
            (name, email, phone, message, datetime.now(timezone.utc).isoformat()),
        )
    return jsonify({"ok": True})


@app.post("/api/auth/signup")
def auth_signup():
    body = request.get_json(force=True) or {}
    email = (body.get("email") or "").strip().lower()
    school_name = (body.get("school_name") or "").strip()
    city = (body.get("city") or "").strip()
    password = body.get("password") or ""
    plan_id = body.get("plan_id") if body.get("plan_id") in PLANS else "free"

    if not email or not school_name or len(password) < 4:
        return jsonify({"error": "შეავსეთ სკოლის დასახელება, ელფოსტა და პაროლი (მინ. 4 სიმბოლო)."}), 400

    now = datetime.now(timezone.utc).isoformat()
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO users (email, school_title, password_hash, plan_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (email, school_name, generate_password_hash(password), plan_id, now),
            )
            user_id = cur.lastrowid
            create_school_record(conn, user_id, school_name, city=city, make_active=True)
    except sqlite3.IntegrityError:
        return jsonify({"error": "ეს ელფოსტა უკვე რეგისტრირებულია."}), 409

    session["user_id"] = user_id
    return jsonify(build_user_payload(current_user()))


@app.post("/api/auth/login")
def auth_login():
    body = request.get_json(force=True) or {}
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""

    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

    if not row or not check_password_hash(row["password_hash"], password):
        return jsonify({"error": "არასწორი ელფოსტა ან პაროლი."}), 401

    session["user_id"] = row["id"]
    return jsonify(build_user_payload(current_user()))


@app.post("/api/auth/logout")
def auth_logout():
    session.clear()
    return jsonify({"authenticated": False})


@app.post("/api/auth/forgot-password")
def auth_forgot_password():
    body = request.get_json(force=True) or {}
    email = (body.get("email") or "").strip().lower()
    if not email:
        return jsonify({"error": "მიუთითეთ ელფოსტა."}), 400

    dev_reset_link = None
    with get_conn() as conn:
        user = conn.execute(
            "SELECT id, email FROM users WHERE lower(email) = ?",
            (email,),
        ).fetchone()
        if user:
            raw_token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            expires_at = (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat()

            conn.execute(
                "UPDATE password_reset_tokens SET used = 1 WHERE user_id = ? AND used = 0",
                (user["id"],),
            )
            conn.execute(
                """
                INSERT INTO password_reset_tokens (user_id, token_hash, expires_at, used)
                VALUES (?, ?, ?, 0)
                """,
                (user["id"], token_hash, expires_at),
            )
            dev_reset_link = f"http://127.0.0.1:5000/?reset_token={raw_token}"
            print("[DEV PASSWORD RESET LINK]:", dev_reset_link)

    resp = {"message": "თუ ეს ელფოსტა სისტემაშია, პაროლის აღდგენის ბმული გაიგზავნა."}
    if app.debug and dev_reset_link:
        resp["dev_reset_link"] = dev_reset_link
    return jsonify(resp), 200


@app.post("/api/auth/reset-password")
def auth_reset_password():
    body = request.get_json(force=True) or {}
    raw_token = (body.get("token") or "").strip()
    new_password = body.get("password") or ""

    if not raw_token or len(new_password) < 4:
        return jsonify({"error": "არასწორი ტოკენი ან მოკლე პაროლი (მინ. 4 სიმბოლო)."}), 400

    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now_iso = datetime.now(timezone.utc).isoformat()

    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, user_id, expires_at, used
            FROM password_reset_tokens
            WHERE token_hash = ?
            """,
            (token_hash,),
        ).fetchone()

        if not row or row["used"] or row["expires_at"] < now_iso:
            return jsonify({"error": "ბმული არასწორია ან ვადა გაუვიდა."}), 400

        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (generate_password_hash(new_password), row["user_id"]),
        )
        conn.execute(
            "UPDATE password_reset_tokens SET used = 1 WHERE id = ?",
            (row["id"],),
        )

    return jsonify({"message": "პაროლი წარმატებით განახლდა."}), 200


@app.get("/api/state")
def api_state():
    user = current_user()
    if not user:
        return jsonify({"authenticated": False, "plans": list(PLANS.values())}), 401
    return jsonify(build_user_payload(user))


@app.post("/api/schools")
def api_create_school():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(force=True) or {}
    name = (body.get("name") or "").strip()
    city = (body.get("city") or "").strip()
    if not name:
        return jsonify({"error": "სკოლის სახელი აუცილებელია."}), 400

    with get_conn() as conn:
        create_school_record(conn, user["id"], name, city=city, make_active=True)
    return jsonify(build_user_payload(user))


@app.post("/api/schools/active")
def api_set_active_school():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(force=True) or {}
    sid = int(body.get("school_id", 0))
    with get_conn() as conn:
        conn.execute("UPDATE user_schools SET is_active = 0 WHERE user_id = ?", (user["id"],))
        conn.execute("UPDATE user_schools SET is_active = 1 WHERE user_id = ? AND id = ?", (user["id"], sid))
    return jsonify(build_user_payload(user))


@app.post("/api/weekdays")
def api_update_weekdays():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(force=True) or {}
    sid = int(body.get("school_id", 0))
    days = [d for d in (body.get("weekdays") or []) if d in DEFAULT_DAYS]
    if not days:
        return jsonify({"error": "აირჩიეთ მინიმუმ ერთი დღე."}), 400

    with get_conn() as conn:
        conn.execute(
            "UPDATE user_schools SET weekdays_csv = ? WHERE id = ? AND user_id = ?",
            (",".join(days), sid, user["id"]),
        )
    return jsonify(build_user_payload(user))


@app.post("/api/grades")
def api_add_grade():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    plan = PLANS.get(user["plan_id"], PLANS["free"])
    body = request.get_json(force=True) or {}
    sid = int(body.get("school_id", 0))
    name = (body.get("name") or "").strip()
    if not name:
        return jsonify({"error": "კლასის სახელი აუცილებელია."}), 400

    with get_conn() as conn:
        if not owns_school(conn, user["id"], sid):
            return jsonify({"error": "სკოლა ვერ მოიძებნა."}), 404
        cnt = conn.execute("SELECT COUNT(*) AS c FROM grades WHERE school_id = ?", (sid,)).fetchone()["c"]
        if cnt >= plan["max_classes"]:
            return jsonify({"error": f"{plan['name']} პაკეტის ლიმიტია მაქსიმუმ {plan['max_classes']} კლასი. განაახლეთ პაკეტი."}), 403
        exists = conn.execute("SELECT 1 FROM grades WHERE school_id = ? AND name = ?", (sid, name)).fetchone()
        if not exists:
            conn.execute("INSERT INTO grades (school_id, name) VALUES (?, ?)", (sid, name))
    return jsonify(build_user_payload(user))


@app.delete("/api/grades")
def api_delete_grade():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(force=True) or {}
    sid = int(body.get("school_id", 0))
    name = (body.get("name") or "").strip()
    with get_conn() as conn:
        if not owns_school(conn, user["id"], sid):
            return jsonify({"error": "სკოლა ვერ მოიძებნა."}), 404
        conn.execute("DELETE FROM grades WHERE school_id = ? AND name = ?", (sid, name))
        conn.execute("DELETE FROM lessons WHERE school_id = ? AND grade_name = ?", (sid, name))
    return jsonify(build_user_payload(user))


@app.post("/api/teachers")
def api_add_teacher():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    plan = PLANS.get(user["plan_id"], PLANS["free"])
    body = request.get_json(force=True) or {}
    sid = int(body.get("school_id", 0))
    name = (body.get("name") or "").strip()
    subject = (body.get("subject") or "").strip()
    if not name or not subject:
        return jsonify({"error": "შეავსეთ მასწავლებლის სახელი და საგანი."}), 400

    with get_conn() as conn:
        if not owns_school(conn, user["id"], sid):
            return jsonify({"error": "სკოლა ვერ მოიძებნა."}), 404
        cnt = conn.execute("SELECT COUNT(*) AS c FROM teachers WHERE school_id = ?", (sid,)).fetchone()["c"]
        if cnt >= plan["max_teachers"]:
            return jsonify({"error": f"{plan['name']} პაკეტის ლიმიტია მაქსიმუმ {plan['max_teachers']} მასწავლებელი. განაახლეთ პაკეტი."}), 403
        tid = f"T_{int(datetime.now().timestamp() * 1000)}_{cnt + 1}"
        conn.execute("INSERT INTO teachers (id, school_id, name, subject) VALUES (?, ?, ?, ?)", (tid, sid, name, subject))
    return jsonify(build_user_payload(user))


@app.delete("/api/teachers")
def api_delete_teacher():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(force=True) or {}
    sid = int(body.get("school_id", 0))
    tid = body.get("teacher_id") or ""
    with get_conn() as conn:
        if not owns_school(conn, user["id"], sid):
            return jsonify({"error": "სკოლა ვერ მოიძებნა."}), 404
        used = conn.execute(
            "SELECT 1 FROM lessons WHERE school_id = ? AND teacher_id = ? LIMIT 1", (sid, tid)
        ).fetchone()
        if used:
            return jsonify({"error": "ამ მასწავლებელს გაკვეთილები აქვს მიბმული — ჯერ წაშალეთ ისინი."}), 409
        conn.execute("DELETE FROM teachers WHERE school_id = ? AND id = ?", (sid, tid))
    return jsonify(build_user_payload(user))


@app.post("/api/lessons")
def api_add_lesson():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(force=True) or {}
    sid = int(body.get("school_id", 0))
    grade_name = (body.get("grade_name") or "").strip()
    subject = (body.get("subject") or "").strip()
    count = max(1, min(15, int(body.get("count", 1))))
    teacher_id = (body.get("teacher_id") or "").strip()
    pref_days = [d for d in (body.get("preferred_days") or []) if d in DEFAULT_DAYS]

    if not grade_name or not subject or not teacher_id:
        return jsonify({"error": "აირჩიეთ კლასი, საგანი და მასწავლებელი."}), 400

    lid = f"L_{int(datetime.now().timestamp() * 1000)}"
    with get_conn() as conn:
        if not owns_school(conn, user["id"], sid):
            return jsonify({"error": "სკოლა ვერ მოიძებნა."}), 404
        if not conn.execute("SELECT 1 FROM grades WHERE school_id = ? AND name = ?", (sid, grade_name)).fetchone():
            return jsonify({"error": "კლასი ვერ მოიძებნა."}), 400
        if not conn.execute("SELECT 1 FROM teachers WHERE school_id = ? AND id = ?", (sid, teacher_id)).fetchone():
            return jsonify({"error": "მასწავლებელი ვერ მოიძებნა."}), 400
        conn.execute(
            """
            INSERT INTO lessons (id, school_id, grade_name, subject, count, teacher_id, preferred_days_csv)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (lid, sid, grade_name, subject, count, teacher_id, ",".join(pref_days)),
        )
    return jsonify(build_user_payload(user))


@app.delete("/api/lessons")
def api_delete_lesson():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(force=True) or {}
    sid = int(body.get("school_id", 0))
    lid = body.get("lesson_id") or ""
    with get_conn() as conn:
        if not owns_school(conn, user["id"], sid):
            return jsonify({"error": "სკოლა ვერ მოიძებნა."}), 404
        conn.execute("DELETE FROM lessons WHERE school_id = ? AND id = ?", (sid, lid))
    return jsonify(build_user_payload(user))


def _active_school_or_error(user: dict):
    payload = build_user_payload(user)
    school = payload.get("activeSchool")
    if not school:
        return None, (jsonify({"error": "აქტიური სკოლა არ მოიძებნა."}), 404)
    return school, None


@app.post("/api/schedule/save")
def api_save_manual_schedule():
    """Save a manually edited/built grid schedule for the active school."""
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    school, err = _active_school_or_error(user)
    if err:
        return err

    body = request.get_json(force=True) or {}
    raw_rows = body.get("rows") or []
    t_map = {t["id"]: t for t in school.get("teachers", [])}
    valid_days = set(school.get("weekdays") or DEFAULT_DAYS)
    valid_grades = set(school.get("grades") or [])

    clean_rows = []
    for r in raw_rows:
        if not isinstance(r, dict):
            continue
        day = (r.get("day") or "").strip()
        period = int(r.get("period") or 0)
        grade_name = (r.get("gradeName") or "").strip()
        subject = (r.get("subject") or "").strip()
        teacher_id = (r.get("teacherId") or "").strip()
        if day not in valid_days or period not in DEFAULT_PERIODS or grade_name not in valid_grades:
            continue
        if not subject or teacher_id not in t_map:
            continue
        t_obj = t_map[teacher_id]
        clean_rows.append({
            "day": day,
            "period": period,
            "gradeName": grade_name,
            "subject": subject,
            "lessonId": r.get("lessonId") or f"M_{day}_{period}_{grade_name}",
            "teacherId": teacher_id,
            "teacher": t_obj["name"],
            "isSubstitute": bool(r.get("isSubstitute", False)),
            "note": (r.get("note") or "ძირითადი").strip(),
        })

    order = {d: i for i, d in enumerate(DEFAULT_DAYS)}
    clean_rows.sort(key=lambda item: (order.get(item["day"], 99), item["period"], _class_sort_key(item["gradeName"])))

    with get_conn() as conn:
        save_schedule(conn, school, clean_rows, [])

    out = build_user_payload(user)
    out["checks"] = validate_schedule(school, clean_rows)
    return jsonify(out)


@app.post("/api/schedule/generate")
def api_generate_schedule():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    school, err = _active_school_or_error(user)
    if err:
        return err
    if not school["grades"] or not school["teachers"] or not school["lessons"]:
        return jsonify({"error": "ცხრილის შესადგენად დაამატეთ კლასები, მასწავლებლები და გაკვეთილები."}), 400
    try:
        rows = build_schedule(school)
    except ScheduleError as e:
        return jsonify({"error": str(e)}), 422
    with get_conn() as conn:
        save_schedule(conn, school, rows, [])
    out = build_user_payload(user)
    out["checks"] = validate_schedule(school, rows)
    return jsonify(out)


@app.post("/api/schedule/reschedule")
def api_reschedule():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    school, err = _active_school_or_error(user)
    if err:
        return err
    if not school.get("schedule"):
        return jsonify({"error": "ჯერ შეადგინეთ ძირითადი ცხრილი."}), 400

    body = request.get_json(force=True) or {}
    absences = [
        {"teacher_id": a.get("teacher_id"), "days": list(a.get("days") or [])}
        for a in (body.get("absences") or [])
        if isinstance(a, dict)
    ]
    extra_text = (body.get("extra_text") or "").strip()
    if extra_text:
        absences += parse_extra_text(extra_text, school["teachers"], school["weekdays"])
    if not absences:
        return jsonify({"error": "აირჩიეთ არმყოფი მასწავლებელი."}), 400

    try:
        updated = build_schedule(school, absences)
    except ScheduleError as e:
        return jsonify({"error": str(e)}), 422

    checks = validate_schedule(school, updated, absences)
    t_map = {t["id"]: t["name"] for t in school["teachers"]}
    parts = []
    for a in absences:
        if a["teacher_id"] in t_map:
            days = ", ".join(a["days"]) if a["days"] else "ყველა დღე"
            parts.append(f"{t_map[a['teacher_id']]} ({days})")
    sub_count = sum(1 for r in updated if r.get("isSubstitute"))
    moved = sum(
        1 for r in updated
        if not any(o["gradeName"] == r["gradeName"] and o["day"] == r["day"] and o["period"] == r["period"]
                   and o["lessonId"] == r.get("lessonId") for o in school["schedule"])
    )
    summary = (
        f"არმყოფი: {'; '.join(parts)}. გადაწყობილია {moved} გაკვეთილი, "
        f"ჩანაცვლებულია {sub_count}. ყველა კლასი შევსებულია ფანჯრების გარეშე და "
        f"არცერთი მასწავლებელი არ არის ორ კლასში ერთდროულად." if checks["ok"] else
        "ცხრილი შედგა, მაგრამ ვალიდაციამ პრობლემები აღმოაჩინა."
    )

    if body.get("save") and checks["ok"]:
        with get_conn() as conn:
            save_schedule(conn, school, updated, absences)

    return jsonify({
        "original": school["schedule"],
        "updated": updated,
        "summary": summary,
        "checks": checks,
        "saved": bool(body.get("save") and checks["ok"]),
    })


@app.post("/api/billing/checkout")
def api_billing_checkout():
    user = current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.get_json(force=True) or {}
    plan_id = body.get("plan_id") or "free"
    card_number = "".join(ch for ch in (body.get("card_number") or "4111222233334444") if ch.isdigit())

    if plan_id not in PLANS:
        return jsonify({"error": "არასწორი პაკეტი."}), 400

    plan = PLANS[plan_id]
    last4 = card_number[-4:] if len(card_number) >= 4 else "4242"
    now = datetime.now(timezone.utc).isoformat()

    with get_conn() as conn:
        conn.execute("UPDATE users SET plan_id = ? WHERE id = ?", (plan_id, user["id"]))
        conn.execute(
            """
            INSERT INTO payments (user_id, plan_id, amount_gel, card_last4, status, created_at)
            VALUES (?, ?, ?, ?, 'paid', ?)
            """,
            (user["id"], plan_id, plan["price_gel"], last4, now),
        )

    return jsonify(build_user_payload(current_user()))


if __name__ == "__main__":
    app.run(debug=True, port=5000)