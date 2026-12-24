import asyncio, json, logging, os, sqlite3, time, uuid
import aiohttp
from pathlib import Path
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import (Message, CallbackQuery, InlineKeyboardMarkup as KB,
                           InlineKeyboardButton as B, WebAppInfo, MenuButtonWebApp, BufferedInputFile, LabeledPrice, PreCheckoutQuery, MessageEntity, BotCommand, BotCommandScopeChat)
from aiogram.utils.web_app import safe_parse_webapp_init_data

TOKEN = os.environ["BOT_TOKEN"]
ADMINS = [int(x) for x in os.environ["ADMIN_IDS"].split(",")]
URL = os.getenv("WEB_URL") or os.environ["RENDER_EXTERNAL_URL"]
CARD, OWNER = "8600 0601 2387 0728", "Kuziyeva Umida"
HERE = Path(__file__).parent

# NARXLAR. index.html dagi narxlar bilan bir xil bo'lishi kerak.
# nom: (narx, turi, qiymat)
ITEMS = {
    "Premium 3 oy": (175000, "premium", (3, 1000)),
    "Premium 6 oy": (235000, "premium", (6, 1500)),
    "Premium 12 oy": (426000, "premium", (12, 2500)),
    "Yurak": (3600, "gift", ("💝", 15)),
    "Ayiqcha": (3600, "gift", ("🧸", 15)),
    "Atirgul": (6000, "gift", ("🌹", 25)),
    "Uzuk": (24000, "gift", ("💍", 100)),
    "Olmos": (24000, "gift", ("💎", 100)),
    "Quti": (6000, "gift", ("🎁", 25)),
    "Tort": (12000, "gift", ("🎂", 50)),
    "Guldasta": (12000, "gift", ("💐", 50)),
    "Raketa": (12000, "gift", ("🚀", 50)),
    "Shampan": (12000, "gift", ("🍾", 50)),
    "Farishta ayiqcha": (12000, "gift", ("🧸", 50)),
    "Kubok": (24000, "gift", ("🏆", 100)),
    "50 Stars": (11200, "stars", 50),
    "100 Stars": (22000, "stars", 100),
    "500 Stars": (100000, "stars", 500),
    "1 000 Stars": (196000, "stars", 1000),
}

# 1 oylik Premium: admin qo'lda yuboradi. Narx berilmasa sotuvda bo'lmaydi.
if os.getenv("PREMIUM1_PRICE"):
    ITEMS["Premium 1 oy"] = (int(os.environ["PREMIUM1_PRICE"]), "premium", (1, 0))
CHANNELS = [c.strip() for c in os.getenv("CHANNELS", "").split(",") if c.strip()]
REF_BONUS = int(os.getenv("REF_BONUS", "0"))

DAILY_MAX, REVIEWS = 200, ""

def manual(n):
    _, kind, val = ITEMS[n]
    return kind == "stars" or (kind == "premium" and val[0] == 1)

db = sqlite3.connect(os.getenv("DB_PATH", "shop.db"), isolation_level=None)
db.executescript("""
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, bal INTEGER DEFAULT 0, pending INTEGER);
CREATE TABLE IF NOT EXISTS topups(id INTEGER PRIMARY KEY, user INTEGER, sum INTEGER, status TEXT DEFAULT 'wait');
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, user INTEGER, item TEXT, price INTEGER, status TEXT);
CREATE TABLE IF NOT EXISTS names(id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE IF NOT EXISTS refs(id INTEGER PRIMARY KEY, ref INTEGER, paid INTEGER DEFAULT 0);
""")
db.execute("CREATE TABLE IF NOT EXISTS unames(id INTEGER PRIMARY KEY, username TEXT)")
db.execute("CREATE TABLE IF NOT EXISTS photos(id INTEGER PRIMARY KEY, url TEXT)")
db.execute("CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT)")
bot, dp = Bot(TOKEN), Dispatcher()

def apply(k, v):
    global REF_BONUS, DAILY_MAX, REVIEWS
    if k == "CHANNELS":
        CHANNELS[:] = [c.strip() for c in v.split(",") if c.strip()]
    elif k == "REF_BONUS":
        REF_BONUS = int(v)
    elif k == "DAILY_MAX":
        DAILY_MAX = int(v)
    elif k == "REVIEWS":
        REVIEWS = v
    elif int(v):
        ITEMS["Premium 1 oy"] = (int(v), "premium", (1, 0))
    else:
        ITEMS.pop("Premium 1 oy", None)

for _k, _v in db.execute("SELECT k,v FROM settings").fetchall():
    apply(_k, _v)

LABELS = {"PREMIUM1_PRICE": "1 oylik Premium narxi", "CHANNELS": "Majburiy kanallar", "REF_BONUS": "Referal bonusi"}
WAIT = {}

@dp.callback_query(F.data.startswith("set:"))
async def ask_setting(c: CallbackQuery):
    if c.from_user.id not in ADMINS:
        return await c.answer()
    k = c.data[4:]
    WAIT[c.from_user.id] = k
    hint = "@kanal1,@kanal2 (o'chirish uchun -)" if k in ("CHANNELS", "REVIEWS") else "so'mda raqam (o'chirish uchun 0)"
    await prompt(c, f"{LABELS[k]}: yangi qiymatni yozing, {hint}.")
    await c.answer()

@dp.message(F.chat.type == "private", lambda m: WAIT.get(m.from_user.id) == "SEND" and not (m.text or "").startswith("/"))
async def send_next(m: Message):
    del WAIT[m.from_user.id]
    await m.answer("Yuborilmoqda…")
    await send_all(m, m.message_id)

