"""sheet_schema.py — work out what each column means and which rules the sheet obeys,
from the data itself, then check every row.

Nothing is tied to one university's layout:
* Roles (id, name, serial, subject, count, result, email, ignore) come from what the cells
  contain: long unique digit strings, multi-word names, short grade-like tokens, small
  numbers, a few repeating words.
* Rules are discovered, not assumed: e.g. "the count column equals how many subject cells
  hold one of {F, AB}" is accepted only if it holds on at least 90% of the clearly read rows.
  The same for "result is X exactly when the count is 0".
* Any row that breaks a discovered rule, or holds a doubtful cell, is NEEDS_REVIEW.
An admin can override any column's role; everything after reading is recomputed.
"""

import itertools
import re
from collections import Counter

import numpy as np

from . import glyph_classifier as gc
from . import text_fix as tf
from .sheet_reader import tesseract_text

ROLES = ["id", "name", "serial", "subject", "count", "result", "email", "ignore"]
ID_RE = re.compile(r"^[A-Z0-9/-]{6,}$")


# ---------------------------------------------------------------------------
# 1. Assemble pages into one table
# ---------------------------------------------------------------------------

def _non_empty_cols(cells):
    R, C = len(cells), len(cells[0])
    keep = []
    for c in range(C):
        filled = sum(1 for r in range(R) if cells[r][c]["text"] or cells[r][c]["glyphs"])
        if filled >= max(2, R * 0.25):
            keep.append(c)
    return keep


def _id_score(text: str) -> bool:
    t = re.sub(r"\s", "", text or "").upper()
    return bool(ID_RE.match(t)) and sum(ch.isdigit() for ch in t) >= 4


def assemble(pages: list) -> dict:
    """pages: outputs of sheet_reader.read_page (with 'cells'). Returns a single table."""
    tables = []
    for pi, page in enumerate(pages):
        cells = page.get("cells")
        if not cells:
            continue
        keep = _non_empty_cols(cells)
        cells = [[row[c] for c in keep] for row in cells]
        C = len(keep)
        id_hits = [sum(_id_score(row[c]["text"]) for row in cells) for c in range(C)]
        id_col = int(np.argmax(id_hits)) if id_hits and max(id_hits) >= 2 else None
        if id_col is None:
            continue
        # The table body starts at the first row whose ID cell holds a number at all — a
        # misread ID (e.g. letters mixed in) must not turn the first student into "header".
        first = next(r for r, row in enumerate(cells)
                     if _id_score(row[id_col]["text"]) or sum(ch.isdigit() for ch in row[id_col]["text"]) >= 4)
        # Walk upward from there: a row that looks like the confident body rows (a name-like
        # cell where names are, short values where grades are) is a student, even if its ID
        # was misread so badly that it has no digits.
        first = _extend_body_upward(cells, first)
        header, body = cells[:first], cells[first:]
        body = [row for row in body if sum(1 for cell in row if cell["text"] or cell["glyphs"]) >= max(2, C * 0.4)]
        centres = []
        for c in range(C):
            xs = [(row[c]["box"][0] + row[c]["box"][2]) / 2 for row in body]
            centres.append(float(np.median(xs)))
        span = (centres[-1] - centres[0]) or 1
        tables.append({"page": pi, "header": header, "body": body, "rel": [(x - centres[0]) / span for x in centres],
                       "title_lines": page.get("title_lines", [])})
    if not tables:
        raise ValueError("No table with an ID-like column (roll / enrolment numbers) was found.")

    ref = max(tables, key=lambda t: len(t["body"]))
    ref_rel = ref["rel"]
    warnings = []
    rows = []
    for t in tables:
        if len(t["rel"]) == len(ref_rel):
            mapping = list(range(len(ref_rel)))
        else:
            warnings.append(f"Page {t['page'] + 1} has {len(t['rel'])} columns, most pages have {len(ref_rel)}; aligned by position")
            mapping = [int(np.argmin([abs(r - x) for x in t["rel"]])) for r in ref_rel]
        for row in t["body"]:
            rows.append({"page": t["page"] + 1, "cells": [dict(row[m]) for m in mapping]})

    # Header text that repeats across most columns of the same header row ("SUBJECT CREDIT: 3.00",
    # "LECTURE TYPE", "G") is a label, not a column title.
    labels = set()
    C0 = len(ref_rel)
    for hrow in ref["header"]:
        shapes = Counter(_label_shape(cell["text"]) for cell in hrow if cell["text"])
        labels |= {sh for sh, n in shapes.items() if n >= max(3, 0.5 * C0)}
    columns = []
    seen = Counter()
    for c in range(len(ref_rel)):
        title, credit, tcell = _header_info([row[c] for row in ref["header"]], labels)
        title = title or f"COLUMN {c + 1}"
        seen[title] += 1
        if seen[title] > 1:          # titles are keys: two columns must never share one
            title = f"{title} ({seen[title]})"
        columns.append({"id": c, "title": title, "credit": credit,
                        "title_box": tcell["box"] if tcell else None, "title_page": ref["page"] + 1})
    title_lines = tables[0]["title_lines"]
    return {"columns": columns, "rows": rows, "warnings": warnings, "title_lines": title_lines}


