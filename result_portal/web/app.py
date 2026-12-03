"""web/app.py — Result distribution portal (FastAPI).

* /api routes go through the admin check in auth.py (enforced when ADMIN_EMAILS is set).
* SQLite is the source of truth. MongoDB Atlas is a best-effort mirror.
* Reading is local; Gemini only sees doubtful bits. Each record is VERIFIED or NEEDS_REVIEW,
  and only VERIFIED records with an email address can be emailed.
* Nothing is simulated: a send either happened or the response says it failed.

Run with:  python -m result_portal
"""

import json
import re
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .. import config
from ..mail import email_service
from ..storage import db
from .auth import require_admin

STATIC_DIR = config.STATIC_DIR
UPLOAD_DIR = config.UPLOAD_DIR
PAGES_DIR = config.PAGES_DIR
MAX_UPLOAD_MB = 40
VALID_GRADES = {"O", "A+", "A", "B+", "B", "C+", "C", "P", "F", "AB"}

db.init_db()
app = FastAPI(title="Academic Result Distribution Portal", docs_url=None, redoc_url=None, openapi_url=None)
api = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])


@app.middleware("http")
async def localhost_and_no_cache(request: Request, call_next):
    """Firebase Auth authorises 'localhost', not '127.0.0.1'. API responses are never cached."""
    if request.headers.get("host", "").startswith("127.0.0.1"):
        return RedirectResponse(url=str(request.url).replace("127.0.0.1", "localhost", 1), status_code=307)
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif path == "/" or path.startswith("/static/"):
        # always pick up the latest page/script (a stale app.js sends no sign-in token)
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def serve_index():
    return FileResponse(STATIC_DIR / "index.html")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mirror(fn, *args, **kwargs):
    """Best-effort MongoDB Atlas mirror. Never blocks or fails the request."""
    try:
        from ..storage import mongo_db
        return getattr(mongo_db, fn)(*args, **kwargs)
    except Exception as e:
        print(f"MongoDB mirror ({fn}) skipped: {e}")
        return None


def _student(roll_no: str) -> dict:
    s = db.student_view(db.get_student_by_roll(roll_no))
    if not s:
        raise HTTPException(404, "Student not found.")
    meta = db.get_active_metadata()
    for k in ("program", "batch", "university"):
        s[k] = meta.get(k, "")
    return s


def _render_email(student: dict) -> tuple[str, str, str]:
    meta = db.get_active_metadata()
    sem = meta.get("semester_name", "Examination Semester")
    plain, html = email_service.format_result_email(student, sem, course_credits=meta.get("subject_credits"))
    subject = f"Result Declaration: {meta.get('program', '')} {sem} — {student['roll_no']}".replace("  ", " ")
    return subject, plain, html


def _send(student: dict, to_email: str, payload: dict, user: dict) -> dict:
    subject, plain, html = _render_email(student)
    token = (payload.get("accessToken") or "").strip()
    if token:
        res = email_service.send_email_via_gmail_api(
            token, to_email, subject, plain, html, sender_name=user["name"], sender_email=user["email"])
    else:
        res = email_service.send_email_via_smtp(to_email, subject, plain, html)
    status = "DELIVERED" if res.get("success") else "FAILED"
    db.log_dispatch(student["roll_no"], to_email, status)
    meta = db.get_active_metadata()
    _mirror("log_email_dispatch", student["roll_no"], semester_key=meta.get("semester_key", "current_sem"),
            status=status, batch=meta.get("collection_name"), university=meta.get("db_name"))
    return res


def _dispatch_blockers(s: dict) -> list:
    reasons = []
    if s["review_status"] != "VERIFIED":
        reasons.append("record needs review: " + "; ".join(s["review_issues"] or ["not verified"]))
    if not s.get("email"):
        reasons.append("no email address linked (upload the student email list)")
    return reasons


def _safe_filename(name: str) -> str:
    base = Path(name or "").name
    base = re.sub(r"[^A-Za-z0-9._ ()-]", "_", base).strip(" .")
    if not base.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF files are accepted.")
    return base[:120]


