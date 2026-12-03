"""Fast tests: no OCR, no network. Run: venv/bin/python -m pytest -q tests"""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["GEMINI_FIX"] = "0"

from result_portal.reading import sheet_schema as ss  # noqa: E402


def cell(v):
    return {"value": v, "doubts": [], "text": v, "glyphs": [], "box": (0, 0, 1, 1)}


def table_from(rows, titles):
    return {"columns": [{"id": i, "title": t, "credit": None, "short": True, "kind": "alpha"} for i, t in enumerate(titles)],
            "rows": [{"page": 1, "cells": [cell(v) for v in r]} for r in rows], "warnings": []}


TITLES = ["ROLL", "NAME", "MATHS", "PHYSICS", "CHEM", "BACKLOGS", "STATUS"]
ROLES = {0: "id", 1: "name", 2: "subject", 3: "subject", 4: "subject", 5: "count", 6: "result"}


def sample_rows():
    rows = []
    grades = [("A", "B", "C"), ("F", "B", "A"), ("A", "A", "A"), ("D", "F", "F"), ("B", "C", "E"),
              ("A", "B", "B"), ("C", "C", "F"), ("A", "D", "B"), ("B", "B", "B"), ("E", "A", "C")]
    for i, g in enumerate(grades):
        fails = sum(x == "F" for x in g)
        rows.append([f"2201{i:04d}", f"STUDENT {chr(65 + i)}", *g, str(fails), "PROMOTED" if fails == 0 else "DETAINED"])
    return rows


def test_rules_are_discovered_from_data():
    t = table_from(sample_rows(), TITLES)
    rules = ss.discover_rules(t, dict(ROLES))
    assert rules["fail_values"] == ["F"]
    assert rules["count_col"] == 5
    assert rules["pass_value"] == "PROMOTED"
    assert rules["id_len"] == 8


def test_row_breaking_a_rule_needs_review():
    rows = sample_rows()
    rows[2][3] = "F"          # a misread: the row now has 1 F but BACKLOGS still says 0
    t = table_from(rows, TITLES)
    roles = dict(ROLES)
    ss.check_rows(t, roles, ss.discover_rules(t, roles))
    assert t["rows"][2]["status"] == "NEEDS_REVIEW"
    assert any("says 0" in i for i in t["rows"][2]["issues"])
    assert t["rows"][2]["cells"][3]["check_fail"]          # implicated cells are marked for re-reading
    assert all(r["status"] == "VERIFIED" for k, r in enumerate(t["rows"]) if k != 2)


def test_doubtful_cell_is_never_verified():
    t = table_from(sample_rows(), TITLES)
    t["rows"][0]["cells"][2]["doubts"] = ["A? (looks like the group read as R)"]
    roles = dict(ROLES)
    ss.check_rows(t, roles, ss.discover_rules(t, roles))
    assert t["rows"][0]["status"] == "NEEDS_REVIEW"


def test_roles_inferred_from_content():
    t = table_from(sample_rows(), TITLES)
    for c in (2, 3, 4):
        t["columns"][c]["kind"] = "alpha"
    t["columns"][5]["kind"] = "digit"
    t["columns"][0]["short"] = t["columns"][1]["short"] = t["columns"][6]["short"] = False
    roles = ss.infer_roles(t)
    assert roles[0] == "id" and roles[1] == "name" and roles[6] == "result"
    assert [roles[c] for c in (2, 3, 4)] == ["subject"] * 3


def test_duplicate_titles_get_unique_keys():
    page = {"cells": [[cell("ROLL"), cell("X"), cell("X")]] + [[cell(f"2201{i:04d}"), cell("A"), cell("B")] for i in range(4)],
            "title_lines": []}
    t = ss.assemble([page])
    titles = [c["title"] for c in t["columns"]]
    assert len(set(titles)) == len(titles)


def test_sgpa_never_invented():
    from result_portal.mail import email_service as e
    assert e.calculate_sgpa({"X": "A+", "Y": "O"}, 0, {"X": 4, "Y": 2})[0] == 9.33
    assert e.calculate_sgpa({"X": "A+", "Y": "O"}, 0, {"X": 4})[0] is None       # a credit missing
    assert e.calculate_sgpa({"X": "78"}, 0, {"X": 3})[0] is None                  # marks, not grades
    assert e.normalize_grade_and_points("78") == ("78", 0)


def test_gemini_disabled_costs_nothing():
    from result_portal.reading import gemini_fixer
    assert gemini_fixer.ask([{"id": "G1", "crops": []}], ["A"]) == {}


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