@dp.callback_query(F.data.startswith("adm:"))
async def admin_menu(c: CallbackQuery):
    if c.from_user.id not in ADMINS:
        return await c.answer()
    await c.answer()
    what = c.data[4:]
    WAIT.pop(c.from_user.id, None)
    if what == "back":
        await send_panel(c.message.chat.id)
        await drop(c.message.chat.id, c.message.message_id)
    elif what == "bal":
        WAIT[c.from_user.id] = "BAL"
        await prompt(c, "ID yoki @username va summani yozing: @ali +5000 (ayirish: -2000)")
    elif what == "send":
        WAIT[c.from_user.id] = "SEND"
        await prompt(c, "Keyingi yuborgan xabaringiz HAMMAGA boradi. Bekor qilish: /admin")
    elif what == "ref":
        rows = db.execute("SELECT ref,COUNT(*),SUM(paid) FROM refs GROUP BY ref ORDER BY 2 DESC LIMIT 10").fetchall()
        await prompt(c, "Referal reyting:\n" + ("\n".join(
            f"ID {u}: {n} ta taklif, {p} ta bonus" for u, n, p in rows) or "Hozircha bo'sh."))
    elif what == "p1":
        rows = db.execute("SELECT id,user,price FROM orders WHERE item='Premium 1 oy' AND status='manual' LIMIT 10").fetchall()
        for i, u, price in rows:
            await c.message.answer(f"Buyurtma #{i}\nXaridor ID: {u}\n{price} so'm",
                                   reply_markup=buttons("st", i, "✅ Yuborildi", "↩️ Pulni qaytarish"))
        if not rows:
            await c.message.answer("Kutilayotgan 1 oylik Premium yo'q.")

import random, datetime as dt
db.executescript("""
CREATE TABLE IF NOT EXISTS daily(id INTEGER, day TEXT, PRIMARY KEY(id,day));
CREATE TABLE IF NOT EXISTS promos(code TEXT PRIMARY KEY, amount INTEGER, lim INTEGER);
CREATE TABLE IF NOT EXISTS used(code TEXT, id INTEGER, PRIMARY KEY(code,id));
CREATE TABLE IF NOT EXISTS ratings(ord INTEGER PRIMARY KEY, stars INTEGER);
CREATE TABLE IF NOT EXISTS joined(id INTEGER PRIMARY KEY, ts TEXT, info TEXT, status TEXT, msgs TEXT);
CREATE TABLE IF NOT EXISTS rewards(month TEXT PRIMARY KEY);
""")
if "ts" not in [c[1] for c in db.execute("PRAGMA table_info(orders)")]:
    db.execute("ALTER TABLE orders ADD COLUMN ts TEXT DEFAULT ''")
db.execute("CREATE TRIGGER IF NOT EXISTS ots AFTER INSERT ON orders BEGIN UPDATE orders SET ts=datetime('now','+5 hours') WHERE id=NEW.id; END")
LABELS.update(DAILY_MAX="Kunlik sovg'a (eng ko'pi)", REVIEWS="Fikrlar kanali")

def now():
    return dt.datetime.utcnow() + dt.timedelta(hours=5)

async def channel_status(uid):
    out = []
    for ch in CHANNELS:
        try:
            x = await bot.get_chat_member(ch, uid)
            ok = x.status not in ("left", "kicked") and getattr(x, "is_member", True)
            out.append(f"{ch}: {'✅ obuna' if ok else '❌ obuna emas'}")
        except Exception:
            out.append(f"{ch}: ❔ tekshirib bo'lmadi")
    return "\n".join(out) or "Majburiy kanal yo'q"

async def track(m, new):
    u = m.from_user
    status = await channel_status(u.id)
    if new:
        ref = db.execute("SELECT ref FROM refs WHERE id=?", (u.id,)).fetchone()
        info = (f"🆕 Yangi foydalanuvchi\nID: {u.id}\nUsername: {'@' + u.username if u.username else 'yo‘q'}\n"
                f"Vaqt: {now():%d.%m.%Y %H:%M}\nTaklif qilgan: {ref[0] if ref else 'o‘zi kirgan'}")
        sent = []
        for a in ADMINS:
            try:
                sent.append(f"{a}:{(await bot.send_message(a, info + chr(10) + status)).message_id}")
            except Exception:
                logging.exception("yangi foydalanuvchi xabari")
        db.execute("INSERT OR IGNORE INTO joined VALUES(?,?,?,?,?)", (u.id, str(now()), info, status, ",".join(sent)))
        return
    row = db.execute("SELECT info,status,msgs FROM joined WHERE id=?", (u.id,)).fetchone()
    if row and row[1] != status:
        db.execute("UPDATE joined SET status=? WHERE id=?", (status, u.id))
        for pair in filter(None, row[2].split(",")):
            a, mid = map(int, pair.split(":"))
            try:
                await bot.edit_message_text(row[0] + "\n" + status, chat_id=a, message_id=mid)
            except Exception:
                pass

async def ask_rating(uid, order):
    kb = KB(inline_keyboard=[[B(text=f"{n}⭐", callback_data=f"rate:{order}:{n}") for n in range(1, 6)]])
    try:
        await notify(uid, "✅ Xaridingiz qabul qilindi. Baholang:", reply_markup=kb)
    except Exception:
        pass

@dp.callback_query(F.data.startswith("rate:"))
async def rate(c: CallbackQuery):
    _, order, n = c.data.split(":")
    row = db.execute("SELECT item FROM orders WHERE id=? AND user=? AND status='done'", (order, c.from_user.id)).fetchone()
    if not row or n not in "12345" or not db.execute("INSERT OR IGNORE INTO ratings VALUES(?,?)", (order, n)).rowcount:
        return await c.answer()
    await c.answer("Rahmat!")
    await drop(c.message.chat.id, c.message.message_id)
    if REVIEWS and int(n) >= 4:
        try:
            await bot.send_message(REVIEWS, f"{'⭐' * int(n)}\n{c.from_user.first_name[:1]}*** — {row[0]}")
        except Exception:
            logging.exception("fikr kanali")

@dp.message(Command("promo"), F.chat.type == "private")
async def promo(m: Message, command: CommandObject):
    code = (command.args or "").strip().upper()
    row = db.execute("SELECT amount,lim FROM promos WHERE code=?", (code,)).fetchone()
    n = db.execute("SELECT COUNT(*) FROM used WHERE code=?", (code,)).fetchone()[0]
    if not row or n >= row[1] or not db.execute("INSERT OR IGNORE INTO used VALUES(?,?)", (code, m.from_user.id)).rowcount:
        return await reply(m, "Promokod noto'g'ri, tugagan yoki ishlatilgan. Namuna: /promo KOD")
    credit(m.from_user.id, row[0])
    db.execute("INSERT INTO topups(user,sum,status) VALUES(?,?,'done')", (m.from_user.id, row[0]))
    await reply(m, f"🎉 Balansga {row[0]} so'm qo'shildi.")

HELP_USER = "uzmnv"