def _sse(obj: dict) -> str:
    return "data: " + json.dumps(obj) + "\n\n"


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------

@api.get("/stats")
def get_stats():
    st = db.get_class_analytics()
    st["metadata"] = db.get_active_metadata()
    st["documents"] = db.get_all_documents()
    return st


@api.get("/students")
def get_students(search: str = "", status: str = "ALL"):
    q = search.strip().upper()
    f = status.strip().upper()
    out = []
    for row in db.get_all_students():
        s = db.student_view(row)
        if q and not any(q in str(s.get(k) or "").upper() for k in ("name", "roll_no", "email")):
            continue
        is_pass = s["overall_result"] == "PASS" and s["total_fail"] == 0
        if (f == "PASS" and not is_pass) or (f == "FAIL" and is_pass):
            continue
        if f == "REVIEW" and s["review_status"] == "VERIFIED":
            continue
        out.append(s)
    out.sort(key=lambda s: (s["sr"] is None, s["sr"] or 0, s["roll_no"]))
    return {"total": len(out), "students": out}


@api.get("/student/{roll_no}")
def get_student_detail(roll_no: str):
    s = _student(roll_no)
    _, s["plain_email"], s["html_email"] = _render_email(s)
    s["dispatch_blockers"] = _dispatch_blockers(s)
    meta = db.get_active_metadata()
    s["valid_grades"] = sorted(set(meta.get("grade_values") or []) | set(meta.get("fail_values") or [])) or sorted(VALID_GRADES)
    s["fail_values"] = meta.get("fail_values") or ["F", "AB"]
    return s


def _save_pages(grays: dict) -> None:
    """Keep the current sheet's page images (local only) so reviewers can see each row as scanned."""
    import cv2
    PAGES_DIR.mkdir(parents=True, exist_ok=True)
    for old in PAGES_DIR.glob("*.png"):
        old.unlink()
    for page, gray in grays.items():
        if gray is not None:
            cv2.imwrite(str(PAGES_DIR / f"{int(page)}.png"), gray)


