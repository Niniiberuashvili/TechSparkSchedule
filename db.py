import json
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "schools.db"

DEFAULT_DAYS = ["ორშაბათი", "სამშაბათი", "ოთხშაბათი", "ხუთშაბათი", "პარასკევი"]
DEFAULT_PERIODS = [1, 2, 3, 4, 5, 6, 7]


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db() -> None:
    with _get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS schools (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                city TEXT NOT NULL DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS school_settings (
                school_id INTEGER PRIMARY KEY,
                days_json TEXT NOT NULL,
                periods_json TEXT NOT NULL,
                FOREIGN KEY (school_id) REFERENCES schools(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS classes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                school_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                max_periods INTEGER NOT NULL DEFAULT 7,
                UNIQUE(school_id, name),
                FOREIGN KEY (school_id) REFERENCES schools(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                school_id INTEGER NOT NULL,
                room_code TEXT NOT NULL,
                room_type TEXT NOT NULL DEFAULT 'standard',
                floor INTEGER NOT NULL DEFAULT 1,
                UNIQUE(school_id, room_code),
                FOREIGN KEY (school_id) REFERENCES schools(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS teachers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                school_id INTEGER NOT NULL,
                teacher_code TEXT NOT NULL,
                name TEXT NOT NULL,
                subject TEXT NOT NULL,
                can_substitute_json TEXT NOT NULL,
                UNIQUE(school_id, teacher_code),
                FOREIGN KEY (school_id) REFERENCES schools(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                school_id INTEGER NOT NULL,
                lesson_code TEXT NOT NULL,
                class_name TEXT NOT NULL,
                subject TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 1,
                teacher_code TEXT NOT NULL,
                room_type TEXT NOT NULL DEFAULT 'standard',
                preferred_days_json TEXT,
                UNIQUE(school_id, lesson_code),
                FOREIGN KEY (school_id) REFERENCES schools(id) ON DELETE CASCADE
            );
            """
        )

        lesson_cols = [r["name"] for r in conn.execute("PRAGMA table_info(lessons);").fetchall()]
        if "preferred_days_json" not in lesson_cols:
            conn.execute("ALTER TABLE lessons ADD COLUMN preferred_days_json TEXT;")

        cur = conn.execute("SELECT COUNT(*) AS cnt FROM schools;")
        if cur.fetchone()["cnt"] == 0:
            _seed_demo_school(conn)


def _seed_demo_school(conn: sqlite3.Connection) -> int:
    cur = conn.execute(
        "INSERT INTO schools (name, city, is_active) VALUES (?, ?, 1);",
        ("საჩვენებელი სკოლა", "თბილისი"),
    )
    school_id = cur.lastrowid

    conn.execute(
        "INSERT INTO school_settings (school_id, days_json, periods_json) VALUES (?, ?, ?);",
        (school_id, json.dumps(DEFAULT_DAYS, ensure_ascii=False), json.dumps(DEFAULT_PERIODS)),
    )

    for cname in ["Iა", "Iბ", "IIა", "XIა", "XIIა"]:
        conn.execute(
            "INSERT INTO classes (school_id, name, max_periods) VALUES (?, ?, 7);",
            (school_id, cname),
        )

    conn.execute(
        "INSERT INTO rooms (school_id, room_code, room_type, floor) VALUES (?, 'R1', 'standard', 1);",
        (school_id,),
    )

    for tcode, name, subj in [
        ("T1", "ნინო კაპანაძე", "ქართული"),
        ("T2", "გიორგი ბერიძე", "მათემატიკა"),
        ("T3", "მარიამ ლომიძე", "ინგლისური"),
    ]:
        conn.execute(
            """
            INSERT INTO teachers (school_id, teacher_code, name, subject, can_substitute_json)
            VALUES (?, ?, ?, ?, ?);
            """,
            (school_id, tcode, name, subj, json.dumps([subj], ensure_ascii=False)),
        )

    for lcode, cname, subj, cnt, tcode, pref_days in [
        ("L1", "Iა", "ქართული", 3, "T1", ["ორშაბათი", "ოთხშაბათი", "პარასკევი"]),
        ("L2", "Iა", "მათემატიკა", 2, "T2", ["სამშაბათი", "ხუთშაბათი"]),
        ("L3", "Iბ", "ინგლისური", 2, "T3", ["ოთხშაბათი", "პარასკევი"]),
        ("L4", "XIა", "მათემატიკა", 3, "T2", ["ორშაბათი", "ოთხშაბათი", "პარასკევი"]),
        ("L5", "XIIა", "ქართული", 2, "T1", ["სამშაბათი", "ხუთშაბათი"]),
    ]:
        conn.execute(
            """
            INSERT INTO lessons (school_id, lesson_code, class_name, subject, count, teacher_code, room_type, preferred_days_json)
            VALUES (?, ?, ?, ?, ?, ?, 'standard', ?);
            """,
            (
                school_id,
                lcode,
                cname,
                subj,
                cnt,
                tcode,
                json.dumps(pref_days, ensure_ascii=False),
            ),
        )

    return school_id


def _build_school_data(conn: sqlite3.Connection, school_id: int) -> dict:
    class_rows = conn.execute(
        "SELECT name, max_periods FROM classes WHERE school_id = ? ORDER BY id;",
        (school_id,),
    ).fetchall()
    classes = [r["name"] for r in class_rows]
    class_max_periods = {r["name"]: int(r["max_periods"]) for r in class_rows}

    rooms = [
        {"id": r["room_code"], "type": r["room_type"], "floor": r["floor"]}
        for r in conn.execute(
            "SELECT room_code, room_type, floor FROM rooms WHERE school_id = ? ORDER BY id;",
            (school_id,),
        ).fetchall()
    ]
    if not rooms:
        rooms = [{"id": "R1", "type": "standard", "floor": 1}]

    teachers = [
        {
            "id": r["teacher_code"],
            "name": r["name"],
            "subject": r["subject"],
            "can_substitute": json.loads(r["can_substitute_json"]),
        }
        for r in conn.execute(
            """
            SELECT teacher_code, name, subject, can_substitute_json
            FROM teachers WHERE school_id = ? ORDER BY id;
            """,
            (school_id,),
        ).fetchall()
    ]

    lessons = []
    for r in conn.execute(
        """
        SELECT lesson_code, class_name, subject, count, teacher_code, room_type, preferred_days_json
        FROM lessons WHERE school_id = ? ORDER BY id;
        """,
        (school_id,),
    ).fetchall():
        pref_days = json.loads(r["preferred_days_json"]) if r["preferred_days_json"] else []
        lessons.append(
            {
                "id": r["lesson_code"],
                "class": r["class_name"],
                "subject": r["subject"],
                "count": r["count"],
                "teacher_id": r["teacher_code"],
                "room_type": r["room_type"],
                "preferred_days": pref_days,
            }
        )

    return {
        "days": list(DEFAULT_DAYS),
        "periods": list(DEFAULT_PERIODS),
        "classes": classes,
        "class_max_periods": class_max_periods,
        "rooms": rooms,
        "teachers": teachers,
        "lessons": lessons,
    }


def load_all_schools() -> dict:
    init_db()
    with _get_conn() as conn:
        school_rows = conn.execute(
            "SELECT id, name, city, is_active FROM schools ORDER BY id;"
        ).fetchall()
        active_row = next((r for r in school_rows if r["is_active"]), school_rows[0])
        schools = [
            {
                "id": sr["id"],
                "name": sr["name"],
                "city": sr["city"],
                "data": _build_school_data(conn, sr["id"]),
            }
            for sr in school_rows
        ]
        return {"active_school_id": active_row["id"], "schools": schools}


def get_active_school(db: dict) -> dict:
    active_id = db.get("active_school_id")
    for s in db["schools"]:
        if s["id"] == active_id:
            return s
    return db["schools"][0]


def set_active_school(db: dict, school_id: int) -> dict:
    init_db()
    with _get_conn() as conn:
        exists = conn.execute("SELECT 1 FROM schools WHERE id = ?;", (int(school_id),)).fetchone()
        if exists:
            conn.execute("UPDATE schools SET is_active = 0;")
            conn.execute("UPDATE schools SET is_active = 1 WHERE id = ?;", (int(school_id),))
    return load_all_schools()


def register_school(db: dict, name: str, city: str = "", start_empty: bool = True) -> dict:
    init_db()
    clean_name = name.strip()
    if not clean_name:
        return load_all_schools()

    with _get_conn() as conn:
        conn.execute("UPDATE schools SET is_active = 0;")
        cur = conn.execute(
            "INSERT INTO schools (name, city, is_active) VALUES (?, ?, 1);",
            (clean_name, city.strip()),
        )
        new_id = cur.lastrowid
        conn.execute(
            "INSERT INTO school_settings (school_id, days_json, periods_json) VALUES (?, ?, ?);",
            (new_id, json.dumps(DEFAULT_DAYS, ensure_ascii=False), json.dumps(DEFAULT_PERIODS)),
        )
        conn.execute(
            "INSERT INTO rooms (school_id, room_code, room_type, floor) VALUES (?, 'R1', 'standard', 1);",
            (new_id,),
        )
        if not start_empty:
            for cname in ["Iა", "IIა", "XIა", "XIIა"]:
                conn.execute(
                    "INSERT INTO classes (school_id, name, max_periods) VALUES (?, ?, 7);",
                    (new_id, cname),
                )
            for tcode, tname, subj in [
                ("T1", "ნინო კაპანაძე", "ქართული"),
                ("T2", "გიორგი ბერიძე", "მათემატიკა"),
                ("T3", "მარიამ ლომიძე", "ინგლისური"),
            ]:
                conn.execute(
                    """
                    INSERT INTO teachers (school_id, teacher_code, name, subject, can_substitute_json)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (new_id, tcode, tname, subj, json.dumps([subj], ensure_ascii=False)),
                )
    return load_all_schools()


def add_class(db: dict, school_id: int, class_name: str) -> dict:
    init_db()
    clean = class_name.strip()
    if not clean:
        return load_all_schools()
    with _get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO classes (school_id, name, max_periods) VALUES (?, ?, 7);",
            (int(school_id), clean),
        )
    return load_all_schools()


def delete_class(db: dict, school_id: int, class_name: str) -> dict:
    init_db()
    with _get_conn() as conn:
        conn.execute(
            "DELETE FROM lessons WHERE school_id = ? AND class_name = ?;",
            (int(school_id), class_name),
        )
        conn.execute(
            "DELETE FROM classes WHERE school_id = ? AND name = ?;",
            (int(school_id), class_name),
        )
    return load_all_schools()


def _next_code(conn: sqlite3.Connection, table: str, col: str, prefix: str, school_id: int) -> str:
    rows = conn.execute(
        f"SELECT {col} AS code FROM {table} WHERE school_id = ?;",
        (int(school_id),),
    ).fetchall()
    nums = [
        int(r["code"][len(prefix) :])
        for r in rows
        if (r["code"] or "").startswith(prefix) and r["code"][len(prefix) :].isdigit()
    ]
    return f"{prefix}{max(nums, default=0) + 1}"


def add_teacher(db: dict, school_id: int, name: str, subject: str) -> dict:
    init_db()
    clean_name = name.strip()
    clean_subj = subject.strip()
    if not clean_name or not clean_subj:
        return load_all_schools()
    with _get_conn() as conn:
        tcode = _next_code(conn, "teachers", "teacher_code", "T", int(school_id))
        conn.execute(
            """
            INSERT INTO teachers (school_id, teacher_code, name, subject, can_substitute_json)
            VALUES (?, ?, ?, ?, ?);
            """,
            (int(school_id), tcode, clean_name, clean_subj, json.dumps([clean_subj], ensure_ascii=False)),
        )
    return load_all_schools()


def delete_teacher(db: dict, school_id: int, teacher_id: str) -> dict:
    init_db()
    with _get_conn() as conn:
        conn.execute(
            "DELETE FROM teachers WHERE school_id = ? AND teacher_code = ?;",
            (int(school_id), teacher_id),
        )
    return load_all_schools()


def add_lesson(
    db: dict,
    school_id: int,
    class_name: str,
    subject: str,
    count: int,
    teacher_id: str,
    preferred_days: list[str] | None = None,
) -> dict:
    init_db()
    clean_subj = subject.strip()
    if not class_name or not clean_subj or not teacher_id:
        return load_all_schools()
    clean_days = [d for d in (preferred_days or []) if d in DEFAULT_DAYS]
    with _get_conn() as conn:
        lcode = _next_code(conn, "lessons", "lesson_code", "L", int(school_id))
        conn.execute(
            """
            INSERT INTO lessons (school_id, lesson_code, class_name, subject, count, teacher_code, room_type, preferred_days_json)
            VALUES (?, ?, ?, ?, ?, ?, 'standard', ?);
            """,
            (
                int(school_id),
                lcode,
                class_name,
                clean_subj,
                int(count),
                teacher_id,
                json.dumps(clean_days, ensure_ascii=False),
            ),
        )
    return load_all_schools()


def delete_lesson(db: dict, school_id: int, lesson_id: str) -> dict:
    init_db()
    with _get_conn() as conn:
        conn.execute(
            "DELETE FROM lessons WHERE school_id = ? AND lesson_code = ?;",
            (int(school_id), lesson_id),
        )
    return load_all_schools()