@pytest.fixture
def api(tmp_path, monkeypatch):
    from result_portal.storage import db
    monkeypatch.setattr(db, "DB_FILE", tmp_path / "test.db")
    db.init_db()
    from result_portal.web import app as webapp
    from result_portal.web.auth import require_admin
    from fastapi.testclient import TestClient
    monkeypatch.setattr(webapp, "UPLOAD_DIR", tmp_path / "uploads")
    webapp.app.dependency_overrides[require_admin] = lambda: {"email": "admin@uni.edu", "name": "Admin"}
    db.set_active_metadata({"subject_credits": {"MATHS": 4, "PHYSICS": 3}, "fail_values": ["F"],
                            "grade_values": ["A", "B", "F"], "semester_name": "Term 2", "program": "BSc"})
    db.upsert_student({"roll_no": "1001", "name": "GOOD", "email": "good@uni.edu", "grades": {"MATHS": "A", "PHYSICS": "B"},
                       "total_fail": 0, "overall_result": "PASS", "review_status": "VERIFIED", "review_issues": []})
    db.upsert_student({"roll_no": "1002", "name": "DOUBT", "email": "doubt@uni.edu", "grades": {"MATHS": "?", "PHYSICS": "B"},
                       "total_fail": 0, "overall_result": "PASS", "review_status": "NEEDS_REVIEW",
                       "review_issues": ["MATHS: not readable"]})
    db.upsert_student({"roll_no": "1003", "name": "NOMAIL", "grades": {"MATHS": "A", "PHYSICS": "A"},
                       "total_fail": 0, "overall_result": "PASS", "review_status": "VERIFIED", "review_issues": []})
    client = TestClient(webapp.app, base_url="http://localhost")
    yield client
    webapp.app.dependency_overrides.clear()


