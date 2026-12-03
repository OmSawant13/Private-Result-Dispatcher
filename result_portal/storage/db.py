"""db.py — SQLite store, the portal's source of truth.

Tables:
- students: one record per student (grades as JSON, review status and issues, where the row is on the scan)
- dispatch_logs: every email sent or failed
- system_documents: which result sheet and email list are active
- active_metadata: sheet metadata plus small key/value items (saved email list, read matrix)
"""

import json
import sqlite3
from datetime import datetime

from .. import config

DB_FILE = config.DB_FILE


def get_connection():
    """Get SQLite database connection with row factory."""
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Initialize database tables."""
    with get_connection() as conn:
        cursor = conn.cursor()

        # 1. Students Academic Records Table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS students (
                roll_no TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT,
                total_fail INTEGER DEFAULT 0,
                overall_result TEXT NOT NULL,
                grades_json TEXT NOT NULL,
                sgpa REAL,
                updated_at TEXT NOT NULL
            )
        """)

        # 2. Dispatch Logs Table (Audit trail of sent emails)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS dispatch_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                roll_no TEXT NOT NULL,
                recipient_email TEXT NOT NULL,
                status TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                FOREIGN KEY (roll_no) REFERENCES students(roll_no)
            )
        """)

        # 3. System Documents Table (Tracks active marksheet and directory uploads)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS system_documents (
                doc_type TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                size_mb TEXT NOT NULL,
                item_count INTEGER DEFAULT 0,
                active INTEGER DEFAULT 1,
                updated_at TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS active_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        # Columns added after the first release (added to existing databases in place)
        existing = {r[1] for r in cursor.execute("PRAGMA table_info(students)").fetchall()}
        for col, ddl in [
            ("review_status", "TEXT DEFAULT 'NEEDS_REVIEW'"),
            ("review_issues", "TEXT DEFAULT '[]'"),
            ("sr", "INTEGER"),
            ("page", "INTEGER"),
            ("reviewed_by", "TEXT"),
            ("scan_box", "TEXT"),
        ]:
            if col not in existing:
                cursor.execute(f"ALTER TABLE students ADD COLUMN {col} {ddl}")

        conn.commit()


def set_active_metadata(meta: dict):
    """Persist active marksheet metadata (semester, program, batch) in SQLite."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS active_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        cursor.execute("""
            INSERT INTO active_metadata (key, value) VALUES ('meta_json', ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (json.dumps(meta),))
        conn.commit()


def get_active_metadata() -> dict:
    """Retrieve active marksheet metadata from SQLite."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS active_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        cursor.execute("SELECT value FROM active_metadata WHERE key = 'meta_json'")
        row = cursor.fetchone()
        if row and row["value"]:
            try:
                return json.loads(row["value"])
            except Exception:
                pass
    return {
        "university": "Academic Institution",
        "program": "Academic Degree Program",
        "batch": "Academic Cohort",
        "semester_name": "Examination Semester",
        "semester_key": "current_sem",
        "academic_year": "Current Academic Year"
    }


def set_value(key: str, value) -> None:
    """Small JSON key/value store (e.g. the read table kept for column remapping)."""
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO active_metadata (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (key, json.dumps(value)))
        conn.commit()


def get_value(key: str, default=None):
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM active_metadata WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_document_state(doc_type: str, filename: str, size_mb: str, item_count: int, active: bool = True):
    """Store or update the state of an uploaded document (marksheet or directory)."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO system_documents (doc_type, filename, size_mb, item_count, active, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(doc_type) DO UPDATE SET
                filename=excluded.filename,
                size_mb=excluded.size_mb,
                item_count=excluded.item_count,
                active=excluded.active,
                updated_at=excluded.updated_at
        """, (doc_type, filename, size_mb, item_count, 1 if active else 0, now))
        conn.commit()


def get_all_documents() -> dict:
    """Retrieve current state of all system documents."""
    docs = {}
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT doc_type, filename, size_mb, item_count, active, updated_at FROM system_documents")
        for row in cursor.fetchall():
            docs[row["doc_type"]] = {
                "filename": row["filename"],
                "size_mb": row["size_mb"],
                "item_count": row["item_count"],
                "active": bool(row["active"]),
                "updated_at": row["updated_at"]
            }
    return docs


def clear_db():
    """Clear all student records, dispatch logs, system documents, and active metadata."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM students")
        cursor.execute("DELETE FROM dispatch_logs")
        cursor.execute("DELETE FROM system_documents")
        cursor.execute("DELETE FROM active_metadata")
        conn.commit()
        return 0



