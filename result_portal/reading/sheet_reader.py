"""sheet_reader.py — turn a scanned table page into a matrix of cells. Format-agnostic.

For every cell we keep:
  text   — what Apple Vision read inside the cell (may be empty for tiny glyphs)
  glyphs — the ink blobs inside the cell, table lines removed (for short values that
           Vision skips, e.g. single grade letters or a lone "0")
Nothing here knows what the columns mean; sheet_schema.py works that out from content.
"""

import re

import cv2
import numpy as np

from . import page_utils as pu
from .table_grid import find_grid


def _glyphs(mask: np.ndarray, gray: np.ndarray, box, row_h: float) -> list:
    x0, y0, x1, y1 = box
    h, w = mask.shape
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return []
    sub = mask[y0:y1, x0:x1]
    n, labels, stats, _ = cv2.connectedComponentsWithStats(sub, connectivity=8)
    min_h = max(3, row_h * 0.08)
    comps = []
    for i in range(1, n):
        cx, cy, cw, ch, area = stats[i]
        if area < 6 or (ch < min_h and cw < min_h):
            continue
        # touching the cell border = remains of a table line or neighbour text
        if cx == 0 or cy == 0 or cx + cw >= sub.shape[1] or cy + ch >= sub.shape[0]:
            if cw > sub.shape[1] * 0.6 or ch > sub.shape[0] * 0.8:
                continue
        comps.append({
            "box": (int(x0 + cx), int(y0 + cy), int(cw), int(ch)),
            "area": int(area),
            "mask": (labels[cy:cy + ch, cx:cx + cw] == i).astype(np.uint8) * 255,
            "gray": gray[y0 + cy:y0 + cy + ch, x0 + cx:x0 + cx + cw],
        })
    if not comps:
        return []
    # keep the central text cluster (drops specks far from the value)
    main = max(comps, key=lambda c: c["area"])
    my = main["box"][1] + main["box"][3] / 2
    mh = main["box"][3]
    comps = [c for c in comps if abs(c["box"][1] + c["box"][3] / 2 - my) < mh * 0.9]
    comps.sort(key=lambda c: c["box"][0])
    # A value is one contiguous run of characters: grow outward from the biggest blob and
    # stop at a wide gap (drops leftover bits of table lines near the cell edges).
    i = comps.index(main)
    lo = hi = i
    gap = mh * 0.8
    while lo > 0 and main_gap(comps[lo - 1], comps[lo]) < gap:
        lo -= 1
    while hi + 1 < len(comps) and main_gap(comps[hi], comps[hi + 1]) < gap:
        hi += 1
    return comps[lo:hi + 1]


def main_gap(a, b) -> float:
    return b["box"][0] - (a["box"][0] + a["box"][2])


def _join_lines(words: list) -> str:
    """Words -> text in reading order: group into lines by vertical overlap, then left to right."""
    lines = []
    for w in sorted(words, key=lambda it: it["cy"]):
        hgt = max(4.0, w["y1"] - w["y0"])
        if lines and abs(w["cy"] - lines[-1][0]) < hgt * 0.6:
            lines[-1][1].append(w)
        else:
            lines.append([w["cy"], [w]])
    out = " ".join(" ".join(x["text"] for x in sorted(ws, key=lambda it: it["cx"])) for _, ws in lines)
    return re.sub(r"\s+", " ", out).strip()


def read_page(img) -> dict:
    """Matrix of cells for one upright page. Returns {'cells': None} if no ruled table is found."""
    gray = np.array(img)
    items = pu.vision_items(img)
    grid = find_grid(gray)
    if grid is None:
        return {"cells": None, "items": items, "size": img.size}
    mask = pu.ink_mask(gray)
    R, C = len(grid.h) - 1, len(grid.v) - 1

    texts = [[[] for _ in range(C)] for _ in range(R)]
    outside = []
    for it in items:
        r, c = grid.locate(it["cx"], it["cy"])
        if r is None or c is None:
            outside.append(it)
        else:
            texts[r][c].append(it)

    cells = []
    for r in range(R):
        row = []
        for c in range(C):
            box = grid.cell_box(r, c, inset=3)
            row_h = box[3] - box[1]
            row.append({
                "text": _join_lines(texts[r][c]),
                "box": box,
                "glyphs": _glyphs(mask, gray, box, row_h),
            })
        cells.append(row)

    title = [it["text"] for it in sorted(outside, key=lambda it: it["cy"]) if it["cy"] < grid.h[0].at(it["cx"])]
    return {"cells": cells, "title_lines": title, "size": img.size, "gray": gray}


def tesseract_text(gray: np.ndarray, box, whitelist: str = "") -> str:
    """Fallback read of one cell when Vision returned nothing."""
    import pytesseract

    x0, y0, x1, y1 = box
    crop = gray[max(0, y0):y1, max(0, x0):x1]
    if crop.size == 0:
        return ""
    crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    cfg = "--psm 7" + (f" -c tessedit_char_whitelist={whitelist}" if whitelist else "")
    return re.sub(r"\s+", " ", pytesseract.image_to_string(crop, config=cfg)).strip()
