import os
import html
import asyncio
import logging
import sqlite3
import re
from datetime import datetime, timedelta
from typing import Dict, Set, Optional
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)


# ========== CONFIGURATION ==========
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is not set!")

ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_IDS", "6354905052").split(",") if x.strip()]
# ========== DATABASE PATH ==========
def _get_db_path() -> str:
    env_path = os.getenv("DB_PATH")
    if env_path:
        return env_path
    if os.path.isdir("/data"):
        return "/data/bot_data.db"
    return "bot_data.db"

DB_PATH = _get_db_path()

# ========== LOGGING ==========
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ========== GLOBALS ==========
BANNED_USERS: Set[int] = set()
FAQ = {
    "help": "🆘 *How to get help*\nSend your query and our team will assist you.",
    "timing": "⏰ *Working Hours*\nMonday - Friday: 9:00 AM - 6:00 PM",
    "payment": "💳 *Payment Methods*\nBank transfers & mobile payments.",
    "contact": "📞 *Contact Us*\nEmail: support@example.com",
}
BLACKLIST_WORDS = ["spam", "scam", "porn", "drugs", "hack", "crack", "kill", "suicide"]
tickets: Dict[str, dict] = {}

WELCOME_TEXT = (
    "🌟 <b>සාදරයෙන් පිළිගනිමු!</b> 🌟\n\n"
    "මම <b>Super Support Bot</b> එකයි. ඔබට ඇති ඕනෑම ගැටළුවක් පහතින් ටයිප් කර යවන්න.\n\n"
    "📌 <b>අපගේ කණ්ඩායම</b> ඔබට ඉක්මනින් පිළිතුරු ලබා දෙනු ඇත."
)

ADMIN_MENU_TEXT = """
👑 <b>Admin Control Panel</b>

📊 <b>Statistics & Management</b>
━━━━━━━━━━━━━━━━━
👥 Total Users: {}
🟢 Active Today: {}
🚫 Currently Blocked: {}
📝 Total Blocks: {}
━━━━━━━━━━━━━━━━━

🔧 <b>Quick Actions:</b>
• Reply to user messages
• Send broadcasts
• Manage bans
• View statistics
• Export user data

💡 <b>Tip:</b> Use the buttons below for quick actions!
"""

# ========== DB HELPERS ==========
def get_db():
    return sqlite3.connect(DB_PATH)

def init_database():
    conn = get_db()
    c = conn.cursor()

    c.execute("""CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        first_name TEXT,
        last_name TEXT,
        registered_date TEXT,
        last_active TEXT,
        message_count INTEGER DEFAULT 0,
        is_banned INTEGER DEFAULT 0,
        is_blocked INTEGER DEFAULT 0,
        block_count INTEGER DEFAULT 0,
        last_block_date TEXT,
        language TEXT DEFAULT 'si'
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS tickets (
        ticket_id TEXT PRIMARY KEY,
        user_id INTEGER,
        username TEXT,
        status TEXT,
        created_date TEXT,
        closed_date TEXT,
        messages INTEGER DEFAULT 0
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        rating INTEGER,
        comment TEXT,
        date TEXT
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS block_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        username TEXT,
        block_date TEXT,
        unblock_date TEXT,
        duration_seconds INTEGER
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS pending_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        message_text TEXT,
        created_date TEXT,
        is_sent INTEGER DEFAULT 0
    )""")

    conn.commit()
    conn.close()

def load_banned_users():
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT user_id FROM users WHERE is_banned = 1")
    for row in c.fetchall():
        BANNED_USERS.add(row[0])
    conn.close()

