"""email_service.py — the result email and its delivery.

* format_result_email: email-safe HTML and plain text for one student.
* send_email_via_gmail_api: sends from the signed-in admin's Gmail (OAuth access token).
* send_email_via_smtp: fallback using EMAIL_USER / EMAIL_PASS (Gmail app password) from .env.
"""

import base64
import os
import re
import smtplib
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, Optional

import requests

from .. import config

BANNER_PATH = config.BANNER_PATH
BANNER_BASE64: Optional[str] = None


def get_banner_base64() -> str:
    """Return cached base64 string of the School of Future Tech banner image."""
    global BANNER_BASE64
    if BANNER_BASE64 is None:
        if BANNER_PATH.exists():
            with open(BANNER_PATH, "rb") as f:
                BANNER_BASE64 = base64.b64encode(f.read()).decode("utf-8")
        else:
            BANNER_BASE64 = ""
    return BANNER_BASE64


# -----------------------------------------------------------------------------
# University Grading System & SGPA Formula (ITM Skills University)
# -----------------------------------------------------------------------------
# Credits come only from the uploaded sheet (never assumed).

GRADE_POINTS = {
    "O": 10,
    "A+": 9,
    "A": 8,
    "B+": 7,
    "B": 6,
    "C": 5,
    "D": 4,
    "P": 4,
    "F": 0,
    "AB": 0,
}

GRADE_DESCRIPTIONS = {
    "O": "Outstanding",
    "A+": "Excellent",
    "A": "Very Good",
    "B+": "Good",
    "B": "Above Average",
    "C": "Average",
    "D": "Pass",
    "P": "Pass",
    "F": "Fail",
    "AB": "Absent",
}


def normalize_grade_and_points(grade_val: Any) -> tuple[str, int]:
    """
    Convert raw grade (letter grade or numerical marks) to official Grade and Grade Points.
    Official University Grading System:
    >= 80%       -> O (10, Outstanding)
    70 - 79%     -> A+ (9, Excellent)
    60 - 69%     -> A (8, Very Good)
    55 - 59%     -> B+ (7, Good)
    50 - 54%     -> B (6, Above Average)
    45 - 49%     -> C (5, Average)
    40 - 44%     -> P (4, Pass)
    < 40%        -> F (0, Fail / ATKT)
    Ab / Absent  -> AB (0, Absent)
    """
    s = str(grade_val).strip().upper()
    # Marks are shown exactly as printed; converting them to a grade would need the
    # university's own cut-offs, which the sheet does not give.
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return s, 0

    # Match Letter Grades
    if s in ["AB", "ABSENT", "A/B"]:
        return "AB", 0
    if s.startswith("O"):
        return "O", 10
    if "A+" in s:
        return "A+", 9
    if s == "A":
        return "A", 8
    if "B+" in s:
        return "B+", 7
    if s == "B":
        return "B", 6
    if s == "C":
        return "C", 5
    if s == "D":
        return "D", 4
    if s == "P":
        return "P", 4
    if s in ("F", "FAIL", "FL"):
        return "F", 0

    return s, GRADE_POINTS.get(s, 0)


def calculate_sgpa(grades: dict, total_fail: int = 0, course_credits: dict = None) -> tuple[Optional[float], float, float]:
    """
    Calculate SGPA according to Official Examination Guideline:
    SGPA (Si) = Σ (Ci x Gi) / Σ Ci
    Rule 6: SGPA will be calculated only when the student has cleared all the courses
            of the particular Semester/ Term.
    Returns: (sgpa, total_credits, total_credit_points)
    """
    total_credit_points = 0.0
    total_credits = 0.0
    has_fail = False
    credits_map = course_credits or {}

    for sub, g in grades.items():
        sub_key = sub.strip()
        credit = credits_map.get(sub_key)
        letter = str(g or "").strip().upper()
        # No credit printed for a subject, or a grade outside the 10-point letter scale:
        # an SGPA would be invented, so none is shown.
        if not credit or letter not in GRADE_POINTS:
            return (None, 0.0, 0.0)
        cr = float(credit)
        letter, gp = normalize_grade_and_points(g)
        if letter in ["F", "AB"]:
            has_fail = True
        total_credits += cr
        total_credit_points += (cr * gp)

    if total_credits == 0:
        return (None, 0.0, 0.0)

    # Clause 6: SGPA calculated ONLY if student cleared all courses
    if total_fail > 0 or has_fail:
        return (None, total_credits, total_credit_points)

    sgpa = round(total_credit_points / total_credits, 2)
    return (sgpa, total_credits, total_credit_points)


