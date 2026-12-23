import asyncio, json, logging, os, sqlite3, time
from pathlib import Path
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject
from aiogram.types import (Message, CallbackQuery, InlineKeyboardMarkup as KB,
                           InlineKeyboardButton as B, WebAppInfo)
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
    "50 Stars": (11200, "stars", 50),
    "100 Stars": (22000, "stars", 100),
    "500 Stars": (100000, "stars", 500),
    "1 000 Stars": (196000, "stars", 1000),
}

db = sqlite3.connect(os.getenv("DB_PATH", "shop.db"), isolation_level=None)
db.executescript("""
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, bal INTEGER DEFAULT 0, pending INTEGER);
CREATE TABLE IF NOT EXISTS topups(id INTEGER PRIMARY KEY, user INTEGER, sum INTEGER, status TEXT DEFAULT 'wait');
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, user INTEGER, item TEXT, price INTEGER, status TEXT);
""")
bot, dp = Bot(TOKEN), Dispatcher()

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

@dp.message(Command("start"), F.chat.type == "private")
async def start(m: Message):
    bal, _ = user(m.from_user.id)
    await m.answer(f"GiftOl Market\nBalans: {bal} so'm\nTo'ldirish: /topup 50000",
                   reply_markup=KB(inline_keyboard=[[B(text="🛒 Do'kon", web_app=WebAppInfo(url=URL))]]))

@dp.message(Command("topup"), F.chat.type == "private")
async def topup(m: Message, command: CommandObject):
    a = (command.args or "").replace(" ", "")
    if not (a.isdecimal() and 1000 <= int(a) <= 5_000_000):
        return await m.answer("Summani yozing (1000 dan 5000000 gacha). Masalan: /topup 50000")
    user(m.from_user.id)
    db.execute("UPDATE users SET pending=? WHERE id=?", (int(a), m.from_user.id))
    await m.answer(f"{a} so'm o'tkazing:\n{CARD}\n{OWNER}\n\nSo'ng chek rasmini shu yerga yuboring.")

@dp.message(F.photo, F.chat.type == "private")
async def receipt(m: Message):
    _, amount = user(m.from_user.id)
    if not amount:
        return await m.answer("Avval summani yozing: /topup 50000")
    i = db.execute("INSERT INTO topups(user,sum) VALUES(?,?)", (m.from_user.id, amount)).lastrowid
    db.execute("UPDATE users SET pending=NULL WHERE id=?", (m.from_user.id,))
    for a in ADMINS:
        try:
            await bot.send_photo(a, m.photo[-1].file_id,
                caption=f"Chek #{i}\n{m.from_user.full_name} (ID {m.from_user.id})\n{amount} so'm\nBankda tekshiring!",
                reply_markup=buttons("top", i, "✅ Tasdiqlash", "❌ Rad etish"))
        except Exception:
            logging.exception("chek yuborilmadi")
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
        text = f"Balansga {s} so'm qo'shildi." if ok == "1" else "Chek rad etildi."
    else:
        uid, item, price = db.execute("SELECT user,item,price FROM orders WHERE id=?", (i,)).fetchone()
        if ok == "0":
            credit(uid, price)
        text = f"{item} yuborildi." if ok == "1" else f"{item} bekor qilindi, pul balansga qaytdi."
    await c.answer("Bajarildi")
    await c.message.edit_reply_markup(reply_markup=None)
    try:
        await bot.send_message(uid, text)
    except Exception:
        logging.exception("mijozga xabar")

async def deliver(tg, name):
    price, kind, val = ITEMS[name]
    i = db.execute("INSERT INTO orders(user,item,price,status) VALUES(?,?,?,'new')", (tg.id, name, price)).lastrowid
    def mark(s):
        db.execute("UPDATE orders SET status=? WHERE id=?", (s, i))
    try:
        if kind == "stars":
            mark("manual")
            await admins(f"Buyurtma #{i}: {name}\nKimga: @{tg.username} (ID {tg.id})\nFragment orqali yuboring.",
                         reply_markup=buttons("st", i, "✅ Yuborildi", "↩️ Pulni qaytarish"))
            return f"{name}: admin yuboradi"
        if kind == "premium":
            await bot.gift_premium_subscription(user_id=tg.id, month_count=val[0], star_count=val[1])
        else:
            gifts = (await bot.get_available_gifts()).gifts
            g = next((g for g in gifts if (g.sticker.emoji, g.star_count) == val), None)
            if not g:
                raise LookupError("gift topilmadi")
            await bot.send_gift(gift_id=g.id, user_id=tg.id)
        mark("done")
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
    bal, _ = user(tg.id)
    if not names:
        return web.json_response({"bal": bal})
    cost = sum(ITEMS[n][0] for n in names)
    if data.get("total") != cost:
        return web.json_response({"error": "Narx o'zgargan."}, status=409)
    if any(ITEMS[n][1] == "stars" for n in names) and not tg.username:
        return web.json_response({"error": "Stars uchun Telegram username kerak."}, status=400)
    if not db.execute("UPDATE users SET bal=bal-? WHERE id=? AND bal>=?", (cost, tg.id, cost)).rowcount:
        return web.json_response({"error": "Balans yetarli emas. Botda /topup yozing."}, status=402)
    result = [await deliver(tg, n) for n in names]
    return web.json_response({"bal": user(tg.id)[0], "result": result})

async def index(req):
    html = (HERE / "index.html").read_text(encoding="utf-8")
    extra = '<script src="https://telegram.org/js/telegram-web-app.js"></script><script src="/app.js"></script>'
    return web.Response(text=html.replace("</body>", extra + "</body>"), content_type="text/html")

async def main():
    logging.basicConfig(level=logging.INFO)
    app = web.Application()
    app.add_routes([web.get("/", index), web.post("/api", api),
                    web.get("/app.js", lambda r: asyncio.sleep(0, web.FileResponse(HERE / "app.js")))])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", 8080))).start()
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