async def bold_first(make_request, bot_, method):
    # Har bir ko'p qatorli xabarning birinchi qatori qalin
    for attr, ent in (("text", "entities"), ("caption", "caption_entities")):
        t = getattr(method, attr, None)
        if isinstance(t, str) and "\n" in t and hasattr(method, ent) and not getattr(method, ent):
            n = len(t.split("\n")[0].encode("utf-16-le")) // 2
            if n:
                method = method.model_copy(update={ent: [MessageEntity(type="bold", offset=0, length=n)]})
    return await make_request(bot_, method)

bot.session.middleware(bold_first)

def help_kb():
    return KB(inline_keyboard=[[B(text="💬 Adminga yozish", url=f"https://t.me/{HELP_USER}")],
                               [B(text="✍️ Muammoni bot orqali yuborish", callback_data="help")]])

@dp.message(Command("help"), F.chat.type == "private")
async def help_cmd(m: Message):
    WAIT.pop(m.from_user.id, None)
    await reply(m, f"🆘 Yordam\nMuammo bo'lsa, @{HELP_USER} ga yozing yoki shu yerdan yuboring.", reply_markup=help_kb())

@dp.callback_query(F.data == "help")
async def help_start(c: CallbackQuery):
    WAIT[c.from_user.id] = "HELP"
    await c.answer()
    await c.message.answer("✍️ Muammoingizni bitta xabarda yozing (rasm ham mumkin). Bekor qilish: /start")

@dp.message(F.chat.type == "private", lambda m: WAIT.get(m.from_user.id) == "HELP" and not (m.text or "").startswith("/"))
async def help_send(m: Message):
    del WAIT[m.from_user.id]
    u = m.from_user
    for a in ADMINS:
        try:
            await bot.send_message(a, f"🆘 Yordam so'rovi\nID {u.id}\n{u.first_name} {'@' + u.username if u.username else ''}\nJavob uchun shu xabarga reply qiling.")
            await bot.copy_message(a, m.chat.id, m.message_id)
        except Exception:
            logging.exception("yordam")
    await m.answer("✅ Adminga yuborildi.")

@dp.message(F.chat.type == "private", F.text, F.reply_to_message.text.startswith("🆘 Yordam so'rovi"), lambda m: m.from_user.id in ADMINS)
async def help_answer(m: Message):
    try:
        uid = int(m.reply_to_message.text.split("\n")[1].split()[1])
        await bot.send_message(uid, f"🆘 Admin javobi\n{m.text}")
        await m.answer("✅ Yuborildi.")
    except Exception:
        await m.answer("Yuborilmadi.")

@dp.callback_query(F.data.startswith(("t:", "f:")))
async def tools(c: CallbackQuery):
    if c.from_user.id not in ADMINS:
        return await c.answer()
    await c.answer()
    m = c.message.model_copy(update={"from_user": c.from_user}).as_(bot)
    if c.data == "t:fill":
        kb = [[B(text=f"⭐ {n}", callback_data=f"f:{n}") for n in (15, 25, 50)],
              [B(text=f"⭐ {n}", callback_data=f"f:{n}") for n in (100, 500, 1000)],
              [B(text="⬅️ Orqaga", callback_data="adm:back")]]
        have = (await bot.get_my_star_balance()).amount
        await m.edit_text(f"⭐ Bot balansi\nHozir: {have} Stars. Qancha qo'shamiz?", reply_markup=KB(inline_keyboard=kb))
    elif c.data.startswith("f:"):
        await fill(m, CommandObject(command="fill", args=c.data[2:]))
    elif c.data == "t:smm":
        await smm_check(m)
    elif c.data == "t:gifts":
        await gift_check(m)

@dp.message(F.chat.type == "private", F.text, ~F.text.startswith("/"), lambda m: WAIT.get(m.from_user.id) == "PROMO")
async def new_promo(m: Message):
    try:
        code, amount, lim = m.text.split()
        amount, lim = int(amount), int(lim)
        assert 0 < amount <= 100000 and 0 < lim <= 100000
    except Exception:
        return await reply(m, "Namuna: INSTA 1000 50 (kod, summa, nechta odam). Bekor qilish: /admin")
    db.execute("INSERT OR REPLACE INTO promos VALUES(?,?,?)", (code.upper(), amount, lim))
    del WAIT[m.from_user.id]
    await send_panel(m.chat.id, f"✅ Promokod {code.upper()} tayyor. Foydalanuvchi: /promo {code.upper()}")

