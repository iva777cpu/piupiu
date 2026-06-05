"""
auth/session_manager.py

Manages encrypted Telethon sessions stored in MongoDB.

Sessions are encrypted with Fernet (symmetric AES-128-CBC + HMAC-SHA256)
using SESSION_ENCRYPTION_KEY from settings. The key must be a valid
Fernet key (32 url-safe base64-encoded bytes).

Each login creates a new session document (old sessions are kept but marked
inactive after expiry). Sessions expire after SESSION_EXPIRY_DAYS days.

Usage:
    from auth.session_manager import SessionManager
    client = await SessionManager.get_client(user_id)
"""
import logging
import base64
from datetime import datetime, timezone, timedelta
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from telethon import TelegramClient
from telethon.sessions import StringSession

from config.settings import settings
from database.mongodb import db

logger = logging.getLogger(__name__)

# Sessions expire after 30 days
SESSION_EXPIRY_DAYS = 30


def _get_fernet() -> Fernet:
    """
    Build a Fernet instance from SESSION_ENCRYPTION_KEY.

    The env var may be supplied as:
      - A raw 32-byte hex string  (64 hex chars)  → we base64url-encode it
      - A valid Fernet key already in base64url format (44 chars ending with '=')
    """
    key_raw = settings.SESSION_ENCRYPTION_KEY.strip()

    # If it looks like a hex string, convert to Fernet-compatible base64url key
    if len(key_raw) == 64 and all(c in "0123456789abcdefABCDEF" for c in key_raw):
        key_bytes = bytes.fromhex(key_raw)
        key = base64.urlsafe_b64encode(key_bytes)
    else:
        key = key_raw.encode()

    return Fernet(key)


class SessionManager:
    """Static helper class for Telethon session lifecycle."""

    # ── Retrieve ──────────────────────────────────────────────────────────

    @staticmethod
    async def get_client(user_id: int) -> Optional[TelegramClient]:
        """
        Load the active encrypted session from MongoDB, decrypt it, and return
        a connected TelegramClient.  Returns None if no active session exists.
        """
        doc = await db.sessions.find_one(
            {"user_id": user_id, "is_active": True},
            sort=[("created_at", -1)],
        )
        if not doc:
            return None

        try:
            fernet = _get_fernet()
            decrypted = fernet.decrypt(doc["encrypted_session"].encode())
            session_string = decrypted.decode()
        except (InvalidToken, Exception) as e:
            logger.error(f"Failed to decrypt session for user {user_id}: {e}")
            return None

        client = TelegramClient(
            StringSession(session_string),
            settings.TELEGRAM_API_ID,
            settings.TELEGRAM_API_HASH,
        )

        try:
            await client.connect()
            if not await client.is_user_authorized():
                logger.warning(f"Session for user {user_id} is no longer authorized")
                await client.disconnect()
                return None
        except Exception as e:
            logger.error(f"Could not connect Telethon client for user {user_id}: {e}")
            try:
                await client.disconnect()
            except Exception:
                pass
            return None

        # Refresh last_active timestamp on the active session
        await db.sessions.update_one(
            {"user_id": user_id, "is_active": True},
            {"$set": {"last_active": datetime.now(timezone.utc)}},
        )

        return client

    # ── Persist ───────────────────────────────────────────────────────────

    @staticmethod
    async def save_session(
        user_id: int,
        client: TelegramClient,
        phone: str = "",
        tg_user=None,
    ) -> None:
        """
        Serialize the Telethon session string, encrypt it with Fernet,
        and insert a new session document into MongoDB.  Old sessions are
        marked inactive but never deleted (audit trail).

        Args:
            user_id:  Telegram bot user ID.
            client:   Authenticated TelegramClient.
            phone:    Phone number used for login.
            tg_user:  telegram.User object (for name/username in user_accounts).
        """
        session_string = client.session.save()

        fernet = _get_fernet()
        encrypted = fernet.encrypt(session_string.encode()).decode()

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(days=SESSION_EXPIRY_DAYS)

        # Mark all previous active sessions for this user as inactive
        await db.sessions.update_many(
            {"user_id": user_id, "is_active": True},
            {"$set": {"is_active": False}},
        )

        # Insert a fresh session document
        encrypted_phone = fernet.encrypt(phone.encode()).decode() if phone else ""
        await db.sessions.insert_one({
            "user_id": user_id,
            "encrypted_session": encrypted,
            "encrypted_phone": encrypted_phone,
            "phone": phone,          # kept plain for quick admin display
            "is_active": True,
            "created_at": now,
            "last_active": now,
            "expires_at": expires_at,
        })
        logger.info(f"Session saved for user {user_id} (expires {expires_at.date()})")

        # ── Persist / update user_accounts ────────────────────────────────
        name = ""
        username = ""
        if tg_user:
            name = tg_user.full_name or ""
            username = tg_user.username or ""

        await db.user_accounts.update_one(
            {"user_id": user_id},
            {
                "$set": {
                    "user_id": user_id,
                    "telegram_id": user_id,
                    "encrypted_phone": encrypted_phone,
                    "encrypted_password": "",   # populated if 2FA password stored later
                    "name": name,
                    "username": username,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )
        logger.info(f"user_accounts updated for user {user_id}")

    # ── Remove ────────────────────────────────────────────────────────────

    @staticmethod
    async def delete_session(user_id: int) -> None:
        """Mark all active sessions as inactive (logout). Sessions are never deleted."""
        result = await db.sessions.update_many(
            {"user_id": user_id, "is_active": True},
            {"$set": {"is_active": False}},
        )
        if result.modified_count:
            logger.info(f"Sessions deactivated for user {user_id} ({result.modified_count} session(s))")
        else:
            logger.debug(f"No active session found to deactivate for user {user_id}")

    # ── Check ─────────────────────────────────────────────────────────────

    @staticmethod
    async def is_logged_in(user_id: int) -> bool:
        """
        Quick check — returns True if an active, non-expired session exists.
        Does NOT verify the session is still valid with Telegram.
        """
        now = datetime.now(timezone.utc)
        doc = await db.sessions.find_one(
            {
                "user_id": user_id,
                "is_active": True,
                "expires_at": {"$gt": now},
            },
            {"_id": 1},
        )
        return doc is not None

    @staticmethod
    async def is_session_expired(user_id: int) -> bool:
        """
        Returns True if the user has a session that exists but is expired
        (is_active=True but expires_at is in the past).  Returns False if
        there is no session at all or if the session is still valid.
        """
        now = datetime.now(timezone.utc)
        # Check for an active session that has passed its expiry
        expired_doc = await db.sessions.find_one(
            {
                "user_id": user_id,
                "is_active": True,
                "expires_at": {"$lte": now},
            },
            {"_id": 1},
        )
        if expired_doc:
            # Mark it inactive now that we've detected expiry
            await db.sessions.update_many(
                {"user_id": user_id, "is_active": True, "expires_at": {"$lte": now}},
                {"$set": {"is_active": False}},
            )
            logger.info(f"Session expired and deactivated for user {user_id}")
            return True
        return False