def _label_shape(text: str) -> str:
    return re.sub(r"\d+(?:\.\d+)?", "#", re.sub(r"\s+", " ", text or "")).strip().upper()


def _extend_body_upward(cells: list, first: int) -> int:
    sample = cells[first:first + 15]
    if len(sample) < 3:
        return first
    C = len(cells[0])

    def is_name(t):
        t = t.strip()
        return len(t) >= 5 and sum(ch.isalpha() for ch in t) >= 0.7 * len(t.replace(" ", ""))

    name_col = max(range(C), key=lambda c: sum(is_name(r[c]["text"]) for r in sample))
    if sum(is_name(r[name_col]["text"]) for r in sample) < 0.6 * len(sample):
        return first
    short_cols = [c for c in range(C) if c != name_col and
                  sum(1 for r in sample if r[c]["glyphs"] and len(r[c]["text"].replace(" ", "")) <= 3) >= 0.6 * len(sample)]
    if len(short_cols) < 2:
        return first
    r = first - 1
    while r >= 0:
        row = cells[r]
        short_ok = sum(1 for c in short_cols if row[c]["glyphs"] and len(row[c]["text"].replace(" ", "")) <= 3)
        if not is_name(row[name_col]["text"]) or short_ok < 0.6 * len(short_cols):
            break
        r -= 1
    return r + 1


def _header_info(cells: list, labels: set = frozenset()):
    """Column title = first header text that is not a repeated label (any length, so a subject
    called just "C" survives); credit = a small decimal number anywhere in the column header."""
    title, tcell = "", None
    for cell in cells:
        t = cell["text"]
        if not t or _label_shape(t) in labels:
            continue
        letters = sum(ch.isalpha() for ch in t)
        if letters >= 1 and letters >= sum(ch.isdigit() for ch in t):
            title, tcell = t.upper(), cell
            break
    credit = None
    for cell in cells:
        m = re.search(r"(?<![\d.])(\d{1,2}\.\d{1,2})(?![\d.])", cell["text"] or "")
        if m and float(m.group(1)) <= 12:
            credit = float(m.group(1))
            break
    return re.sub(r"\s+", " ", title).strip(), credit, tcell


# ---------------------------------------------------------------------------
# 2. Read values
# ---------------------------------------------------------------------------

def read_values(table: dict, grays: dict) -> None:
    """Fill cell['value'] / cell['doubts'] for every cell."""
    C = len(table["columns"])
    short = {}
    for c in range(C):
        col_cells = [row["cells"][c] for row in table["rows"]]
        lens = [len(re.sub(r"\s", "", cell["text"])) for cell in col_cells if cell["text"]]
        nglyph = [len(cell["glyphs"]) for cell in col_cells if cell["glyphs"]]
        med_len = float(np.median(lens)) if lens else 0
        med_g = float(np.median(nglyph)) if nglyph else 0
        is_short = (not lens or med_len <= 3) and med_g <= 3
        table["columns"][c]["short"] = bool(is_short)
        if is_short:
            short[c] = col_cells
    for row in table["rows"]:
        for cell in row["cells"]:
            cell["page"] = row["page"]
    table["clusters"] = gc.read_cells(short)
    table["short_cols"] = sorted(short)
    for row in table["rows"]:
        for cell in row["cells"]:
            for part in cell.get("parts") or []:
                part["page"] = row["page"]
    for c in range(C):
        table["columns"][c]["kind"] = short[c][0].get("kind") if c in short and short[c] else "text"
        if c in short:
            continue
        for row in table["rows"]:
            cell = row["cells"][c]
            cell["doubts"] = []
            if cell["text"]:
                cell["value"] = cell["text"].strip()
            elif cell["glyphs"]:
                cell["value"] = tesseract_text(grays[row["page"]], cell["box"])
                cell["doubts"].append("read by fallback OCR")
            else:
                cell["value"] = ""


