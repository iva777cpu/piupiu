"""
database/mongodb.py
MongoDB Atlas connection + schema definitions for all collections.
Collections:
  users         — registered bot users, login state, premium flag
  sessions      — encrypted Telethon sessions per user
  chats         — user's tracked source/destination chats
  jobs          — archive/forward jobs (pending, running, done, failed)
  logs          — action log (forwarded, duplicates, errors)
  premium       — premium user list with expiry
  subscriptions — which users passed the ads gate check
"""
import logging
from datetime import datetime, timezone
from motor.motor_asyncio import AsyncIOMotorClient
from config.settings import settings

logger = logging.getLogger(__name__)

_client: AsyncIOMotorClient = None
db = None  # Accessible as: from database.mongodb import db


async def init_db():
    global _client, db
    _client = AsyncIOMotorClient(settings.MONGODB_URI)
    db = _client[settings.MONGODB_DB_NAME]
    from database.schemas import create_indexes as create_schema_indexes
    await create_schema_indexes(db)
    logger.info(f"✅ MongoDB connected → {settings.MONGODB_DB_NAME}")


async def close_db():
    if _client:
        _client.close()


# ── Document factories (create new docs with correct shape) ──

def new_user_doc(user_id: int, username: str = None, full_name: str = None) -> dict:
    return {
        "user_id": user_id,
        "username": username,
        "full_name": full_name,
        "is_premium": False,
        "is_admin": False,
        "is_banned": False,
        "test_mode": None,          # None | "premium" | "free"
        "login_state": "none",      # none | pending_phone | pending_otp | logged_in
        "phone_number": None,
        "subscriptions_verified": False,
        "free_restricted_used": 0,
        "default_destination": None,
        "settings": {
            "live_forward": False,
            "forward_with_timer": False,
            "timer_seconds": 2,
            "file_types": ["all"],
        },
        "created_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
    }


def new_session_doc(user_id: int, encrypted_session: str, phone: str) -> dict:
    return {
        "user_id": user_id,
        "encrypted_session": encrypted_session,
        "phone": phone,
        "created_at": datetime.now(timezone.utc),
        "last_active": datetime.now(timezone.utc),
    }


def new_chat_doc(user_id: int, chat_id: int, chat_type: str,
          chat_title: str = None, is_source: bool = True) -> dict:
    return {
        "user_id": user_id,
        "chat_id": chat_id,
        "chat_type": chat_type,  # private | group | supergroup | channel
        "chat_title": chat_title,
        "is_source": is_source,
        "created_at": datetime.now(timezone.utc),
    }


def new_job_doc(user_id: int, job_type: str, source_chat_id: int,
         dest_chat_id: int, status: str = "pending") -> dict:
    return {
        "user_id": user_id,
        "job_type": job_type,  # archive | forward
        "source_chat_id": source_chat_id,
        "dest_chat_id": dest_chat_id,
        "status": status,  # pending | running | done | failed
        "message_count": 0,
        "forwarded_count": 0,
        "duplicate_count": 0,
        "error_count": 0,
        "created_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
    }


def new_log_doc(user_id: int, action: str, details: dict = None) -> dict:
    return {
        "user_id": user_id,
        "action": action,
        "details": details or {},
        "created_at": datetime.now(timezone.utc),
    }