GRADE_STYLE = {   # (background, text, border) per grade family
    "O": ("#dcfce7", "#166534", "#86efac"),
    "A+": ("#e0e7ff", "#3730a3", "#a5b4fc"),
    "A": ("#dbeafe", "#1e40af", "#93c5fd"),
    "B+": ("#e0f2fe", "#075985", "#7dd3fc"),
    "B": ("#e0f2fe", "#075985", "#7dd3fc"),
    "C": ("#f1f5f9", "#334155", "#cbd5e1"),
    "D": ("#f1f5f9", "#334155", "#cbd5e1"),
    "P": ("#f1f5f9", "#334155", "#cbd5e1"),
    "F": ("#fee2e2", "#991b1b", "#fca5a5"),
    "AB": ("#fee2e2", "#991b1b", "#fca5a5"),
}


def _esc(v) -> str:
    return (str(v if v is not None else "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def format_result_email(student: dict, semester_name: str = "Examination Semester", course_credits: dict = None) -> tuple[str, str]:
    """Plain-text and HTML result email for one student.

    Email-safe HTML: table layout and inline styles (Gmail, Outlook, Apple Mail), 640 px wide,
    stacking to one column on phones. Shows only what the sheet published: credits and SGPA
    appear only when the sheet printed every subject's credit."""
    name = (student.get("name") or "Student").strip().title()
    roll = (student.get("roll_no") or "").strip()
    total_fail = int(student.get("total_fail") or 0)
    overall = (student.get("overall_result") or "").strip().upper()
    grades = student.get("grades", {}) or {}
    credits_map = course_credits or student.get("subject_credits") or {}
    university = student.get("university") or "Academic Institution"
    program = student.get("program") or ""
    batch = student.get("batch") or ""
    if not re.search(r"\d", batch):      # no batch printed on the sheet ("cohort" placeholder): leave it out
        batch = ""

    is_pass = overall == "PASS" and total_fail == 0
    sgpa, total_credits, total_points = calculate_sgpa(grades, total_fail, credits_map)
    show_credits = bool(grades) and all(credits_map.get(sub.strip()) for sub in grades)

    if is_pass:
        verdict, verdict_sub = "Passed", "All courses cleared"
        v_bg, v_ink, v_line = "#ecfdf5", "#065f46", "#a7f3d0"
    else:
        verdict = "Not cleared" if overall not in ("", "PASS") or total_fail else (overall.title() or "Result")
        verdict_sub = f"{total_fail} course{'s' if total_fail != 1 else ''} to clear" if total_fail else overall.title()
        v_bg, v_ink, v_line = "#fef2f2", "#991b1b", "#fecaca"

    FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
    MONO = "'SFMono-Regular', Menlo, Consolas, monospace"

    def pill(letter: str) -> str:
        bg, ink, line = GRADE_STYLE.get(letter, ("#f1f5f9", "#334155", "#cbd5e1"))
        return (f'<span style="display:inline-block; min-width:30px; padding:4px 10px; border-radius:999px; '
                f'background:{bg}; color:{ink}; border:1px solid {line}; font:800 13px {FONT}; letter-spacing:.02em; text-align:center;">'
                f'{_esc(letter)}</span>')

    rows_html, rows_text = "", ""
    for i, (sub, g) in enumerate(grades.items()):
        letter, gp = normalize_grade_and_points(g)
        desc = GRADE_DESCRIPTIONS.get(letter, "")
        failed = letter in ("F", "AB")
        cr = float(credits_map.get(sub.strip()) or 0)
        border = "border-top:1px solid #eef2f7;" if i else ""
        credit_cells = (
            f'<td class="hide-sm" align="center" style="{border} padding:12px 8px; font:600 13px {MONO}; color:#475569;">{cr:g}</td>'
            f'<td class="hide-sm" align="right" style="{border} padding:12px 16px 12px 8px; font:700 13px {MONO}; '
            f'color:{"#b91c1c" if failed else "#0f172a"};">{cr * gp:g}</td>'
        ) if show_credits else ""
        rows_html += f"""
                <tr>
                  <td style="{border} padding:12px 8px 12px 16px; font:600 14px/1.4 {FONT}; color:#0f172a;">{_esc(sub)}</td>
                  <td align="right" style="{border} padding:12px {"8px" if show_credits else "16px"} 12px 8px; white-space:nowrap;">
                    {pill(letter)}<div style="font:500 11px {FONT}; color:{"#b91c1c" if failed else "#64748b"}; margin-top:3px;">{_esc(desc)}</div>
                  </td>{credit_cells}
                </tr>"""
        rows_text += f"  {sub[:44]:<44} {letter:>3}" + (f"   {cr:g} cr" if show_credits else "") + "\n"

    credit_head = (
        f'<th class="hide-sm" align="center" style="padding:10px 8px; font:700 11px {FONT}; letter-spacing:.06em; text-transform:uppercase; color:#64748b;">Credits</th>'
        f'<th class="hide-sm" align="right" style="padding:10px 16px 10px 8px; font:700 11px {FONT}; letter-spacing:.06em; text-transform:uppercase; color:#64748b;">Points</th>'
    ) if show_credits else ""

    sgpa_block = ""
    if sgpa is not None:
        sgpa_block = f"""
              <td class="stack flush stack-gap" width="38%" valign="top" style="padding-left:12px;">
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#eef2ff; border:1px solid #c7d2fe; border-radius:12px;">
                  <tr><td style="padding:16px 18px;">
                    <div style="font:700 11px {FONT}; letter-spacing:.08em; text-transform:uppercase; color:#4338ca;">SGPA</div>
                    <div style="font:800 30px/1.1 {FONT}; color:#1e1b4b; margin-top:4px;">{sgpa:.2f}<span style="font:600 14px {FONT}; color:#6366f1;"> / 10</span></div>
                    <div style="font:500 12px {FONT}; color:#4f46e5; margin-top:4px;">{total_points:g} points / {total_credits:g} credits</div>
                  </td></tr>
                </table>
              </td>"""
    elif show_credits and not is_pass:
        sgpa_block = f"""
              <td class="stack flush stack-gap" width="38%" valign="top" style="padding-left:12px;">
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#f8fafc; border:1px solid #e2e8f0; border-radius:12px;">
                  <tr><td style="padding:16px 18px;">
                    <div style="font:700 11px {FONT}; letter-spacing:.08em; text-transform:uppercase; color:#64748b;">SGPA</div>
                    <div style="font:600 14px/1.4 {FONT}; color:#334155; margin-top:6px;">Given once every course is cleared.</div>
                  </td></tr>
                </table>
              </td>"""

    b64_banner = get_banner_base64()
    # data URI for the in-browser preview; send_email_* swap it for an inline CID attachment
    banner_src = f"data:image/jpeg;base64,{b64_banner}" if b64_banner else "/static/images/school_of_future_tech_banner.jpg"
    term = " · ".join(_esc(x) for x in (semester_name, program, f"Batch {batch}" if batch else "") if x)
    fail_note = "" if is_pass else f"""
          <tr><td class="px" style="padding:0 32px 8px;">
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#fffbeb; border:1px solid #fde68a; border-radius:10px;">
              <tr><td style="padding:14px 16px; font:500 13px/1.55 {FONT}; color:#78350f;">
                <strong>Next step:</strong> please contact the examination office about re-examination for the course{"s" if total_fail != 1 else ""} marked F or AB.
              </td></tr>
            </table>
          </td></tr>"""

    html_content = f"""<!DOCTYPE html>
<html lang="en" xmlns="http://www.w3.org/1999/xhtml">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="x-apple-disable-message-reformatting">
  <meta name="color-scheme" content="light">
  <meta name="supported-color-schemes" content="light">
  <title>Your result — {_esc(semester_name)}</title>
  <style>
    body {{ margin:0 !important; padding:0 !important; width:100% !important; }}
    table {{ border-collapse:collapse; }}
    img {{ border:0; line-height:100%; outline:none; text-decoration:none; }}
    @media only screen and (max-width:620px) {{
      .container {{ width:100% !important; border-radius:0 !important; }}
      .outer {{ padding:0 !important; }}
      .px {{ padding-left:18px !important; padding-right:18px !important; }}
      .stack {{ display:block !important; width:100% !important; }}
      .flush {{ padding-left:0 !important; padding-right:0 !important; }}
      .stack-gap {{ padding-top:12px !important; }}
      .hide-sm {{ display:none !important; }}
      .h1 {{ font-size:24px !important; }}
    }}
  </style>
  <!--[if mso]><style>body, table, td, div, span {{ font-family: Arial, Helvetica, sans-serif !important; }}</style><![endif]-->
</head>
<body style="margin:0; padding:0; background:#f1f5f9;">
  <div style="display:none; max-height:0; overflow:hidden; opacity:0;">{_esc(semester_name)} result for {_esc(name)} ({_esc(roll)}): {verdict}{f", SGPA {sgpa:.2f}" if sgpa is not None else ""}.</div>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#f1f5f9;">
    <tr><td class="outer" align="center" style="padding:28px 12px;">

      <table role="presentation" class="container" width="640" cellpadding="0" cellspacing="0" border="0" style="width:640px; max-width:640px; background:#ffffff; border-radius:16px; overflow:hidden; border:1px solid #e2e8f0;">

        <tr><td style="padding:0; line-height:0; background:#ffd901;">
          <img src="{banner_src}" alt="{_esc(university)}" width="640" style="display:block; width:100%; max-width:640px; height:auto;">
        </td></tr>

        <tr><td class="px" style="padding:28px 32px 6px;">
          <div style="font:700 11px {FONT}; letter-spacing:.1em; text-transform:uppercase; color:#4338ca;">{_esc(university)} · Office of the Controller of Examinations</div>
          <h1 class="h1" style="margin:8px 0 4px; font:800 28px/1.2 {FONT}; color:#0f172a; letter-spacing:-.01em;">Your {_esc(semester_name)} result</h1>
          <div style="font:500 14px/1.5 {FONT}; color:#64748b;">{term}</div>
        </td></tr>

        <tr><td class="px" style="padding:18px 32px 4px; font:400 15px/1.6 {FONT}; color:#334155;">
          Dear {_esc(name)},<br>here is your result as published by the university.
        </td></tr>

        <tr><td class="px" style="padding:16px 32px 8px;">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
            <tr>
              <td class="stack flush" valign="top" style="padding-right:{12 if sgpa_block else 0}px;">
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{v_bg}; border:1px solid {v_line}; border-radius:12px;">
                  <tr><td style="padding:16px 18px;">
                    <div style="font:700 11px {FONT}; letter-spacing:.08em; text-transform:uppercase; color:{v_ink};">Result</div>
                    <div style="font:800 30px/1.1 {FONT}; color:{v_ink}; margin-top:4px;">{_esc(verdict)}</div>
                    <div style="font:600 13px {FONT}; color:{v_ink}; margin-top:4px;">{_esc(verdict_sub)}</div>
                  </td></tr>
                </table>
              </td>{sgpa_block}
            </tr>
          </table>
        </td></tr>

        <tr><td class="px" style="padding:12px 32px 8px;">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #e2e8f0; border-radius:12px;">
            <tr>
              <td class="stack" width="50%" valign="top" style="padding:14px 18px;">
                <div style="font:700 11px {FONT}; letter-spacing:.08em; text-transform:uppercase; color:#94a3b8;">Name</div>
                <div style="font:700 15px/1.4 {FONT}; color:#0f172a; margin-top:2px;">{_esc(name)}</div>
              </td>
              <td class="stack" width="50%" valign="top" style="padding:14px 18px;">
                <div style="font:700 11px {FONT}; letter-spacing:.08em; text-transform:uppercase; color:#94a3b8;">Roll number</div>
                <div style="font:700 15px/1.4 {MONO}; color:#0f172a; margin-top:2px;">{_esc(roll)}</div>
              </td>
            </tr>
          </table>
        </td></tr>

        <tr><td class="px" style="padding:16px 32px 8px;">
          <div style="font:700 12px {FONT}; letter-spacing:.08em; text-transform:uppercase; color:#475569; margin-bottom:8px;">Courses ({len(grades)})</div>
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #e2e8f0; border-radius:12px; border-collapse:separate; overflow:hidden;">
            <tr style="background:#f8fafc;">
              <th align="left" style="padding:10px 8px 10px 16px; font:700 11px {FONT}; letter-spacing:.06em; text-transform:uppercase; color:#64748b;">Course</th>
              <th align="right" style="padding:10px {"8px" if show_credits else "16px"} 10px 8px; font:700 11px {FONT}; letter-spacing:.06em; text-transform:uppercase; color:#64748b;">Grade</th>{credit_head}
            </tr>{rows_html}
          </table>
        </td></tr>
{fail_note}
        <tr><td class="px" style="padding:16px 32px 28px; font:400 12.5px/1.6 {FONT}; color:#64748b;">
          This email was prepared from the result sheet published by {_esc(university)}. If anything here differs from the official result, the official result applies. For questions, contact the examination office.
        </td></tr>

        <tr><td class="px" style="padding:18px 32px; background:#f8fafc; border-top:1px solid #e2e8f0; font:600 12.5px/1.5 {FONT}; color:#475569;">
          Office of the Controller of Examinations<br><span style="font-weight:400; color:#94a3b8;">{_esc(university)}</span>
        </td></tr>

      </table>
    </td></tr>
  </table>
</body>
</html>
"""

    line = "-" * 60
    plain_content = f"""{university}
Office of the Controller of Examinations

Your {semester_name} result
{" · ".join(x for x in (program, f"Batch {batch}" if batch else "") if x)}

Dear {name},
here is your result as published by the university.

Name        : {name}
Roll number : {roll}
Result      : {verdict} ({verdict_sub})
{f"SGPA        : {sgpa:.2f} / 10  ({total_points:g} points / {total_credits:g} credits)" if sgpa is not None else ""}
{line}
Courses
{rows_text}{line}
{"" if is_pass else "Next step: please contact the examination office about re-examination for the courses marked F or AB." + chr(10)}
This email was prepared from the result sheet published by {university}.
If anything here differs from the official result, the official result applies.
"""
    plain_content = re.sub(r"\n{3,}", "\n\n", plain_content)
    return plain_content, html_content


def send_email_via_gmail_api(
    access_token: str,
    to: str,
    subject: str,
    body_text: str,
    html_text: Optional[str] = None,
    sender_name: Optional[str] = None,
    sender_email: Optional[str] = None
) -> Dict[str, Any]:
    """Send an email on behalf of the user using Gmail API and Google OAuth2 Access Token (Tarika 1)."""
    if not access_token:
        return {"success": False, "error": "Google OAuth2 access token is required."}

    b64_banner = get_banner_base64()
    data_uri = f"data:image/jpeg;base64,{b64_banner}" if b64_banner else ""

    if BANNER_PATH.exists() and html_text:
        # Related message container allows inline CID attachments to display in Gmail
        msg = MIMEMultipart("related")
        if sender_name and sender_email:
            msg["From"] = f'"{sender_name}" <{sender_email}>'
        elif sender_email:
            msg["From"] = sender_email

        msg["To"] = to
        msg["Subject"] = subject

        # Replace base64 data URI with CID reference for real email inboxes
        html_dispatch = html_text
        if data_uri and data_uri in html_dispatch:
            html_dispatch = html_dispatch.replace(data_uri, "cid:school_of_future_tech_banner")
        if "/static/images/school_of_future_tech_banner.jpg" in html_dispatch:
            html_dispatch = html_dispatch.replace("/static/images/school_of_future_tech_banner.jpg", "cid:school_of_future_tech_banner")

        alt_part = MIMEMultipart("alternative")
        alt_part.attach(MIMEText(body_text, "plain", "utf-8"))
        alt_part.attach(MIMEText(html_dispatch, "html", "utf-8"))
        msg.attach(alt_part)

        try:
            with open(BANNER_PATH, "rb") as f:
                img_part = MIMEImage(f.read(), _subtype="jpeg")
                img_part.add_header("Content-ID", "<school_of_future_tech_banner>")
                img_part.add_header("Content-Disposition", "inline", filename="school_of_future_tech_banner.jpg")
                msg.attach(img_part)
        except Exception as e:
            print(f"[WARN] Could not attach inline banner image: {e}")
    else:
        msg = MIMEMultipart("alternative")
        if sender_name and sender_email:
            msg["From"] = f'"{sender_name}" <{sender_email}>'
        elif sender_email:
            msg["From"] = sender_email

        msg["To"] = to
        msg["Subject"] = subject
        msg.attach(MIMEText(body_text, "plain", "utf-8"))
        if html_text:
            msg.attach(MIMEText(html_text, "html", "utf-8"))

    raw_bytes = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8").rstrip("=")

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json"
    }

    try:
        resp = requests.post(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
            headers=headers,
            json={"raw": raw_bytes},
            timeout=10
        )
        if resp.status_code == 200:
            data = resp.json()
            return {"success": True, "message_id": data.get("id"), "method": "gmail_api"}
        else:
            err_data = resp.json()
            err_msg = err_data.get("error", {}).get("message", resp.text)
            return {"success": False, "error": f"Gmail API error ({resp.status_code}): {err_msg}"}
    except Exception as e:
        return {"success": False, "error": str(e)}


def send_email_via_smtp(
    to: str,
    subject: str,
    body_text: str,
    html_text: Optional[str] = None
) -> Dict[str, Any]:
    """Send an email using SMTP credentials from .env (Tarika 2)."""
    user = os.getenv("EMAIL_USER")
    pwd = os.getenv("EMAIL_PASS")

    if not user or not pwd or "your_gmail" in user:
        return {
            "success": False,
            "error": "EMAIL_USER / EMAIL_PASS not set in .env. Configure Google App Password."
        }

    b64_banner = get_banner_base64()
    data_uri = f"data:image/jpeg;base64,{b64_banner}" if b64_banner else ""

    if BANNER_PATH.exists() and html_text:
        msg = MIMEMultipart("related")
        msg["From"] = f'"ITM Skills University Examinations" <{user}>'
        msg["To"] = to
        msg["Subject"] = subject

        html_dispatch = html_text
        if data_uri and data_uri in html_dispatch:
            html_dispatch = html_dispatch.replace(data_uri, "cid:school_of_future_tech_banner")
        if "/static/images/school_of_future_tech_banner.jpg" in html_dispatch:
            html_dispatch = html_dispatch.replace("/static/images/school_of_future_tech_banner.jpg", "cid:school_of_future_tech_banner")

        alt_part = MIMEMultipart("alternative")
        alt_part.attach(MIMEText(body_text, "plain", "utf-8"))
        alt_part.attach(MIMEText(html_dispatch, "html", "utf-8"))
        msg.attach(alt_part)

        try:
            with open(BANNER_PATH, "rb") as f:
                img_part = MIMEImage(f.read(), _subtype="jpeg")
                img_part.add_header("Content-ID", "<school_of_future_tech_banner>")
                img_part.add_header("Content-Disposition", "inline", filename="school_of_future_tech_banner.jpg")
                msg.attach(img_part)
        except Exception as e:
            print(f"[WARN] Could not attach inline banner image: {e}")
    else:
        msg = MIMEMultipart("alternative")
        msg["From"] = f'"ITM Skills University Examinations" <{user}>'
        msg["To"] = to
        msg["Subject"] = subject
        msg.attach(MIMEText(body_text, "plain", "utf-8"))
        if html_text:
            msg.attach(MIMEText(html_text, "html", "utf-8"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as server:
            server.login(user, pwd)
            server.sendmail(user, [to], msg.as_string())
        return {"success": True, "method": "smtp", "from": user}
    except Exception as e:
        return {"success": False, "error": f"SMTP delivery failed: {str(e)}"}
