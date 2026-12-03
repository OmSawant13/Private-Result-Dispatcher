"""marksheet.py — read any ruled results table from a PDF, check it, and fix doubts smartly.

  pages -> grid + cells (sheet_reader) -> one table (sheet_schema.assemble)
        -> values (glyph shapes, Vision, Tesseract) -> column roles -> discovered rules
        -> row checks -> Gemini only for doubtful shapes/cells (gemini_fixer, 1 request)
        -> checks again -> VERIFIED / NEEDS_REVIEW per student
"""

import os
import re

from . import gemini_fixer
from . import glyph_classifier as gc
from . import page_utils as pu
from . import sheet_reader
from . import sheet_schema as ss
from . import text_fix as tf

ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}


def _crop(grays, page, box, pad=4):
    g = grays[page]
    x0, y0, x1, y1 = box
    return g[max(0, y0 - pad):y1 + pad, max(0, x0 - pad):x1 + pad]


def _part_crop(grays, part, pad=3):
    x, y, w, h = part["box"]
    return grays[part["page"]][max(0, y - pad):y + h + pad, max(0, x - pad):x + w + pad]


def _gemini_round(table, roles, rules, grays) -> dict:
    """Send ambiguous shape groups and doubtful cells to Gemini, apply what passes basic sanity."""
    clusters = {c["id"]: c for c in table["clusters"]}
    members = {cid: [] for cid in clusters}
    for row in table["rows"]:
        for cell in row["cells"]:
            for part in cell.get("parts") or []:
                if part.get("cluster") is not None:
                    members[part["cluster"]].append(part)

    tiles, targets = [], {}
    # Big ambiguous shape groups first: one answer fixes every cell in the group.
    # Groups of 1-2 blobs (often smudges) are cheaper to settle as whole cells.
    for cid, cl in sorted(clusters.items(), key=lambda kv: -len(members[kv[0]])):
        if cl["ambiguous"] and len(members[cid]) >= 3:
            sample = sorted(members[cid], key=lambda p: -p.get("sim", 0))[:3]
            tiles.append({"id": f"G{cid}", "crops": [_part_crop(grays, p) for p in sample]})
            targets[f"G{cid}"] = ("cluster", cid)

    # Subject titles are keys in every student's email: let Gemini double-check them (cheap, few tiles)
    for c, r in roles.items():
        col = table["columns"][c]
        if r == "subject" and col.get("title_box") and col.get("title_page") in grays:
            tiles.insert(0, {"id": f"T{c}", "crops": [_crop(grays, col["title_page"], col["title_box"])]})
            targets[f"T{c}"] = ("title", c)

    watched = [c for c, r in roles.items() if r in ("subject", "count", "id", "result")]
    big_cluster = lambda p: p.get("cluster") is not None and len(members.get(p["cluster"], [])) >= 3  # noqa: E731
    per_row = []
    for ri, row in enumerate(table["rows"]):
        cells = []
        for c in watched:
            cell = row["cells"][c]
            only_cluster_doubt = (bool(cell.get("parts")) and all(d.endswith(")") and "?" in d for d in cell.get("doubts", []))
                                  and all(big_cluster(p) or p["sign"] for p in cell["parts"]))
            if ((cell.get("doubts") and not only_cluster_doubt) or not cell.get("value")
                    or "?" in str(cell.get("value")) or cell.get("check_fail")):
                cells.append(c)
        # a row with most cells broken is a job for a person, not worth the tiles
        if cells and len(cells) <= max(2, 0.6 * len(watched)):
            per_row.append((len(cells), ri, cells))
    budget = int(os.getenv("GEMINI_MAX_TILES", "240")) - len(tiles)
    # Whole rows, easiest first: every answered tile is then likely to finish a row.
    for n, ri, cells in sorted(per_row):
        if n > budget:
            continue
        budget -= n
        for c in cells:
            tid = f"V{ri}.{c}"
            tiles.append({"id": tid, "crops": [_crop(grays, table["rows"][ri]["page"], table["rows"][ri]["cells"][c]["box"])]})
            targets[tid] = ("cell", ri, c)

    if not tiles:
        return {"asked": 0, "applied": 0}
    vocab = sorted(rules.get("vocab", {}), key=lambda v: -rules["vocab"][v])[:15]
    answers = gemini_fixer.ask(tiles, vocab)
    applied = 0
    for tid, ans in answers.items():
        t = targets.get(tid)
        if not t or not ans or "?" in ans:
            continue
        if t[0] == "title":
            col = table["columns"][t[1]]
            new_title = re.sub(r"\s+", " ", ans).strip().upper()
            taken = {x["title"] for x in table["columns"] if x is not col}
            if new_title and new_title not in taken and tf.similar(new_title, col["title"]) >= 0.6:
                col["title"] = new_title
                applied += 1
            continue
        if t[0] == "cluster":
            cl = clusters[t[1]]
            ch = gc.normalise_text(ans, cl["kind"])
            # Gemini picks between what the local readers proposed; a brand-new answer stays for a person
            if len(ch) == 1 and ch in cl.get("candidates", []):
                cl["label"], cl["ambiguous"], cl["reasons"], cl["source"] = ch, False, [], "gemini"
                applied += 1
        else:
            _, ri, c = t
            cell = table["rows"][ri]["cells"][c]
            kind = cell.get("kind", "text")
            val = gc.normalise_text(ans, kind) if kind in ("alpha", "digit") else ans.strip()
            if roles.get(c) == "id":
                val = tf.clean_id(val)
            if kind == "digit" and not val.isdigit():
                continue
            cell["override"] = val
            cell["value"], cell["doubts"], cell["fixed_by"] = val, [], "gemini"
            applied += 1
    gc.apply_values(ss.short_columns(table), table["clusters"])
    return {"asked": len(tiles), "applied": applied, "answered": len(answers)}