def test_api_requires_sign_in_when_admins_configured(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@uni.edu")
    from result_portal.web import app as webapp
    from fastapi.testclient import TestClient
    c = TestClient(webapp.app, base_url="http://localhost")
    assert c.get("/api/students").status_code == 401
    assert c.post("/api/dispatch-student", json={"roll_no": "1"}).status_code == 401


def test_unverified_or_emailless_record_is_never_sent(api, monkeypatch):
    from result_portal.mail import email_service
    sent = []
    monkeypatch.setattr(email_service, "send_email_via_smtp", lambda *a, **k: sent.append(a) or {"success": True, "method": "smtp"})
    r = api.post("/api/dispatch-student", json={"roll_no": "1002"}).json()
    assert r["status"] == "skipped" and not sent
    r = api.post("/api/dispatch-student", json={"roll_no": "1003"}).json()
    assert r["status"] == "skipped" and not sent
    r = api.post("/api/dispatch-student", json={"roll_no": "1001"}).json()
    assert r["status"] == "sent" and sent[0][0] == "good@uni.edu"


def test_failed_send_is_reported_as_failed(api, monkeypatch):
    from result_portal.mail import email_service
    monkeypatch.setattr(email_service, "send_email_via_smtp", lambda *a, **k: {"success": False, "error": "no smtp"})
    r = api.post("/api/dispatch-student", json={"roll_no": "1001"}).json()
    assert r["status"] == "failed" and not r["delivery"]["success"]


def test_open_mode_without_admin_list(monkeypatch):
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    from result_portal.web import app as webapp
    from fastapi.testclient import TestClient
    c = TestClient(webapp.app, base_url="http://localhost")
    assert c.get("/api/stats").status_code == 200


def test_test_copy_only_to_own_address(api):
    r = api.post("/api/dispatch-targeted", json={"target_name": "GOOD", "override_email": "someone@else.com"})
    assert r.status_code == 403


def test_review_rejects_inconsistent_values(api):
    r = api.put("/api/student/1002", json={"grades": {"MATHS": "F", "PHYSICS": "B"}, "total_fail": 0, "overall_result": "PASS"})
    assert r.status_code == 400
    r = api.put("/api/student/1002", json={"grades": {"MATHS": "A", "PHYSICS": "B"}, "total_fail": 0, "overall_result": "PASS"})
    assert r.status_code == 200 and r.json()["review_status"] == "VERIFIED" and r.json()["reviewed_by"] == "admin@uni.edu"


def test_upload_rejects_non_pdf_and_bad_names(api):
    r = api.post("/api/upload", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert r.status_code == 400
    r = api.post("/api/upload", files={"file": ("../../evil.pdf", b"not a pdf", "application/pdf")})
    assert r.status_code == 400


def test_review_can_correct_a_misread_id(api):
    r = api.put("/api/student/1002", json={"grades": {"MATHS": "A", "PHYSICS": "B"}, "roll_no": "1009"})
    assert r.status_code == 200 and r.json()["roll_no"] == "1009"
    assert api.get("/api/student/1002").status_code == 404
    r = api.put("/api/student/1009", json={"grades": {"MATHS": "A", "PHYSICS": "B"}, "roll_no": "1001"})
    assert r.status_code == 400          # cannot take another student's ID


def test_name_only_email_match_goes_to_review(api):
    from result_portal.storage import db
    res = db.link_emails([{"roll_no": None, "name": "NOMAIL", "email": "nomail@uni.edu"},
                          {"roll_no": "1001", "name": "GOOD", "email": "good2@uni.edu"}])
    assert res["by_roll"] == 1 and res["by_name"] == 1
    s = db.student_view(db.get_student_by_roll("1003"))
    assert s["email"] == "nomail@uni.edu" and s["review_status"] == "NEEDS_REVIEW"


@pytest.mark.skipif(not os.getenv("RUN_SLOW"), reason="OCR end-to-end; set RUN_SLOW=1")
def test_reads_a_completely_different_sheet_format(tmp_path):
    """Different words, columns, grade system, result words and orientation than the ITM sheets."""
    sys.path.insert(0, str(ROOT / "tests"))
    import make_synthetic_sheet
    from result_portal.reading import marksheet
    pdf = tmp_path / "other.pdf"
    rows = make_synthetic_sheet.make(str(pdf))
    truth = {r[0]: r[2:8] for r in rows}
    result = None
    for ev in marksheet.stream(str(pdf)):
        result = ev.get("result", result)
    st = result["students"]
    assert len(st) == len(rows)
    verified = [s for s in st if s["review_status"] == "VERIFIED"]
    assert len(verified) >= 0.8 * len(rows)
    for s in verified:
        assert list(s["grades"].values()) == truth[s["roll_no"]]


def test_email_list_cleans_names_and_repairs_broken_ids(api):
    from result_portal.storage import db
    db.upsert_student({"roll_no": "1OO4", "name": "PRIYA SHARM)", "grades": {"MATHS": "A", "PHYSICS": "A"},
                       "total_fail": 0, "overall_result": "PASS", "review_status": "NEEDS_REVIEW",
                       "review_issues": ["ID 1OO4 does not match the pattern of the other IDs"]})
    res = db.link_emails([{"roll_no": "1001", "name": "GOOD", "email": "good@uni.edu"},
                          {"roll_no": "1004", "name": "PRIYA SHARMA", "email": "priya@uni.edu"}])
    assert res["by_roll"] == 1 and res["id_fixed"] == 1
    fixed = db.student_view(db.get_student_by_roll("1004"))
    assert fixed["name"] == "PRIYA SHARMA" and fixed["email"] == "priya@uni.edu"
    assert fixed["review_status"] == "NEEDS_REVIEW"     # an ID change is always confirmed by a person
    assert db.get_student_by_roll("1OO4") is None


def test_name_checks_and_confusables():
    from result_portal.reading import text_fix as tf
    assert tf.clean_name("СHАКОILAКОNI") == "CHAKOILAKONI"      # Cyrillic look-alikes -> Latin
    assert tf.name_is_odd("ARYAN MANO) YADAV") and not tf.name_is_odd("ARYAN MANOJ YADAV")
    assert tf.digits_candidate("15OO967S5O12") == "150096755012"


def _doubt(t, r, c, label, candidates):
    """Make one subject cell doubtful: its shape group was read as `label`, but could be any of `candidates`."""
    cid = len(t.setdefault("clusters", []))
    t["clusters"].append({"id": cid, "label": label, "candidates": candidates})
    cl = t["rows"][r]["cells"][c]
    cl.update(value=label, text=label, parts=[{"sign": "", "cluster": cid}], doubts=[f"{label}? (looks like another group)"])


def test_count_settles_a_doubt_only_when_one_answer_fits():
    rows = sample_rows()
    t = table_from(rows, TITLES)
    roles = dict(ROLES)
    rules = ss.discover_rules(t, roles)
    _doubt(t, 1, 2, "F", ["B", "F"])          # row 1: BACKLOGS=1 and the only F is the doubtful cell -> F
    _doubt(t, 2, 3, "F", ["A", "F"])          # row 2: BACKLOGS=0 -> must be the pass-side value A
    _doubt(t, 6, 3, "C", ["C", "F"])          # row 6: BACKLOGS=1 and two doubtful cells could each be
    _doubt(t, 6, 4, "F", ["B", "F"])          # the one F: not decidable, so both stay doubtful
    assert ss.solve_with_count(t, roles, rules) == 2
    assert t["rows"][1]["cells"][2]["value"] == "F" and not t["rows"][1]["cells"][2]["doubts"]
    assert t["rows"][2]["cells"][3]["value"] == "A"
    assert t["rows"][6]["cells"][3]["doubts"] and t["rows"][6]["cells"][4]["doubts"]


def test_count_never_settles_from_a_doubtful_count_or_outside_candidates():
    t = table_from(sample_rows(), TITLES)
    roles = dict(ROLES)
    rules = ss.discover_rules(t, roles)
    _doubt(t, 1, 2, "F", ["B", "F"])
    t["rows"][1]["cells"][5]["doubts"] = ["1? (looks unusual)"]     # the total itself is unsure
    _doubt(t, 4, 2, "F", ["F"])                                    # readers never proposed a pass value
    assert ss.solve_with_count(t, roles, rules) == 0


def test_id_suggested_from_neighbours_but_never_applied():
    rows = [[f"2201{i:04d}", f"STUDENT {i}", "A", "B", "C", "0", "PROMOTED"] for i in range(14)]
    rows[5][0] = "22010004"                  # SR 6 misread as a duplicate of SR 5
    rows[9][0] = "22019009"                  # one digit wrong, breaks the order
    del rows[12]                              # a real gap in the rolls: no suggestion may cross it blindly
    t = table_from(rows, TITLES)
    roles = dict(ROLES)
    rules = ss.discover_rules(t, roles)
    ss.check_rows(t, roles, rules)
    assert ss.suggest_ids(t, roles, rules) == 2
    assert any("Suggested ID: 22010005" in i for i in t["rows"][5]["issues"])
    assert any("Suggested ID: 22010009" in i for i in t["rows"][9]["issues"])
    assert t["rows"][5]["cells"][0]["value"] == "22010004"          # only suggested
    assert t["rows"][5]["status"] == "NEEDS_REVIEW"


def test_sheet_teaches_its_own_letter_confusions():
    from result_portal.reading import text_fix as tf
    reads = [["MANO)", "MANOJ", "MANO]"], ["RA)U", "RAJU", "RAJU"], ["VI)AY", "VIJAY", "VI]AY"],
             ["SU]IT", "SUJIT", "SUJIT"], ["IHA", "JHA", "JHA"], ["IAY", "JAY", "JAY"]]
    pmap, pairs = tf.learn_confusions(reads)
    assert pmap.get(")") == "J" and pmap.get("]") == "J"
    assert frozenset("IJ") in pairs
    assert tf.apply_punct_map("ARYAN MANO) YADAV", pmap) == "ARYAN MANOJ YADAV"
    assert tf.risky_difference("IHA", "JHA", pairs)          # I/J mix-ups are never auto-accepted


def test_sign_read_on_wrong_side_uses_sheets_own_order():
    rows = sample_rows()
    for r in rows[:4]:
        r[3] = "A-" if r[3] != "F" else r[3]
    rows[5][3] = "-A"
    t = table_from(rows, TITLES)
    roles = dict(ROLES)
    rules = ss.discover_rules(t, roles)
    assert ss.fix_sign_order(t, roles, rules) == 1
    assert t["rows"][5]["cells"][3]["value"] == "A-"


def test_name_reconcile_prefers_spaced_majority_and_flags_near_miss():
    from result_portal.reading import marksheet
    c1 = cell("PATILSNEHA NANDKISHOR")
    c2 = cell("IHA ANKITRAJ")
    changed = marksheet._reconcile_name_reads([
        (c1, ("PATILSNEHA NANDKISHOR", "PATIL SNEHA NANDKISHOR", "PATIL SNEHA NANDKISHOR")),
        (c2, ("IHA ANKITRAJ", "IHA ANKITRAJ", "JHA ANKITRAJ")),
    ])
    assert changed == 1
    assert c1["value"] == "PATIL SNEHA NANDKISHOR" and not c1["doubts"]
    assert c2["doubts"]


def test_gemini_does_not_memoize_by_default(tmp_path, monkeypatch):
    import json
    import numpy as np
    from result_portal.reading import gemini_fixer
    cache_file = tmp_path / "cache.json"
    monkeypatch.setattr(gemini_fixer, "CACHE_FILE", cache_file)
    monkeypatch.delenv("GEMINI_CACHE", raising=False)
    monkeypatch.setenv("GEMINI_FIX", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    tiles = [{"id": "V0.1", "crops": [np.full((12, 12), 200, dtype=np.uint8)]}]
    # Pre-populate cache with a stale answer: must be ignored when GEMINI_CACHE is not '1'
    import hashlib, io
    buf = io.BytesIO()
    gemini_fixer.build_sheet(tiles).save(buf, format="PNG")
    key = hashlib.sha256(buf.getvalue() + b'["A"]').hexdigest()
    cache_file.write_text(json.dumps({key: {"V0.1": "STALE"}}))

    class FakeResp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps({"answers": [{"id": "V0.1", "text": "O"}]})}]}}]}).encode()

    monkeypatch.setattr(gemini_fixer.urllib.request, "urlopen", lambda *a, **k: FakeResp())
    assert gemini_fixer.ask(tiles, ["A"]) == {"V0.1": "O"}