# ---------------------------------------------------------------------------
# 3. Roles
# ---------------------------------------------------------------------------

def _vals(table, c):
    return [row["cells"][c].get("value", "") for row in table["rows"]]


def infer_roles(table: dict) -> dict:
    C = len(table["columns"])
    n = max(1, len(table["rows"]))
    roles = {}
    stats = {}
    for c in range(C):
        v = [re.sub(r"\s+", " ", x).strip().upper() for x in _vals(table, c)]
        nz = [x for x in v if x]
        uniq = len(set(nz)) / max(1, len(nz))
        stats[c] = {
            "fill": len(nz) / n,
            "id": sum(_id_score(x) for x in nz) / max(1, len(nz)),
            "email": sum("@" in x for x in nz) / max(1, len(nz)),
            "name": sum(bool(re.fullmatch(r"[A-Z][A-Z .'-]{2,}", x)) and len(x) >= 4 for x in nz) / max(1, len(nz)),
            "int": sum(x.isdigit() and len(x) <= 3 for x in nz) / max(1, len(nz)),
            "word": sum(bool(re.fullmatch(r"[A-Z]{3,}", x.replace(" ", ""))) for x in nz) / max(1, len(nz)),
            "uniq": uniq,
            "distinct": len(set(nz)),
            "short": table["columns"][c].get("short"),
            "kind": table["columns"][c].get("kind"),
            "values": nz,
        }

    def best(pred, key):
        cands = [c for c in range(C) if c not in roles and pred(stats[c])]
        return max(cands, key=lambda c: stats[c][key]) if cands else None

    c = best(lambda s: s["id"] >= 0.5, "id")
    if c is not None:
        roles[c] = "id"
    c = best(lambda s: s["email"] >= 0.5, "email")
    if c is not None:
        roles[c] = "email"
    c = best(lambda s: s["name"] >= 0.5 and s["uniq"] >= 0.7 and not s["short"], "name")
    if c is not None:
        roles[c] = "name"
    def top2(s):
        cnt = Counter(s["values"])
        return sum(v for _, v in cnt.most_common(2)) / max(1, len(s["values"]))
    for c in stats:
        stats[c]["top2"] = top2(stats[c])
    c = best(lambda s: s["word"] >= 0.6 and s["top2"] >= 0.8 and not s["short"], "top2")
    if c is not None:
        roles[c] = "result"
    for c in range(C):
        if c in roles:
            continue
        s = stats[c]
        if s["short"] and s["kind"] == "digit":
            ints = [int(x) for x in s["values"] if x.isdigit()]
            steps = sum(1 for a, b in zip(ints, ints[1:]) if b == a + 1)
            roles[c] = "serial" if len(ints) > 3 and steps >= 0.6 * (len(ints) - 1) else "count"
        elif s["short"] and s["kind"] == "alpha":
            roles[c] = "subject"
        elif s["int"] >= 0.8 and s["distinct"] > 5:
            roles[c] = "subject"      # numeric marks
        else:
            roles[c] = "ignore"
    # Several count-like columns: keep the one that fits a rule best later; the others are marks
    return roles


# ---------------------------------------------------------------------------
# 4. Rules
# ---------------------------------------------------------------------------

def _clean_rows(table, roles):
    subj = [c for c, r in roles.items() if r == "subject"]
    out = []
    for row in table["rows"]:
        cells = [row["cells"][c] for c in subj]
        # Rules are statistics over the sheet: a row counts if every value was read, even if
        # some reads are doubtful. A wrong read shows up as a disagreeing row, not a new rule.
        if all(cell.get("value") and "?" not in cell["value"] for cell in cells):
            out.append(row)
    return out, subj