@dp.callback_query(F.data.startswith("x:"))
async def extra_admin(c: CallbackQuery):
    if c.from_user.id not in ADMINS:
        return await c.answer()
    await c.answer()
    month = (now().replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    top = db.execute("SELECT user,SUM(price) FROM orders WHERE status='done' AND ts LIKE ? GROUP BY user ORDER BY 2 DESC LIMIT 3", (month + "%",)).fetchall()
    if c.data == "x:promo":
        WAIT[c.from_user.id] = "PROMO"
        rows = db.execute("SELECT code,amount,lim,(SELECT COUNT(*) FROM used WHERE used.code=promos.code) FROM promos").fetchall()
        report = "\n".join(f"{k}: {a} so'm, {n}/{l} ishlatilgan" for k, a, l, n in rows)
        await prompt(c, f"{report}\n\nYangi promokod: KOD summa soni\nNamuna: INSTA 1000 50")
    elif c.data == "x:month":
        kb = [[B(text="🎁 Sovg'alarni yuborish", callback_data="x:give")]] if top else []
        kb.append([B(text="⬅️ Orqaga", callback_data="adm:back")])
        await c.message.edit_text(f"{month} top-3:\n" + ("\n".join(f"{i}. ID {u}: {s} so'm" for i, (u, s) in enumerate(top, 1)) or "Xarid yo'q."),
                                  reply_markup=KB(inline_keyboard=kb))
    elif c.data == "x:give" and top and db.execute("INSERT OR IGNORE INTO rewards VALUES(?)", (month,)).rowcount:
        await c.message.edit_reply_markup(reply_markup=None)
        gifts = (await bot.get_available_gifts()).gifts
        result = []
        for (uid, _), want in zip(top, (("🌹", 25), ("🧸", 15), ("💝", 15))):
            try:
                g = next(g for g in gifts if (g.sticker.emoji, g.star_count) == want)
                await bot.send_gift(gift_id=g.id, user_id=uid, text="Oylik reyting mukofoti!")
                result.append(f"{uid}: yuborildi {want[0]}")
            except Exception as e:
                result.append(f"{uid}: yuborilmadi ({type(e).__name__}), qo'lda yuboring")
        await c.message.answer("\n".join(result))
    else:
        await c.message.answer("Bu oy uchun mukofot allaqachon berilgan yoki xarid yo'q.")

@dp.message(F.chat.type == "private", F.text, ~F.text.startswith("/"), lambda m: WAIT.get(m.from_user.id) == "BAL")
async def change_balance(m: Message):
    if m.from_user.id not in ADMINS:
        return
    part = m.text.split()
    try:
        who, delta = part[0], int("".join(part[1:]))
        assert delta and abs(delta) <= 10_000_000
        if who.startswith("@"):
            uid = db.execute("SELECT id FROM unames WHERE username=?", (who[1:].lower(),)).fetchone()[0]
        else:
            uid = int(who)
    except Exception:
        return await reply(m, "Topilmadi yoki format xato. Namuna: @ali +5000. U avval botga /start yozgan bo'lsin. Bekor qilish: /admin")
    if not db.execute("UPDATE users SET bal=bal+? WHERE id=? AND bal+?>=0", (delta, uid, delta)).rowcount:
        return await reply(m, "Foydalanuvchi yo'q yoki balansi yetarli emas. Bekor qilish: /admin")
    del WAIT[m.from_user.id]
    db.execute("INSERT INTO topups(user,sum,status) VALUES(?,?,'done')", (uid, delta))
    logging.info("balans: admin=%s user=%s delta=%s", m.from_user.id, uid, delta)
    bal = user(uid)[0]
    await send_panel(m.chat.id, f"✅ ID {uid} balansi: {bal} so'm")
    try:
        await bot.send_message(uid, f"Balansingiz o'zgartirildi: {delta:+} so'm. Hozir: {bal} so'm")
    except Exception:
        logging.exception("mijozga xabar")

@dp.message(F.chat.type == "private", F.text, ~F.text.startswith("/"), lambda m: m.from_user.id in WAIT)
async def save_setting(m: Message):
    k, v = WAIT[m.from_user.id], m.text.strip()
    if k in ("CHANNELS", "REVIEWS"):
        v = "" if v == "-" else v.replace(" ", "")
        for ch in filter(None, v.split(",")):
            try:
                me = await bot.get_chat_member(ch, (await bot.me()).id)
                assert me.status == "administrator"
            except Exception:
                return await reply(m, f"{ch}: kanal topilmadi yoki bot unda admin emas. Qayta yozing.")
    else:
        v = v.replace(" ", "")
        if not (v.isdecimal() and int(v) <= 10_000_000):
            return await reply(m, "Faqat raqam yozing.")
    db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, v))
    apply(k, v)
    del WAIT[m.from_user.id]
    await send_panel(m.chat.id, f"✅ {LABELS[k]}: {v or 'o‘chirildi'}")

def user(uid):
    db.execute("INSERT OR IGNORE INTO users(id) VALUES(?)", (uid,))
    return db.execute("SELECT bal, pending FROM users WHERE id=?", (uid,)).fetchone()

def credit(uid, s):
    db.execute("UPDATE users SET bal=bal+? WHERE id=?", (s, uid))

def buttons(kind, i, yes, no):
    return KB(inline_keyboard=[[B(text=yes, callback_data=f"{kind}:{i}:1"),
                                B(text=no, callback_data=f"{kind}:{i}:0")]])

async def admins(text, **kw):
    for a in ADMINS:
        try:
            await bot.send_message(a, text, **kw)
        except Exception:
            logging.exception("admin xabari")

def green(text, **kw):
    return B(text=text, style="success", **kw)

def home_kb():
    return KB(inline_keyboard=[[green("🛍 Do'konga o'tish", web_app=WebAppInfo(url=URL))],
        [green("🎁 Kunlik sovg'a", callback_data="u:daily")],
        [green("💳 Balans to'ldirish", callback_data="u:top"), green("👥 Referal", callback_data="u:ref")],
        [B(text="🆘 Yordam", callback_data="help")]])

def welcome(uid, name):
    return (f"👋 Assalomu alaykum, {name}!\n\n"
            "🌿 Foydalistarbot'ga xush kelibsiz.\n\n"
            "⭐ Stars, 👑 Premium va 🎁 sovg'alarni shu yerdan oson olasiz. "
            "Premium (3, 6, 12 oy) va sovg'alar avtomatik yuboriladi, "
            f"{'Stars ham avtomatik yuboriladi.' if SMM_KEY else 'Stars buyurtmangizni esa admin yetkazib beradi.'}\n\n"
            f"💰 Balansingiz: {user(uid)[0]} so'm")

@dp.message(Command("start"), F.chat.type == "private")
async def start(m: Message):
    WAIT.pop(m.from_user.id, None)
    await reply(m, welcome(m.from_user.id, m.from_user.first_name), reply_markup=home_kb())

@dp.callback_query(F.data.startswith(("u:", "amt:")))
async def user_menu(c: CallbackQuery):
    uid = c.from_user.id
    if not await subscribed(uid):
        return await c.answer("Avval kanalga obuna bo'ling.", show_alert=True)
    await c.answer()
    back = [green("⬅️ Orqaga", callback_data="u:home")]
    if c.data == "u:home":
        text, kb = welcome(uid, c.from_user.first_name), home_kb()
    elif c.data == "u:daily":
        user(uid)
        if not DAILY_MAX:
            text = "Kunlik sovg'a hozircha yopiq."
        elif db.execute("INSERT OR IGNORE INTO daily VALUES(?,?)", (uid, f"{now():%Y-%m-%d}")).rowcount:
            win = random.randint(min(50, DAILY_MAX), DAILY_MAX)
            credit(uid, win)
            text = f"🎁 Qutidan {win} so'm chiqdi! Ertaga yana keling."
        else:
            text = "Bugungi sovg'ani oldingiz. Ertaga yana keling 🌿"
        kb = KB(inline_keyboard=[back])
    elif c.data == "u:top":
        rows = [[green(f"💵 {v} so'm", callback_data=f"amt:{v}") for v in pair]
                for pair in ((10000, 25000), (50000, 100000), (250000, 500000))]
        text, kb = "💳 Summani tanlang.\nBoshqa summa: /topup 70000", KB(inline_keyboard=rows + [back])
    elif c.data == "u:ref":
        me = await bot.me()
        n = db.execute("SELECT COUNT(*) FROM refs WHERE ref=?", (uid,)).fetchone()[0]
        bonus = f"\n🎁 Har bir do'st uchun bonus: {REF_BONUS} so'm (u 10000+ so'm to'ldirsa)" if REF_BONUS else ""
        text = f"👥 Do'stlaringizni taklif qiling:\nhttps://t.me/{me.username}?start={uid}\n\nTakliflar: {n}{bonus}"
        kb = KB(inline_keyboard=[back])
    else:
        amount = c.data[4:]
        if not (c.data.startswith("amt:") and amount.isdecimal() and 1000 <= int(amount) <= 5_000_000):
            return
        user(uid)
        db.execute("UPDATE users SET pending=? WHERE id=?", (int(amount), uid))
        text = f"💳 {amount} so'm o'tkazing:\n{CARD}\n{OWNER}\n\n📸 So'ng chek rasmini shu yerga yuboring."
        kb = KB(inline_keyboard=[back])
    await c.message.edit_text(text, reply_markup=kb)

