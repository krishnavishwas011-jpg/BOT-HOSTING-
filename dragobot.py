import logging
import asyncio
import random
import string
from datetime import datetime, timedelta
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton, Bot, WebAppInfo, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes, CallbackQueryHandler
from pymongo import MongoClient

# =========================================================================
# === ANDROID DNS FIX FOR PYMONGO ===
# =========================================================================

try:
    import dns.resolver
    dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
    dns.resolver.default_resolver.nameservers = ["8.8.8.8"]
except ImportError:
    pass

# =========================================================================
# === FIREBASE / FIRESTORE (for HTML Admin Panel sync) ===
# =========================================================================

try:
    import firebase_admin
    from firebase_admin import credentials, firestore as fb_firestore
    cred = credentials.Certificate("serviceAccountKey.json")
    firebase_admin.initialize_app(cred)
    fs_db = fb_firestore.client()
    FIRESTORE_AVAILABLE = True
    print("✅ Firestore connected!")
except Exception as e:
    FIRESTORE_AVAILABLE = False
    fs_db = None
    print(f"⚠️  Firestore not connected (HTML panel sync disabled): {e}")

# --- TOKENS & DATABASE ---

MAIN_BOT_TOKEN  = "8781930419:AAGq77Ncf4W4MqkiUXVYirD-dn-cPqbwsL8"
ADMIN_BOT_TOKEN = "7761204812:AAEdKud8GhGNGwub5EnTQfSKAUwmHfRKDVM"
ADMIN_CHAT_ID   = "6656009938"
MONGO_URI       = (
    "mongodb+srv://krishnavishwas011_db_user:OgktWrNR3KGzo2rj"
    "@datacenter.xuicoag.mongodb.net/ai_predictions"
    "?retryWrites=true&w=majority&appName=Datacenter"
)

TUTORIAL_VIDEO_FILE_ID = "BAACAgUAAxkBAAFIwulp-Lir3sxtjDuOIAy1woCpRWXi3QACIiEAArDxwFc7SANDAYWH5zsE"

# ✅ PLAN IMAGES
PLAN_IMAGES = {
    "3days":  "https://i.ibb.co/rKVtVgPL/20260505-064604.jpg",
    "7days":  "https://i.ibb.co/XftYjSRL/20260505-064935.jpg",
    "15days": "https://i.ibb.co/k2sYLkBS/20260505-065128.jpg",
    "30days": "https://i.ibb.co/mFHc4Jc7/20260505-065312.jpg"
}

# ✅ PLAN LABELS  →  days for expiry
PLAN_LABELS = {
    "💳 3 DAYS ₹249":   {"key": "3days",  "label": "3 Days ₹249",  "days": 3},
    "💳 7 DAYS ₹499":   {"key": "7days",  "label": "7 Days ₹499",  "days": 7},
    "💳 15 DAYS ₹999":  {"key": "15days", "label": "15 Days ₹999", "days": 15},
    "💳 30 DAYS ₹1599": {"key": "30days", "label": "30 Days ₹1599","days": 30},
}

# Plan name → days mapping (used during approval)
PLAN_DAYS = {
    "3 Days ₹249":  3,
    "7 Days ₹499":  7,
    "15 Days ₹999": 15,
    "30 Days ₹1599":30,
}

# --- MONGODB SETUP ---

try:
    mongo_client     = MongoClient(MONGO_URI)
    db               = mongo_client["user_database"]
    users_collection    = db["users"]
    settings_collection = db["settings"]
    payments_collection = db["payments"]
    keys_collection     = db["keys"]
    mongo_client.admin.command("ping")
    print("✅ MongoDB connected successfully!")
except Exception as e:
    print(f"❌ MongoDB Error: {e}")
    import sys
    sys.exit(1)

# =========================================================================
# === KEY UTILITY FUNCTIONS ===
# =========================================================================

_SUFFIX_CHARS = string.ascii_uppercase + string.digits

def _generate_suffix(length: int = 4) -> str:
    return "".join(random.choices(_SUFFIX_CHARS, k=length))


def build_unique_key(base_password: str) -> str:
    while True:
        suffix    = _generate_suffix(4)
        final_key = f"{base_password.upper()}#{suffix}"
        if keys_collection.find_one({"key": final_key}) is None:
            return final_key


def get_plan_name_for_firestore(plan_label: str) -> str:
    mapping = {
        "3 Days ₹249":  "Basic Plan",
        "7 Days ₹499":  "Pro Plan",
        "15 Days ₹999": "Advance Plan",
        "30 Days ₹1599":"Turbo Plan",
    }
    return mapping.get(plan_label, "Pro Plan")


def sync_key_to_firestore(key: str, client_name: str, plan_label: str, days: int, user_id: int):
    if not FIRESTORE_AVAILABLE or fs_db is None:
        return
    try:
        expiry_dt   = datetime.utcnow() + timedelta(days=days)
        plan_name   = get_plan_name_for_firestore(plan_label)
        doc_id = key[:10].replace("#", "_")
        fs_db.collection("devices").document(doc_id).set({
            "deviceId":   key,
            "clientName": client_name,
            "planName":   plan_name,
            "active":     True,
            "blocked":    False,
            "expiryDate": expiry_dt.isoformat(),
            "telegramId": user_id,
            "createdAt":  fb_firestore.SERVER_TIMESTAMP,
            "updatedAt":  fb_firestore.SERVER_TIMESTAMP,
        })
        print(f"✅ Key synced to Firestore: {key}")
    except Exception as e:
        print(f"⚠️  Firestore sync failed: {e}")

# =========================================================================
# === DATABASE FUNCTIONS ===
# =========================================================================

def get_user(user_id: int):
    return users_collection.find_one({"user_id": user_id})

def is_user_active(user_id: int) -> bool:
    user = get_user(user_id)
    return user is not None and user.get("status") == "active"