def discover_rules(table: dict, roles: dict) -> dict:
    rules = {"fail_values": None, "count_col": None, "result_col": None, "pass_value": None,
             "id_len": None, "id_prefix": "", "vocab": {}, "notes": []}
    clean, subj = _clean_rows(table, roles)

    # Vocabulary of subject values (rare values are suspicious)
    vocab = Counter(row["cells"][c].get("value") for row in table["rows"] for c in subj if row["cells"][c].get("value"))
    rules["vocab"] = dict(vocab)

    # Count column = number of subject cells whose value is in some set S
    counts = [c for c, r in roles.items() if r == "count"]
    values = [v for v, _ in vocab.most_common()]
    best = (0.0, None, None, 0.0)
    for c in counts:
        rows = [(row, row["cells"][c].get("value")) for row in clean]
        rows = [(row, int(k)) for row, k in rows if str(k).isdigit()]
        if len(rows) < 5:
            continue
        nonzero = sum(1 for _, k in rows if k > 0)
        baseline = sum(1 for _, k in rows if k == 0) / len(rows)   # "no rule": count is always 0
        for S in [s for k in (1, 2, 3) for s in itertools.combinations(values[:12], k)]:
            score = sum(1 for row, k in rows if sum(row["cells"][j]["value"] in S for j in subj) == k) / len(rows)
            key = score - 0.01 * (len(S) - 1)   # prefer the smallest set that explains the counts
            if key > best[0]:
                best = (key, c, S, baseline)
        if nonzero == 0 and best[1] is None:
            best = (1.0, c, (), 1.0)
    # Accept when most rows follow it and it explains clearly more than "always zero":
    # rows that break it are exactly the ones to re-read.
    if best[1] is not None and best[0] >= 0.75 and (best[0] - best[3] >= 0.05 or not best[2]):
        rules["count_col"], rules["fail_values"] = best[1], list(best[2])
        rules["notes"].append(f"Column '{table['columns'][best[1]]['title']}' = number of subjects graded "
                              f"{', '.join(best[2]) or '(none seen)'} ({best[0]:.0%} of clear rows agree)")
    for c in counts:
        if c != rules["count_col"]:
            roles[c] = "subject" if rules["count_col"] is not None else roles[c]

    # Result column: which value means "no fails"
    rc = next((c for c, r in roles.items() if r == "result"), None)
    if rc is not None:
        def fails_of(row):
            if rules["count_col"] is not None and str(row["cells"][rules["count_col"]].get("value", "")).isdigit():
                return int(row["cells"][rules["count_col"]]["value"])
            if rules["fail_values"] is not None:
                return sum(row["cells"][j]["value"] in rules["fail_values"] for j in subj)
            return None
        pairs = [(norm_word(row["cells"][rc].get("value")), fails_of(row)) for row in clean]
        pairs = [(v, f) for v, f in pairs if v and f is not None]
        if pairs:
            zero = Counter(v for v, f in pairs if f == 0)
            if zero:
                pv = zero.most_common(1)[0][0]
                agree = sum(1 for v, f in pairs if (v == pv) == (f == 0)) / len(pairs)
                if agree >= 0.75:
                    rules["result_col"], rules["pass_value"] = rc, pv
                    other = Counter(v for v, f in pairs if v != pv and f > 0)
                    rules["fail_word"] = other.most_common(1)[0][0] if other else "UNSUCCESSFUL"
                    rules["notes"].append(f"'{pv}' in column '{table['columns'][rc]['title']}' means no failed subjects ({agree:.0%} agree)")

    # ID shape
    idc = next((c for c, r in roles.items() if r == "id"), None)
    if idc is not None:
        ids = [re.sub(r"\s", "", str(v)).upper() for v in _vals(table, idc) if v]
        if ids:
            rules["id_len"] = Counter(len(i) for i in ids).most_common(1)[0][0]
            same = [i for i in ids if len(i) == rules["id_len"]]
            prefix = ""
            for k in range(1, rules["id_len"] - 1):
                p = Counter(i[:k] for i in same).most_common(1)[0]
                if p[1] >= 0.8 * len(same):
                    prefix = p[0]
                else:
                    break
            rules["id_prefix"] = prefix
    if rules["count_col"] is None and rules["result_col"] is None:
        rules["notes"].append("No total/result column could be linked to the grades — rows can only be checked for unreadable cells")
    return rules


def norm_word(v) -> str:
    return re.sub(r"[^A-Z]", "", str(v or "").upper())