def _gemini_recheck(table, roles, rules, grays) -> dict:
    """Second, small request for rows that still break a grade rule after the first round.

    Every grade cell and the total of such a row is sent again. An answer is kept only if the
    whole row then passes every check; otherwise that row is put back exactly as it was and
    left for a person. Rows held back by a name or ID problem are not sent (Gemini cannot clear
    those), so no tile is spent on a row that would stay in review anyway."""
    watched = [c for c, r in roles.items() if r in ("subject", "count")]
    rows = [ri for ri, row in enumerate(table["rows"])
            if row["status"] != "VERIFIED" and not any(i.startswith(("Name", "ID", "Suggested ID")) for i in row["issues"])]
    budget = int(os.getenv("GEMINI_MAX_TILES", "240"))
    tiles, targets = [], {}
    for ri in rows:
        if len(tiles) + len(watched) > budget:
            break
        row = table["rows"][ri]
        for c in watched:
            tid = f"W{ri}.{c}"
            tiles.append({"id": tid, "crops": [_crop(grays, row["page"], row["cells"][c]["box"], pad=6)]})
            targets[tid] = (ri, c)
    if not tiles:
        return {"asked": 0, "rows_fixed": 0}
    vocab = sorted(rules.get("vocab", {}), key=lambda v: -rules["vocab"][v])[:15]
    answers = gemini_fixer.ask(tiles, vocab)
    saved = {}
    for tid, ans in answers.items():
        if tid not in targets or not ans or "?" in ans:
            continue
        ri, c = targets[tid]
        cell = table["rows"][ri]["cells"][c]
        val = gc.normalise_text(ans, cell.get("kind", "alpha"))
        if roles[c] == "count" and not val.isdigit():
            continue
        saved[(ri, c)] = {k: cell.get(k) for k in ("value", "override", "doubts", "fixed_by")}
        cell.update(value=val, override=val, doubts=[], fixed_by="gemini-recheck")
    ss.check_rows(table, roles, rules)
    fixed = set()
    for (ri, c), old in saved.items():
        if table["rows"][ri]["status"] == "VERIFIED":
            fixed.add(ri)
        else:
            table["rows"][ri]["cells"][c].update(old)     # not proven by the row's own checks: undo
    return {"asked": len(tiles), "rows_fixed": len(fixed)}


SMALL_WORDS = {"of", "in", "and", "for", "the", "on", "at", "to", "a", "an", "&"}


def _nice_title(text: str) -> str:
    """Title case that keeps acronyms (ITM, B.TECH, CSE) and lower-cases small joining words."""
    out = []
    for i, w in enumerate(str(text or "").split()):
        letters = re.sub(r"[^A-Za-z]", "", w)
        if letters.isupper() and (len(letters) <= 4 or "." in w) and w.lower() not in SMALL_WORDS:
            out.append(w)                                  # acronym as printed
        elif i and w.lower() in SMALL_WORDS:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:].lower())
    return " ".join(out)


