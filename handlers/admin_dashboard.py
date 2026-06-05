"""
handlers/admin_dashboard.py

Admin dashboard commands:
  /admin          — Overview: user counts, login stats, recent activity
  /adminusers     — Paginated user list (10 per page) with inline nav
  /adminsessions  — Session history for a specific user
"""
import logging
from datetime import datetime, timezone, timedelta
from math import ceil

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes, CallbackQueryHandler

from config.settings import settings
from database.mongodb import db
from handlers.admin import admin_only

logger = logging.getLogger(__name__)

USERS_PER_PAGE = 10


# ── Helpers ───────────────────────────────────────────────────────────────────

def _time_ago(dt: datetime) -> str:
    """Return a human-readable 'X ago' string for a UTC datetime."""
    if not dt:
        return "never"
    now = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = now - dt
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def _fmt_date(dt: datetime) -> str:
    """Format a UTC datetime as YYYY-MM-DD."""
    if not dt:
        return "N/A"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.strftime("%Y-%m-%d")


# ── /admin — Overview ─────────────────────────────────────────────────────────

@admin_only
async def admin_dashboard_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/admin — Show a high-level overview of the bot's user base."""
    now = datetime.now(timezone.utc)
    since_24h = now - timedelta(hours=24)

    total_users = await db.users.count_documents({})
    premium_users = await db.users.count_documents({"is_premium": True})

    # Logged-in = has an active, non-expired session
    logged_in_count = await db.sessions.count_documents({
        "is_active": True,
        "expires_at": {"$gt": now},
    })

    # Recent activity: users who had a session active in the last 24 h
    recent_active = await db.sessions.count_documents({
        "last_active": {"$gte": since_24h},
    })

    # New users in last 24 h
    new_users_24h = await db.users.count_documents({
        "created_at": {"$gte": since_24h},
    })

    # Total sessions ever created
    total_sessions = await db.sessions.count_documents({})

    lines = [
        "🛠 *Admin Dashboard — Overview*\n",
        f"👤 Total users:      `{total_users}`",
        f"🆕 New (last 24 h):  `{new_users_24h}`",
        f"🔑 Currently logged in: `{logged_in_count}`",
        f"⭐ Premium users:    `{premium_users}`",
        f"📊 Active (last 24 h):  `{recent_active}`",
        f"🗂 Total sessions:   `{total_sessions}`",
        f"\n🕒 {now.strftime('%Y-%m-%d %H:%M UTC')}",
        "\n_Use /adminusers to browse users._",
    ]

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


# ── /adminusers — Paginated user list ────────────────────────────────────────

@admin_only
async def admin_users_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/adminusers [page] — Paginated list of all registered users."""
    page = 1
    if context.args:
        try:
            page = max(1, int(context.args[0]))
        except ValueError:
            pass

    await _send_user_page(update, context, page, edit=False)


async def _send_user_page(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    page: int,
    edit: bool = False,
) -> None:
    """Render and send (or edit) a page of the user list."""
    now = datetime.now(timezone.utc)
    total_users = await db.users.count_documents({})
    total_pages = max(1, ceil(total_users / USERS_PER_PAGE))
    page = max(1, min(page, total_pages))

    skip = (page - 1) * USERS_PER_PAGE
    users = await db.users.find(
        {},
        {"user_id": 1, "username": 1, "full_name": 1, "is_premium": 1, "created_at": 1},
    ).sort("created_at", -1).skip(skip).limit(USERS_PER_PAGE).to_list(length=USERS_PER_PAGE)

    lines = [f"👥 *Users — Page {page}/{total_pages}* ({total_users} total)\n"]

    for user in users:
        uid = user["user_id"]
        username = f"@{user['username']}" if user.get("username") else "no username"
        name = user.get("full_name") or "Unknown"
        is_premium = user.get("is_premium", False)

        # Check login status
        session_doc = await db.sessions.find_one(
            {"user_id": uid, "is_active": True, "expires_at": {"$gt": now}},
            {"last_active": 1},
        )
        if session_doc:
            login_status = f"✅ Logged In | Last: {_time_ago(session_doc.get('last_active'))}"
        else:
            login_status = "❌ Not logged in"

        # Premium expiry
        premium_doc = await db.premium_users.find_one({"user_id": uid}, {"expires_at": 1})
        if is_premium:
            if premium_doc and premium_doc.get("expires_at"):
                premium_str = f"⭐ Yes | Expires: {_fmt_date(premium_doc['expires_at'])}"
            else:
                premium_str = "⭐ Yes | Lifetime"
        else:
            premium_str = "No"

        lines.append(
            f"👤 *User #{uid}*\n"
            f"  {username} | {name}\n"
            f"  Status: {login_status}\n"
            f"  Premium: {premium_str}"
        )

    text = "\n\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "\n…"

    # Pagination buttons
    nav_buttons = []
    if page > 1:
        nav_buttons.append(
            InlineKeyboardButton("⬅️ Previous", callback_data=f"adminusers_page_{page - 1}")
        )
    if page < total_pages:
        nav_buttons.append(
            InlineKeyboardButton("Next ➡️", callback_data=f"adminusers_page_{page + 1}")
        )

    keyboard = InlineKeyboardMarkup([nav_buttons]) if nav_buttons else None

    if edit and update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode="Markdown", reply_markup=keyboard
        )
    else:
        msg = update.message or (update.callback_query.message if update.callback_query else None)
        if msg:
            await msg.reply_text(text, parse_mode="Markdown", reply_markup=keyboard)


async def admin_users_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle Previous/Next pagination buttons for /adminusers."""
    query = update.callback_query
    await query.answer()

    # callback_data format: "adminusers_page_<N>"
    try:
        page = int(query.data.split("_")[-1])
    except (ValueError, IndexError):
        page = 1

    # Verify caller is admin
    if query.from_user.id not in settings.ADMIN_USER_IDS:
        await query.answer("⛔ Admin only.", show_alert=True)
        return

    await _send_user_page(update, context, page, edit=True)