def upsert_student(data: dict, course_credits: dict = None):
    """Insert or update a student record exactly as extracted. Nothing is invented:
    no default email, no grade substitution."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    grades = data.get("grades", {}) if isinstance(data.get("grades"), dict) else {}
    readable = grades and all(str(g) != "?" for g in grades.values())

    sgpa = data.get("sgpa")
    if sgpa is None and readable:
        try:
            from ..mail import email_service
            sgpa, _, _ = email_service.calculate_sgpa(grades, int(data.get("total_fail") or 0), course_credits)
        except Exception:
            sgpa = None

    issues = data.get("review_issues") or []
    status = data.get("review_status") or ("VERIFIED" if not issues else "NEEDS_REVIEW")
    email = (data.get("email") or "").strip() or None

    with get_connection() as conn:
        conn.execute("""
            INSERT INTO students (
                roll_no, name, email, total_fail, overall_result, grades_json, sgpa, updated_at,
                review_status, review_issues, sr, page, reviewed_by, scan_box
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(roll_no) DO UPDATE SET
                name=excluded.name,
                email=coalesce(excluded.email, students.email),
                total_fail=excluded.total_fail,
                overall_result=excluded.overall_result,
                grades_json=excluded.grades_json,
                sgpa=excluded.sgpa,
                updated_at=excluded.updated_at,
                review_status=excluded.review_status,
                review_issues=excluded.review_issues,
                sr=excluded.sr,
                page=excluded.page,
                reviewed_by=excluded.reviewed_by,
                scan_box=coalesce(excluded.scan_box, students.scan_box)
        """, (
            str(data.get("roll_no", "")).strip(),
            str(data.get("name", "")).strip(),
            email,
            int(data.get("total_fail") or 0),
            str(data.get("overall_result") or "?").strip(),
            json.dumps(grades),
            sgpa,
            now,
            status,
            json.dumps(issues),
            data.get("sr"),
            data.get("page"),
            data.get("reviewed_by"),
            json.dumps([int(v) for v in data["scan"]]) if data.get("scan") else None,
        ))
        conn.commit()


def upsert_students_batch(students_list: list, course_credits: dict = None):
    """Batch insert student records."""
    for s in students_list:
        upsert_student(s, course_credits)


def student_view(row: dict | None) -> dict | None:
    """DB row -> API shape (grades and issues decoded)."""
    if not row:
        return None
    return {
        "roll_no": row["roll_no"],
        "name": row["name"],
        "email": row.get("email"),
        "total_fail": row.get("total_fail") or 0,
        "overall_result": row.get("overall_result"),
        "sgpa": row.get("sgpa"),
        "grades": json.loads(row["grades_json"]) if row.get("grades_json") else {},
        "review_status": row.get("review_status") or "NEEDS_REVIEW",
        "review_issues": json.loads(row.get("review_issues") or "[]"),
        "reviewed_by": row.get("reviewed_by"),
        "sr": row.get("sr"),
        "page": row.get("page"),
        "scan": json.loads(row["scan_box"]) if row.get("scan_box") else None,
    }


def _set_issues(roll_no: str, issues: list):
    with get_connection() as conn:
        conn.execute("UPDATE students SET review_issues = ?, review_status = ? WHERE roll_no = ?",
                     (json.dumps(issues), "VERIFIED" if not issues else "NEEDS_REVIEW", roll_no))
        conn.commit()


def link_emails(directory: list) -> dict:
    """Attach the email list to the students, and use it as a second, cleaner source for
    names and IDs (it is usually typed, not scanned).

    * ID match: email attached. If the list's name is clearly the same person, the list's
      spelling replaces the scanned name; if it is clearly different, the row goes to review.
    * A row whose scanned ID is broken gets the list's ID when the names match closely and
      that ID is not on the sheet already.
    * Name-only match: email attached but the row goes to review."""
    import re
    from ..reading import text_fix as tf

    students = {s["roll_no"]: s for s in get_all_students()}
    issues_of = {r: json.loads(s.get("review_issues") or "[]") for r, s in students.items()}
    by_roll, by_name, id_fixed, names_fixed, unmatched = 0, 0, 0, 0, []
    taken = set()
    valid = []
    for entry in directory:
        email = str(entry.get("email") or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", email):
            unmatched.append({**entry, "reason": "invalid email"})
            continue
        valid.append({**entry, "email": email, "roll_no": re.sub(r"\D", "", str(entry.get("roll_no") or ""))})

    def attach(roll, entry, how):
        nonlocal names_fixed
        taken.add(roll)
        iss = [i for i in issues_of[roll]]
        sheet_name, list_name = students[roll]["name"], tf.clean_name(entry.get("name"))
        new_name = sheet_name
        if list_name and how in ("roll", "id-fixed"):
            sim = tf.similar(sheet_name, list_name)
            if sim >= 0.5:
                if list_name != sheet_name:
                    new_name, names_fixed = list_name, names_fixed + 1
                iss = [i for i in iss if not i.startswith("Name")]
            else:
                iss.append(f"Name on the sheet '{sheet_name}' differs from the email list '{list_name}'")
        if how == "name":
            iss.append(f"Email {entry['email']} was matched by name only — confirm it belongs to this student")
        iss += [f"Directory: {i}" for i in entry.get("review_issues") or []]
        iss = list(dict.fromkeys(iss))
        with get_connection() as conn:
            conn.execute("UPDATE students SET email = ?, name = ? WHERE roll_no = ?", (entry["email"], new_name, roll))
            conn.commit()
        _set_issues(roll, iss)
        issues_of[roll] = iss

    rest = []
    for e in valid:                                   # 1. exact ID
        if e["roll_no"] and e["roll_no"] in students and e["roll_no"] not in taken:
            attach(e["roll_no"], e, "roll")
            by_roll += 1
        else:
            rest.append(e)

    still = []
    for e in rest:                                    # 2. broken scanned ID, same person by name
        broken = [r for r in students if r not in taken and any(i.startswith("ID") for i in issues_of[r])]
        best = max(broken, key=lambda r: tf.similar(students[r]["name"], e.get("name")), default=None)
        if (e["roll_no"] and best and e["roll_no"] not in students
                and tf.similar(students[best]["name"], e.get("name")) >= 0.85):
            new = e["roll_no"]
            with get_connection() as conn:
                conn.execute("UPDATE students SET roll_no = ? WHERE roll_no = ?", (new, best))
                conn.execute("UPDATE dispatch_logs SET roll_no = ? WHERE roll_no = ?", (new, best))
                conn.commit()
            students[new] = {**students.pop(best), "roll_no": new}
            issues_of[new] = [i for i in issues_of.pop(best) if not i.startswith("ID")] + \
                [f"ID corrected from '{best}' using the email list (names match)"]
            attach(new, e, "id-fixed")
            id_fixed += 1
        else:
            still.append(e)

    for e in still:                                   # 3. name only
        d = e.get("name")
        best = max((r for r in students if r not in taken), key=lambda r: tf.similar(students[r]["name"], d), default=None)
        if best and tf.similar(students[best]["name"], d) >= 0.8:
            attach(best, e, "name")
            by_name += 1
        else:
            unmatched.append({**e, "reason": "no matching student"})
    return {"matched_count": by_roll + by_name + id_fixed, "by_roll": by_roll, "by_name": by_name,
            "id_fixed": id_fixed, "names_fixed": names_fixed, "unmatched": unmatched}


def review_student(roll_no: str, changes: dict, reviewer: str) -> dict | None:
    """Apply a human correction and mark the record VERIFIED by that reviewer."""
    row = get_student_by_roll(roll_no)
    if not row:
        return None
    cur = student_view(row)
    grades = changes.get("grades", cur["grades"])
    data = {
        "roll_no": roll_no,
        "name": changes.get("name", cur["name"]),
        "email": changes.get("email", cur["email"]),
        "grades": grades,
        "total_fail": changes.get("total_fail", cur["total_fail"]),
        "overall_result": changes.get("overall_result", cur["overall_result"]),
        "review_status": "VERIFIED",
        "review_issues": [],
        "sr": cur["sr"],
        "page": cur["page"],
        "reviewed_by": reviewer,
        "scan": cur.get("scan"),
    }
    new_roll = changes.get("new_roll_no")
    if new_roll:
        with get_connection() as conn:
            conn.execute("DELETE FROM students WHERE roll_no = ?", (roll_no,))
            conn.execute("UPDATE dispatch_logs SET roll_no = ? WHERE roll_no = ?", (new_roll, roll_no))
            conn.commit()
        data["roll_no"] = new_roll
    meta = get_active_metadata()
    upsert_student(data, meta.get("subject_credits"))
    return student_view(get_student_by_roll(data["roll_no"]))


def get_student_by_roll(roll_no: str) -> dict | None:
    """Query a specific student by Roll Number."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM students WHERE roll_no = ?", (roll_no.strip(),))
        row = cursor.fetchone()
        return dict(row) if row else None


