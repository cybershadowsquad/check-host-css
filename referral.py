"""Channel join gate + refer / point system."""
import logging
import sqlite3
from contextlib import closing

from aiogram import F, types
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

logger = logging.getLogger(__name__)

JOIN_BONUS = 10   # চ্যানেলে জয়েন করলে (একবার)
REF_BONUS = 5     # প্রতি সফল রেফারে
HOST_COST = 5     # প্রতি বট হোস্ট
MAX_POINTS = 10**12

DB_PATH = None
BOT = None
CHANNEL_LINK = ''
CHANNEL_CHAT = None
ADMINS = set()
BANNED = set()
KNOWN_USERS = set()
MAIN_KEYBOARD = None


def _conn():
    return sqlite3.connect(DB_PATH, timeout=10)


def get_points(uid):
    with closing(_conn()) as c:
        row = c.execute('SELECT points FROM points WHERE user_id=?', (uid,)).fetchone()
    return row[0] if row else 0


def ref_count(uid):
    with closing(_conn()) as c:
        return c.execute('SELECT COUNT(*) FROM points WHERE referrer=? AND joined=1', (uid,)).fetchone()[0]


def add_points(uid, amount):
    """Admin give/remove points. Balance কখনো 0 এর নিচে যাবে না।"""
    amount = max(-MAX_POINTS, min(MAX_POINTS, amount))
    with closing(_conn()) as c, c:
        c.execute('INSERT OR IGNORE INTO points (user_id) VALUES (?)', (uid,))
        c.execute('UPDATE points SET points=MIN(?, MAX(0, points+?)) WHERE user_id=?', (MAX_POINTS, amount, uid))
    return get_points(uid)


def register(uid, referrer=None):
    """প্রথমবার আসা ইউজার সেভ করে। শুধু একদম নতুন ইউজারই রেফার হিসেবে গণ্য।"""
    if uid in KNOWN_USERS or referrer == uid:
        referrer = None
    with closing(_conn()) as c, c:
        if referrer and not c.execute('SELECT 1 FROM points WHERE user_id=? AND joined=1', (referrer,)).fetchone() \
                and referrer not in KNOWN_USERS:
            referrer = None
        c.execute('INSERT OR IGNORE INTO points (user_id, referrer) VALUES (?, ?)', (uid, referrer))


def grant_join_bonus(uid):
    """Returns (bonus_given, referrer_to_notify)."""
    with closing(_conn()) as c, c:
        c.execute('INSERT OR IGNORE INTO points (user_id) VALUES (?)', (uid,))
        cur = c.execute('UPDATE points SET joined=1, points=points+? WHERE user_id=? AND joined=0', (JOIN_BONUS, uid))
        if cur.rowcount == 0:
            return False, None
        ref = c.execute('SELECT referrer FROM points WHERE user_id=?', (uid,)).fetchone()[0]
        if ref:
            c.execute('INSERT OR IGNORE INTO points (user_id) VALUES (?)', (ref,))
            c.execute('UPDATE points SET points=points+? WHERE user_id=?', (REF_BONUS, ref))
    return True, ref


def charge_hosting(uid, file_name):
    """'free' = আগেই পেমেন্ট করা / admin, 'paid' = এখন কাটা হলো, 'poor' = পয়েন্ট নেই।"""
    if uid in ADMINS:
        return 'free'
    with closing(_conn()) as c:
        cur = c.execute('INSERT OR IGNORE INTO hosted (user_id, file_name) VALUES (?, ?)', (uid, file_name))
        if cur.rowcount == 0:
            return 'free'
        cur = c.execute('UPDATE points SET points=points-? WHERE user_id=? AND points>=?', (HOST_COST, uid, HOST_COST))
        if cur.rowcount == 0:
            c.rollback()
            return 'poor'
        c.commit()
    return 'paid'