# ── /adminsessions — Session history for a user ───────────────────────────────

@admin_only
async def admin_sessions_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/adminsessions <user_id> — Show all sessions for a user."""
    if not context.args:
        await update.message.reply_text(
            "Usage: `/adminsessions <user_id>`\n\nExample: `/adminsessions 123456789`",
            parse_mode="Markdown",
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID. Must be a number.")
        return

    # Verify user exists
    user_doc = await db.users.find_one({"user_id": target_id}, {"username": 1, "full_name": 1})
    if not user_doc:
        await update.message.reply_text(
            f"❌ User `{target_id}` not found in database.",
            parse_mode="Markdown",
        )
        return

    username = f"@{user_doc['username']}" if user_doc.get("username") else "no username"
    name = user_doc.get("full_name") or "Unknown"

    # Fetch all sessions (newest first)
    sessions = await db.sessions.find(
        {"user_id": target_id},
        {"encrypted_session": 1, "phone": 1, "is_active": 1,
         "created_at": 1, "last_active": 1, "expires_at": 1},
    ).sort("created_at", -1).to_list(length=50)

    if not sessions:
        await update.message.reply_text(
            f"ℹ️ No sessions found for user `{target_id}`.",
            parse_mode="Markdown",
        )
        return

    lines = [
        f"🗂 *Session History — User #{target_id}*",
        f"  {username} | {name}",
        f"  Total sessions: {len(sessions)}\n",
    ]

    for i, sess in enumerate(sessions, start=1):
        is_active = sess.get("is_active", False)
        status_icon = "🟢" if is_active else "🔴"
        created = _fmt_date(sess.get("created_at"))
        last_active = _time_ago(sess.get("last_active"))
        expires = _fmt_date(sess.get("expires_at"))
        phone = sess.get("phone") or "N/A"

        # Show first 20 chars of encrypted session string
        enc = sess.get("encrypted_session", "")
        enc_preview = enc[:20] + "..." if len(enc) > 20 else enc

        lines.append(
            f"{status_icon} *Session #{i}*\n"
            f"  Created: `{created}` | Last active: {last_active}\n"
            f"  Expires: `{expires}`\n"
            f"  Phone: `{phone}`\n"
            f"  Session: `{enc_preview}`"
        )

    # Revoke button for the active session (if any)
    active_sess = next((s for s in sessions if s.get("is_active")), None)
    keyboard = None
    if active_sess:
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "🚫 Revoke Active Session",
                callback_data=f"revoke_session_{target_id}",
            )
        ]])

    text = "\n\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "\n…"

    await update.message.reply_text(text, parse_mode="Markdown", reply_markup=keyboard)


async def revoke_session_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the 'Revoke Active Session' button."""
    query = update.callback_query
    await query.answer()

    if query.from_user.id not in settings.ADMIN_USER_IDS:
        await query.answer("⛔ Admin only.", show_alert=True)
        return

    try:
        target_id = int(query.data.split("_")[-1])
    except (ValueError, IndexError):
        await query.edit_message_text("❌ Invalid session revoke request.")
        return

    result = await db.sessions.update_many(
        {"user_id": target_id, "is_active": True},
        {"$set": {"is_active": False}},
    )

    if result.modified_count:
        await query.edit_message_text(
            f"✅ Revoked {result.modified_count} active session(s) for user `{target_id}`.",
            parse_mode="Markdown",
        )
        logger.info(
            f"Admin {query.from_user.id} revoked sessions for user {target_id} "
            f"({result.modified_count} session(s))"
        )
    else:
        await query.edit_message_text(
            f"ℹ️ No active sessions found for user `{target_id}`.",
            parse_mode="Markdown",
        )