def register_user(user_id: int, username: str, first_name: str, last_name: str = ""):
    conn = get_db()
    c = conn.cursor()
    c.execute(
        """INSERT OR REPLACE INTO users
           (user_id, username, first_name, last_name, registered_date, last_active)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            user_id,
            username or "N/A",
            first_name or "Unknown",
            last_name or "",
            datetime.now().isoformat(),
            datetime.now().isoformat(),
        ),
    )
    conn.commit()
    conn.close()

def update_user_active(user_id: int):
    conn = get_db()
    c = conn.cursor()
    c.execute(
        "UPDATE users SET last_active = ?, message_count = message_count + 1 WHERE user_id = ?",
        (datetime.now().isoformat(), user_id),
    )
    conn.commit()
    conn.close()

def log_block(user_id: int, username: str):
    conn = get_db()
    c = conn.cursor()
    c.execute(
        "UPDATE users SET is_blocked = 1, block_count = block_count + 1, last_block_date = ? WHERE user_id = ?",
        (datetime.now().isoformat(), user_id),
    )
    c.execute(
        "INSERT INTO block_history (user_id, username, block_date) VALUES (?, ?, ?)",
        (user_id, username or "N/A", datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()

def log_unblock(user_id: int):
    conn = get_db()
    c = conn.cursor()
    c.execute("UPDATE users SET is_blocked = 0 WHERE user_id = ?", (user_id,))
    c.execute(
        """UPDATE block_history
           SET unblock_date = ?, duration_seconds =
           (SELECT strftime('%s','now') - strftime('%s', block_date)
            FROM block_history WHERE user_id = ? AND unblock_date IS NULL
            ORDER BY id DESC LIMIT 1)
           WHERE user_id = ? AND unblock_date IS NULL""",
        (datetime.now().isoformat(), user_id, user_id),
    )
    conn.commit()
    conn.close()

def get_block_stats():
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM users WHERE is_blocked = 1")
    currently_blocked = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM block_history")
    total_blocks = c.fetchone()[0]
    c.execute("SELECT username, block_count FROM users ORDER BY block_count DESC LIMIT 5")
    top_blockers = c.fetchall()
    conn.close()
    return currently_blocked, total_blocks, top_blockers

def save_pending_message(user_id: int, message_text: str):
    conn = get_db()
    c = conn.cursor()
    c.execute(
        "INSERT INTO pending_messages (user_id, message_text, created_date) VALUES (?, ?, ?)",
        (user_id, message_text, datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()

def get_pending_messages(user_id: int):
    conn = get_db()
    c = conn.cursor()
    c.execute(
        "SELECT id, message_text, created_date FROM pending_messages "
        "WHERE user_id = ? AND is_sent = 0 ORDER BY created_date ASC",
        (user_id,),
    )
    messages = c.fetchall()
    conn.close()
    return messages

def mark_message_sent(message_id: int):
    conn = get_db()
    c = conn.cursor()
    c.execute("UPDATE pending_messages SET is_sent = 1 WHERE id = ?", (message_id,))
    conn.commit()
    conn.close()

# ========== SAFE EDIT HELPER ==========
async def safe_edit(query, text: str, parse_mode: Optional[str] = None,
                    reply_markup: Optional[InlineKeyboardMarkup] = None):
    """edit_message_text wrapper that ignores 'Message is not modified' errors."""
    try:
        kwargs = {}
        if parse_mode:
            kwargs["parse_mode"] = parse_mode
        if reply_markup is not None:
            kwargs["reply_markup"] = reply_markup
        await query.edit_message_text(text, **kwargs)
    except BadRequest as e:
        if "Message is not modified" in str(e):
            return
        raise

# ========== START ==========
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    user_id = user.id

    if user_id in ADMIN_IDS:
        await admin_panel(update, context)
        return

    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT is_blocked, block_count, last_block_date FROM users WHERE user_id = ?", (user_id,))
    result = c.fetchone()
    conn.close()

    was_blocked = False
    block_count = 0
    last_block = None
    if result:
        was_blocked = result[0] == 1
        block_count = result[1] or 0
        last_block = result[2]

    register_user(user_id, user.username, user.first_name, user.last_name)

    pending_msgs = []
    if was_blocked:
        log_unblock(user_id)

        block_duration = "Unknown"
        if last_block:
            try:
                block_time = datetime.fromisoformat(last_block)
                duration = datetime.now() - block_time
                hours = duration.total_seconds() / 3600
                block_duration = f"{hours:.1f} hours" if hours < 24 else f"{hours/24:.1f} days"
            except Exception:
                pass

        admin_notification = (
            f"🔄 <b>USER UNBLOCKED BOT</b> 🔄\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"👤 <b>User:</b> {user.mention_html()}\n"
            f"🆔 <b>ID:</b> <code>{user_id}</code>\n"
            f"📛 <b>Username:</b> @{html.escape(user.username) if user.username else 'N/A'}\n"
            f"🔢 <b>Block Count:</b> #{block_count + 1}\n"
            f"⏱️ <b>Block Duration:</b> {block_duration}\n"
            f"📅 <b>Unblocked At:</b> {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"⚠️ <i>This user has blocked the bot {block_count + 1} times.</i>"
        )
        for admin_id in ADMIN_IDS:
            try:
                await context.bot.send_message(chat_id=admin_id, text=admin_notification, parse_mode="HTML")
            except Exception as e:
                logger.error(f"Could not notify admin {admin_id}: {e}")

        pending_msgs = get_pending_messages(user_id)
        for msg_id, msg_text, created_date in pending_msgs:
            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=(f"📨 <b>Pending Message from Admin</b>\n"
                          f"━━━━━━━━━━━━━━━━━\n{html.escape(msg_text)}\n"
                          f"━━━━━━━━━━━━━━━━━\n📅 {created_date}"),
                    parse_mode="HTML",
                )
                mark_message_sent(msg_id)
            except Exception:
                pass

    welcome_msg = f"👋 හලෝ {user.mention_html()},\n\n{WELCOME_TEXT}"
    keyboard = [
        [InlineKeyboardButton("❓ FAQ", callback_data="faq")],
        [InlineKeyboardButton("📊 Feedback", callback_data="feedback")],
        [InlineKeyboardButton("📞 Contact Support", callback_data="contact")],
        [InlineKeyboardButton("ℹ️ About", callback_data="about")],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    await update.message.reply_html(welcome_msg, reply_markup=reply_markup)

    if was_blocked and pending_msgs:
        await update.message.reply_text(
            f"📨 ඔබ සඳහා {len(pending_msgs)} pending messages ඇත."
        )

# ========== ADMIN PANEL ==========
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query

    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM users")
    total_users = c.fetchone()[0]
    today = datetime.now().strftime("%Y-%m-%d")
    c.execute("SELECT COUNT(*) FROM users WHERE last_active LIKE ?", (f"{today}%",))
    active_today = c.fetchone()[0]
    conn.close()

    currently_blocked, total_blocks, _ = get_block_stats()
    text = ADMIN_MENU_TEXT.format(total_users, active_today, currently_blocked, total_blocks)

    keyboard = [
        [InlineKeyboardButton("📊 Stats", callback_data="admin_stats"),
         InlineKeyboardButton("📢 Broadcast", callback_data="admin_broadcast")],
        [InlineKeyboardButton("🚫 Ban User", callback_data="admin_ban"),
         InlineKeyboardButton("✅ Unban User", callback_data="admin_unban")],
        [InlineKeyboardButton("📤 Export Users", callback_data="admin_export"),
         InlineKeyboardButton("📨 Pending Messages", callback_data="admin_pending")],
        [InlineKeyboardButton("🔍 User Search", callback_data="admin_search"),
         InlineKeyboardButton("📋 Block History", callback_data="admin_block_history")],
        [InlineKeyboardButton("🔄 Refresh", callback_data="admin_refresh"),
         InlineKeyboardButton("❌ Close", callback_data="admin_close")],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    if query:
        await safe_edit(query, text, parse_mode="HTML", reply_markup=reply_markup)
    else:
        await update.message.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)

# ========== ADMIN CALLBACK ==========
async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user = update.effective_user
    if user.id not in ADMIN_IDS:
        await safe_edit(query, "⛔ ඔබට අවසර නැත.")
        return

    data = query.data

    if data == "admin_stats":
        await admin_stats(update, context)
    elif data == "admin_broadcast":
        await safe_edit(query,
            "📢 <b>Broadcast Message</b>\n\n"
            "Send a broadcast message to all users.\n\n"
            "Usage: <code>/broadcast Your message here</code>\n\n"
            "Example: <code>/broadcast Hello everyone!</code>",
            parse_mode="HTML")
    elif data == "admin_ban":
        await safe_edit(query,
            "🚫 <b>Ban User</b>\n\n"
            "Usage: <code>/ban user_id</code>\n\n"
            "Example: <code>/ban 123456789</code>",
            parse_mode="HTML")
    elif data == "admin_unban":
        await safe_edit(query,
            "✅ <b>Unban User</b>\n\n"
            "Usage: <code>/unban user_id</code>\n\n"
            "Example: <code>/unban 123456789</code>",
            parse_mode="HTML")
    elif data == "admin_export":
        await export_users(update, context)
    elif data == "admin_pending":
        await view_pending_messages(update, context)
    elif data == "admin_search":
        await safe_edit(query,
            "🔍 <b>Search User</b>\n\n"
            "Usage: <code>/search user_id_or_username</code>\n\n"
            "Example: <code>/search 123456789</code>\n"
            "Or: <code>/search @username</code>",
            parse_mode="HTML")
    elif data == "admin_block_history":
        await block_history(update, context)
    elif data == "admin_refresh":
        await admin_panel(update, context)
    elif data == "admin_close":
        await safe_edit(query, "✅ Admin panel closed.")

# ========== ADMIN STATS ==========
async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    conn = get_db()
    c = conn.cursor()

    c.execute("SELECT COUNT(*) FROM users"); total = c.fetchone()[0]
    today = datetime.now().strftime("%Y-%m-%d")
    c.execute("SELECT COUNT(*) FROM users WHERE last_active LIKE ?", (f"{today}%",)); active = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM users WHERE is_banned = 1"); banned = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM users WHERE is_blocked = 1"); blocked = c.fetchone()[0]
    c.execute("SELECT SUM(message_count) FROM users"); total_messages = c.fetchone()[0] or 0
    c.execute("SELECT COUNT(*) FROM feedback"); feedback_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM tickets WHERE status = 'open'"); open_tickets = c.fetchone()[0]
    conn.close()

    stats_text = (
        f"📊 <b>Detailed Statistics</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"👥 Total Users: {total}\n"
        f"🟢 Active Today: {active}\n"
        f"🚫 Banned Users: {banned}\n"
        f"🔒 Blocked Users: {blocked}\n"
        f"💬 Total Messages: {total_messages}\n"
        f"📊 Feedback Count: {feedback_count}\n"
        f"🎫 Open Tickets: {open_tickets}\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"📅 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    )
    keyboard = [[InlineKeyboardButton("🔙 Back", callback_data="admin_refresh")]]
    await safe_edit(query, stats_text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(keyboard))

# ========== /stats COMMAND ==========
async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        await update.message.reply_text("⛔ ඔබට අවසර නැත.")
        return

    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM users"); total = c.fetchone()[0]
    today = datetime.now().strftime("%Y-%m-%d")
    c.execute("SELECT COUNT(*) FROM users WHERE last_active LIKE ?", (f"{today}%",)); active = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM users WHERE is_banned = 1"); banned = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM users WHERE is_blocked = 1"); blocked = c.fetchone()[0]
    c.execute("SELECT SUM(message_count) FROM users"); total_messages = c.fetchone()[0] or 0
    conn.close()

    stats_text = (
        f"📊 <b>Bot Statistics</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"👥 Total Users: {total}\n"
        f"🟢 Active Today: {active}\n"
        f"🚫 Banned Users: {banned}\n"
        f"🔒 Blocked Users: {blocked}\n"
        f"💬 Total Messages: {total_messages}\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"📅 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    )
    await update.message.reply_text(stats_text, parse_mode="HTML")

# ========== EXPORT USERS ==========
async def export_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT user_id, username, first_name, last_name, registered_date, message_count, is_banned FROM users")
    users = c.fetchall()
    conn.close()

    if not users:
        await safe_edit(query, "📭 No users found.")
        return

    csv_content = "User ID,Username,First Name,Last Name,Registered Date,Message Count,Is Banned\n"
    for u in users:
        csv_content += f"{u[0]},{u[1]},{u[2]},{u[3]},{u[4]},{u[5]},{u[6]}\n"

    filename = f"/tmp/users_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    with open(filename, "w", encoding="utf-8") as f:
        f.write(csv_content)

    with open(filename, "rb") as f:
        await context.bot.send_document(
            chat_id=update.effective_user.id,
            document=f,
            filename=os.path.basename(filename),
            caption=f"📊 User Data Export\n📅 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        )
    try:
        os.remove(filename)
    except Exception:
        pass
    await safe_edit(query, "✅ User data exported successfully!")

# ========== PENDING MESSAGES ==========
async def view_pending_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM pending_messages WHERE is_sent = 0")
    count = c.fetchone()[0]
    conn.close()

    if count == 0:
        await safe_edit(query, "📭 No pending messages.")
        return

    await safe_edit(query,
        f"📨 <b>Pending Messages</b>\n\n"
        f"There are {count} pending messages for users who blocked the bot.\n\n"
        f"These will be sent when users unblock the bot.",
        parse_mode="HTML")

# ========== BLOCK HISTORY ==========
async def block_history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT username, block_date, unblock_date, duration_seconds FROM block_history ORDER BY id DESC LIMIT 10")
    history = c.fetchall()
    conn.close()

    if not history:
        await safe_edit(query, "📭 No block history found.")
        return

    text = "📋 <b>Recent Block History</b>\n━━━━━━━━━━━━━━━━━\n"
    for username, block_date, unblock_date, duration in history:
        status = "🔴 Blocked" if not unblock_date else "🟢 Unblocked"
        duration_str = f"{duration//3600}h {(duration%3600)//60}m" if duration else "N/A"
        text += (f"• @{html.escape(username or 'N/A')}: {status}\n"
                 f"  ⏱️ {duration_str}\n"
                 f"  📅 {str(block_date)[:10]}\n\n")
    keyboard = [[InlineKeyboardButton("🔙 Back", callback_data="admin_refresh")]]
    await safe_edit(query, text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(keyboard))

# ========== USER MESSAGE ==========
async def handle_user_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message = update.message

    if user.id in ADMIN_IDS:
        return
    if user.id in BANNED_USERS:
        await message.reply_text("⛔ ඔබව මෙම බෝට් එකෙන් තහනම් කර ඇත.")
        return

    update_user_active(user.id)

    if message.text:
        lower = message.text.lower()
        for word in BLACKLIST_WORDS:
            if word in lower:
                try:
                    await message.delete()
                except Exception:
                    pass
                await message.reply_text(f"⛔ Your message contains inappropriate content: {word}")
                for admin_id in ADMIN_IDS:
                    try:
                        await context.bot.send_message(
                            chat_id=admin_id,
                            text=f"⚠️ <b>Violation Alert</b>\nUser: {user.mention_html()}\nWord: <code>{html.escape(word)}</code>",
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass
                return

        for keyword, reply in FAQ.items():
            if keyword in lower:
                await message.reply_text(reply, parse_mode="Markdown")
                return

    username = f"@{user.username}" if user.username else "No username"
    user_mention = user.mention_html()
    user_id = user.id

    admin_msg = (
        f"📩 <b>New Message</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>User:</b> {user_mention}\n"
        f"🆔 <b>ID:</b> <code>{user_id}</code>\n"
        f"📛 <b>Username:</b> {html.escape(username)}\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"💬 {html.escape(message.text or 'Media message')}\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"<i>Reply to respond</i>"
    )

    for admin_id in ADMIN_IDS:
        try:
            sent_msg = await context.bot.send_message(
                chat_id=admin_id, text=admin_msg, parse_mode="HTML"
            )
            # Store in bot_data (shared), not user_data (per user)
            context.bot_data[f"reply_map_{sent_msg.message_id}"] = user_id

            if message.photo:
                await context.bot.send_photo(chat_id=admin_id, photo=message.photo[-1].file_id,
                                             caption=f"📎 Photo from {user_mention}", parse_mode="HTML")
            elif message.document:
                await context.bot.send_document(chat_id=admin_id, document=message.document.file_id,
                                                caption=f"📎 Document from {user_mention}", parse_mode="HTML")
            elif message.voice:
                await context.bot.send_voice(chat_id=admin_id, voice=message.voice.file_id,
                                             caption=f"🎤 Voice from {user_mention}", parse_mode="HTML")
            elif message.video:
                await context.bot.send_video(chat_id=admin_id, video=message.video.file_id,
                                             caption=f"🎬 Video from {user_mention}", parse_mode="HTML")
        except Exception as e:
            logger.error(f"Could not send to admin {admin_id}: {e}")

    await update.message.reply_text(
        "✅ ඔබගේ පණිවිඩය අපගේ කණ්ඩායම වෙත යවන ලදී.\n"
        "අපි ඉක්මනින් පිළිතුරු ලබා දෙන්නෙමු! 🙏"
    )

# ========== ADMIN TEXT REPLY ==========
async def handle_admin_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message = update.message
    if user.id not in ADMIN_IDS:
        return
    if not message.reply_to_message:
        await message.reply_text("⚠️ User message එකට Reply කරන්න.")
        return

    replied = message.reply_to_message
    user_id = context.bot_data.get(f"reply_map_{replied.message_id}")

    if not user_id:
        patterns = [
            r"ID:</b>\s*<code>(\d+)</code>",
            r"ID:\* `(\d+)`",
            r"ID: `(\d+)`",
            r"ID: (\d+)",
            r"<code>(\d+)</code>",
        ]
        for p in patterns:
            m = re.search(p, replied.text or "")
            if m:
                user_id = int(m.group(1))
                break

    if not user_id and replied.forward_from:
        user_id = replied.forward_from.id
    if not user_id:
        m = re.search(r"(\d{8,15})", replied.text or "")
        if m:
            user_id = int(m.group(1))

    if not user_id:
        await message.reply_text("⚠️ User ID හොයාගන්න බැරි වුණා. Use `/reply user_id message`")
        return

    try:
        reply_text = (
            f"📢 <b>Reply from Admin</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"{html.escape(message.text or 'Media reply')}\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"👤 <i>Admin: {user.mention_html()}</i>"
        )
        try:
            await context.bot.send_message(chat_id=user_id, text=reply_text, parse_mode="HTML")
            await message.reply_text(f"✅ Reply sent to user {user_id}")
        except Exception as e:
            if "bot was blocked" in str(e):
                save_pending_message(user_id, message.text or "Media message")
                await message.reply_text(
                    f"📨 Message saved. User {user_id} blocked the bot.\n"
                    f"It will be sent when user unblocks."
                )
            else:
                raise
        context.bot_data.pop(f"reply_map_{replied.message_id}", None)
    except Exception as e:
        await message.reply_text(f"❌ Error: {e}")
        logger.error(f"Error sending reply to {user_id}: {e}")

# ========== ADMIN MEDIA ==========
async def handle_admin_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message = update.message
    if user.id not in ADMIN_IDS:
        return
    if not message.reply_to_message:
        await message.reply_text("⚠️ User message එකට Reply කරන්න.")
        return

    replied = message.reply_to_message
    user_id = context.bot_data.get(f"reply_map_{replied.message_id}")
    if not user_id:
        m = re.search(r"ID:</b>\s*<code>(\d+)</code>", replied.text or "") or \
            re.search(r"ID: `(\d+)`", replied.text or "")
        if m:
            user_id = int(m.group(1))

    if not user_id:
        await message.reply_text("⚠️ මෙය user message එකක් නොවේ.")
        return

    try:
        caption = f"📢 <b>Reply from Admin</b>\n{html.escape(message.caption or '')}"
        if message.photo:
            await context.bot.send_photo(chat_id=user_id, photo=message.photo[-1].file_id,
                                         caption=caption, parse_mode="HTML")
        elif message.document:
            await context.bot.send_document(chat_id=user_id, document=message.document.file_id,
                                            caption=caption, parse_mode="HTML")
        elif message.voice:
            await context.bot.send_voice(chat_id=user_id, voice=message.voice.file_id,
                                         caption=caption, parse_mode="HTML")
        elif message.video:
            await context.bot.send_video(chat_id=user_id, video=message.video.file_id,
                                         caption=caption, parse_mode="HTML")
        else:
            await message.reply_text("⚠️ Unsupported media")
            return
        await message.reply_text(f"✅ Media reply sent to user {user_id}")
    except Exception as e:
        await message.reply_text(f"❌ Error: {e}")

# ========== /reply COMMAND ==========
async def reply_to_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        await update.message.reply_text("⛔ ඔබට අවසර නැත.")
        return
    if not context.args or len(context.args) < 2:
        await update.message.reply_text("Usage: /reply user_id message")
        return

    try:
        user_id = int(context.args[0])
        reply_text = " ".join(context.args[1:])
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=(f"📢 <b>Reply from Admin</b>\n"
                      f"━━━━━━━━━━━━━━━━━\n{html.escape(reply_text)}\n"
                      f"━━━━━━━━━━━━━━━━━\n👤 <i>Admin: {user.mention_html()}</i>"),
                parse_mode="HTML",
            )
            await update.message.reply_text(f"✅ Reply sent to user {user_id}")
        except Exception as e:
            if "bot was blocked" in str(e):
                save_pending_message(user_id, reply_text)
                await update.message.reply_text(
                    f"📨 Message saved. User {user_id} blocked the bot."
                )
            else:
                raise
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.")
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")

# ========== BAN / UNBAN ==========
async def ban_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        return
    try:
        target_id = int(context.args[0])
        BANNED_USERS.add(target_id)
        conn = get_db()
        c = conn.cursor()
        c.execute("UPDATE users SET is_banned = 1 WHERE user_id = ?", (target_id,))
        conn.commit(); conn.close()
        await update.message.reply_text(f"✅ User {target_id} banned!")
        try:
            await context.bot.send_message(chat_id=target_id,
                                           text="⛔ ඔබව මෙම බෝට් එකෙන් තහනම් කර ඇත.")
        except Exception:
            pass
    except Exception:
        await update.message.reply_text("Usage: /ban user_id")

async def unban_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        return
    try:
        target_id = int(context.args[0])
        BANNED_USERS.discard(target_id)
        conn = get_db()
        c = conn.cursor()
        c.execute("UPDATE users SET is_banned = 0 WHERE user_id = ?", (target_id,))
        conn.commit(); conn.close()
        await update.message.reply_text(f"✅ User {target_id} unbanned!")
    except Exception:
        await update.message.reply_text("Usage: /unban user_id")

# ========== BROADCAST ==========
async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        await update.message.reply_text("⛔ ඔබට අවසර නැත.")
        return
    text = update.message.text[len("/broadcast"):].strip()
    if not text:
        await update.message.reply_text("Usage: /broadcast Your message")
        return

    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT user_id FROM users WHERE is_banned = 0 AND is_blocked = 0")
    users = c.fetchall()
    conn.close()

    success = 0
    fail = 0
    progress = await update.message.reply_text("📤 Sending broadcast...")
    for (uid,) in users:
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=f"📢 <b>Announcement</b>\n\n{html.escape(text)}",
                parse_mode="HTML",
            )
            success += 1
            await asyncio.sleep(0.05)
        except Exception:
            fail += 1
    await progress.edit_text(
        f"✅ Sent: {success}\n❌ Failed: {fail}\n📅 {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    )

# ========== SEARCH ==========
async def search_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        return
    if not context.args:
        await update.message.reply_text("Usage: /search user_id_or_username")
        return
    term = context.args[0]
    conn = get_db()
    c = conn.cursor()
    if term.startswith("@"):
        c.execute("SELECT user_id, username, first_name FROM users WHERE username LIKE ?",
                  (f"%{term[1:]}%",))
    else:
        try:
            uid = int(term)
        except ValueError:
            await update.message.reply_text("❌ Invalid search term.")
            conn.close(); return
        c.execute("SELECT user_id, username, first_name FROM users WHERE user_id = ?", (uid,))
    results = c.fetchall()
    conn.close()

    if not results:
        await update.message.reply_text("❌ No users found.")
        return
    text = "🔍 <b>Search Results</b>\n━━━━━━━━━━━━━━━━━\n"
    for r in results[:10]:
        text += f"🆔 <code>{r[0]}</code> - @{html.escape(str(r[1]))} ({html.escape(str(r[2]))})\n"
    await update.message.reply_text(text, parse_mode="HTML")

# ========== ERROR HANDLER ==========
async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    err = context.error
    logger.error(f"Error: {err}")

    if isinstance(err, BadRequest) and "Message is not modified" in str(err):
        return  # harmless, ignore

    if "Forbidden: bot was blocked" in str(err):
        if update and update.effective_user:
            u = update.effective_user
            log_block(u.id, u.username)
            for admin_id in ADMIN_IDS:
                try:
                    await context.bot.send_message(
                        chat_id=admin_id,
                        text=(f"🚫 <b>USER BLOCKED BOT</b>\n"
                              f"👤 {u.mention_html()}\n"
                              f"🆔 <code>{u.id}</code>\n"
                              f"📅 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass

# ========== BUTTON CALLBACKS ==========
async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user = query.from_user

    if data.startswith("admin_"):
        await admin_callback(update, context)
        return

    if data == "faq":
        faq_text = "❓ <b>FAQ</b>\n\n"
        for q, a in FAQ.items():
            faq_text += f"• <b>{q.upper()}</b>: {a}\n\n"
        await safe_edit(query, faq_text, parse_mode="Markdown")
    elif data == "feedback":
        keyboard = [
            [InlineKeyboardButton("⭐ 1", callback_data="fb_1")],
            [InlineKeyboardButton("⭐⭐ 2", callback_data="fb_2")],
            [InlineKeyboardButton("⭐⭐⭐ 3", callback_data="fb_3")],
            [InlineKeyboardButton("⭐⭐⭐⭐ 4", callback_data="fb_4")],
            [InlineKeyboardButton("⭐⭐⭐⭐⭐ 5", callback_data="fb_5")],
        ]
        await safe_edit(query, "📊 <b>Rate Our Service</b>\n\nHow was your experience?",
                        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(keyboard))
    elif data.startswith("fb_"):
        rating = int(data.split("_")[1])
        stars = "⭐" * rating
        conn = get_db()
        c = conn.cursor()
        c.execute("INSERT INTO feedback (user_id, rating, date) VALUES (?, ?, ?)",
                  (user.id, rating, datetime.now().isoformat()))
        conn.commit(); conn.close()
        await safe_edit(query, f"✅ <b>Thank You!</b>\n\nYou rated us: {stars}\nWe appreciate your feedback! 🙏",
                        parse_mode="HTML")
    elif data == "contact":
        await safe_edit(query,
            "📞 <b>Contact Support</b>\n\n"
            "• Send a message to this bot\n"
            "• Our team will respond within 24 hours\n\n"
            "📧 Email: support@example.com\n"
            "📱 Phone: +94 70 000 0000",
            parse_mode="HTML")
    elif data == "about":
        await safe_edit(query,
            "🤖 <b>Super Support Bot v3.0</b>\n"
            "━━━━━━━━━━━━━━━━━\n"
            "✨ Features:\n"
            "• 24/7 Support\n• Ticket System\n• FAQ Auto-reply\n"
            "• Block Detection\n• Analytics\n• Pending Messages\n• Admin Panel\n"
            "━━━━━━━━━━━━━━━━━\n"
            "📅 2024",
            parse_mode="HTML")

# ========== SET COMMANDS ==========
async def set_bot_commands(application: Application):
    await application.bot.set_my_commands([
        BotCommand("start", "Start the bot"),
        BotCommand("faq", "View FAQ"),
        BotCommand("feedback", "Give feedback"),
        BotCommand("help", "Get help"),
    ])

# ========== MAIN ==========
def main():
    init_database()
    load_banned_users()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .connect_timeout(60.0)
        .read_timeout(60.0)
        .write_timeout(60.0)
        .pool_timeout(60.0)
        .build()
    )

    application.post_init = set_bot_commands

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("stats", stats))
    application.add_handler(CommandHandler("broadcast", broadcast))
    application.add_handler(CommandHandler("ban", ban_user))
    application.add_handler(CommandHandler("unban", unban_user))
    application.add_handler(CommandHandler("reply", reply_to_user))
    application.add_handler(CommandHandler("search", search_user))

    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND & ~filters.User(ADMIN_IDS),
                       handle_user_message)
    )
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND & filters.User(ADMIN_IDS),
                       handle_admin_reply)
    )
    application.add_handler(
        MessageHandler(filters.ATTACHMENT & filters.User(ADMIN_IDS),
                       handle_admin_media)
    )

    application.add_handler(CallbackQueryHandler(button_callback))
    application.add_error_handler(error_handler)

    print("🤖 Super Support Bot v3.0 is running!")
    print(f"👥 Admins: {ADMIN_IDS}")
    print(f"🗄️ DB path: {DB_PATH}")

    retry_count = 0
    max_retries = 3
    while retry_count < max_retries:
        try:
            print(f"🔄 Attempt {retry_count + 1}/{max_retries}...")
            application.run_polling(
                allowed_updates=Update.ALL_TYPES,
                drop_pending_updates=True,
                timeout=60.0,
            )
            break
        except Exception as e:
            retry_count += 1
            print(f"❌ Error: {e}")
            if retry_count < max_retries:
                print(f"⏳ Retrying in 5 seconds...")
                import time
                time.sleep(5)
            else:
                print("❌ Max retries reached.")

if __name__ == "__main__":
    main()