def add_or_update_user(user_id: int, first_name=None, username=None, status="active"):
    data = {"status": status}
    if first_name: data["first_name"] = first_name
    if username:   data["username"]   = username
    user = get_user(user_id)
    if not user:
        data["joined_date"] = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        users_collection.insert_one({"user_id": user_id, **data})
    else:
        users_collection.update_one({"user_id": user_id}, {"$set": data})

def remove_user(user_id: int):
    users_collection.delete_one({"user_id": user_id})

def get_all_users():
    return list(users_collection.find())

def save_user_messages(user_id: int, msg_ids: list):
    users_collection.update_one(
        {"user_id": user_id},
        {"$set": {"bot_message_ids": msg_ids}},
        upsert=True
    )

def get_user_messages(user_id: int) -> list:
    u = get_user(user_id)
    return u.get("bot_message_ids", []) if u else []

def clear_user_messages(user_id: int):
    users_collection.update_one({"user_id": user_id}, {"$set": {"bot_message_ids": []}})

def save_payment(user_id: int, data: dict):
    payments_collection.update_one({"user_id": user_id}, {"$set": data}, upsert=True)

def get_payment(user_id: int):
    return payments_collection.find_one({"user_id": user_id})

def get_payment_state(user_id: int):
    p = get_payment(user_id)
    return p.get("state") if p else None

def save_key_record(user_id: int, key: str, plan: str, days: int, name: str):
    expiry = datetime.utcnow() + timedelta(days=days)
    keys_collection.update_one(
        {"user_id": user_id},
        {"$set": {
            "user_id":    user_id,
            "key":        key,
            "plan":       plan,
            "name":       name,
            "days":       days,
            "expiry":     expiry.strftime("%Y-%m-%d %H:%M:%S"),
            "active":     True,
            "created_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
        }},
        upsert=True
    )

# Enable logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# =========================================================================
# === BOLD CAPS CONVERTER ===
# =========================================================================

def bold_caps(text: str) -> str:
    normal = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    bold   = "𝗔𝗕𝗖𝗗𝗘𝗙𝗚𝗛𝗜𝗝𝗞𝗟𝗠𝗡𝗢𝗣𝗤𝗥𝗦𝗧𝗨𝗩𝗪𝗫𝗬𝗭𝗮𝗯𝗰𝗱𝗲𝗳𝗴𝗵𝗶𝗷𝗸𝗹𝗺𝗻𝗼𝗽𝗾𝗿𝘀𝘁𝘂𝘃𝘄𝘅𝘆𝘇𝟬𝟭𝟮𝟯𝟰𝟱𝟲𝟳𝟴𝟵"
    result = ""
    for ch in text:
        idx = normal.find(ch)
        result += bold[idx] if idx != -1 else ch
    return result

# =========================================================================
# === ANIMATIONS ===
# =========================================================================

ADVANCED_ANIMATIONS = [
    ["🚀 𝗛𝗔𝗖𝗞","🔥 𝗛𝗔𝗖𝗞","⚡ 𝗛𝗔𝗖𝗞","💥 𝗛𝗔𝗖𝗞","💎 𝗛𝗔𝗖𝗞","✨ 𝗛𝗔𝗖𝗞","🌟 𝗛𝗔𝗖𝗞","⏳ 𝗛𝗔𝗖𝗞"],
    ["▏ 𝗛𝗔𝗖𝗞","▎ 𝗛𝗔𝗖𝗞","▍ 𝗛𝗔𝗖𝗞","▌ 𝗛𝗔𝗖𝗞","▋ 𝗛𝗔𝗖𝗞","▊ 𝗛𝗔𝗖𝗞","▉ 𝗛𝗔𝗖𝗞","█ 𝗛𝗔𝗖𝗞"],
    ["𝗛𝗔𝗖𝗞 ⭕","𝗛𝗔𝗖𝗞 ⭕⭕","𝗛𝗔𝗖𝗞 ⭕⭕⭕","𝗛𝗔𝗖𝗞 ⭕⭕⭕⭕","𝗛𝗔𝗖𝗞 ⭕⭕⭕⭕⭕","𝗛𝗔𝗖𝗞 ⭕⭕⭕⭕","𝗛𝗔𝗖𝗞 ⭕⭕⭕","𝗛𝗔𝗖𝗞 ⭕⭕"],
    ["⠋ 𝗛𝗔𝗖𝗞","⠙ 𝗛𝗔𝗖𝗞","⠹ 𝗛𝗔𝗖𝗞","⠸ 𝗛𝗔𝗖𝗞","⠼ 𝗛𝗔𝗖𝗞","⠴ 𝗛𝗔𝗖𝗞","⠦ 𝗛𝗔𝗖𝗞","⠧ 𝗛𝗔𝗖𝗞"],
    ["𝗛𝗔𝗖𝗞 ⬇️","𝗛𝗔𝗖𝗞 ↘️","𝗛𝗔𝗖𝗞 ➡️","𝗛𝗔𝗖𝗞 ↗️","𝗛𝗔𝗖𝗞 ⬆️","𝗛𝗔𝗖𝗞 ↖️","𝗛𝗔𝗖𝗞 ⬅️","𝗛𝗔𝗖𝗞 ↙️"],
    ["╔ 𝗛𝗔𝗖𝗞 ╗","║ 𝗛𝗔𝗖𝗞 ║","╚ 𝗛𝗔𝗖𝗞 ╝","╭ 𝗛𝗔𝗖𝗞 ╮","╰ 𝗛𝗔𝗖𝗞 ╯","┌ 𝗛𝗔𝗖𝗞 ┐","└ 𝗛𝗔𝗖𝗞 ┘","├ 𝗛𝗔𝗖𝗞 ┤"],
]

# =========================================================================
# === KEYBOARDS ===
# =========================================================================