def metadata(table, roles, rules) -> dict:
    lines = table.get("title_lines", [])
    up = [l.upper() for l in lines]
    pick = lambda *keys: next((l for l, u in zip(lines, up) if any(k in u for k in keys)), "")  # noqa: E731
    university = pick("UNIVERSITY", "COLLEGE", "INSTITUTE", "SCHOOL")
    program = re.sub(r"^PROGRAMM?E?\s*:?\s*", "", pick("PROGRAM", "COURSE", "BRANCH", "DEGREE"), flags=re.I)
    sem_line = pick("SEMESTER", "TERM")
    sem = None
    m = re.search(r"(?:SEMESTER|TERM)\s*[-:.]*\s*([IVXl|1]+|\d{1,2})(?![A-Za-z0-9])", sem_line, flags=re.I)
    if m:
        tok = m.group(1)
        if tok.isdigit() and not set(tok) <= {"1"}:
            sem = int(tok)
        else:
            # OCR often turns the I of a roman numeral into l, | or 1
            roman = tok.upper().replace("L", "I").replace("|", "I").replace("1", "I")
            sem = ROMAN.get(roman)
    inv = {v: k for k, v in ROMAN.items()}
    batch_m = re.search(r"\d{4}\s*[-–]\s*\d{4}", pick("BATCH", "COHORT"))
    year_m = re.search(r"\d{4}\s*[-–]\s*\d{4}", pick("ACADEMIC YEAR", "SESSION", "A.Y"))
    slug = lambda t: re.sub(r"[^a-z0-9]+", "_", str(t or "").lower()).strip("_")  # noqa: E731
    batch = re.sub(r"\s", "", batch_m.group()).replace("–", "-") if batch_m else "cohort"
    subj = [c for c, r in roles.items() if r == "subject"]
    university = _nice_title(university) or "Academic Institution"
    program = _nice_title(program) or "Degree Program"
    return {
        "university": university,
        "db_name": slug(university) or "academic_institution",
        "program": program,
        "batch": batch,
        "collection_name": f"{slug(program)}_{batch.replace('-', '_')}",
        "semester_key": f"sem_{sem}" if sem else "current_sem",
        "semester_name": f"Semester {inv.get(sem, sem)}" if sem else "Examination Semester",
        "academic_year": re.sub(r"\s", "", year_m.group()).replace("–", "-") if year_m else "",
        "subject_credits": {table["columns"][c]["title"]: table["columns"][c]["credit"] for c in subj},
        "detected_subjects": [table["columns"][c]["title"] for c in subj],
        "fail_values": rules.get("fail_values") or [],
        "grade_values": sorted(rules.get("vocab", {})),
        "rule_notes": rules.get("notes", []),
    }


def _normalise_ids(table, roles) -> None:
    """Latin letters only; in an all-digit ID column, look-alike letters become digit candidates
    (flagged, so the row is re-read or reviewed instead of silently trusted)."""
    idc = next((c for c, r in roles.items() if r == "id"), None)
    if idc is None:
        return
    cells = [row["cells"][idc] for row in table["rows"]]
    vals = [tf.clean_id(cell.get("value")) for cell in cells]
    filled = [v for v in vals if v]
    digit_style = filled and sum(v.isdigit() for v in filled) >= 0.8 * len(filled)
    for cell, v in zip(cells, vals):
        if digit_style and v and not v.isdigit():
            cand = tf.digits_candidate(v)
            cell.setdefault("doubts", []).append(f"ID read as {v}")
            cell["value"] = cand or v
        else:
            cell["value"] = v