def release_hosting(uid, file_name, refund=False):
    with closing(_conn()) as c, c:
        cur = c.execute('DELETE FROM hosted WHERE user_id=? AND file_name=?', (uid, file_name))
        if refund and cur.rowcount:
            c.execute('UPDATE points SET points=points+? WHERE user_id=?', (HOST_COST, uid))


async def is_member(uid):
    try:
        m = await BOT.get_chat_member(CHANNEL_CHAT, uid)
    except Exception as e:
        logger.error(f"Channel check failed (bot কি চ্যানেলের admin?): {e}")
        return False
    if m.status == 'restricted':
        return m.is_member
    return m.status in ('member', 'administrator', 'creator')


def join_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Join Channel", url=CHANNEL_LINK)],
        [InlineKeyboardButton(text="✅ আমি জয়েন করেছি", callback_data="check_join")]
    ])


async def reward(uid):
    given, ref = grant_join_bonus(uid)
    if not given:
        return
    try:
        await BOT.send_message(uid, f"🎁 চ্যানেলে জয়েন করার জন্য আপনি {JOIN_BONUS} পয়েন্ট পেয়েছেন!")
        if ref:
            await BOT.send_message(ref, f"🎉 আপনার রেফার লিংকে একজন জয়েন করেছে! +{REF_BONUS} পয়েন্ট\n💰 ব্যালেন্স: {get_points(ref)}")
    except Exception as e:
        logger.warning(f"Bonus notify failed: {e}")


async def gate(handler, event, data):
    """সব message ও button এর আগে চ্যানেল জয়েন চেক করে।"""
    user = event.from_user
    if not user or user.id in ADMINS or user.id in BANNED:
        return await handler(event, data)
    is_msg = isinstance(event, types.Message)

    if is_msg and event.text and event.text.startswith('/start'):
        parts = event.text.split(maxsplit=1)
        arg = parts[1] if len(parts) > 1 else ''
        ref = int(arg[4:]) if arg.startswith('ref_') and arg[4:].isdecimal() and len(arg) < 25 else None
        register(user.id, ref)

    if not is_msg and event.data == 'check_join':
        return await handler(event, data)

    if await is_member(user.id):
        await reward(user.id)
        return await handler(event, data)

    text = ("🔒 <b>বট ব্যবহার করতে আগে আমাদের চ্যানেলে জয়েন করুন।</b>\n\n"
            f"জয়েন করলেই পাবেন <b>{JOIN_BONUS} পয়েন্ট</b> (প্রথমবার)। তারপর নিচের বাটনে চাপুন।")
    if not is_msg:
        await event.answer("আগে চ্যানেলে জয়েন করুন!", show_alert=True)
        await BOT.send_message(user.id, text, reply_markup=join_keyboard(), parse_mode="HTML")
    elif event.chat.type == 'private':
        await event.answer(text, reply_markup=join_keyboard(), parse_mode="HTML")


async def check_join(callback: types.CallbackQuery):
    uid = callback.from_user.id
    if not await is_member(uid):
        await callback.answer("❌ আপনি এখনো চ্যানেলে জয়েন করেননি!", show_alert=True)
        return
    register(uid)
    await reward(uid)
    KNOWN_USERS.add(uid)
    with closing(_conn()) as c, c:
        c.execute("INSERT OR IGNORE INTO active_users (user_id, join_date, last_active) "
                  "VALUES (?, strftime('%Y-%m-%dT%H:%M:%S','now','localtime'), strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))", (uid,))
    await callback.message.edit_text(
        f"✅ <b>ধন্যবাদ!</b>\n\n💰 আপনার পয়েন্ট: <b>{get_points(uid)}</b>\n🤖 প্রতি বট হোস্ট: {HOST_COST} পয়েন্ট",
        reply_markup=MAIN_KEYBOARD(uid), parse_mode="HTML")
    await callback.answer()