def _crop_page(box, pad_y=6, pad_x=4):
    import cv2
    page, x0, y0, x1, y1 = box
    img = cv2.imread(str(PAGES_DIR / f"{int(page)}.png"), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    h, w = img.shape
    return img[max(0, y0 - pad_y):min(h, y1 + pad_y), max(0, x0 - pad_x):min(w, x1 + pad_x)]


@api.get("/student/{roll_no}/scan")
def student_scan(roll_no: str):
    """PNG of this student's row as scanned, with the column-title band above it."""
    import cv2
    import numpy as np

    s = _student(roll_no)
    if not s.get("scan"):
        raise HTTPException(404, "No scan is stored for this row. Upload the result sheet again to see it.")
    row = _crop_page(s["scan"])
    if row is None or row.size == 0:
        raise HTTPException(404, "The page image is no longer stored. Upload the result sheet again to see it.")
    parts = [row]
    head_box = db.get_active_metadata().get("header_scan")
    head = _crop_page(head_box) if head_box else None
    if head is not None and head.size:
        head = cv2.resize(head, (row.shape[1], max(1, int(head.shape[0] * row.shape[1] / head.shape[1]))))
        gap = np.full((6, row.shape[1]), 255, np.uint8)
        parts = [head, gap, row]
    ok, png = cv2.imencode(".png", np.vstack(parts))
    return Response(png.tobytes(), media_type="image/png", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# Review
# ---------------------------------------------------------------------------

@api.put("/student/{roll_no}")
def review_student(roll_no: str, payload: dict, user: dict = Depends(require_admin)):
    """A person checked this row against the paper sheet: save their values and mark VERIFIED."""
    cur = _student(roll_no)
    meta = db.get_active_metadata()
    allowed = set(meta.get("grade_values") or []) | set(meta.get("fail_values") or []) | VALID_GRADES
    fail_set = set(meta.get("fail_values") or ["F", "AB"])
    changes = {}
    if "grades" in payload:
        grades = {k: str(v).strip().upper() for k, v in (payload["grades"] or {}).items()}
        if set(grades) != set(cur["grades"]):
            raise HTTPException(400, "Grades must cover exactly the subjects on the sheet.")
        bad = [f"{k}={v}" for k, v in grades.items() if not v or v == "?" or (v not in allowed and not re.fullmatch(r"\d+(\.\d+)?", v))]
        if bad:
            raise HTTPException(400, "Invalid grade(s): " + ", ".join(bad))
        changes["grades"] = grades
    grades = changes.get("grades", cur["grades"])
    if any(not v or v == "?" for v in grades.values()):
        raise HTTPException(400, "Every grade must be filled in before the record can be verified.")
    fails = sum(1 for v in grades.values() if v in fail_set)
    total_fail = int(payload.get("total_fail", fails))
    result = str(payload.get("overall_result") or ("PASS" if fails == 0 else "UNSUCCESSFUL")).upper()
    if total_fail != fails:
        raise HTTPException(400, f"Failed-subject count ({total_fail}) must equal the number of {'/'.join(sorted(fail_set))} grades ({fails}).")
    if (fails == 0) != (result == "PASS"):
        raise HTTPException(400, f"Result must be PASS exactly when there are no {'/'.join(sorted(fail_set))} grades.")
    changes["total_fail"], changes["overall_result"] = total_fail, result
    new_roll = re.sub(r"\s", "", str(payload.get("roll_no") or "")).upper()
    if new_roll and new_roll != roll_no:
        if db.get_student_by_roll(new_roll):
            raise HTTPException(400, f"Another record already has ID {new_roll}.")
        changes["new_roll_no"] = new_roll
    if "name" in payload and str(payload["name"]).strip():
        changes["name"] = str(payload["name"]).strip().upper()
    if "email" in payload:
        email = str(payload["email"] or "").strip().lower()
        if email and not re.fullmatch(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", email):
            raise HTTPException(400, "Email address is not valid.")
        changes["email"] = email or None
    updated = db.review_student(roll_no, changes, user["email"])
    _mirror("ingest_students_dynamic", [updated], meta)
    return updated


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------

@api.post("/upload")
async def handle_upload(file: UploadFile = File(...)):
    filename = _safe_filename(file.filename)
    content = await file.read()
    if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"File is larger than {MAX_UPLOAD_MB} MB.")
    if not content.startswith(b"%PDF"):
        raise HTTPException(400, "This file is not a PDF.")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = UPLOAD_DIR / filename
    dest.write_bytes(content)
    size_mb = f"{len(content) / 1024 / 1024:.2f} MB"

    def event_stream():
        from ..reading import directory_reader, marksheet

        yield _sse({"log": {"tag": "UPLOAD", "msg": f"Received {filename} ({size_mb})", "type": "info"}})
        try:
            kind = directory_reader.detect_kind(str(dest))
            entries = directory_reader.read_directory(str(dest)) if kind == "EMAIL_DIRECTORY" else None
            if entries is not None and len(entries) < 3:
                entries = None      # looked like a list but holds no student emails: read it as a result sheet
            if entries is None:
                result = None
                for ev in marksheet.stream(str(dest)):
                    result = ev.get("result", result)
                    yield _sse({"log": {k: v for k, v in ev.items() if k != "result"}})
                if not result["metadata"].get("detected_subjects"):
                    # no grade columns at all: if it is a list of student emails, treat it as one
                    alt = directory_reader.read_directory(str(dest))
                    if len(alt) >= 3:
                        entries = alt
            if entries is not None:
                yield _sse({"log": {"tag": "DETECTED", "msg": "Student email list detected. Reading...", "type": "info"}})
                db.set_value("directory", entries)
                res = db.link_emails(entries)
                db.set_document_state("directory", filename, size_mb, res["matched_count"], active=True)
                note = (f"{res['by_roll']} linked by roll number, {res['id_fixed']} by fixing a misread roll number (sent to review), "
                        f"{res['by_name']} by name only (sent to review), {len(res['unmatched'])} not matched. "
                        f"{res['names_fixed']} scanned name(s) replaced with the list's spelling.")
                yield _sse({"done": True, "status": "success", "type": "EMAIL_DIRECTORY", "file_name": filename,
                            "size_mb": size_mb, "matched_count": res["matched_count"], "total_extracted": len(entries),
                            "unmatched": res["unmatched"][:50],
                            "log": {"tag": "LINKED", "msg": note, "type": "pass" if not res["unmatched"] else "warning"}})
                return

            meta, students = result["metadata"], result["students"]
            seen = {}
            for st in students:
                rid = st["roll_no"] or "UNREAD"
                seen[rid] = seen.get(rid, 0) + 1
                if seen[rid] > 1 or not st["roll_no"]:
                    # never let one row overwrite another student's record
                    st["roll_no"] = f"{rid}#{seen[rid]}"
                    st["review_status"] = "NEEDS_REVIEW"
                    st["review_issues"] = st.get("review_issues", []) + ["ID read twice or not at all — correct it against the sheet"]

            directory = db.get_value("directory")
            dir_doc = db.get_all_documents().get("directory") or {}
            db.clear_db()
            if directory:
                db.set_value("directory", directory)
            db.set_active_metadata(meta)
            db.set_value("matrix", result["matrix"])
            _save_pages(result.get("pages") or {})
            db.upsert_students_batch(students, meta.get("subject_credits"))
            db.set_document_state("marksheet", filename, size_mb, len(students), active=True)
            if directory:
                linked = db.link_emails(directory)
                db.set_document_state("directory", dir_doc["filename"], dir_doc["size_mb"], linked["matched_count"], active=True)
                yield _sse({"log": {"tag": "EMAILS", "msg": f"Re-linked the saved email list: {linked['matched_count']} students have an email.", "type": "info"}})
            _mirror("clear_collection", batch=meta.get("collection_name"), university=meta.get("db_name"))
            _mirror("ingest_students_dynamic", students, meta)

            for w in result["warnings"]:
                yield _sse({"log": {"tag": "WARNING", "msg": w, "type": "warning"}})
            stats = db.get_class_analytics()
            yield _sse({"done": True, "status": "success", "type": "MARKSHEET", "file_name": filename,
                        "size_mb": size_mb, "metadata": meta, "ingested_count": len(students), "analytics": stats,
                        "warnings": result["warnings"],
                        "log": {"tag": "COMPLETE", "msg": f"{len(students)} students saved: {stats['verified']} verified, "
                                f"{stats['needs_review']} need review before they can be emailed.",
                                "type": "pass" if stats["needs_review"] == 0 else "warning"}})
        except Exception as e:
            yield _sse({"done": True, "status": "error", "log": {"tag": "ERROR", "msg": f"Could not read this PDF: {e}", "type": "atkt"}})

    return StreamingResponse(event_stream(), media_type="text/event-stream")


ROLE_CHOICES = ["id", "name", "serial", "subject", "count", "result", "email", "ignore"]


@api.get("/mapping")
def get_mapping():
    matrix = db.get_value("matrix")
    if not matrix:
        return {"columns": [], "roles": ROLE_CHOICES, "rule_notes": []}
    meta = db.get_active_metadata()
    cols = [{"id": c["id"], "title": c["title"], "credit": c.get("credit"),
             "role": matrix["roles"].get(str(c["id"]), "ignore"),
             "sample": [r["cells"][c["id"]]["value"] for r in matrix["rows"][:4]]} for c in matrix["columns"]]
    return {"columns": cols, "roles": ROLE_CHOICES, "rule_notes": meta.get("rule_notes", [])}


@api.put("/mapping")
def put_mapping(payload: dict):
    """Admin corrects what a column means. Rules, checks and records are rebuilt (reviews reset)."""
    from ..reading import marksheet

    matrix = db.get_value("matrix")
    if not matrix:
        raise HTTPException(400, "Upload a result sheet first.")
    roles = {str(k): v for k, v in (payload.get("roles") or {}).items()}
    if any(v not in ROLE_CHOICES for v in roles.values()):
        raise HTTPException(400, "Unknown role.")
    if list(roles.values()).count("id") != 1:
        raise HTTPException(400, "Exactly one column must be the ID (roll number) column.")
    emails = {r["roll_no"]: r.get("email") for r in db.get_all_students() if r.get("email")}
    out = marksheet.remap(matrix, roles)
    for st in out["students"]:
        st["email"] = st.get("email") or emails.get(st["roll_no"])
    docs = db.get_all_documents()
    directory = db.get_value("directory")
    header_scan = db.get_active_metadata().get("header_scan")
    db.clear_db()
    if directory:
        db.set_value("directory", directory)
    db.set_active_metadata({**out["metadata"], "header_scan": header_scan})
    db.set_value("matrix", out["matrix"])
    db.upsert_students_batch(out["students"], out["metadata"].get("subject_credits"))
    for kind, d in docs.items():
        db.set_document_state(kind, d["filename"], d["size_mb"], d["item_count"], d["active"])
    stats = db.get_class_analytics()
    return {"status": "success", "verified": stats["verified"], "needs_review": stats["needs_review"],
            "rule_notes": out["metadata"].get("rule_notes", [])}


@api.post("/clear-db")
def clear_db():
    meta = db.get_active_metadata()
    deleted_mongo = _mirror("clear_collection", batch=meta.get("collection_name"), university=meta.get("db_name")) or 0
    db.clear_db()
    for f in PAGES_DIR.glob("*.png"):
        f.unlink()
    return {"status": "success", "deleted_mongo": deleted_mongo, "current_count": 0}


@api.post("/clear-directory")
def clear_directory():
    db.set_value("directory", [])
    db.set_document_state(doc_type="directory", filename="", size_mb="", item_count=0, active=False)
    return {"status": "success", "message": "Email list unlinked."}


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

@api.post("/dispatch-student")
def dispatch_single_student(payload: dict, user: dict = Depends(require_admin)):
    """Email one student their own result. Refused unless the record is verified and has an email."""
    roll_no = str(payload.get("roll_no", "")).strip()
    if not roll_no:
        raise HTTPException(400, "roll_no required.")
    s = _student(roll_no)
    blockers = _dispatch_blockers(s)
    if blockers:
        return {"status": "skipped", "roll_no": roll_no, "reasons": blockers,
                "delivery": {"success": False, "error": "; ".join(blockers)}}
    res = _send(s, s["email"], payload, user)
    return {"status": "sent" if res.get("success") else "failed", "roll_no": roll_no,
            "recipient": s["email"], "delivery": res}


@api.post("/dispatch-targeted")
def dispatch_targeted_student(payload: dict, user: dict = Depends(require_admin)):
    """Test send for one student found by name or roll number.

    `override_email` may only be the signed-in admin's own address (to preview the real
    email in your own inbox). It can never redirect a student's result to someone else."""
    target = str(payload.get("target_name", "")).strip()
    override = str(payload.get("override_email") or "").strip().lower()
    if not target:
        raise HTTPException(400, "target_name required.")
    if override and user["email"] and override != user["email"]:
        raise HTTPException(403, f"Test copies can only be sent to your own address ({user['email']}).")

    candidates = [db.student_view(r) for r in db.get_student_by_name(target)]
    if not candidates:
        return {"status": "not_found", "message": f"No student matching '{target}'."}
    if len(candidates) > 1:
        return {"status": "ambiguous", "message": f"{len(candidates)} students match '{target}'. Use the roll number.",
                "candidates": [{"roll_no": c["roll_no"], "name": c["name"]} for c in candidates]}

    s = _student(candidates[0]["roll_no"])
    if override:
        if s["review_status"] != "VERIFIED":
            return {"status": "skipped", "student": s, "message": "Record needs review: " + "; ".join(s["review_issues"])}
        to_email = override
    else:
        blockers = _dispatch_blockers(s)
        if blockers:
            return {"status": "skipped", "student": s, "message": "; ".join(blockers)}
        to_email = s["email"]
    res = _send(s, to_email, payload, user)
    ok = res.get("success", False)
    return {"status": "success" if ok else "failed", "student": s, "recipient": to_email, "delivery": res,
            "message": f"Sent to {to_email}." if ok else f"Not sent: {res.get('error', 'unknown error')}"}


app.include_router(api)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
