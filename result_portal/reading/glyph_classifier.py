"""glyph_classifier.py — read short cell values (grades, small numbers) from their ink blobs.

No fixed grade list. For each column we decide whether it holds letters or digits (from
what Vision and Tesseract see in it), then read every blob by shape:
  1. compare with characters rendered from a few fonts,
  2. rebuild the templates from this document's own clear matches (same printer/font),
  3. cross-check with Tesseract and with Vision where Vision read the cell.
"+" and "-" are recognised by their geometry.
Every cell gets a value and a list of doubts. A doubtful cell is never silently trusted:
it goes to Gemini (if enabled) or to a person.
"""

import os
import re
import string
from collections import Counter

import cv2
import numpy as np
import pytesseract
from PIL import Image, ImageDraw, ImageFont

SIG = 32
MIN_SIM = 0.78
MIN_MARGIN = 0.05
LOOKALIKE = 0.83
ALPHA = string.ascii_uppercase
DIGIT = string.digits

FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",
    "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Tahoma Bold.ttf",
    "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
    "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/timesbd.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/arial.ttf",
]


# ---------------------------------------------------------------------------
# Shapes
# ---------------------------------------------------------------------------

def signature(mask: np.ndarray):
    pts = cv2.findNonZero(mask)
    if pts is None:
        return None
    x, y, w, h = cv2.boundingRect(pts)
    m = mask[y:y + h, x:x + w]
    side = max(w, h)
    sq = np.zeros((side, side), np.uint8)
    sq[(side - h) // 2:(side - h) // 2 + h, (side - w) // 2:(side - w) // 2 + w] = m
    s = cv2.resize(sq, (SIG, SIG), interpolation=cv2.INTER_AREA).astype(np.float32)
    s = cv2.GaussianBlur(s, (3, 3), 0)
    s -= s.mean()
    n = np.linalg.norm(s)
    return (s / n).flatten() if n else None


def sign_of(comp: dict, char_h: float) -> str:
    """'+' or '-' if this blob is one, else ''."""
    x, y, w, h = comp["box"]
    if h > char_h * 0.95 or w > char_h * 1.2:
        return ""
    if h < char_h * 0.3 and w > h * 2:
        # a real minus is a clear dash about half a letter wide, at mid height; specks are not
        return "-" if w >= char_h * 0.4 and comp["area"] >= w * h * 0.6 else "~"
    if not (0.6 < w / max(1, h) < 1.7):
        return ""
    m = cv2.resize(comp["mask"], (15, 15), interpolation=cv2.INTER_AREA) > 100
    row = m[6:9, :].any(axis=0).mean()
    col = m[:, 6:9].any(axis=1).mean()
    corners = np.mean([m[:4, :4].mean(), m[:4, -4:].mean(), m[-4:, :4].mean(), m[-4:, -4:].mean()])
    return "+" if row > 0.6 and col > 0.6 and corners < 0.25 else ""


_TEMPLATE_CACHE = {}


def font_templates(chars: str) -> dict:
    if chars in _TEMPLATE_CACHE:
        return _TEMPLATE_CACHE[chars]
    out = {c: [] for c in chars}
    for path in FONT_CANDIDATES:
        if not os.path.exists(path):
            continue
        font = ImageFont.truetype(path, 72)
        for c in chars:
            im = Image.new("L", (120, 120), 0)
            ImageDraw.Draw(im).text((20, 10), c, fill=255, font=font)
            sig = signature(np.array(im))
            if sig is not None:
                out[c].append(sig)
    res = {c: np.stack(v) for c, v in out.items() if v}
    _TEMPLATE_CACHE[chars] = res
    return res


def tess_char(gray: np.ndarray, whitelist: str) -> str:
    if gray.size == 0:
        return ""
    scale = 64 / max(1, gray.shape[0])
    im = cv2.resize(gray, (max(1, int(gray.shape[1] * scale)), 64), interpolation=cv2.INTER_CUBIC)
    im = cv2.normalize(im, None, 0, 255, cv2.NORM_MINMAX)
    im = cv2.copyMakeBorder(im, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
    txt = pytesseract.image_to_string(im, config=f"--psm 10 -c tessedit_char_whitelist={whitelist}").strip().upper()
    return txt if len(txt) == 1 else ""


def _match(sig, templates):
    scores = sorted(((float(np.max(t @ sig)), c) for c, t in templates.items()), reverse=True)
    if not scores:
        return "", 0.0, 0.0
    second = scores[1][0] if len(scores) > 1 else 0.0
    return scores[0][1], scores[0][0], scores[0][0] - second


def normalise_text(text: str, kind: str) -> str:
    t = re.sub(r"\s+", "", str(text or "")).upper()
    if kind == "alpha":
        t = t.replace("0", "O")
    else:
        t = t.translate(str.maketrans({"O": "0", "D": "0", "Q": "0", "I": "1", "L": "1"}))
    return t


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

def _cluster(blobs: list, threshold: float = 0.85):
    """Group blob signatures: same printed shape -> same group. Returns (centres, members)."""
    centres, members = [], []
    for i, b in enumerate(blobs):
        if centres:
            sims = np.stack(centres) @ b["sig"]
            j = int(np.argmax(sims))
            if sims[j] >= threshold:
                members[j].append(i)
                m = np.mean([blobs[k]["sig"] for k in members[j]], axis=0)
                centres[j] = m / np.linalg.norm(m)
                continue
        centres.append(b["sig"])
        members.append([i])
    # settle: reassign everything to the final centres once
    C = np.stack(centres)
    members = [[] for _ in centres]
    for i, b in enumerate(blobs):
        members[int(np.argmax(C @ b["sig"]))].append(i)
    keep = [k for k, m in enumerate(members) if m]
    members = [members[k] for k in keep]
    centres = []
    for m in members:
        c = np.mean([blobs[i]["sig"] for i in m], axis=0)
        centres.append(c / np.linalg.norm(c))
    return centres, members


def _label_clusters(blobs: list, chars: str, kind: str, start_id: int) -> list:
    """Label each shape group by votes and flag groups whose label is not safe."""
    centres, members = _cluster(blobs)
    fonts = font_templates(chars)
    clusters = []
    for k, (centre, m) in enumerate(zip(centres, members)):
        votes = Counter()
        for i in m:
            if blobs[i]["tess"]:
                votes[blobs[i]["tess"]] += 1
            if blobs[i].get("vision"):
                votes[blobs[i]["vision"]] += 2
        font_char, _, _ = _match(centre, fonts)
        votes[font_char] += max(1, len(m))
        label, top = votes.most_common(1)[0]
        share = top / sum(votes.values())
        reasons = []
        if len(m) < 3:
            reasons.append("rare shape")
        if share < 0.6:
            reasons.append("readers split: " + "/".join(c for c, _ in votes.most_common(3)))
        cid = start_id + k
        clusters.append({"id": cid, "kind": kind, "label": label, "centre": centre, "members": m,
                         "reasons": reasons, "source": "local", "candidates": sorted(votes)})
        for i in m:
            blobs[i]["cluster"] = cid
            blobs[i]["sim"] = float(centre @ blobs[i]["sig"])
    # Two groups that look alike but got different labels: one of them is probably wrong
    for x in clusters:
        for y in clusters:
            # Measured on three different sheets: distinct letters in the same font stay <= 0.79,
            # while one letter split into two differently-labelled groups is >= 0.84.
            if x["id"] < y["id"] and x["label"] != y["label"] and float(x["centre"] @ y["centre"]) >= LOOKALIKE:
                x["reasons"].append(f"looks like the group read as {y['label']}")
                y["reasons"].append(f"looks like the group read as {x['label']}")
                x["candidates"] = sorted(set(x["candidates"]) | {y["label"]})
                y["candidates"] = sorted(set(y["candidates"]) | {x["label"]})
    for c in clusters:
        c["ambiguous"] = bool(c["reasons"])
    return clusters


def column_kind(cells: list) -> str:
    """'alpha' or 'digit', from Vision text where present, else a few Tesseract reads."""
    letters = digits = 0
    for cell in cells:
        t = re.sub(r"[^A-Za-z0-9]", "", cell.get("text") or "")
        letters += sum(ch.isalpha() and ch not in "oO" for ch in t)
        digits += sum(ch.isdigit() and ch != "0" for ch in t)
    if letters + digits < 3:
        for cell in cells[:25]:
            for g in cell["glyphs"][:1]:
                t = tess_char(g["gray"], ALPHA + DIGIT)
                letters += t.isalpha() and t != "O"
                digits += t.isdigit() and t != "0"
    return "alpha" if letters >= digits else "digit"


def read_cells(columns: dict) -> list:
    """columns: {col_id: [cell, ...]} for short-value columns.

    Sets cell['value'] / cell['doubts'] / cell['parts'] and returns the shape groups
    (clusters). Call `apply_values` again after any cluster gets a new label."""
    blobs = []
    for col, cells in columns.items():
        kind = column_kind(cells)
        for cell in cells:
            cell["kind"] = kind
            cell["parts"] = []
            glyphs = cell["glyphs"]
            if not glyphs:
                continue
            char_h = max(g["box"][3] for g in glyphs)
            for g in glyphs:
                sign = sign_of(g, char_h)
                if sign == "~":      # a speck, not part of the value
                    continue
                part = {"sign": sign, "box": g["box"]}
                if not sign:
                    part.update(sig=signature(g["mask"]), kind=kind,
                                tess=tess_char(g["gray"], ALPHA if kind == "alpha" else DIGIT))
                    if part["sig"] is not None:
                        blobs.append(part)
                cell["parts"].append(part)
            vis = re.sub(r"[^A-Z0-9]", "", normalise_text(cell.get("text"), kind))
            chars_parts = [p for p in cell["parts"] if not p["sign"]]
            if vis and len(vis) == len(chars_parts):
                for p, ch in zip(chars_parts, vis):
                    p["vision"] = ch

    clusters = []
    for kind, chars in (("alpha", ALPHA), ("digit", DIGIT)):
        live = [b for b in blobs if b["kind"] == kind]
        if live:
            clusters += _label_clusters(live, chars, kind, len(clusters))
    apply_values(columns, clusters)
    return clusters


def apply_values(columns: dict, clusters: list) -> None:
    """(Re)build every cell value from its parts and the current cluster labels."""
    by_id = {c["id"]: c for c in clusters}
    for col, cells in columns.items():
        for cell in cells:
            parts = cell.get("parts") or []
            kind = cell.get("kind", "alpha")
            doubts = []
            if cell.get("override") is not None:
                cell["value"], cell["doubts"] = cell["override"], []
                continue
            if not parts:
                cell["value"] = normalise_text(cell["text"], kind) if cell.get("text") else ""
                if cell["value"]:
                    doubts.append("only Vision read this cell")
                cell["doubts"] = doubts
                continue
            value = ""
            for p in parts:
                if p["sign"]:
                    value += p["sign"]
                    continue
                cl = by_id.get(p.get("cluster"))
                if cl is None:
                    value += "?"
                    continue
                value += cl["label"]
                if cl["ambiguous"]:
                    doubts.append(f"{cl['label']}? ({'; '.join(cl['reasons'])})")
                if p.get("sim", 1) < 0.8:
                    doubts.append(f"{cl['label']} looks unusual here")
            vis = normalise_text(cell.get("text"), kind)
            if vis and vis != value:
                doubts.append(f"Vision reads {vis}")
            cell["value"] = value
            cell["doubts"] = list(dict.fromkeys(doubts))
