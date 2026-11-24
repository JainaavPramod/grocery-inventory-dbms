"""
backend/db.py
MySQL and MongoDB connection helpers, JSON serialization utilities,
and MongoDB audit_log writer for the FastAPI backend.
"""

from __future__ import annotations

import datetime
import os
import ssl
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

# Python 3.15 + mysql-connector-python compatibility shim
for _attr in ("PROTOCOL_TLSv1", "PROTOCOL_TLSv1_1", "PROTOCOL_TLSv1_2"):
    if not hasattr(ssl, _attr):
        setattr(ssl, _attr, getattr(ssl, "PROTOCOL_TLS", None))

import mysql.connector
from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient
from pymongo.database import Database

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")

MYSQL_HOST = os.getenv("MYSQL_HOST", "localhost")
MYSQL_USER = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DB = os.getenv("MYSQL_DB", "grocery_db")
MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB", "grocery_nosql")

_mongo_client: MongoClient | None = None


def to_jsonable(value: Any, *, exclude_mongo_id: bool = False) -> Any:
    """Recursively convert Decimal, date/datetime, and ObjectId values for JSON."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, dict):
        return {
            k: to_jsonable(v, exclude_mongo_id=exclude_mongo_id)
            for k, v in value.items()
            if not (exclude_mongo_id and k == "_id")
        }
    if isinstance(value, list):
        return [to_jsonable(item, exclude_mongo_id=exclude_mongo_id) for item in value]
    if isinstance(value, tuple):
        return [to_jsonable(item, exclude_mongo_id=exclude_mongo_id) for item in value]
    return value


def get_mysql_conn() -> mysql.connector.MySQLConnection:
    """Open a MySQL connection with autocommit=False for explicit transaction control."""
    conn = mysql.connector.connect(
        host=MYSQL_HOST,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DB,
    )
    conn.autocommit = False
    return conn


@contextmanager
def mysql_cursor(*, commit: bool = False) -> Iterator[tuple[mysql.connector.MySQLConnection, Any]]:
    """
    Yield (conn, dictionary_cursor) with explicit commit/rollback handling.
    Always closes cursor and connection on exit.
    """
    conn = get_mysql_conn()
    cur = conn.cursor(dictionary=True)
    try:
        yield conn, cur
        if commit:
            conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        cur.close()
        conn.close()


def get_mongo_client() -> MongoClient:
    """Return a shared PyMongo client instance."""
    global _mongo_client
    if _mongo_client is None:
        _mongo_client = MongoClient(MONGO_URI)
    return _mongo_client


def get_mongo_db() -> Database:
    """Return the configured MongoDB database handle."""
    return get_mongo_client()[MONGO_DB]


def log_audit(
    actor: str,
    action: str,
    entity: str,
    entity_id: Any,
    details: dict[str, Any] | None = None,
) -> str:
    """Append a timestamped audit entry to MongoDB audit_log."""
    doc = {
        "actor": actor or "system",
        "action": action,
        "entity": entity,
        "entity_id": to_jsonable(entity_id),
        "timestamp": datetime.datetime.now().isoformat(),
        "details": to_jsonable(details or {}),
    }
    res = get_mongo_db()["audit_log"].insert_one(doc)
    return str(res.inserted_id)
