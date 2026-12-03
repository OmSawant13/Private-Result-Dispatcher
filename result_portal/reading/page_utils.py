"""page_utils.py — page images at scan resolution, orientation, deskew, Apple Vision words, ink mask."""

import io
import os
import re

import cv2
import numpy as np
import pypdf
import pytesseract
from pdf2image import convert_from_path
from PIL import Image

for _p in ["/opt/homebrew/bin", "/usr/local/bin"]:
    if _p not in os.environ.get("PATH", "") and os.path.isdir(_p):
        os.environ["PATH"] = f"{_p}:{os.environ.get('PATH', '')}"


# ---------------------------------------------------------------------------
# Page images
# ---------------------------------------------------------------------------

def page_images(pdf_path: str) -> list:
    """Native-resolution page images. Falls back to a 300 dpi render for pages that are not a single scan."""
    out = []
    reader = pypdf.PdfReader(pdf_path)
    for i, page in enumerate(reader.pages, 1):
        img = None
        try:
            imgs = list(page.images)
            if len(imgs) == 1:
                img = imgs[0].image.convert("L")
        except Exception:
            img = None
        if img is None or max(img.size) < 1500:
            img = convert_from_path(pdf_path, dpi=300, first_page=i, last_page=i)[0].convert("L")
        out.append(img)
    return out


def _orientation_score(img: Image.Image) -> int:
    data = pytesseract.image_to_data(img, config="--psm 11", output_type=pytesseract.Output.DICT)
    words = sum(
        1 for conf, text in zip(data["conf"], data["text"])
        if float(conf) > 50 and len(text.strip()) >= 3 and text.strip().isalpha()
    )
    long_numbers = sum(1 for text in data["text"] if re.fullmatch(r"\d{8,}", text.strip()))
    return words + 3 * long_numbers


def make_upright(page: Image.Image) -> Image.Image:
    """Try every right-angle rotation and keep the one Tesseract can read best."""
    small = page.copy()
    small.thumbnail((1700, 1700))
    # No assumption about portrait vs landscape: try all four and keep the readable one.
    angles = [0, 90, 180, 270]
    best = max(angles, key=lambda a: _orientation_score(small.rotate(a, expand=True)))
    page = page.rotate(best, expand=True) if best else page
    return deskew(page)


def deskew(img: Image.Image) -> Image.Image:
    g = np.array(img)
    bw = cv2.adaptiveThreshold(~g, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 15, -2)
    lines = cv2.HoughLinesP(bw, 1, np.pi / 1800, threshold=250, minLineLength=g.shape[1] // 6, maxLineGap=25)
    angles = []
    for l in (lines if lines is not None else []):
        x1, y1, x2, y2 = l.flatten()[:4]
        if abs(x2 - x1) > 200:
            a = np.degrees(np.arctan2(y2 - y1, x2 - x1))
            if abs(a) < 5:
                angles.append(a)
    if not angles or abs(np.median(angles)) < 0.05:
        return img
    h, w = g.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), float(np.median(angles)), 1.0)
    return Image.fromarray(cv2.warpAffine(g, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE))


# ---------------------------------------------------------------------------
# Apple Vision text (macOS). Pixel boxes, origin top-left.
# ---------------------------------------------------------------------------

def vision_items(img: Image.Image, language_correction: bool = False) -> list:
    import Cocoa
    import Vision

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = Cocoa.NSData.dataWithBytes_length_(buf.getvalue(), len(buf.getvalue()))
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(language_correction)
    Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None).performRequests_error_([req], None)
    w, h = img.size
    items = []
    for r in req.results() or []:
        bb = r.boundingBox()
        x0, y1 = bb.origin.x * w, (1 - bb.origin.y) * h
        x1, y0 = x0 + bb.size.width * w, y1 - bb.size.height * h
        items.append({"text": r.topCandidates_(1)[0].string().strip(), "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                      "cx": (x0 + x1) / 2, "cy": (y0 + y1) / 2})
    return items


def ink_mask(gray: np.ndarray) -> np.ndarray:
    """Binary ink with long table lines removed."""
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    h, w = bw.shape
    hl = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(25, w // 60), 1)))
    vl = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(25, h // 40))))
    return cv2.subtract(bw, cv2.bitwise_or(hl, vl))


