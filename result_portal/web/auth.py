"""auth.py — optional admin check for /api routes (on only when ADMIN_EMAILS is set).

Firebase ID tokens are verified directly against Google's public signing certificates:
signature, expiry, audience (project) and issuer. No service-account file is involved, so a
broken GOOGLE_APPLICATION_CREDENTIALS file can no longer make every sign-in fail.
"""

import os

from fastapi import Header, HTTPException
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from .. import config  # noqa: F401  (loads .env before FIREBASE_PROJECT_ID / ADMIN_EMAILS are read)

PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID", "result-6edca")
_request = google_requests.Request()


def admin_emails() -> set:
    return {e.strip().lower() for e in os.getenv("ADMIN_EMAILS", "").split(",") if e.strip()}


def _claims(authorization: str):
    if not authorization.lower().startswith("bearer "):
        return None
    try:
        claims = id_token.verify_firebase_token(
            authorization.split(" ", 1)[1], _request, audience=PROJECT_ID, clock_skew_in_seconds=30)
        if not claims or claims.get("iss") != f"https://securetoken.google.com/{PROJECT_ID}":
            raise ValueError("token was not issued by this Firebase project")
        return claims
    except Exception as e:
        print(f"auth: token rejected: {type(e).__name__}: {e}")
        return None


def require_admin(authorization: str = Header(default="")) -> dict:
    """Without ADMIN_EMAILS in .env the portal works as before: no server-side check
    (the server only listens on this machine). With ADMIN_EMAILS set, only those
    signed-in Google accounts can use it."""
    claims = _claims(authorization)
    email = str((claims or {}).get("email") or "").lower()
    allowed = admin_emails()
    if not allowed:
        return {"email": email, "name": (claims or {}).get("name") or email or "Admin"}
    if claims is None:
        raise HTTPException(401, "Sign-in could not be verified. Please sign out and sign in again.")
    if not claims.get("email_verified") or email not in allowed:
        raise HTTPException(403, f"{email or 'This account'} is not allowed to use this portal.")
    return {"email": email, "name": claims.get("name") or email}