UNVERIFIED_KEYBOARD = ReplyKeyboardMarkup(
    [[KeyboardButton("✅ Verify Account")]],
    resize_keyboard=True, one_time_keyboard=True
)

VERIFIED_KEYBOARD = ReplyKeyboardMarkup(
    [
        [KeyboardButton("🚀 𝗛𝗔𝗖𝗞"),              KeyboardButton("📞 𝗖𝗢𝗡𝗧𝗔𝗖𝗧")],
        [KeyboardButton("📹 𝗛𝗢𝗪 𝗧𝗢 𝗨𝗦𝗘")],
        [KeyboardButton("🔑 𝗞𝗘𝗬 𝗔𝗖𝗧𝗜𝗩𝗔𝗧𝗘 🔑")]
    ],
    resize_keyboard=True
)

PREMIUM_KEYBOARD = ReplyKeyboardMarkup(
    [
        [KeyboardButton("💳 3 DAYS ₹249"),  KeyboardButton("💳 7 DAYS ₹499")],
        [KeyboardButton("💳 15 DAYS ₹999"), KeyboardButton("💳 30 DAYS ₹1599")],
        [KeyboardButton("⬅️ BACK")]
    ],
    resize_keyboard=True
)

CONFIRM_KEYBOARD = ReplyKeyboardMarkup(
    [[KeyboardButton("✅ CONFIRM")]],
    resize_keyboard=True
)

# =========================================================================
# === HELPERS ===
# =========================================================================

async def delete_all_user_messages(bot: Bot, chat_id: int, user_id: int):
    msg_ids = get_user_messages(user_id)
    for mid in msg_ids:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=mid)
            await asyncio.sleep(0.1)
        except Exception:
            pass
    clear_user_messages(user_id)

def track_message(user_id: int, message_id: int):
    existing = get_user_messages(user_id)
    existing.append(message_id)
    if len(existing) > 50:
        existing = existing[-50:]
    save_user_messages(user_id, existing)

# =========================================================================
# === ANIMATION FUNCTIONS ===
# =========================================================================

async def animate_hack_button_advanced(
    message, deleted_flag: list, bot: Bot, chat_id: int, animation_style: int = 0
):
    animation_sequence = ADVANCED_ANIMATIONS[animation_style % len(ADVANCED_ANIMATIONS)]
    frame_index  = 0
    update_count = 0

    while not deleted_flag[0]:
        style = animation_sequence[frame_index % len(animation_sequence)]
        try:
            markup = InlineKeyboardMarkup([[
                InlineKeyboardButton(style, web_app=WebAppInfo(url="https://novaxbyak0111.vercel.app"))
            ]])
            await bot.edit_message_reply_markup(
                chat_id=chat_id, message_id=message.message_id, reply_markup=markup
            )
            update_count += 1
        except asyncio.CancelledError:
            break
        except Exception as e:
            if "not modified" not in str(e).lower():
                break
        frame_index += 1
        await asyncio.sleep(0.8)

    logger.info(f"✅ Animation done: {update_count} frames")


async def hack_auto_cleanup(
    bot: Bot, chat_id: int, msg_id: int,
    deleted_flag: list, anim_task: asyncio.Task, delay: int = 30
):
    await asyncio.sleep(delay)
    deleted_flag[0] = True
    anim_task.cancel()
    try:
        await anim_task
    except asyncio.CancelledError:
        pass
    try:
        await bot.delete_message(chat_id=chat_id, message_id=msg_id)
    except Exception as e:
        logger.info(f"Could not delete hack message: {e}")

# =========================================================================
# === USER BOT HANDLERS ===
# =========================================================================

async def main_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user      = update.effective_user
    chat_id   = update.effective_chat.id
    existing  = get_user(user.id)
    cur_status= existing.get("status", "inactive") if existing else "inactive"

    if not existing:
        add_or_update_user(user.id, user.first_name, user.username, status="inactive")
        logger.info(f"🆕 New user auto-saved: {user.id} | {user.first_name} | @{user.username}")
    else:
        add_or_update_user(user.id, user.first_name, user.username, status=cur_status)
        logger.info(f"🔄 Existing user updated: {user.id} | {user.first_name}")

    user_name = user.first_name if user.first_name else "User"
    bold_name = bold_caps(user_name)

    welcome_text = (
        f"𝐖ᴇʟᴄᴏᴍᴇ ➠ {bold_name}\n"
        "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
        "𝐃ʀᴀɢᴏ 𝐏ʀᴇᴅɪᴄᴛᴏʀ ꪜ1.4\n\n"
        "• ᴀᴅᴠᴀɴᴄᴇ ᴀɪ ᴘʀᴇᴅɪᴄᴛɪᴏɴ sʏsᴛᴇᴍ\n"
        "• ʀᴇᴀʟ ᴛɪᴍᴇ ᴅᴀᴛᴀ ᴀɪ ᴀɴᴀʟʏsɪs ᴘʀᴇᴅɪᴄᴛᴏʀ\n"
        "• 24x7 sᴜᴘᴘᴏʀᴛ"
    )

    if is_user_active(user.id):
        sent = await update.message.reply_photo(
            photo="https://i.ibb.co/7tjj5yHL/20260423-090233.jpg",
            caption=welcome_text,
            reply_markup=VERIFIED_KEYBOARD
        )
    else:
        sent = await update.message.reply_photo(
            photo="https://i.ibb.co/7tjj5yHL/20260423-090233.jpg",
            caption=welcome_text + "\n\n👇 ᴠᴇʀɪғʏ ʏᴏᴜʀ ᴀᴄᴄᴏᴜɴᴛ ʙᴇʟᴏᴡ",
            reply_markup=UNVERIFIED_KEYBOARD
        )
    track_message(user.id, sent.message_id)