def get_student_by_name(name_query: str) -> list:
    """Smart fuzzy search student by full name, partial name words, or roll number."""
    q = name_query.strip()
    if not q:
        return []

    with get_connection() as conn:
        cursor = conn.cursor()

        # 1. Exact roll number match
        if q.isdigit():
            cursor.execute("SELECT * FROM students WHERE roll_no LIKE ?", (f"%{q}%",))
            res = [dict(row) for row in cursor.fetchall()]
            if res:
                return res

        # 2. Exact substring match (e.g. 'Bankim', 'Om Madan')
        cursor.execute("SELECT * FROM students WHERE name LIKE ? LIMIT 5", (f"%{q}%",))
        exact_matches = [dict(row) for row in cursor.fetchall()]
        if exact_matches:
            return exact_matches

        # 3. Multi-word search (e.g. 'OM SAWANT' matches 'OM MADAN SAWANT')
        words = [w for w in q.split() if len(w) >= 2]
        if words:
            clauses = " AND ".join(["name LIKE ?" for _ in words])
            params = [f"%{w}%" for w in words]
            cursor.execute(f"SELECT * FROM students WHERE {clauses} LIMIT 5", params)
            word_matches = [dict(row) for row in cursor.fetchall()]
            if word_matches:
                return word_matches

        # 4. Fallback: match any significant word
        for w in words:
            cursor.execute("SELECT * FROM students WHERE name LIKE ? LIMIT 5", (f"%{w}%",))
            res = [dict(row) for row in cursor.fetchall()]
            if res:
                return res

        return []