def _cell_candidates(cell: dict, clusters: dict, vocab: dict) -> set:
    """Values this cell's own readers proposed (shape-group votes, look-alike groups, Vision),
    limited to values that occur elsewhere on the sheet. Empty when nothing was proposed."""
    parts = cell.get("parts") or []
    if not parts:
        return set()
    opts = {""}
    for p in parts:
        if p.get("sign"):
            opts = {o + p["sign"] for o in opts}
            continue
        cl = clusters.get(p.get("cluster"))
        if cl is None:
            return set()
        labels = set(cl.get("candidates") or []) | {cl["label"]}
        opts = {o + ch for o in opts for ch in labels}
    vis = re.sub(r"\s", "", str(cell.get("text") or "")).upper()
    if vis:
        opts.add(vis)
    return {o for o in opts if vocab.get(o, 0) >= 2}


def fix_sign_order(table: dict, roles: dict, rules: dict) -> int:
    """A '+'/'-' read on the wrong side of its letter ('-A' when the sheet writes 'A-'): use the
    other order when only that order occurs on the sheet. Learned from the sheet's own values."""
    vocab = rules.get("vocab", {})
    fixed = 0
    for row in table["rows"]:
        for c, r in roles.items():
            if r != "subject":
                continue
            cell = row["cells"][c]
            v = str(cell.get("value") or "")
            m = re.fullmatch(r"([+-]+)([A-Z0-9]+)", v)
            if m and vocab.get(v, 0) < 2 and vocab.get(m.group(2) + m.group(1), 0) >= 2:
                cell["value"] = cell["override"] = m.group(2) + m.group(1)
                fixed += 1
    if fixed:
        vocab_new = Counter(row["cells"][c].get("value") for row in table["rows"]
                            for c, r in roles.items() if r == "subject" and row["cells"][c].get("value"))
        rules["vocab"] = dict(vocab_new)
    return fixed


def solve_with_count(table: dict, roles: dict, rules: dict) -> int:
    """Settle doubtful subject cells from the row's own total, like a Sudoku.

    Applied only when (a) the count cell is clean and agrees with the result word, (b) every
    doubtful cell has a pass-type and a fail-type value among its own readers' proposals, and
    (c) the count leaves exactly one way to choose, with one value per chosen side.
    Anything less certain is left for Gemini or a person. Returns the number of cells settled."""
    if rules.get("count_col") is None or not rules.get("fail_values"):
        return 0
    clusters = {c["id"]: c for c in table.get("clusters") or []}
    if not clusters:
        return 0
    F = set(rules["fail_values"])
    vocab = rules.get("vocab", {})
    subj = [c for c, r in roles.items() if r == "subject"]
    kc, rc = rules["count_col"], rules.get("result_col")
    solved = 0
    for row in table["rows"]:
        cells = row["cells"]
        k = str(cells[kc].get("value", ""))
        if not k.isdigit() or cells[kc].get("doubts"):
            continue
        k = int(k)
        if rc is not None:
            rv = norm_word(cells[rc].get("value"))
            if not rv or cells[rc].get("doubts") or (rv == rules["pass_value"]) != (k == 0):
                continue
        doubtful = [c for c in subj if cells[c].get("doubts") or not cells[c].get("value") or "?" in cells[c].get("value", "")]
        if not doubtful:
            continue
        fixed = sum(cells[c].get("value") in F for c in subj if c not in doubtful)
        choice = {}
        for c in doubtful:
            cand = _cell_candidates(cells[c], clusters, vocab)
            fail_side, pass_side = cand & F, cand - F
            if not fail_side or not pass_side:
                choice = None
                break
            choice[c] = (fail_side, pass_side)
        if not choice:
            continue
        need = k - fixed
        if need == 0:
            pick = {c: ps for c, (fs, ps) in choice.items()}
        elif need == len(choice):
            pick = {c: fs for c, (fs, ps) in choice.items()}
        else:
            continue          # several ways to satisfy the count: not decidable
        if any(len(v) != 1 for v in pick.values()):
            continue
        for c, v in pick.items():
            cell = cells[c]
            cell["solved_from"] = {"value": cell.get("value"), "doubts": cell.get("doubts")}
            cell["value"] = cell["override"] = next(iter(v))   # locked: a later group relabel must not undo it
            cell["doubts"] = []
            solved += 1
    return solved


# ---------------------------------------------------------------------------
# 5. Row checks and output
# ---------------------------------------------------------------------------

