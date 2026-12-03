"""directory_reader.py — student email list PDFs (digital text or scanned), and PDF type detection.

Local only. Emails are taken exactly as read; anything that does not look like a valid
address, or whose domain differs from the rest of the list, is flagged for review.
"""

import re
from collections import Counter

import cv2
import numpy as np
import pypdf
import pytesseract

from . import page_utils

WIDE_TABLE = 7          # columns: serial, ID, name, email + at least 3 values per row = a result sheet
EMAIL_RE = re.compile(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
ROLL_RE = re.compile(r"\d{9,}")


def _entry(line: str) -> dict | None:
    m = EMAIL_RE.search(line)
    if not m:
        return None
    email = m.group().strip().lower()
    roll = ROLL_RE.search(line.replace(email, ""))
    name = line.replace(m.group(), "")
    if roll:
        name = name.replace(roll.group(), "")
    name = re.sub(r"^\s*\d+[\s.)]*", "", name)
    name = re.sub(r"[^A-Za-z\s]", " ", name)
    return {"roll_no": roll.group() if roll else None, "name": re.sub(r"\s+", " ", name).strip().upper(), "email": email}


def read_directory(pdf_path: str) -> list:
    entries = []
    try:  # digital PDF
        for page in pypdf.PdfReader(pdf_path).pages:
            for line in (page.extract_text() or "").splitlines():
                e = _entry(line)
                if e:
                    entries.append(e)
    except Exception:
        entries = []

    if not entries:  # scanned PDF: Apple Vision, grouped into lines by y
        for img in page_utils.page_images(pdf_path):
            items = page_utils.vision_items(img)
            items.sort(key=lambda it: it["cy"])
            lines, cur, cur_y = [], [], None
            for it in items:
                if cur and abs(it["cy"] - cur_y) > (it["y1"] - it["y0"]) * 0.6:
                    lines.append(cur)
                    cur = []
                cur.append(it)
                cur_y = it["cy"]
            if cur:
                lines.append(cur)
            gray = np.array(img)
            for line in lines:
                text = " ".join(it["text"] for it in sorted(line, key=lambda it: it["cx"]))
                text = re.sub(r"\s*@\s*", "@", text)
                text = re.sub(r"(\w)\s*\.\s+(\w)", r"\1.\2", text)
                e = _entry(text)
                if e:
                    # Second, independent read of the email: a single wrong letter would send
                    # a student's result to someone else's inbox.
                    at = [it for it in line if "@" in it["text"]]
                    parts = [it for it in line if at and it["x0"] >= min(a["x0"] for a in at) - 2] if at else []
                    if parts:
                        x0 = int(min(p["x0"] for p in parts)) - 6
                        x1 = int(max(p["x1"] for p in parts)) + 6
                        y0 = int(min(p["y0"] for p in parts)) - 6
                        y1 = int(max(p["y1"] for p in parts)) + 6
                        crop = gray[max(0, y0):y1, max(0, x0):x1]
                        if crop.size:
                            if crop.mean() < 110:      # light text on a dark background
                                crop = 255 - crop
                            crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
                            t = pytesseract.image_to_string(crop, config="--psm 7").strip().lower()
                            t = re.sub(r"\s+", "", t)
                            m = EMAIL_RE.search(t)
                            e["second_read"] = m.group().lower() if m else t
                    entries.append(e)

    domains = Counter(e["email"].split("@")[1] for e in entries)
    main = domains.most_common(1)[0][0] if domains else ""
    for e in entries:
        issues = []
        if e["email"].split("@")[1] != main:
            issues.append(f"email domain differs from the rest of the list ({main})")
        if not e["roll_no"]:
            issues.append("no roll number next to this email")
        if "second_read" in e and e["second_read"] != e["email"]:
            issues.append(f"second reader saw '{e['second_read']}' — check the email address")
        e["review_issues"] = issues
    return entries


def detect_kind(pdf_path: str) -> str:
    """MARKSHEET or EMAIL_DIRECTORY, from the structure of page 1 (no institution's wording).

    An email list is a page full of email addresses in a narrow table (serial, ID, name, email,
    perhaps a phone or division). A result sheet may also carry an email column, but every row
    then has many more value columns (one per subject plus totals)."""
    text = ""
    try:
        text = pypdf.PdfReader(pdf_path).pages[0].extract_text() or ""
    except Exception:
        pass
    img = None
    if not text.strip():
        img = page_utils.make_upright(page_utils.page_images(pdf_path)[0])
        text = " ".join(it["text"] for it in page_utils.vision_items(img))
    if len(EMAIL_RE.findall(text)) < 3:
        return "MARKSHEET"
    if img is None:
        img = page_utils.make_upright(page_utils.page_images(pdf_path)[0])
    from . import table_grid
    gray = np.array(img.convert("L") if hasattr(img, "convert") else img)
    grid = table_grid.find_grid(gray)
    columns = len(grid.v) - 1 if grid else 0
    return "MARKSHEET" if columns >= WIDE_TABLE else "EMAIL_DIRECTORY"
    if len(EMAIL_RE.findall(text)) >= 3:
        return "EMAIL_DIRECTORY"
    return "MARKSHEET"