def _reconcile_name_reads(reads_of: list) -> int:
    """Reconcile (first, second, third) name reads per cell using sheet-learned confusions."""
    from collections import Counter

    pmap, letter_pairs = tf.learn_confusions([list(r) for _, r in reads_of])
    changed = 0
    for cell, (first, second, third) in reads_of:
        cell.setdefault("doubts", [])
        mapped = [tf.clean_name(tf.apply_punct_map(r, pmap)) for r in (first, second, third)]
        reads = [r for r in mapped if r and not tf.name_is_odd(r)]
        key = lambda r: r.replace(" ", "")  # noqa: E731
        exact = Counter(reads)
        votes = {r: sum(1 for x in reads if key(x) == key(r)) for r in reads}
        # Prefer consensus across reads, then exact spelling (preserves spaces), then more tokens.
        best = max(votes, key=lambda r: (votes[r], exact[r], len(r.split()), r == mapped[0]), default="")
        if not best:
            cell["value"] = first
            continue
        cell["value"] = best
        changed += best != first
        others = [r for r in reads if key(r) != key(best)]
        # every read counts when looking for a risky letter, even one dropped for a stray symbol
        risky = any(tf.risky_difference(key(r), key(best), letter_pairs) for r in mapped if r and key(r) != key(best))
        agree = {i for i, r in enumerate(mapped) if r and key(r) == key(best)}
        # reads 0 and 1 are both Apple Vision and fail together; read 2 is Tesseract, a different engine
        independent = 2 in agree and bool(agree & {0, 1})
        near_miss_tess = (
            agree == {0, 1} and bool(mapped[2]) and not tf.name_is_odd(mapped[2])
            and len(key(mapped[2])) == len(key(best)) and tf.similar(mapped[2], best) >= 0.85
        )
        if votes[best] >= 2 and (not risky or independent) and not near_miss_tess:
            continue          # readers agree, and on a letter this sheet confuses, two different engines agree
        if others or tf.name_is_odd(first) or risky or near_miss_tess:
            shown = " / ".join(dict.fromkeys(r for r in (first, second, third) if r))
            cell["doubts"].append(f"readers disagree: {shown}")
    return changed


