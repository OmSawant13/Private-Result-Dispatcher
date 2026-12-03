"""table_grid.py — find the ruled grid of a table on a scanned page, whatever its columns are.

Table lines are pulled out of the ink with long thin morphological kernels. Broken pieces
of the same line are chained together, and each line is fitted with a gentle curve, so a
photographed page that bends or tilts still produces correct cells.

Output: a Grid with horizontal lines (y as a function of x) and vertical lines (x as a
function of y). Cell (r, c) is the area between h-lines r, r+1 and v-lines c, c+1.
"""

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class Line:
    coef: np.ndarray      # polynomial: position across = f(position along)
    lo: float             # extent along the line
    hi: float

    def at(self, t: float) -> float:
        return float(np.polyval(self.coef, t))


@dataclass
class Grid:
    h: list               # horizontal Lines, top to bottom (y = f(x))
    v: list               # vertical Lines, left to right (x = f(y))

    def cell_box(self, r: int, c: int, inset: int = 0):
        """Axis-aligned box inside cell (r, c): (x0, y0, x1, y1)."""
        top, bot = self.h[r], self.h[r + 1]
        left, right = self.v[c], self.v[c + 1]
        ym = (top.at(0) + bot.at(0)) / 2
        x0, x1 = left.at(ym), right.at(ym)
        xm = (x0 + x1) / 2
        y0, y1 = top.at(xm), bot.at(xm)
        x0, x1 = left.at((y0 + y1) / 2), right.at((y0 + y1) / 2)
        return int(x0 + inset), int(y0 + inset), int(x1 - inset), int(y1 - inset)

    def locate(self, x: float, y: float):
        """(row, col) of the cell containing a point, or (None, None)."""
        r = next((i for i in range(len(self.h) - 1) if self.h[i].at(x) <= y < self.h[i + 1].at(x)), None)
        c = next((j for j in range(len(self.v) - 1) if self.v[j].at(y) <= x < self.v[j + 1].at(y)), None)
        return r, c


def _line_mask(bw: np.ndarray, horizontal: bool) -> np.ndarray:
    h, w = bw.shape
    if horizontal:
        k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 60), 1))
        m = cv2.morphologyEx(bw, cv2.MORPH_OPEN, k)
        return cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 3)))
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h // 60)))
    m = cv2.morphologyEx(bw, cv2.MORPH_OPEN, k)
    return cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 9)))


def _pieces(mask: np.ndarray, horizontal: bool, min_len: int):
    """Connected line pieces as point clouds in (along, across) coordinates."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        length = w if horizontal else h
        thick = h if horizontal else w
        if length < min_len or thick > length * 0.2:
            continue
        ys, xs = np.nonzero(labels[y:y + h, x:x + w] == i)
        along = (xs + x) if horizontal else (ys + y)
        across = (ys + y) if horizontal else (xs + x)
        # one representative point per 4 px of length keeps fitting cheap
        order = np.argsort(along)
        along, across = along[order], across[order]
        bins = (along // 4).astype(int)
        _, idx = np.unique(bins, return_index=True)
        pts_a = np.array([along[idx[k]:idx[k + 1] if k + 1 < len(idx) else None].mean() for k in range(len(idx))])
        pts_c = np.array([across[idx[k]:idx[k + 1] if k + 1 < len(idx) else None].mean() for k in range(len(idx))])
        out.append({"a": pts_a, "c": pts_c, "lo": pts_a.min(), "hi": pts_a.max()})
    return out


def _fit(a, c, deg):
    deg = min(deg, max(0, len(a) - 1))
    return np.polyfit(a, c, deg)


def _chain(pieces: list, tol: float) -> list:
    """Join pieces that lie on the same physical line."""
    for p in pieces:
        p["coef"] = _fit(p["a"], p["c"], 1)
    pieces.sort(key=lambda p: np.polyval(p["coef"], (p["lo"] + p["hi"]) / 2))
    lines = []
    for p in pieces:
        placed = False
        for L in lines:
            mid = (p["lo"] + p["hi"]) / 2
            if abs(np.polyval(L["coef"], mid) - np.polyval(p["coef"], mid)) < tol:
                L["a"] = np.concatenate([L["a"], p["a"]])
                L["c"] = np.concatenate([L["c"], p["c"]])
                L["lo"], L["hi"] = min(L["lo"], p["lo"]), max(L["hi"], p["hi"])
                L["coef"] = _fit(L["a"], L["c"], 2 if len(L["a"]) > 40 else 1)
                placed = True
                break
        if not placed:
            lines.append(dict(p))
    return lines


def _covered(L, lo, hi) -> float:
    """Fraction of [lo, hi] actually covered by ink points of this line."""
    if hi <= lo:
        return 0.0
    a = np.sort(L["a"])
    a = a[(a >= lo) & (a <= hi)]
    if len(a) < 2:
        return 0.0
    gaps = np.diff(a)
    return float(gaps[gaps < 12].sum() / (hi - lo))


def find_grid(gray: np.ndarray) -> Grid | None:
    h, w = gray.shape
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    hp = _chain(_pieces(_line_mask(bw, True), True, w // 25), tol=h / 300 + 4)
    vp = _chain(_pieces(_line_mask(bw, False), False, h // 30), tol=w / 300 + 4)
    if len(hp) < 3 or len(vp) < 3:
        return None

    # Table extent: where long horizontal lines live
    longest = max(L["hi"] - L["lo"] for L in hp)
    main_h = [L for L in hp if L["hi"] - L["lo"] >= longest * 0.6]
    x_lo = np.median([L["lo"] for L in main_h])
    x_hi = np.median([L["hi"] for L in main_h])
    tw = x_hi - x_lo
    hlines = [L for L in hp if _covered(L, x_lo, x_hi) >= 0.5]
    hlines.sort(key=lambda L: np.polyval(L["coef"], (x_lo + x_hi) / 2))
    if len(hlines) < 3:
        return None
    y_lo = np.polyval(hlines[0]["coef"], (x_lo + x_hi) / 2)
    y_hi = np.polyval(hlines[-1]["coef"], (x_lo + x_hi) / 2)
    th = y_hi - y_lo

    # Vertical lines: must run through most of the table body (header rows may merge cells)
    vlines = [L for L in vp if _covered(L, y_lo, y_hi) >= 0.45 and x_lo - tw * 0.02 <= np.polyval(L["coef"], (y_lo + y_hi) / 2) <= x_hi + tw * 0.02]
    vlines.sort(key=lambda L: np.polyval(L["coef"], (y_lo + y_hi) / 2))

    def dedupe(lines, key_at, min_gap):
        out = []
        for L in lines:
            if out and abs(np.polyval(L["coef"], key_at) - np.polyval(out[-1]["coef"], key_at)) < min_gap:
                if L["hi"] - L["lo"] > out[-1]["hi"] - out[-1]["lo"]:
                    out[-1] = L
                continue
            out.append(L)
        return out

    hlines = dedupe(hlines, (x_lo + x_hi) / 2, max(8, th / 200))
    vlines = dedupe(vlines, (y_lo + y_hi) / 2, max(8, tw / 200))
    if len(vlines) < 3:
        return None
    return Grid(
        h=[Line(L["coef"], L["lo"], L["hi"]) for L in hlines],
        v=[Line(L["coef"], L["lo"], L["hi"]) for L in vlines],
    )