@dp.message(Command("id"))
async def my_id(m: Message):
    role = "admin" if m.from_user.id in ADMINS else "admin emas"
    await reply(m, f"ID: {m.from_user.id} ({role})")

async def send_panel(chat, note=""):
    def one(q):
        return db.execute(q).fetchone()[0]
    text = (note or "⚙️ Admin panel") + "\n\n" + (
        f"Foydalanuvchilar: {one('SELECT COUNT(*) FROM users')}\n"
        f"Sotuv: {one('''SELECT COALESCE(SUM(price),0) FROM orders WHERE status='done' ''')} so'm\n"
        f"Kutilayotgan cheklar: {one('''SELECT COUNT(*) FROM topups WHERE status='wait' ''')}\n"
        f"Balanslar jami: {one('SELECT COALESCE(SUM(bal),0) FROM users')} so'm\n\n"
        f"1 oylik Premium: {ITEMS.get('Premium 1 oy', ['sotilmaydi'])[0]}\n"
        f"Kanallar: {', '.join(CHANNELS) or 'yo‘q'}\n"
        f"Referal bonusi: {REF_BONUS} so'm")
    icons = {"PREMIUM1_PRICE": "👑", "CHANNELS": "📢", "REF_BONUS": "🤝", "DAILY_MAX": "🎁", "REVIEWS": "⭐"}
    kb = [[B(text=f"{icons.get(k, '⚙️')} {t}", callback_data="set:" + k)] for k, t in LABELS.items()]
    kb += [[B(text="⭐ Bot balansi", callback_data="t:fill"), B(text="💼 SmmUpper", callback_data="t:smm")],
           [B(text="🎀 Sovg'alarni tekshirish", callback_data="t:gifts")]]
    kb += [[B(text=t, callback_data="adm:" + k)] for k, t in (("bal", "💰 Balans o'zgartirish"),
           ("send", "📣 Rassilka"), ("ref", "👥 Referal reyting"), ("p1", "👑 1 oylik buyurtmalar"))]
    kb += [[B(text="🎟 Promokod", callback_data="x:promo"), B(text="🏆 Oylik top-3", callback_data="x:month")]]
    old = LAST.get(chat)
    LAST[chat] = (await bot.send_message(chat, text, reply_markup=KB(inline_keyboard=kb))).message_id
    if old:
        await drop(chat, old)

async def prompt(c, text):
    back = KB(inline_keyboard=[[B(text="⬅️ Orqaga", callback_data="adm:back")]])
    sent = await c.message.answer(text, reply_markup=back)
    LAST[c.message.chat.id] = sent.message_id
    await drop(c.message.chat.id, c.message.message_id)

@dp.message(Command("admin"), F.chat.type == "private")
async def panel(m: Message):
    if m.from_user.id in ADMINS:
        WAIT.pop(m.from_user.id, None)
        await send_panel(m.chat.id)

async def subscribed(uid):
    if uid in ADMINS:
        return True
    for ch in CHANNELS:
        try:
            x = await bot.get_chat_member(ch, uid)
        except Exception:
            logging.exception("kanal tekshiruvi: bot kanalda adminmi?")
            return False
        if x.status in ("left", "kicked") or (x.status == "restricted" and not x.is_member):
            return False
    return True

LAST = {}

async def drop(chat, msg):
    try:
        await bot.delete_message(chat, msg)
    except Exception:
        pass

async def reply(m, text, **kw):
    old = LAST.get(m.chat.id)
    sent = await m.answer(text, **kw)
    LAST[m.chat.id] = sent.message_id
    if old:
        await drop(m.chat.id, old)

@dp.message.outer_middleware()
async def clean(handler, m, data):
    typed = WAIT.get(m.from_user.id) not in (None, "SEND", "HELP")
    try:
        return await handler(m, data)
    finally:
        if m.chat.type == "private" and m.text and (typed or m.text.startswith("/")):
            await drop(m.chat.id, m.message_id)

@dp.message.outer_middleware()
async def gate(handler, m, data):
    if m.chat.type != "private":
        return await handler(m, data)
    uid = m.from_user.id
    part = (m.text or "").split()
    new = not db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone()
    user(uid)
    db.execute("INSERT OR REPLACE INTO unames VALUES(?,?)", (uid, (m.from_user.username or "").lower()))
    if new and len(part) == 2 and part[0] == "/start" and part[1].isdecimal():
        ref = int(part[1])
        if ref != uid and db.execute("SELECT 1 FROM users WHERE id=?", (ref,)).fetchone():
            db.execute("INSERT OR IGNORE INTO refs(id,ref) VALUES(?,?)", (uid, ref))
    await track(m, new)
    if not await subscribed(uid):
        return await m.answer("Avval kanalga obuna bo'ling:\n" + "\n".join(CHANNELS) + "\n\nSo'ng /start bosing.")
    return await handler(m, data)

@dp.message(Command("ref"), F.chat.type == "private")
async def referral(m: Message):
    me = await bot.me()
    n = db.execute("SELECT COUNT(*) FROM refs WHERE ref=?", (m.from_user.id,)).fetchone()[0]
    bonus = f"\nDo'stingiz birinchi marta balans to'ldirsa: +{REF_BONUS} so'm" if REF_BONUS else ""
    await reply(m, f"https://t.me/{me.username}?start={m.from_user.id}\nTakliflar: {n}{bonus}")