async def main_text_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text    = update.message.text
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    bot     = context.bot

    track_message(user_id, update.message.message_id)

    # =========================================================================
    # PAYMENT FLOW - STATE MACHINE
    # =========================================================================

    payment_state = get_payment_state(user_id)

    # ── STATE: waiting_utr ───────────────────────────────────────────────────
    if payment_state == "waiting_utr":
        if text == "⬅️ BACK":
            payments_collection.delete_one({"user_id": user_id})
            sent = await bot.send_message(chat_id, "❌ Payment cancelled.", reply_markup=PREMIUM_KEYBOARD)
            track_message(user_id, sent.message_id)
            return

        utr = text.strip()
        if not utr.isdigit() or len(utr) != 12:
            err = await bot.send_message(
                chat_id,
                "❌ 𝗜𝗻𝘃𝗮𝗹𝗶𝗱 𝗨𝗧𝗥!\n\n📋 𝗣𝗮𝘀𝘁𝗲 𝗬𝗼𝘂𝗿 𝗨𝗧𝗥 𝗛𝗲𝗿𝗲 👇"
            )
            track_message(user_id, err.message_id)
            return

        save_payment(user_id, {
            "user_id":  user_id,
            "utr":      utr,
            "state":    "waiting_password",
            "plan":     get_payment(user_id).get("plan", ""),
            "name":     update.effective_user.first_name or "User",
            "date":     datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        })

        sent = await bot.send_message(
            chat_id,
            "✅ UTR Received!\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "🔐 𝗣𝗟𝗘𝗔𝗦𝗘 𝗠𝗔𝗞𝗘 𝗬𝗢𝗨𝗥 𝗣𝗔𝗦𝗦𝗪𝗢𝗥𝗗\n\n"
            "Example: 𝗦𝗨𝗥𝗔𝗝𝟴𝟱𝟳\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "👇 Type your password below:"
        )
        track_message(user_id, sent.message_id)
        return

    # ── STATE: waiting_password ──────────────────────────────────────────────
    if payment_state == "waiting_password":
        if text == "⬅️ BACK":
            payments_collection.delete_one({"user_id": user_id})
            sent = await bot.send_message(chat_id, "❌ Payment cancelled.", reply_markup=PREMIUM_KEYBOARD)
            track_message(user_id, sent.message_id)
            return

        password = text.strip()
        p        = get_payment(user_id)

        save_payment(user_id, {
            "user_id":  user_id,
            "utr":      p.get("utr", ""),
            "plan":     p.get("plan", ""),
            "name":     update.effective_user.first_name or "User",
            "date":     p.get("date", datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")),
            "password": password,
            "state":    "waiting_confirm"
        })

        sent = await bot.send_message(
            chat_id,
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔑 𝗬𝗼𝘂𝗿 𝗣𝗮𝘀𝘀𝘄𝗼𝗿𝗱: `{password}`\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "✅ Click CONFIRM to submit your payment request.",
            reply_markup=CONFIRM_KEYBOARD,
            parse_mode="Markdown"
        )
        track_message(user_id, sent.message_id)
        return

    # ── STATE: waiting_confirm ───────────────────────────────────────────────
    if payment_state == "waiting_confirm" and text == "✅ CONFIRM":
        p = get_payment(user_id)
        if not p:
            await bot.send_message(chat_id, "❌ Error! Please try again.", reply_markup=VERIFIED_KEYBOARD)
            return

        user_name = p.get("name", "User")
        plan      = p.get("plan", "N/A")
        date      = p.get("date", "N/A")
        password  = p.get("password", "N/A")
        utr       = p.get("utr", "N/A")

        admin_text = (
            "💰 𝗡𝗘𝗪 𝗣𝗔𝗬𝗠𝗘𝗡𝗧 𝗥𝗘𝗤𝗨𝗘𝗦𝗧\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 𝗡𝗔𝗠𝗘  : {user_name}\n"
            f"📦 𝗣𝗟𝗔𝗡  : {plan}\n"
            f"📅 𝗗𝗔𝗧𝗘  : {date}\n"
            f"🔢 𝗨𝗧𝗥   : `{utr}`\n"
            f"🔑 𝗕𝗔𝗦𝗘 𝗞𝗘𝗬 : `{password}`\n"
            "━━━━━━━━━━━━━━━━━━━━━━"
        )

        admin_inline = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ APPROVE", callback_data=f"approve_{user_id}"),
            InlineKeyboardButton("❌ REJECT",  callback_data=f"reject_{user_id}")
        ]])

        try:
            await Bot(ADMIN_BOT_TOKEN).send_message(
                chat_id=ADMIN_CHAT_ID,
                text=admin_text,
                reply_markup=admin_inline,
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.error(f"Admin message error: {e}")

        save_payment(user_id, {**p, "state": "submitted"})

        await delete_all_user_messages(bot, chat_id, user_id)

        welcome_caption = (
            f"𝐖ᴇʟᴄᴏᴍᴇ ➠ {bold_caps(user_name)}\n"
            "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
            "𝐃ʀᴀɢᴏ 𝐏ʀᴇᴅɪᴄᴛᴏʀ ꪜ1.4\n\n"
            f"🔑 𝗕𝗔𝗦𝗘 𝗞𝗘𝗬 : `{password}`\n\n"
            "⏳ 𝗣𝗮𝘆𝗺𝗲𝗻𝘁 𝗿𝗲𝗾𝘂𝗲𝘀𝘁 𝘀𝘂𝗯𝗺𝗶𝘁𝘁𝗲𝗱!\n"
            "Please wait for admin approval. 🙏"
        )

        sent = await bot.send_photo(
            chat_id=chat_id,
            photo="https://i.ibb.co/7tjj5yHL/20260423-090233.jpg",
            caption=welcome_caption,
            reply_markup=VERIFIED_KEYBOARD,
            parse_mode="Markdown"
        )
        track_message(user_id, sent.message_id)
        return

    # =========================================================================
    # NORMAL BUTTON HANDLERS
    # =========================================================================

    # ── Verify Account ────────────────────────────────────────────────────────
    if text == "✅ Verify Account":
        loading_msg = await update.message.reply_text("⏳ ᴡᴀɪᴛ...")
        track_message(user_id, loading_msg.message_id)
        await asyncio.sleep(1.5)

        if is_user_active(user_id):
            await delete_all_user_messages(bot, chat_id, user_id)
            user_name = update.effective_user.first_name or "User"
            welcome_text = (
                f"𝐖ᴇʟᴄᴏᴍᴇ ➠ {bold_caps(user_name)}\n"
                "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
                "𝐃ʀᴀɢᴏ 𝐏ʀᴇᴅɪᴄᴛᴏʀ ꪜ1.4\n\n"
                "• ᴀᴅᴠᴀɴᴄᴇ ᴀɪ ᴘʀᴇᴅɪᴄᴛɪᴏɴ sʏsᴛᴇᴍ\n"
                "• ʀᴇᴀʟ ᴛɪᴍᴇ ᴅᴀᴛᴀ ᴀɪ ᴀɴᴀʟʏsɪs ᴘʀᴇᴅɪᴄᴛᴏʀ\n"
                "• 24x7 sᴜᴘᴘᴏʀᴛ"
            )
            sent = await bot.send_photo(
                chat_id=chat_id,
                photo="https://i.ibb.co/7tjj5yHL/20260423-090233.jpg",
                caption=welcome_text,
                reply_markup=VERIFIED_KEYBOARD
            )
            track_message(user_id, sent.message_id)
        else:
            try:
                await loading_msg.delete()
            except Exception:
                pass
            err_sent = await bot.send_message(
                chat_id,
                "𝐘ᴏᴜʀ 𝐀ᴄᴄᴏᴜɴᴛ ɪs ɴᴏᴛ ᴠᴇʀɪғɪᴇᴅ ❌\n\n"
                "ᴅᴍ ғᴏʀ ᴠᴇʀɪғɪᴄᴀᴛɪᴏɴ : @xx_drago",
                reply_markup=UNVERIFIED_KEYBOARD
            )
            track_message(user_id, err_sent.message_id)

    # ── HACK Button ───────────────────────────────────────────────────────────
    elif text == "🚀 𝗛𝗔𝗖𝗞":
        if not is_user_active(user_id):
            err = await update.message.reply_text(
                "𝐘ᴏᴜʀ 𝐀ᴄᴄᴏᴜɴᴛ ɪs ɴᴏᴛ ᴠᴇʀɪғɪᴇᴅ ❌\n\nᴅᴍ ғᴏʀ ᴠᴇʀɪғɪᴄᴀᴛɪᴏɴ : @xx_drago",
                reply_markup=UNVERIFIED_KEYBOARD
            )
            track_message(user_id, err.message_id)
            return

        hack_text    = "𝗖𝗟𝗜𝗖𝗞 𝗛𝗘𝗥𝗘 𝗛𝗔𝗖𝗞 𝗕𝗨𝗧𝗧𝗢𝗡 𝗧𝗢 𝗦𝗧𝗔𝗥𝗧 𝗣𝗥𝗘𝗗𝗜𝗖𝗧𝗢𝗥 👇"
        first_markup = InlineKeyboardMarkup([[
            InlineKeyboardButton(ADVANCED_ANIMATIONS[0][0], web_app=WebAppInfo(url="https://novaxbyak0111.vercel.app"))
        ]])

        msg = await bot.send_message(chat_id=chat_id, text=hack_text, reply_markup=first_markup)
        track_message(user_id, msg.message_id)

        random_animation = user_id % 6
        deleted_flag     = [False]

        anim_task = asyncio.create_task(
            animate_hack_button_advanced(msg, deleted_flag, bot, chat_id, random_animation)
        )
        asyncio.create_task(
            hack_auto_cleanup(bot, chat_id, msg.message_id, deleted_flag, anim_task, delay=30)
        )
        logger.info(f"🎬 Animation Style {random_animation + 1} for user {user_id}")
        return

    # ── CONTACT Button ────────────────────────────────────────────────────────
    elif text == "📞 𝗖𝗢𝗡𝗧𝗔𝗖𝗧":
        if not is_user_active(user_id):
            err = await update.message.reply_text(
                "𝐘ᴏᴜʀ 𝐀ᴄᴄᴏᴜɴᴛ ɪs ɴᴏᴛ ᴠᴇʀɪғɪᴇᴅ ❌\n\nᴅᴍ ғᴏʀ ᴠᴇʀɪғɪᴄᴀᴛɪᴏɴ : @xx_drago",
                reply_markup=UNVERIFIED_KEYBOARD
            )
            track_message(user_id, err.message_id)
            return
        sent = await update.message.reply_text("𝗗𝗠  →  @xx_drago", reply_markup=VERIFIED_KEYBOARD)
        track_message(user_id, sent.message_id)

    # ── HOW TO USE Button ─────────────────────────────────────────────────────
    elif text == "📹 𝗛𝗢𝗪 𝗧𝗢 𝗨𝗦𝗘":
        if not is_user_active(user_id):
            err = await update.message.reply_text(
                "𝐘ᴏᴜʀ 𝐀ᴄᴄᴏᴜɴᴛ ɪs ɴᴏᴛ ᴠᴇʀɪғɪᴇᴅ ❌\n\nᴅᴍ ғᴏʀ ᴠᴇʀɪғɪᴄᴀᴛɪᴏɴ : @xx_drago",
                reply_markup=UNVERIFIED_KEYBOARD
            )
            track_message(user_id, err.message_id)
            return

        loading = await update.message.reply_text("⏳ ᴠɪᴅᴇᴏ ʟᴏᴀᴅ ʜᴏ ʀʜᴀ ʜᴀɪ...")
        track_message(user_id, loading.message_id)
        await asyncio.sleep(1)
        try:
            await loading.delete()
        except Exception:
            pass
        try:
            sent = await bot.send_video(chat_id=chat_id, video=TUTORIAL_VIDEO_FILE_ID, caption="")
            track_message(user_id, sent.message_id)
        except Exception as e:
            error_msg = await update.message.reply_text(
                f"❌ Video Error!\n\n{str(e)[:80]}", reply_markup=VERIFIED_KEYBOARD
            )
            track_message(user_id, error_msg.message_id)

    # ── KEY ACTIVATE Button ───────────────────────────────────────────────────
    elif text == "🔑 𝗞𝗘𝗬 𝗔𝗖𝗧𝗜𝗩𝗔𝗧𝗘 🔑":
        if not is_user_active(user_id):
            err = await update.message.reply_text(
                "𝐘ᴏᴜʀ 𝐀ᴄᴄᴏᴜɴᴛ ɪs ɴᴏᴛ ᴠᴇʀɪғɪᴇᴅ ❌\n\nᴅᴍ ғᴏʀ ᴠᴇʀɪғɪᴄᴀᴛɪᴏɴ : @xx_drago",
                reply_markup=UNVERIFIED_KEYBOARD
            )
            track_message(user_id, err.message_id)
            return

        premium_text = (
            "👑 𝐃𝐑𝐀𝐆𝐎 𝐏𝐑𝐄𝐌𝐈𝐔𝐌 🔓\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "✨ 𝐀𝐔𝐍𝐋𝐈𝐌𝐈𝐓𝐄𝐃 𝐀𝐂𝐂𝐄𝐒𝐒\n"
            "✨ 𝐀𝐋𝐋 𝐅𝐄𝐀𝐓𝐔𝐑𝐄𝐒 𝐔𝐍𝐋𝐎𝐂𝐊𝐄𝐃\n"
            "✨ 𝟐𝟒/𝟕 𝐒𝐔𝐏𝐏𝐎𝐑𝐓\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "💳 Select Your Plan:"
        )
        sent = await bot.send_message(chat_id, premium_text, reply_markup=PREMIUM_KEYBOARD)
        track_message(user_id, sent.message_id)

    # ── Premium Plan Buttons - PAYMENT FLOW START ─────────────────────────────
    elif text in PLAN_LABELS:
        plan_info  = PLAN_LABELS[text]
        plan_key   = plan_info["key"]
        plan_label = plan_info["label"]

        img = await bot.send_photo(chat_id=chat_id, photo=PLAN_IMAGES[plan_key])
        track_message(user_id, img.message_id)

        pay_msg = await bot.send_message(
            chat_id,
            "━━━━━━━━━━━━━━━\n💰 𝗠𝗮𝗸𝗲 𝗣𝗮𝘆𝗺𝗲𝗻𝘁\n━━━━━━━━━━━━━━━"
        )
        track_message(user_id, pay_msg.message_id)

        utr_msg = await bot.send_message(chat_id, "📋 𝗣𝗮𝘀𝘁𝗲 𝗬𝗼𝘂𝗿 𝗨𝗧𝗥 𝗛𝗲𝗿𝗲 👇")
        track_message(user_id, utr_msg.message_id)

        save_payment(user_id, {
            "user_id": user_id,
            "plan":    plan_label,
            "name":    update.effective_user.first_name or "User",
            "date":    datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
            "state":   "waiting_utr"
        })

    # ── BACK Button ───────────────────────────────────────────────────────────
    elif text == "⬅️ BACK":
        payments_collection.delete_one({"user_id": user_id})
        welcome_text = (
            f"𝐖ᴇʟᴄᴏᴍᴇ ➠ {update.effective_user.first_name}\n"
            "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
            "𝐃ʀᴀɢᴏ 𝐏ʀᴇᴅɪᴄᴛᴏʀ ꪜ1.4\n\n"
            "• ᴀᴅᴠᴀɴᴄᴇ ᴀɪ ᴘʀᴇᴅɪᴄᴛɪᴏɴ sʏsᴛᴇᴍ\n"
            "• ʀᴇᴀʟ ᴛɪᴍᴇ ᴅᴀᴛᴀ ᴀɪ ᴀɴᴀʟʏsɪs ᴘʀᴇᴅɪᴄᴛᴏʀ\n"
            "• 24x7 sᴜᴘᴘᴏʀᴛ"
        )
        sent = await bot.send_photo(
            chat_id=chat_id,
            photo="https://i.ibb.co/7tjj5yHL/20260423-090233.jpg",
            caption=welcome_text,
            reply_markup=VERIFIED_KEYBOARD
        )
        track_message(user_id, sent.message_id)

# =========================================================================
# === ADMIN CALLBACK - APPROVE / REJECT ===
# =========================================================================

async def admin_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    # ── APPROVE ──────────────────────────────────────────────────────────────
    if data.startswith("approve_"):
        target_user_id = int(data.split("_")[1])
        p = payments_collection.find_one({"user_id": target_user_id})

        if not p:
            await query.edit_message_text("❌ Payment record not found.")
            return

        base_password = p.get("password", "USER")
        user_name     = p.get("name", "User")
        plan_label    = p.get("plan", "7 Days ₹499")

        final_key = build_unique_key(base_password)
        days = PLAN_DAYS.get(plan_label, 7)

        save_key_record(target_user_id, final_key, plan_label, days, user_name)
        sync_key_to_firestore(final_key, user_name, plan_label, days, target_user_id)

        main_bot = Bot(MAIN_BOT_TOKEN)

        await delete_all_user_messages(main_bot, target_user_id, target_user_id)

        expiry_date = (datetime.utcnow() + timedelta(days=days)).strftime("%d %b %Y")
        approved_caption = (
            f"𝐖ᴇʟᴄᴏᴍᴇ ➠ {bold_caps(user_name)}\n"
            "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
            "𝐃ʀᴀɢᴏ 𝐏ʀᴇᴅɪᴄᴛᴏʀ ꪜ1.4\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "✅ 𝗞𝗘𝗬 𝗛𝗔𝗦 𝗕𝗘𝗘𝗡 𝗩𝗘𝗥𝗜𝗙𝗜𝗘𝗗\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🔑 𝗬𝗼𝘂𝗿 𝗞𝗲𝘆 : `{final_key}`\n\n"
            f"📦 𝗣𝗹𝗮𝗻    : {plan_label}\n"
            f"📅 𝗘𝘅𝗽𝗶𝗿𝘆  : {expiry_date}\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🎉 𝐖𝐄𝐋𝐂𝐎𝐌𝐄 𝐓𝐎 𝐃𝐑𝐀𝐆𝐎 𝐏𝐑𝐄𝐃𝐈𝐂𝐓𝐎𝐑\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "⚠️ 𝗗𝗼 𝗻𝗼𝘁 𝘀𝗵𝗮𝗿𝗲 𝘆𝗼𝘂𝗿 𝗸𝗲𝘆 𝘄𝗶𝘁𝗵 𝗮𝗻𝘆𝗼𝗻𝗲!"
        )

        try:
            sent = await main_bot.send_photo(
                chat_id=target_user_id,
                photo="https://i.ibb.co/7tjj5yHL/20260423-090233.jpg",
                caption=approved_caption,
                reply_markup=VERIFIED_KEYBOARD,
                parse_mode="Markdown"
            )
            track_message(target_user_id, sent.message_id)

            await main_bot.pin_chat_message(
                chat_id=target_user_id,
                message_id=sent.message_id,
                disable_notification=True
            )
            logger.info(f"📌 Key message pinned for user {target_user_id}")

        except Exception as e:
            logger.error(f"Approve send/pin error: {e}")

        try:
            await query.edit_message_text(
                text=(
                    query.message.text
                    + f"\n\n✅ 𝗔𝗣𝗣𝗥𝗢𝗩𝗘𝗗\n"
                    f"🔑 Key: `{final_key}`\n"
                    f"📅 Expiry: {expiry_date}"
                ),
                parse_mode="Markdown"
            )
        except Exception:
            pass

        payments_collection.delete_one({"user_id": target_user_id})

    # ── REJECT ────────────────────────────────────────────────────────────────
    elif data.startswith("reject_"):
        target_user_id = int(data.split("_")[1])
        main_bot = Bot(MAIN_BOT_TOKEN)

        try:
            sent = await main_bot.send_message(
                chat_id=target_user_id,
                text=(
                    "━━━━━━━━━━━━━━━━━━━━━━\n"
                    "❌ 𝗔𝗽𝗸𝗮 𝗥𝗲𝗾𝘂𝗲𝘀𝘁 𝗥𝗲𝗷𝗲𝗰𝘁 𝗛𝗼 𝗚𝘆𝗮 𝗛𝗮𝗶\n"
                    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
                    "𝗖𝗢𝗡𝗧𝗔𝗖𝗧 → @xx_drago"
                ),
                reply_markup=VERIFIED_KEYBOARD
            )
            track_message(target_user_id, sent.message_id)
        except Exception as e:
            logger.error(f"Reject send error: {e}")

        try:
            await query.edit_message_text(
                text=query.message.text + "\n\n❌ 𝗥𝗘𝗝𝗘𝗖𝗧𝗘𝗗",
                parse_mode="Markdown"
            )
        except Exception:
            pass

        payments_collection.delete_one({"user_id": target_user_id})

# =========================================================================
# === ADMIN BOT KEYBOARDS ===
# =========================================================================

ADMIN_KEYBOARD = ReplyKeyboardMarkup(
    [
        [KeyboardButton("➕ ADD USER")],
        [KeyboardButton("⚙️ MANAGE USER")],
        [KeyboardButton("👥 ALL USER LIST")],
        [KeyboardButton("📢 BROADCAST")]
    ],
    resize_keyboard=True
)

MANAGE_KEYBOARD = ReplyKeyboardMarkup(
    [
        [KeyboardButton("❌ REMOVE USER")],
        [KeyboardButton("⬅️ BACK")]
    ],
    resize_keyboard=True
)

# =========================================================================
# === ADMIN BOT HANDLERS ===
# =========================================================================

async def admin_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if str(update.effective_user.id) != ADMIN_CHAT_ID:
        return
    context.user_data.clear()
    await update.message.reply_text("👨‍💻 Admin Panel\n\nSelect an option:", reply_markup=ADMIN_KEYBOARD)

async def admin_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if str(update.effective_user.id) != ADMIN_CHAT_ID:
        return

    text  = update.message.text
    state = context.user_data.get("state")

    if text == "⬅️ BACK":
        context.user_data.clear()
        await update.message.reply_text("👨‍💻 Admin Panel", reply_markup=ADMIN_KEYBOARD)
        return

    if text == "❌ REMOVE USER":
        target = context.user_data.get("manage_target")
        if target:
            remove_user(target)
            context.user_data.clear()
            await update.message.reply_text(f"✅ User {target} Removed!", reply_markup=ADMIN_KEYBOARD)
        else:
            context.user_data.clear()
            await update.message.reply_text("❌ No user selected.", reply_markup=ADMIN_KEYBOARD)
        return

    if text == "📢 BROADCAST":
        context.user_data.clear()
        context.user_data["state"] = "broadcast_msg"
        await update.message.reply_text(
            "📢 𝗕𝗥𝗢𝗔𝗗𝗖𝗔𝗦𝗧 𝗠𝗘𝗦𝗦𝗔𝗚𝗘\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "✏️ Jo message bhejni hai type karo:\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "⬅️ BACK likhkar cancel kar sakte ho."
        )
        return

    if state == "broadcast_msg":
        broadcast_text = text.strip()
        all_users      = get_all_users()
        main_bot       = Bot(MAIN_BOT_TOKEN)

        success_count = 0
        fail_count    = 0
        blocked_count = 0

        prog_msg = await update.message.reply_text(
            f"📤 Broadcast shuru ho raha hai...\n👥 Total users: {len(all_users)}"
        )

        for u in all_users:
            uid = u.get("user_id")
            if not uid:
                continue
            try:
                await main_bot.send_message(
                    chat_id=uid,
                    text=(
                        "📢 𝗗𝗥𝗔𝗚𝗢 𝗣𝗥𝗘𝗗𝗜𝗖𝗧𝗢𝗥\n"
                        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"{broadcast_text}\n\n"
                        "━━━━━━━━━━━━━━━━━━━━━━"
                    )
                )
                success_count += 1
            except Exception as e:
                err_str = str(e).lower()
                if "blocked" in err_str or "deactivated" in err_str or "not found" in err_str:
                    blocked_count += 1
                else:
                    fail_count += 1
            await asyncio.sleep(0.05)

        try:
            await prog_msg.edit_text(
                f"✅ 𝗕𝗥𝗢𝗔𝗗𝗖𝗔𝗦𝗧 𝗖𝗢𝗠𝗣𝗟𝗘𝗧𝗘\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"👥 Total Users   : {len(all_users)}\n"
                f"✅ Success        : {success_count}\n"
                f"🚫 Blocked/Left  : {blocked_count}\n"
                f"❌ Failed         : {fail_count}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━"
            )
        except Exception:
            pass

        context.user_data.clear()
        await update.message.reply_text("👨‍💻 Admin Panel", reply_markup=ADMIN_KEYBOARD)
        return

    if text == "➕ ADD USER":
        context.user_data.clear()
        context.user_data["state"] = "add_id"
        await update.message.reply_text("🆔 Enter User ID:")
        return

    if text == "⚙️ MANAGE USER":
        context.user_data.clear()
        context.user_data["state"] = "manage_id"
        await update.message.reply_text("🆔 Enter User ID:")
        return

    if text == "👥 ALL USER LIST":
        context.user_data.clear()
        users = get_all_users()
        if not users:
            await update.message.reply_text("❌ No users.", reply_markup=ADMIN_KEYBOARD)
            return
        msg = "👥 All Users:\n\n"
        for i, u in enumerate(users):
            icon = "✅" if u.get("status") == "active" else "❌"
            name = u.get("first_name", "N/A")
            msg += f"{i+1}. {icon} {u['user_id']} - {name}\n"
        await update.message.reply_text(msg, reply_markup=ADMIN_KEYBOARD)
        return

    if state == "add_id":
        if text and text.strip().isdigit():
            uid = int(text.strip())
            add_or_update_user(uid, status="active")
            context.user_data.clear()
            await update.message.reply_text(f"✅ User {uid} Activated!", reply_markup=ADMIN_KEYBOARD)
            try:
                await Bot(MAIN_BOT_TOKEN).send_message(uid, "🎉 Account activated!")
            except Exception:
                pass
        else:
            context.user_data.clear()
            await update.message.reply_text("❌ Invalid!", reply_markup=ADMIN_KEYBOARD)
        return

    if state == "manage_id":
        if text and text.strip().isdigit():
            uid = int(text.strip())
            u   = get_user(uid)
            if u:
                context.user_data["manage_target"] = u["user_id"]
                context.user_data["state"]         = "manage_action"
                icon = "✅" if u.get("status") == "active" else "❌"
                await update.message.reply_text(
                    f"User: {u.get('first_name')} {icon}",
                    reply_markup=MANAGE_KEYBOARD
                )
            else:
                context.user_data.clear()
                await update.message.reply_text("❌ User not found.", reply_markup=ADMIN_KEYBOARD)
        else:
            context.user_data.clear()
            await update.message.reply_text("❌ Invalid!", reply_markup=ADMIN_KEYBOARD)
        return

# =========================================================================
# === RUN BOTH BOTS ===
# =========================================================================

async def run_bots():
    main_app  = Application.builder().token(MAIN_BOT_TOKEN).build()
    admin_app = Application.builder().token(ADMIN_BOT_TOKEN).build()

    main_app.add_handler(CommandHandler("start", main_start))
    main_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, main_text_messages))

    admin_app.add_handler(CommandHandler("start", admin_start))
    admin_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, admin_messages))

    # ✅ Admin callback - APPROVE/REJECT
    admin_app.add_handler(CallbackQueryHandler(admin_callback_handler))

    await main_app.initialize()
    await admin_app.initialize()
    await main_app.start()
    await admin_app.start()

    print("🤖 Both bots running!")
    print("✅ Payment Flow       - ACTIVE")
    print("✅ Approve/Reject     - ACTIVE")
    print("✅ Unique Key Gen     - ACTIVE  (PASSWORD#XXXX format)")
    print("✅ Key Pin on Approve - ACTIVE")
    print("✅ MongoDB Keys DB    - ACTIVE")
    print("✅ Auto User Save     - ACTIVE  (har /start pe DB me save)")
    print("✅ Broadcast Feature  - ACTIVE  (Admin → 📢 BROADCAST)")
    print("✅ Firestore Sync     - " + ("ACTIVE" if FIRESTORE_AVAILABLE else "DISABLED (add serviceAccountKey.json)"))

    await asyncio.gather(
        main_app.updater.start_polling(allowed_updates=Update.ALL_TYPES),
        admin_app.updater.start_polling(allowed_updates=Update.ALL_TYPES)
    )

    await asyncio.Event().wait()

if __name__ == "__main__":
    try:
        import nest_asyncio
        nest_asyncio.apply()
    except Exception:
        pass
    asyncio.run(run_bots())