def check_rows(table: dict, roles: dict, rules: dict) -> None:
    subj = [c for c, r in roles.items() if r == "subject"]
    idc = next((c for c, r in roles.items() if r == "id"), None)
    namec = next((c for c, r in roles.items() if r == "name"), None)
    ids = Counter(re.sub(r"\s", "", str(row["cells"][idc].get("value", ""))).upper() for row in table["rows"]) if idc is not None else Counter()
    vocab = rules.get("vocab", {})
    for row in table["rows"]:
        issues = []
        cells = row["cells"]
        titles = table["columns"]
        for cell in cells:
            cell["check_fail"] = False
        if idc is not None:
            rid = re.sub(r"\s", "", str(cells[idc].get("value", ""))).upper()
            if not rid:
                issues.append("ID not readable")
            else:
                if rules["id_len"] and (len(rid) != rules["id_len"] or not rid.startswith(rules["id_prefix"])):
                    issues.append(f"ID {rid} does not match the pattern of the other IDs")
                    cells[idc]["check_fail"] = True
                if ids[rid] > 1:
                    issues.append(f"ID {rid} appears more than once")
            if cells[idc].get("doubts"):
                issues.append("ID: " + "; ".join(cells[idc]["doubts"]))
                cells[idc]["check_fail"] = True
        if namec is not None:
            nm = tf.clean_name(cells[namec].get("value"))
            if not nm:
                issues.append("Name not readable")
            elif cells[namec].get("doubts"):
                issues.append(f"Name: {'; '.join(cells[namec]['doubts'])}")
            elif tf.name_is_odd(nm):
                issues.append(f"Name '{nm}' has characters that are not part of a name")
        for c in subj:
            cell = cells[c]
            v = cell.get("value", "")
            if not v or "?" in v:
                issues.append(f"{titles[c]['title']}: not readable")
            elif cell.get("doubts"):
                issues.append(f"{titles[c]['title']}: " + "; ".join(cell["doubts"]))
            elif vocab.get(v, 0) < 2 and len(vocab) > 1:
                issues.append(f"{titles[c]['title']}: '{v}' appears nowhere else on the sheet")
        fails = None
        if rules["fail_values"] is not None:
            fails = sum(cells[c].get("value") in rules["fail_values"] for c in subj)
        if rules["count_col"] is not None:
            k = str(cells[rules["count_col"]].get("value", ""))
            if not k.isdigit():
                issues.append(f"{titles[rules['count_col']]['title']}: not readable")
            elif cells[rules["count_col"]].get("doubts"):
                issues.append(f"{titles[rules['count_col']]['title']}: " + "; ".join(cells[rules["count_col"]]["doubts"]))
            elif fails is not None and int(k) != fails:
                cells[rules["count_col"]]["check_fail"] = True
                failing = [c for c in subj if cells[c].get("value") in rules["fail_values"]]
                if fails > int(k):
                    suspects = failing                       # some fail grades were misread
                else:                                        # some fail grades were missed
                    suspects = [c for c in subj if c not in failing and cells[c].get("doubts")] or \
                               [c for c in subj if c not in failing]
                for c in suspects:
                    cells[c]["check_fail"] = True
                issues.append(f"{fails} subject(s) graded {'/'.join(rules['fail_values'])} but {titles[rules['count_col']]['title']} says {k}")
        if rules["result_col"] is not None:
            rv = norm_word(cells[rules["result_col"]].get("value"))
            k = cells[rules["count_col"]].get("value") if rules["count_col"] is not None else None
            f = int(k) if k is not None and str(k).isdigit() else fails
            if not rv:
                issues.append(f"{titles[rules['result_col']]['title']}: not readable")
            elif f is not None and (rv == rules["pass_value"]) != (f == 0):
                cells[rules["result_col"]]["check_fail"] = True
                if rules["count_col"] is not None:
                    cells[rules["count_col"]]["check_fail"] = True
                issues.append(f"Result '{rv}' does not fit {f} failed subject(s)")
        row["issues"] = list(dict.fromkeys(issues))
        row["status"] = "VERIFIED" if not row["issues"] else "NEEDS_REVIEW"