@dp.message(Command("send"), F.chat.type == "private")
async def broadcast(m: Message):
    if m.from_user.id not in ADMINS:
        return
    src = m.reply_to_message
    if not src:
        return await m.answer("Yuboriladigan xabarga javob (reply) qilib /send yozing.")
    await send_all(m, src.message_id)

async def send_all(m, msg_id):
    ok = bad = 0
    for (uid,) in db.execute("SELECT id FROM users").fetchall():
        for _ in range(2):
            try:
                await bot.copy_message(uid, m.chat.id, msg_id)
                ok += 1
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
            except Exception:
                bad += 1
                break
        else:
            bad += 1
        await asyncio.sleep(0.05)
    await m.answer(f"Yuborildi: {ok}, yetmadi: {bad}")

@dp.message(Command("topup"), F.chat.type == "private")
async def topup(m: Message, command: CommandObject):
    a = (command.args or "").replace(" ", "")
    if not (a.isdecimal() and 1000 <= int(a) <= 5_000_000):
        return await reply(m, "Summani yozing (1000 dan 5000000 gacha). Masalan: /topup 50000")
    user(m.from_user.id)
    db.execute("UPDATE users SET pending=? WHERE id=?", (int(a), m.from_user.id))
    await reply(m, f"{a} so'm o'tkazing:\n{CARD}\n{OWNER}\n\nSo'ng chek rasmini shu yerga yuboring.")

@dp.message(F.photo | F.document.mime_type.startswith("image/"), F.chat.type == "private")
async def receipt(m: Message):
    _, amount = user(m.from_user.id)
    if not amount:
        return await m.answer("Avval summani yozing: /topup 50000")
    i = db.execute("INSERT INTO topups(user,sum) VALUES(?,?)", (m.from_user.id, amount)).lastrowid
    db.execute("UPDATE users SET pending=NULL WHERE id=?", (m.from_user.id,))
    ok = 0
    for a in ADMINS:
        try:
            send = bot.send_photo if m.photo else bot.send_document
            await send(a, m.photo[-1].file_id if m.photo else m.document.file_id,
                caption=f"Chek #{i}\n{m.from_user.full_name} (ID {m.from_user.id})\n{amount} so'm\nBankda tekshiring!",
                reply_markup=buttons("top", i, "✅ Tasdiqlash", "❌ Rad etish"))
            ok += 1
        except Exception:
            logging.exception("chek yuborilmadi")
    if not ok:
        db.execute("UPDATE topups SET status='rejected' WHERE id=?", (i,))
        db.execute("UPDATE users SET pending=? WHERE id=?", (amount, m.from_user.id))
        return await m.answer("Chek adminga yetmadi. Birozdan keyin qayta yuboring.")
    await m.answer("Chek adminga yuborildi.")

@dp.callback_query(F.data.regexp(r"^(top|st):\d+:[01]$"))
async def decide(c: CallbackQuery):
    if c.from_user.id not in ADMINS:
        return await c.answer()
    kind, i, ok = c.data.split(":")
    table, old = ("topups", "wait") if kind == "top" else ("orders", "manual")
    new = "done" if ok == "1" else "rejected"
    # Faqat bitta admin, faqat bir marta
    if not db.execute(f"UPDATE {table} SET status=? WHERE id=? AND status=?", (new, i, old)).rowcount:
        return await c.answer("Allaqachon hal qilingan")
    if kind == "top":
        uid, s = db.execute("SELECT user,sum FROM topups WHERE id=?", (i,)).fetchone()
        if ok == "1":
            credit(uid, s)
            row = db.execute("SELECT ref FROM refs WHERE id=? AND paid=0", (uid,)).fetchone()
            if row and REF_BONUS and s >= 10000:
                db.execute("UPDATE refs SET paid=1 WHERE id=?", (uid,))
                credit(row[0], REF_BONUS)
        text = f"Balansga {s} so'm qo'shildi." if ok == "1" else "Chek rad etildi."
    else:
        uid, item, price = db.execute("SELECT user,item,price FROM orders WHERE id=?", (i,)).fetchone()
        if ok == "0":
            credit(uid, price)
        text = f"{item} yuborildi." if ok == "1" else f"{item} bekor qilindi, pul balansga qaytdi."
    await c.answer("Bajarildi")
    await drop(c.message.chat.id, c.message.message_id)
    try:
        await notify(uid, text)
    except Exception:
        logging.exception("mijozga xabar")
    if kind == "st" and ok == "1":
        await ask_rating(uid, int(i))

NOTE = {}

async def notify(uid, text, **kw):
    old = NOTE.get(uid)
    NOTE[uid] = (await bot.send_message(uid, text, **kw)).message_id
    if old:
        await drop(uid, old)

SMM_KEY = (os.getenv("PROVIDER_API_KEY") or os.getenv("SMMUPPER_API_KEY") or "").strip()
SMM_URL = "https://smmupper.uz/api/v2"

async def smm(action, **params):
    # Kalit URL ichida ketadi: xato matnini hech qachon logga yoki chatga chiqarmang
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as ses:
        async with ses.get(SMM_URL, params={"action": action, "api_key": SMM_KEY, **params}) as resp:
            data = await resp.json(content_type=None)
    if not isinstance(data, dict) or "success" not in data:
        raise ValueError("kutilmagan javob")
    return data

def auto(kind, val):
    return bool(SMM_KEY) and (kind == "stars" or (kind == "premium" and val[0] != 1))

@dp.message(Command("gifts"), F.chat.type == "private")
async def gift_check(m: Message):
    if m.from_user.id not in ADMINS:
        return
    have = {(g.sticker.emoji, g.star_count) for g in (await bot.get_available_gifts()).gifts}
    await reply(m, "Botdan yuborib bo'ladimi:\n" + "\n".join(
        f"{'✅' if v[2] in have else '❌'} {n} ({v[2][1]} Stars)" for n, v in ITEMS.items() if v[1] == "gift"))

