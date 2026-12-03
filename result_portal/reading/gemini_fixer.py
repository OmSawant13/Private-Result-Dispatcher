"""gemini_fixer.py — ask Gemini only about what the local reader is unsure of.

What is sent (one request per upload):
  * one tile per ambiguous shape group (2-3 samples of the same printed character), and
  * one tile per doubtful cell (the cell crop only — never a whole row, name or email).
Nothing is remembered between uploads: every upload asks afresh (set GEMINI_CACHE=1 to reuse
answers for byte-identical crops, e.g. while testing).
Its answer is not trusted blindly: the caller re-runs every sheet check afterwards.

Settings (.env):
  GEMINI_API_KEY        required to enable
  GEMINI_FIX=0          turn off
  GEMINI_MODEL          default gemini-flash-lite-latest
  GEMINI_MAX_TILES      default 240 (tiles per request, sent as images of 40; extra doubts stay for a person)
"""

import base64
import hashlib
import io
import json
import os
import time
import urllib.error
import urllib.request

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .. import config

CACHE_FILE = config.GEMINI_CACHE_FILE
TILE_W, TILE_H = 260, 110


def enabled() -> bool:
    return bool(os.getenv("GEMINI_API_KEY")) and os.getenv("GEMINI_FIX", "1") != "0"


def _font(size=22):
    for p in ["/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf"]:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def _fit(crop: np.ndarray, w: int, h: int) -> Image.Image:
    crop = cv2.normalize(crop, None, 0, 255, cv2.NORM_MINMAX)
    s = min(w / max(1, crop.shape[1]), h / max(1, crop.shape[0]), 4.0)
    crop = cv2.resize(crop, (max(1, int(crop.shape[1] * s)), max(1, int(crop.shape[0] * s))), interpolation=cv2.INTER_CUBIC)
    return Image.fromarray(crop)


def build_sheet(tiles: list) -> Image.Image:
    """tiles: [{'id': str, 'crops': [np.ndarray, ...]}] -> one labelled montage image."""
    cols = 5
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("L", (cols * TILE_W, rows * (TILE_H + 34)), 255)
    draw = ImageDraw.Draw(sheet)
    font = _font()
    for k, t in enumerate(tiles):
        x, y = (k % cols) * TILE_W, (k // cols) * (TILE_H + 34)
        draw.rectangle([x + 2, y + 2, x + TILE_W - 3, y + TILE_H + 31], outline=0, width=2)
        draw.text((x + 8, y + 4), t["id"], fill=0, font=font)
        crops = t["crops"][:3]
        w = (TILE_W - 16) // max(1, len(crops))
        for j, c in enumerate(crops):
            im = _fit(c, w - 8, TILE_H - 10)
            sheet.paste(im, (x + 8 + j * w, y + 30 + (TILE_H - im.height) // 2))
    return sheet


PROMPT = """This image has numbered boxes cut from a scanned results table.
- Boxes whose label starts with G show 1-3 samples of the SAME printed character. Answer that single character (uppercase letter or digit).
- Boxes whose label starts with V show one table cell. Answer exactly what is printed in it, e.g. "A+", "O", "B", "12", "PASS", or a roll number.
- Boxes whose label starts with T show a column heading. Answer the heading text exactly as printed, including symbols such as "+" or "#".
Answer every box.
Copy what is printed; do not guess. If a box is unreadable answer "?".
Context: grade cells on this sheet usually contain one of: {vocab}."""

SCHEMA = {
    "type": "OBJECT",
    "properties": {"answers": {"type": "ARRAY", "items": {
        "type": "OBJECT", "properties": {"id": {"type": "STRING"}, "text": {"type": "STRING"}},
        "required": ["id", "text"]}}},
    "required": ["answers"],
}


def _cache():
    try:
        return json.loads(CACHE_FILE.read_text())
    except Exception:
        return {}


def ask(tiles: list, vocab: list) -> dict:
    """Returns {tile_id: text}. Empty dict if disabled, over budget or failed."""
    if not tiles or not enabled():
        return {}
    max_tiles = int(os.getenv("GEMINI_MAX_TILES", "240"))
    tiles = tiles[:max_tiles]
    pngs = []
    for k in range(0, len(tiles), 40):  # several small images in ONE request keep tiles legible
        buf = io.BytesIO()
        build_sheet(tiles[k:k + 40]).save(buf, format="PNG")
        pngs.append(buf.getvalue())
    use_cache = os.getenv("GEMINI_CACHE", "0") == "1"
    key = hashlib.sha256(b"".join(pngs) + json.dumps(sorted(vocab)).encode()).hexdigest()
    cache = _cache() if use_cache else {}
    if use_cache and key in cache:
        return cache[key]

    model = os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest")
    body = json.dumps({
        "contents": [{"parts": [
            *[{"inline_data": {"mime_type": "image/png", "data": base64.b64encode(p).decode()}} for p in pngs],
            {"text": PROMPT.format(vocab=", ".join(vocab) or "unknown")},
        ]}],
        "generationConfig": {"temperature": 0, "response_mime_type": "application/json", "response_schema": SCHEMA},
    }).encode()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    for attempt in range(3):
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/json", "x-goog-api-key": os.getenv("GEMINI_API_KEY", "")})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode())
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            answers = {a["id"].strip(): a["text"].strip().upper() for a in json.loads(text).get("answers", [])}
            if use_cache:
                cache[key] = answers
                CACHE_FILE.parent.mkdir(exist_ok=True)
                CACHE_FILE.write_text(json.dumps(cache))
            return answers
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504):
                print(f"Gemini fixer: HTTP {e.code}")
                return {}
        except Exception as e:
            print(f"Gemini fixer: {e}")
        time.sleep(4 * (attempt + 1))
    return {}