def suggest_ids(table: dict, roles: dict, rules: dict) -> int:
    """For rows whose ID failed a check, suggest an ID from the order of the IDs around them.

    Used only when this sheet's clean IDs rise row by row (checked, not assumed). Rolls can have
    gaps, so a suggestion is made only when the free numbers between the two clean neighbours are
    exactly as many as the broken rows, and each suggestion is at most 2 digits from what was read.
    It is a suggestion for the reviewer, never applied automatically."""
    idc = next((c for c, r in roles.items() if r == "id"), None)
    if idc is None or not rules.get("id_len"):
        return 0
    rows = table["rows"]
    ids = [re.sub(r"\s", "", str(r["cells"][idc].get("value", ""))).upper() for r in rows]
    counts = Counter(ids)
    good = [i for i, (r, v) in enumerate(zip(rows, ids))
            if v.isdigit() and len(v) == rules["id_len"] and v.startswith(rules["id_prefix"])
            and counts[v] == 1 and not r["cells"][idc].get("doubts")]
    if len(good) < 10:
        return 0
    rising = sum(int(ids[a]) < int(ids[b]) for a, b in zip(good, good[1:]))
    if rising < 0.95 * (len(good) - 1):
        return 0
    used = {int(ids[i]) for i in good}
    made = 0
    for a, b in zip(good, good[1:]):
        run = list(range(a + 1, b))
        if not run:
            continue
        lo, hi = int(ids[a]), int(ids[b])
        if hi - lo - 1 > 50:
            continue
        pool = [n for n in range(lo + 1, hi) if n not in used]
        if len(pool) != len(run):
            continue
        for i, n in zip(run, pool):
            cand, read = str(n).zfill(rules["id_len"]), ids[i]
            if cand == read or len(read) != len(cand) or sum(x != y for x, y in zip(read, cand)) > 2:
                continue
            rows[i]["issues"].append(f"Suggested ID: {cand} (fits between neighbouring IDs {ids[a]} and {ids[b]}; confirm on the paper)")
            made += 1
    return made


def _row_box(row: dict):
    """[page, x0, y0, x1, y1] of the whole row on the page image, for showing it to a reviewer."""
    boxes = [c["box"] for c in row["cells"] if c.get("box")]
    if not boxes:
        return None
    return [row["page"], min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def to_students(table: dict, roles: dict, rules: dict) -> list:
    subj = [c for c, r in roles.items() if r == "subject"]
    get = lambda role: next((c for c, r in roles.items() if r == role), None)  # noqa: E731
    idc, namec, emailc, serialc = get("id"), get("name"), get("email"), get("serial")
    out = []
    for row in table["rows"]:
        cells = row["cells"]
        grades = {table["columns"][c]["title"]: (cells[c].get("value") or "?") for c in subj}
        if rules["count_col"] is not None and str(cells[rules["count_col"]].get("value", "")).isdigit():
            total_fail = int(cells[rules["count_col"]]["value"])
        elif rules["fail_values"] is not None:
            total_fail = sum(v in rules["fail_values"] for v in grades.values())
        else:
            total_fail = 0
        if rules["result_col"] is not None:
            rv = norm_word(cells[rules["result_col"]].get("value"))
            result = "PASS" if rv == rules["pass_value"] else (rules.get("fail_word") or "UNSUCCESSFUL")
        else:
            result = "PASS" if total_fail == 0 else "UNSUCCESSFUL"
        serial = cells[serialc].get("value") if serialc is not None else None
        out.append({
            "sr": int(serial) if serial and str(serial).isdigit() else None,
            "roll_no": re.sub(r"\s", "", str(cells[idc].get("value", ""))).upper() if idc is not None else "",
            "name": tf.clean_name(cells[namec].get("value", "")) if namec is not None else "",
            "email": (cells[emailc].get("value") or "").lower() if emailc is not None else None,
            "grades": grades,
            "total_fail": total_fail,
            "overall_result": result,
            "review_status": row["status"],
            "review_issues": row["issues"],
            "page": row["page"],
            "scan": _row_box(row),
        })
    return out


def missing_serials(students: list) -> list:
    """Serial numbers skipped between rows — only when the serial column is trustworthy."""
    srs = [s.get("sr") for s in students if s.get("sr")]
    steps = sum(1 for a, b in zip(srs, srs[1:]) if b == a + 1)
    if len(srs) < 5 or steps < 0.8 * (len(srs) - 1):
        return []
    gaps = []
    for a, b in zip(students, students[1:]):
        if a.get("sr") and b.get("sr") and b["sr"] > a["sr"] + 1:
            if b["sr"] - a["sr"] <= 5:
                gaps.extend(range(a["sr"] + 1, b["sr"]))
    return gaps


def short_columns(table: dict) -> dict:
    return {c: [row["cells"][c] for row in table["rows"]] for c in table.get("short_cols", [])}