def get_all_students() -> list:
    """Fetch all student records."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM students ORDER BY roll_no ASC")
        return [dict(row) for row in cursor.fetchall()]


def get_class_analytics() -> dict:
    """Generate comprehensive class performance analytics."""
    with get_connection() as conn:
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM students")
        total_students = cursor.fetchone()[0]

        if total_students == 0:
            return {
                "total_students": 0,
                "passed": 0,
                "failed_or_atkt": 0,
                "pass_percentage": "0.00%",
                "subject_backlogs": {}
            }

        cursor.execute("SELECT COUNT(*) FROM students WHERE overall_result = 'PASS' AND total_fail = 0")
        total_pass = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM students WHERE total_fail > 0 OR overall_result != 'PASS'")
        total_fail = cursor.fetchone()[0]

        pass_percentage = round((total_pass / total_students) * 100, 2)

        # Dynamically compute subject-wise backlogs from grades_json
        cursor.execute("SELECT grades_json FROM students")
        subject_backlogs = {}
        for row in cursor.fetchall():
            try:
                g_dict = json.loads(row[0]) if row[0] else {}
                for sub, grade in g_dict.items():
                    if str(grade).upper() in ("F", "FAIL", "AB", "ABS"):
                        subject_backlogs[sub] = subject_backlogs.get(sub, 0) + 1
            except Exception:
                pass

        cursor.execute("SELECT COUNT(*) FROM students WHERE review_status = 'VERIFIED'")
        verified = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM students WHERE email IS NULL OR email = ''")
        no_email = cursor.fetchone()[0]

        return {
            "total_students": total_students,
            "verified": verified,
            "needs_review": total_students - verified,
            "missing_email": no_email,
            "passed": total_pass,
            "failed_or_atkt": total_fail,
            "pass_percentage": f"{pass_percentage}%",
            "subject_backlogs": subject_backlogs
        }


def log_dispatch(roll_no: str, email: str, status: str):
    """Log an email dispatch attempt."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO dispatch_logs (roll_no, recipient_email, status, sent_at)
            VALUES (?, ?, ?, ?)
        """, (roll_no.strip(), email.strip(), status.strip(), now))
        conn.commit()