def _second_read_names(table, roles, grays) -> int:
    """Read every name cell a second time with the table lines erased, then reconcile."""
    import cv2
    import numpy as np
    import pytesseract
    from PIL import Image

    namec = next((c for c, r in roles.items() if r == "name"), None)
    if namec is None:
        return 0
    cleaned_pages = {}
    reads_of = []
    for row in table["rows"]:
        page = row["page"]
        if page not in cleaned_pages:
            g = grays[page]
            bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 15)
            lines = cv2.dilate(cv2.subtract(bw, pu.ink_mask(g)), np.ones((3, 3), np.uint8))
            clean = g.copy()
            clean[lines > 0] = int(np.median(g))
            cleaned_pages[page] = clean
        cell = row["cells"][namec]
        x0, y0, x1, y1 = cell["box"]
        sub = cleaned_pages[page][max(0, y0):y1, max(0, x0):x1]
        if sub.size == 0:
            continue
        bg = int(np.median(sub))
        crop = cv2.resize(sub, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        crop = cv2.copyMakeBorder(crop, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=bg)
        first = tf.clean_name(cell.get("value"))
        second = tf.clean_name(sheet_reader._join_lines(pu.vision_items(Image.fromarray(crop), language_correction=True)))
        third = tf.clean_name(pytesseract.image_to_string(crop, config="--psm 7"))
        reads_of.append((cell, (first, second, third)))

    return _reconcile_name_reads(reads_of)


def finish(table, roles) -> dict:
    """Rules, checks and output for a table whose values are read. Used again when an admin remaps columns."""
    _normalise_ids(table, roles)
    rules = ss.discover_rules(table, roles)
    ss.fix_sign_order(table, roles, rules)
    solved = ss.solve_with_count(table, roles, rules)
    ss.check_rows(table, roles, rules)
    suggested = ss.suggest_ids(table, roles, rules)
    students = ss.to_students(table, roles, rules)
    return {"rules": rules, "students": students, "solved": solved, "suggested": suggested}


def stream(pdf_path: str):
    """Progress events; the last one carries 'result'."""
    pages, grays = [], {}
    images = pu.page_images(pdf_path)
    yield {"tag": "RENDER", "msg": f"{len(images)} page(s) loaded at scan resolution.", "type": "info"}
    for i, raw in enumerate(images, 1):
        page = sheet_reader.read_page(pu.make_upright(raw))
        grays[i] = page.pop("gray", None)
        pages.append(page)
        n = len(page["cells"]) if page.get("cells") else 0
        yield {"tag": f"PAGE {i}/{len(images)}", "msg": f"table grid found ({n} rows)" if n else "no ruled table on this page",
               "type": "pass" if n else "warning"}

    table = ss.assemble(pages)
    yield {"tag": "READ", "msg": "Reading cell values (shapes + Vision + Tesseract)...", "type": "info"}
    ss.read_values(table, grays)
    roles = ss.infer_roles(table)
    fixed_names = _second_read_names(table, roles, grays)
    if fixed_names:
        yield {"tag": "NAMES", "msg": f"Second read of names (table lines removed) cleaned {fixed_names} name(s).", "type": "info"}
    out = finish(table, roles)
    before = sum(s["review_status"] == "VERIFIED" for s in out["students"])
    if out["solved"]:
        yield {"tag": "SOLVE", "msg": f"{out['solved']} doubtful grade(s) settled from the row's own fail count (only where one answer fits).", "type": "info"}
    yield {"tag": "CHECK", "msg": f"Columns understood. {before}/{len(out['students'])} rows pass every check locally.", "type": "info"}
    for note in out["rules"]["notes"]:
        yield {"tag": "RULE", "msg": note, "type": "info"}

    if gemini_fixer.enabled() and before < len(out["students"]):
        g = _gemini_round(table, roles, out["rules"], grays)
        if g["asked"]:
            out = finish(table, roles)
            after = sum(s["review_status"] == "VERIFIED" for s in out["students"])
            yield {"tag": "GEMINI", "msg": f"Asked Gemini about {g['asked']} doubtful item(s) in 1 request; "
                   f"{g.get('applied', 0)} answers used. Verified rows: {before} → {after}.", "type": "pass"}
            if after < len(out["students"]):
                r2 = _gemini_recheck(table, roles, out["rules"], grays)
                if r2["asked"]:
                    out = finish(table, roles)
                    yield {"tag": "GEMINI", "msg": f"Second look at {r2['asked']} cell(s) of rows that still broke a grade rule; "
                           f"{r2['rows_fixed']} row(s) now pass every check.", "type": "pass"}

    gaps = ss.missing_serials(out["students"])
    warnings = list(table["warnings"]) + ([f"Rows possibly not read (serial numbers): {', '.join(map(str, gaps))}"] if gaps else [])
    if out["rules"]["count_col"] is None and out["rules"]["result_col"] is None:
        warnings.append("This sheet has no total/result column the grades could be checked against. Spot-check a few rows before sending.")
    verified = sum(s["review_status"] == "VERIFIED" for s in out["students"])
    yield {
        "tag": "CHECKED",
        "msg": f"{verified}/{len(out['students'])} rows verified; {len(out['students']) - verified} need review.",
        "type": "pass" if verified == len(out["students"]) else "warning",
        "result": {
            "metadata": {**metadata(table, roles, out["rules"]), "header_scan": _header_box(table)},
            "students": out["students"],
            "warnings": warnings,
            "matrix": export_matrix(table, roles),
            "pages": grays,          # page images, so a reviewer can see each row as scanned
        },
    }


def _header_box(table):
    """[page, x0, y0, x1, y1] of the column-title band, shown above a row for the reviewer."""
    boxes = [(c["title_page"], c["title_box"]) for c in table["columns"] if c.get("title_box")]
    if not boxes:
        return None
    page = boxes[0][0]
    b = [bx for pg, bx in boxes if pg == page]
    return [int(page), int(min(x[0] for x in b)), int(min(x[1] for x in b)), int(max(x[2] for x in b)), int(max(x[3] for x in b))]


def export_matrix(table, roles) -> dict:
    """Everything needed to remap columns later without re-reading the PDF."""
    return {
        "columns": [{k: c.get(k) for k in ("id", "title", "credit", "kind", "short")} for c in table["columns"]],
        "roles": {str(c): r for c, r in roles.items()},
        "title_lines": table.get("title_lines", []),
        "rows": [{"page": r["page"], "cells": [{"value": c.get("value", ""), "doubts": c.get("doubts", []),
                                                "fixed_by": c.get("fixed_by"),
                                                "box": [int(v) for v in c["box"]] if c.get("box") else None}
                                               for c in r["cells"]]} for r in table["rows"]],
    }


def remap(matrix: dict, roles: dict) -> dict:
    """Recompute rules, checks and students with admin-chosen roles."""
    table = {"columns": matrix["columns"], "title_lines": matrix.get("title_lines", []),
             "rows": [{"page": r["page"], "cells": [dict(c) for c in r["cells"]]} for r in matrix["rows"]]}
    roles = {int(c): r for c, r in roles.items()}
    out = finish(table, roles)
    return {"metadata": metadata(table, roles, out["rules"]), "students": out["students"],
            "matrix": {**matrix, "roles": {str(c): r for c, r in roles.items()}}}
