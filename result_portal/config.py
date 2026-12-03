"""Paths and environment, in one place.

Everything the portal writes at run time (database, uploaded PDFs, page images) lives in
DATA_DIR, outside the code. Set DATA_DIR in .env to keep it somewhere else.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR") or PROJECT_ROOT / "data")
DB_FILE = DATA_DIR / "results.db"
UPLOAD_DIR = DATA_DIR / "uploads"
PAGES_DIR = UPLOAD_DIR / "pages"            # page images of the current sheet, for the review dialog
GEMINI_CACHE_FILE = DATA_DIR / "gemini_cache.json"

STATIC_DIR = Path(__file__).resolve().parent / "web" / "static"
BANNER_PATH = STATIC_DIR / "images" / "school_of_future_tech_banner.jpg"

# Tesseract and Poppler from Homebrew, when the server is started outside a login shell
for _bin in ("/opt/homebrew/bin", "/usr/local/bin"):
    if os.path.isdir(_bin) and _bin not in os.environ.get("PATH", ""):
        os.environ["PATH"] = f"{_bin}:{os.environ.get('PATH', '')}"