async def refer_text(uid):
    me = await BOT.me()
    return (f"👥 <b>REFER &amp; EARN</b>\n\n💰 আপনার পয়েন্ট: <b>{get_points(uid)}</b>\n"
            f"✅ সফল রেফার: <b>{ref_count(uid)}</b>\n\n"
            f"• প্রতি রেফারে: +{REF_BONUS} পয়েন্ট\n• প্রতি বট হোস্ট: {HOST_COST} পয়েন্ট\n\n"
            f"🔗 আপনার রেফার লিংক:\n<code>https://t.me/{me.username}?start=ref_{uid}</code>\n\n"
            "নতুন কেউ এই লিংকে বট স্টার্ট করে চ্যানেলে জয়েন করলে আপনি পয়েন্ট পাবেন।")


def _back():
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🏠 Main Menu", callback_data="back_to_main")]])


async def cb_refer(callback: types.CallbackQuery):
    await callback.message.edit_text(await refer_text(callback.from_user.id), reply_markup=_back(), parse_mode="HTML")
    await callback.answer()


async def cmd_refer(message: types.Message):
    await message.answer(await refer_text(message.from_user.id), reply_markup=_back(), parse_mode="HTML")


async def cb_admin_points(callback: types.CallbackQuery):
    if callback.from_user.id not in ADMINS:
        await callback.answer("❌ Admin only!", show_alert=True)
        return
    await callback.message.edit_text(
        "🎁 <b>GIVE POINTS</b>\n\n<code>/addpoints USER_ID AMOUNT</code>\n\n"
        "উদাহরণ:\n<code>/addpoints 123456789 100</code>\n<code>/addpoints 123456789 -20</code> (কমাতে)",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Back", callback_data="admin_panel")]]),
        parse_mode="HTML")
    await callback.answer()


async def cmd_add_points(message: types.Message):
    if message.from_user.id not in ADMINS:
        await message.answer("❌ Permission denied!")
        return
    try:
        _, uid, amount = message.text.split()
        uid, amount = int(uid), int(amount)
        if not 0 < uid < 2**63:
            raise ValueError
    except ValueError:
        await message.answer("Usage: /addpoints USER_ID AMOUNT")
        return
    balance = add_points(uid, amount)
    await message.answer(f"✅ User <code>{uid}</code>: {amount:+d} পয়েন্ট\n💰 নতুন ব্যালেন্স: {balance}", parse_mode="HTML")
    try:
        await BOT.send_message(uid, f"🎁 Admin আপনার পয়েন্ট আপডেট করেছে: {amount:+d}\n💰 ব্যালেন্স: {balance}")
    except Exception:
        pass


def setup(dp, bot, db_path, channel_link, channel_id, admins, banned, known_users, main_keyboard):
    global DB_PATH, BOT, CHANNEL_LINK, CHANNEL_CHAT, ADMINS, BANNED, KNOWN_USERS, MAIN_KEYBOARD
    DB_PATH, BOT, ADMINS, BANNED, MAIN_KEYBOARD = db_path, bot, admins, banned, main_keyboard
    KNOWN_USERS = known_users
    CHANNEL_LINK = channel_link
    CHANNEL_CHAT = int(channel_id) if channel_id else '@' + channel_link.rstrip('/').split('/')[-1]
    with closing(_conn()) as c, c:
        c.execute('''CREATE TABLE IF NOT EXISTS points (user_id INTEGER PRIMARY KEY,
                     points INTEGER NOT NULL DEFAULT 0, referrer INTEGER, joined INTEGER NOT NULL DEFAULT 0)''')
        c.execute('CREATE TABLE IF NOT EXISTS hosted (user_id INTEGER, file_name TEXT, PRIMARY KEY (user_id, file_name))')
    dp.message.outer_middleware(gate)
    dp.callback_query.outer_middleware(gate)
    dp.callback_query.register(check_join, F.data == "check_join")
    dp.callback_query.register(cb_refer, F.data == "refer")
    dp.callback_query.register(cb_admin_points, F.data == "admin_points")
    dp.message.register(cmd_refer, Command("refer"))
    dp.message.register(cmd_add_points, Command("addpoints"))
