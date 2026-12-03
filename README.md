# Private Result Distribution Portal — ITM Skills University

**Send every student only their own semester result privately — without ever sharing one public sheet containing the entire batch's grades and backlogs.**

---

## Why This Exists

Usually, semester results are circulated as a single PDF containing every student's roll number, full name, subject grades, and backlogs. Every student can see how their classmates performed, which compromises student privacy and creates avoidable stress.

This portal solves that problem for the university examination workflow: it reads the official marksheet PDF, cross-checks every student's record for accuracy, gives coordinators a quick screen to confirm anything unclear, and emails each student **only their own personal grade report**.

---

## How It Works (4 Simple Steps)

### 1. Upload the Official Sheets
The examination coordinator uploads two PDFs:
- **Semester Marksheet PDF** — works with digital PDFs, scanned copies, or even tilted/rotated phone scans across different semesters and programmes.
- **Student Email List PDF** — links each student's roll number to their official email address.

### 2. Automatic Reading & Self-Checking
The system reads every student row and automatically checks it against the marksheet's own rules:
- Checks whether the number of failed subjects matches the **Total Fail** column.
- Checks whether **PASS / UNSUCCESSFUL** matches the student's grades.
- Verifies that roll numbers are unique and properly formatted, and reads student names cleanly without table-border clutter.
- Computes SGPA **only** when subject credits are printed on the sheet and grades follow the 10-point scale (it never invents or guesses an SGPA).

### 3. Coordinator Review Gate (Zero Guesswork)
No uncertain record is ever sent to a student automatically:
- Rows that pass all checks are marked **Verified**.
- Any row with an unclear scan, smudged grade, or mismatch is held back under **Needs Review**.
- In the review panel, the coordinator sees the **exact cropped image from the scanned paper** right next to the extracted text, making it effortless to verify or correct against the original sheet. Every manual approval records the reviewer's email.

### 4. Private Individual Email Delivery
Once verified, the coordinator can:
- **Send a Safe Test Copy** strictly to their own signed-in inbox to preview the email layout.
- **Send to Selected Students or the Entire Verified Batch** directly from the authorized university Gmail account (or configured institutional SMTP).
- Any student who is still **Needs Review** or missing a linked email is automatically skipped with a clear reason.

---

## Key Privacy & Governance Safeguards

- **Strict Student Privacy:** Every email contains only that individual student's grades, SGPA, and result status.
- **Verified-Only Sending:** Unverified rows cannot be dispatched under any condition.
- **Nothing Unsure Is Remembered or Invented:** No blank email is guessed, no unclear grade is filled in by assumption, and every upload is processed fresh.
- **Read-Only Assistant:** The built-in query assistant can answer batch statistics or look up student records for coordinators, but cannot send emails or alter data.
- **Admin Access Control:** Sign-in is powered by Google/Firebase authentication and can be restricted strictly to listed university examination administrators (`ADMIN_EMAILS`).

---

## Tested Accuracy on Real University Sheets

Before putting records in front of coordinators, the system was tested across real ITM Skills University marksheets of varying scan quality:

| Examination Sheet | Total Students | Auto-Verified Locally + 1 Check | Spot-Check Accuracy (Verified Rows) |
|---|---|---|---|
| **Semester III** (Clean Scan) | 154 | 148 | 0 errors across all 152 grades on Page 1 |
| **Semester II** (Phone DocScanner Scan) | 189 | 161 | 0 errors across 12 random full student rows |
| **Semester IV** (Low-Quality Scan) | 154 | 127 | 0 errors across 10 random full student rows |

*(Remaining rows with blurry ink, cut-off roll numbers, or border smudges were intentionally held in **Needs Review** so a coordinator could confirm them visually before sending.)*

---

## Supported Document Formats

- Works across different semesters, credit structures, subject counts, and column orders without manual configuration.
- Supports both letter grades and numeric marks inside **ruled table marksheets** (sheets with printed row and column grid lines).
- If the portal ever misidentifies a column role, the coordinator can adjust the column mapping directly in the UI (**"How the sheet was understood"**) without re-uploading the PDF.

---

<details>
<summary><strong>Technical Setup & Developer Reference (For IT Team)</strong></summary>

### Requirements (macOS)
- Python 3.11+ with `tesseract` and `poppler` (`brew install tesseract poppler`)
- Apple Vision framework (built into macOS; falls back to Tesseract on other platforms)

### Quick Start
```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # Configure ADMIN_EMAILS, GEMINI_API_KEY, email/MongoDB settings
python -m result_portal     # Opens at http://localhost:8000
```

### Configuration (`.env`)
- `ADMIN_EMAILS`: Comma-separated authorized admin emails (enforces server-side Firebase token verification)
- `FIREBASE_PROJECT_ID`: Firebase project ID (`result-6edca`)
- `GEMINI_API_KEY`: Optional — inspects only isolated unclear cell crops (never names or emails)
- `EMAIL_USER` / `EMAIL_PASS`: Optional SMTP fallback if not sending via signed-in Gmail OAuth
- `MONGO_URI` (or `MONGO_USER`, `MONGO_PASS`, `MONGO_CLUSTER`): Optional MongoDB Atlas mirror (`University → Programme/Batch → Student → Semesters`)

### Tests
```bash
pip install -r requirements-dev.txt
python -m pytest                    # Fast unit & API tests (no OCR/network)
RUN_SLOW=1 python -m pytest         # Includes end-to-end synthetic sheet OCR test
```

</details>
