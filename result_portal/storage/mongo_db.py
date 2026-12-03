"""mongo_db.py — optional MongoDB Atlas mirror of the SQLite store.

Database = the university (from the sheet), collection = the programme and batch, one document
per student holding every semester's result. SQLite stays the source of truth: the web app
calls these functions best-effort and carries on if Atlas is not configured or not reachable.

Connection settings come from .env: MONGODB_URI, or MONGO_USER / MONGO_PASS / MONGO_CLUSTER.
"""

import os
import time
import urllib.parse
from datetime import datetime
from typing import Optional

from pymongo import MongoClient, UpdateOne
from pymongo.server_api import ServerApi

from .. import config  # noqa: F401  (loads .env)

_user, _password, _cluster = (os.getenv(k, "") for k in ("MONGO_USER", "MONGO_PASS", "MONGO_CLUSTER"))
MONGO_URI = os.getenv("MONGODB_URI") or (
    f"mongodb+srv://{_user}:{urllib.parse.quote_plus(_password)}@{_cluster}/?retryWrites=true&w=majority"
    if _user and _password and _cluster else ""
)

FALLBACK_DB = "result_portal"
FALLBACK_COLLECTION = "students"

_client: Optional[MongoClient] = None
_checked_at = 0.0
_online = False


def _get_client() -> MongoClient:
    global _client
    if not MONGO_URI:
        raise RuntimeError("MongoDB mirror not configured (.env)")
    if _client is None:
        import certifi
        _client = MongoClient(MONGO_URI, server_api=ServerApi("1"), serverSelectionTimeoutMS=800,
                              connectTimeoutMS=800, tlsCAFile=certifi.where())
    return _client


def _available() -> bool:
    """Cached reachability check (30 s), so an offline Atlas never stalls a request."""
    global _checked_at, _online
    if time.time() - _checked_at < 30:
        return _online
    try:
        _get_client().admin.command("ping")
        _online = True
    except Exception:
        _online = False
    _checked_at = time.time()
    return _online


def _collection(university: Optional[str], batch: Optional[str]):
    if not MONGO_URI:
        raise RuntimeError("not configured in .env")
    if not _available():
        raise ConnectionError("MongoDB Atlas is not reachable")
    return _get_client()[university or FALLBACK_DB][batch or FALLBACK_COLLECTION]


def ingest_students_dynamic(students: list, metadata: dict) -> int:
    """Upsert student records into <db_name>.<collection_name> under semesters.<semester_key>."""
    coll = _collection(metadata.get("db_name"), metadata.get("collection_name"))
    sem_key = metadata.get("semester_key") or "current_sem"
    now = datetime.now().isoformat()
    operations = []
    for s in students:
        roll_no = s["roll_no"].strip()
        operations.append(UpdateOne(
            {"_id": roll_no},
            {
                "$set": {
                    "name": s["name"].strip(),
                    "email": s.get("email"),
                    "university": metadata.get("university", ""),
                    "program": metadata.get("program", ""),
                    "batch": metadata.get("batch", ""),
                    f"semesters.{sem_key}": {
                        "semester_name": metadata.get("semester_name", ""),
                        "academic_year": metadata.get("academic_year", ""),
                        "grades": s.get("grades", {}),
                        "total_fail": s.get("total_fail", 0),
                        "overall_result": s.get("overall_result", ""),
                        "review_status": s.get("review_status", "NEEDS_REVIEW"),
                        "dispatch_status": {"dispatched": False},
                        "updated_at": now,
                    },
                    "updated_at": now,
                },
                "$setOnInsert": {"roll_no": roll_no, "created_at": now},
            },
            upsert=True,
        ))
    if operations:
        coll.bulk_write(operations)
    return len(operations)


def clear_collection(batch: Optional[str] = None, university: Optional[str] = None) -> int:
    """Delete every document in the batch collection. Returns how many were deleted."""
    return _collection(university, batch).delete_many({}).deleted_count


def log_email_dispatch(roll_no: str, semester_key: str = "current_sem", status: str = "SENT",
                       batch: Optional[str] = None, university: Optional[str] = None) -> None:
    """Record a send attempt on the student's document."""
    _collection(university, batch).update_one(
        {"_id": roll_no.strip()},
        {"$set": {f"semesters.{semester_key}.dispatch_status": {
            "dispatched": status == "DELIVERED",
            "dispatched_at": datetime.now().isoformat(),
            "status": status,
        }}},
    )