@dp.message(Command("fill"), F.chat.type == "private")
async def fill(m: Message, command: CommandObject):
    if m.from_user.id not in ADMINS:
        return
    n = (command.args or "").strip()
    if not (n.isdecimal() and 1 <= int(n) <= 10000):
        have = (await bot.get_my_star_balance()).amount
        return await reply(m, f"Botda {have} Stars bor.\nTo'ldirish: /fill 100")
    await m.answer_invoice(title="Bot balansi", description=f"Botga {n} Stars qo'shish",
                           payload="fill", currency="XTR", prices=[LabeledPrice(label="Stars", amount=int(n))])

@dp.pre_checkout_query()
async def checkout(q: PreCheckoutQuery):
    ok = q.invoice_payload == "fill" and q.from_user.id in ADMINS
    await q.answer(ok=ok, error_message=None if ok else "Bu to'lov faqat admin uchun.")

@dp.message(F.successful_payment)
async def filled(m: Message):
    have = (await bot.get_my_star_balance()).amount
    await reply(m, f"✅ {m.successful_payment.total_amount} Stars qo'shildi. Botda: {have} Stars")

@dp.message(Command("smm"), F.chat.type == "private")
async def smm_check(m: Message):
    if m.from_user.id not in ADMINS:
        return
    if not SMM_KEY:
        return await reply(m, "PROVIDER_API_KEY Render'da kiritilmagan.")
    try:
        d = await smm("getBalance")
    except Exception as e:
        return await reply(m, f"SmmUpper javob bermadi ({type(e).__name__}).")
    d.pop("api_key", None)
    await reply(m, f"SmmUpper javobi:\n{str(d)[:500]}")

async def provider_order(tg, name, i, to, mark):
    price, kind, val = ITEMS[name]
    who = (to or tg.username or "").lstrip("@")
    extra = {"amount": val} if kind == "stars" else {"months": val[0]}
    try:
        if not who:
            d = {"success": False, "error": "username yo'q"}
        else:
            d = await smm("buyStars" if kind == "stars" else "buyPremium",
                          username=who, request_id=uuid.uuid4().hex, **extra)
    except Exception as e:
        # Natija noma'lum: qayta yubormaymiz va pulni o'zicha qaytarmaymiz
        mark("manual")
        await admins(f"Buyurtma #{i} ({name} → @{who}): SmmUpper javobi noma'lum ({type(e).__name__}). "
                     "SmmUpper'da tekshiring!", reply_markup=buttons("st", i, "✅ Yetib borgan", "↩️ Pulni qaytarish"))
        return f"{name}: tekshirilmoqda"
    if not d["success"]:
        mark("failed")
        credit(tg.id, price)
        await admins(f"Buyurtma #{i} ({name} → @{who}) rad etildi: {d.get('error')}. Pul mijozga qaytdi.")
        return f"{name}: bajarilmadi, pul qaytdi"
    mark("done")
    logging.info("buyurtma %s smmupper=%s", i, d.get("order_id"))
    await ask_rating(tg.id, i)
    return f"{name}: qabul qilindi, yuborilmoqda"

async def deliver(tg, name, to="", rcpt=None, note="", anon=False):
    price, kind, val = ITEMS[name]
    if kind == "gift" and anon:
        price += price // 10
    i = db.execute("INSERT INTO orders(user,item,price,status) VALUES(?,?,?,'new')", (tg.id, name, price)).lastrowid
    def mark(s):
        db.execute("UPDATE orders SET status=? WHERE id=?", (s, i))
    if auto(kind, val):
        return await provider_order(tg, name, i, to, mark)
    try:
        if manual(name):
            mark("manual")
            await admins(f"Buyurtma #{i}: {name}\nKimga: @{to or tg.username or '-'}\nXaridor ID: {tg.id}\nFragment orqali yuboring.",
                         reply_markup=buttons("st", i, "✅ Yuborildi", "↩️ Pulni qaytarish"))
            return f"{name}: admin yuboradi"
        if kind == "premium":
            await bot.gift_premium_subscription(user_id=tg.id, month_count=val[0], star_count=val[1])
        else:
            gifts = (await bot.get_available_gifts()).gifts
            g = next((g for g in gifts if (g.sticker.emoji, g.star_count) == val), None)
            if not g:
                raise LookupError("gift topilmadi")
            sign = "" if anon else f"\n— {'@' + tg.username if tg.username else tg.first_name}"
            await bot.send_gift(gift_id=g.id, user_id=rcpt or tg.id, text=(note[:128 - len(sign) - 4] + sign).strip() or None)
        mark("done")
        await ask_rating(tg.id, i)
        return f"{name}: yuborildi"
    except (TelegramBadRequest, TelegramForbiddenError, LookupError) as e:
        mark("failed")
        credit(tg.id, price)
        await admins(f"Buyurtma #{i} ({name}) yuborilmadi: {e}. Pul qaytarildi.")
        return f"{name}: yuborilmadi, pul qaytdi"
    except Exception as e:
        # Natija noma'lum: ikki marta yubormaslik uchun admin tekshiradi
        mark("manual")
        await admins(f"Buyurtma #{i} ({name}, ID {tg.id}) holati noma'lum: {e}",
                     reply_markup=buttons("st", i, "✅ Yetib borgan", "↩️ Pulni qaytarish"))
        return f"{name}: admin tekshiradi"

