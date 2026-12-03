"""Build a scanned-looking result sheet in a completely different format from the ITM sheets.

Different words, column order, grade system, result words, page orientation and font —
used to check the reader works from content, not from one university's layout.
"""

import random
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT = "/System/Library/Fonts/Supplemental/Arial.ttf"
BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
FIRST = ["RIYA", "ARJUN", "MEERA", "KABIR", "ZOYA", "DEV", "ANIKA", "ROHAN", "ISHA", "VIVAAN", "TARA", "NEEL", "SARA", "AARAV", "DIYA"]
LAST = ["MEHTA", "IYER", "KAPOOR", "NAIR", "SHAH", "RAO", "GILL", "BOSE", "DAS", "JOSHI"]
SUBJECTS = ["Linear Algebra", "Thermodynamics", "Signals", "Economics", "Ethics", "Lab Work"]
GRADES = ["A", "A", "B", "B", "B", "C", "C", "D", "E", "F"]


def make(path: str, n: int = 24, seed: int = 3):
    rnd = random.Random(seed)
    W, H = 2480, 3508  # A4 portrait at 300 dpi
    img = Image.new("L", (W, H), 245)
    d = ImageDraw.Draw(img)
    f, fb, ft = ImageFont.truetype(FONT, 34), ImageFont.truetype(BOLD, 34), ImageFont.truetype(BOLD, 52)
    d.text((W // 2 - 560, 120), "NORTHFIELD INSTITUTE OF TECHNOLOGY", font=ft, fill=20)
    d.text((W // 2 - 420, 200), "End Term Grade Statement - Term 2", font=fb, fill=20)
    cols = ["Enrollment No", "Candidate Name"] + SUBJECTS + ["Backlogs", "Status"]
    widths = [330, 520] + [170] * 6 + [170, 230]
    x0, y0, rh = 60, 330, 92
    xs = [x0]
    for w in widths:
        xs.append(xs[-1] + w)
    rows = []
    for i in range(n):
        g = [rnd.choice(GRADES) for _ in SUBJECTS]
        fails = sum(x == "F" for x in g)
        rows.append([f"NIT22{rnd.randint(1000, 9999)}{i:02d}", f"{rnd.choice(FIRST)} {rnd.choice(LAST)}"] + g +
                    [str(fails), "PROMOTED" if fails == 0 else "DETAINED"])
    y = y0
    d.rectangle([x0, y, xs[-1], y + rh * 1.6], fill=215)
    for j, c in enumerate(cols):
        d.text((xs[j] + 10, y + 20), c if len(c) < 14 else c[:12], font=fb, fill=10)
    y_lines = [y, y + int(rh * 1.6)]
    y += int(rh * 1.6)
    for r in rows:
        for j, v in enumerate(r):
            tw = d.textlength(v, font=f)
            d.text((xs[j] + (widths[j] - tw) / 2 if j >= 2 else xs[j] + 12, y + 28), v, font=fb if j >= 2 else f, fill=15)
        y += rh
        y_lines.append(y)
    for yy in y_lines:
        d.line([x0, yy, xs[-1], yy], fill=0, width=3)
    for xx in xs:
        d.line([xx, y_lines[0], xx, y_lines[-1]], fill=0, width=3)
    img = img.rotate(0.7, expand=False, fillcolor=245, resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(1.1))
    arr = np.array(img).astype(np.float32) + np.random.default_rng(seed).normal(0, 9, (H, W))
    Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).save(path, "PDF", resolution=300)
    return rows


if __name__ == "__main__":
    rows = make(sys.argv[1])
    with open(sys.argv[1] + ".truth.txt", "w") as fh:
        for r in rows:
            fh.write(" ".join([r[0]] + r[2:8] + [r[8], r[9]]) + "\n")