async def api(req):
    try:
        data = await req.json()
        init = safe_parse_webapp_init_data(TOKEN, data["init"])
        if time.time() - init.auth_date.timestamp() > 86400:
            raise ValueError
        tg = init.user
        items = data.get("items") or {}
        names = []
        for n, q in items.items():
            n = n.replace("\u00a0", " ")
            if n not in ITEMS or type(q) is not int or not 1 <= q <= 10:
                raise ValueError
            names += [n] * q
        if len(names) > 10:
            raise ValueError
    except Exception:
        return web.json_response({"error": "So'rov noto'g'ri (bir xaridda 10 tagacha)."}, status=400)
    if not await subscribed(tg.id):
        return web.json_response({"error": "Avval kanalga obuna bo'ling: " + " ".join(CHANNELS)}, status=403)
    bal, _ = user(tg.id)
    db.execute("INSERT OR REPLACE INTO names VALUES(?,?)", (tg.id, tg.first_name))
    db.execute("INSERT OR REPLACE INTO photos VALUES(?,?)", (tg.id, tg.photo_url or ""))
    db.execute("INSERT OR REPLACE INTO unames VALUES(?,?)", (tg.id, (tg.username or "").lower()))
    if "topup" in data:
        a = data["topup"]
        if type(a) is not int or not 1000 <= a <= 5_000_000:
            return web.json_response({"error": "Summa 1000 dan 5000000 gacha."}, status=400)
        try:
            await bot.send_message(tg.id, f"{a} so'm o'tkazing:\n{CARD}\n{OWNER}\n\nSo'ng chek rasmini yuboring.")
        except Exception:
            return web.json_response({"error": "Avval botga /start yozing."}, status=400)
        db.execute("UPDATE users SET pending=? WHERE id=?", (a, tg.id))
        return web.json_response({"ok": True})
    if not names:
        q = lambda sql, *p: db.execute(sql, p).fetchall()
        return web.json_response({"bal": bal, "prices": ITEMS, "card": [CARD, OWNER],
            "orders": q("SELECT item,price,status FROM orders WHERE user=? ORDER BY id DESC LIMIT 30", tg.id),
            "topups": q("SELECT 'Balans',sum,status FROM topups WHERE user=? ORDER BY id DESC LIMIT 30", tg.id),
            "top": q("SELECT n.name,COUNT(*),SUM(o.price),p.url FROM orders o JOIN names n ON n.id=o.user LEFT JOIN photos p ON p.id=o.user WHERE o.status='done' GROUP BY o.user ORDER BY 3 DESC LIMIT 10")})
    to = str(data.get("to") or tg.username or "").lstrip("@")
    anon, note = bool(data.get("anon")), str(data.get("note") or "").strip()[:80]
    cost = sum(ITEMS[n][0] + (ITEMS[n][0] // 10 if anon and ITEMS[n][1] == "gift" else 0) for n in names)
    rcpt = tg.id
    if any(ITEMS[n][1] == "gift" for n in names) and to and to.lower() != (tg.username or "").lower():
        row = db.execute("SELECT id FROM unames WHERE username=?", (to.lower(),)).fetchone()
        if not row:
            return web.json_response({"error": "Sovg'a olishi uchun u avval shu botga /start bosishi kerak."}, status=400)
        rcpt = row[0]
    if data.get("total") != cost:
        return web.json_response({"error": "Narx o'zgargan."}, status=409)
    if any(ITEMS[n][1] != "gift" for n in names) and not (4 <= len(to) <= 32 and to.replace("_", "").isalnum()):
        return web.json_response({"error": "Username noto'g'ri."}, status=400)
    if not db.execute("UPDATE users SET bal=bal-? WHERE id=? AND bal>=?", (cost, tg.id, cost)).rowcount:
        return web.json_response({"error": "Balans yetarli emas. Botda /topup yozing."}, status=402)
    result = [await deliver(tg, n, to, rcpt, note, anon) for n in names]
    return web.json_response({"bal": user(tg.id)[0], "result": result})

async def mini(req):
    return web.FileResponse(HERE / "app.html", headers={"Cache-Control": "no-store"})

async def receipt_api(req):
    def err(text):
        return web.json_response({"error": text}, status=400)
    try:
        form = await req.post()
        init = safe_parse_webapp_init_data(TOKEN, form["init"])
        assert time.time() - init.auth_date.timestamp() <= 86400
        tg, amount = init.user, int(form["amount"])
        raw = form["file"].file.read()
    except Exception:
        return err("Yuborilmadi. Rasm 8 MB dan kichik bo'lsin, botdan qayta oching.")
    if not 1000 <= amount <= 5_000_000:
        return err("Summa 1000 dan 5000000 gacha.")
    if raw[:3] == b"\xff\xd8\xff":
        ext = "jpg"
    elif raw[:4] == b"\x89PNG":
        ext = "png"
    elif raw[8:12] == b"WEBP":
        ext = "webp"
    else:
        return err("JPG yoki PNG rasm yuboring.")
    if not await subscribed(tg.id):
        return err("Avval kanalga obuna bo'ling.")
    user(tg.id)
    if db.execute("SELECT COUNT(*) FROM topups WHERE user=? AND status='wait'", (tg.id,)).fetchone()[0] >= 3:
        return err("Oldingi cheklaringiz tekshirilmoqda, biroz kuting.")
    i = db.execute("INSERT INTO topups(user,sum) VALUES(?,?)", (tg.id, amount)).lastrowid
    kw = dict(caption=f"Chek #{i}\n{tg.first_name} (ID {tg.id})\n{amount} so'm\nRasmdagi summani bankda tekshiring!",
              reply_markup=buttons("top", i, "✅ Tasdiqlash", "❌ Rad etish"))
    ok = 0
    for a in ADMINS:
        try:
            try:
                await bot.send_photo(a, BufferedInputFile(raw, f"chek.{ext}"), **kw)
            except TelegramBadRequest:
                await bot.send_document(a, BufferedInputFile(raw, f"chek.{ext}"), **kw)
            ok += 1
        except Exception:
            logging.exception("chek yuborilmadi")
    if not ok:
        db.execute("UPDATE topups SET status='rejected' WHERE id=?", (i,))
        return err("Chek adminga yetmadi. Qayta urinib ko'ring.")
    return web.json_response({"ok": True})

async def index(req):
    html = (HERE / "index.html").read_text(encoding="utf-8")
    extra = '<script src="https://telegram.org/js/telegram-web-app.js"></script><script src="/app.js"></script>'
    return web.Response(text=html.replace("</body>", extra + "</body>"), content_type="text/html")

async def main():
    logging.basicConfig(level=logging.INFO)
    app = web.Application(client_max_size=8 * 1024 ** 2)
    app.add_routes([web.get("/", mini), web.get("/3d", index), web.post("/api", api), web.post("/receipt", receipt_api),
                    web.get("/app.js", lambda r: asyncio.sleep(0, web.FileResponse(HERE / "app.js")))])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", 8080))).start()
    await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Do'kon", web_app=WebAppInfo(url=URL)))
    cmds = [BotCommand(command="start", description="🏠 Bosh menyu"), BotCommand(command="help", description="🆘 Yordam")]
    await bot.set_my_commands(cmds)
    for a in ADMINS:
        try:
            await bot.set_my_commands(cmds + [BotCommand(command="admin", description="⚙️ Admin panel")],
                                      scope=BotCommandScopeChat(chat_id=a))
        except Exception:
            logging.exception("admin buyruqlari")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
