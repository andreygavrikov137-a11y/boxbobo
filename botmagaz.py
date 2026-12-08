import asyncio
import html
import logging
import os
import sqlite3
from datetime import datetime

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

# ================= НАСТРОЙКИ =================
TOKEN = os.getenv("BOT_TOKEN", "ВСТАВЬ_ТОКЕН")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))   # твой числовой ID (узнать: /id)
CHANNEL = "@akkstim"                          # бот должен быть админом канала
REF_REWARD = 5
DAILY_BONUS = 1                               # 0 = выключить ежедневный бонус
DB_FILE = "bot.db"

# код: (название, цена). Новый товар = новая строка.
SHOP = {
    "random": ("🎲 Рандом ключ", 10),
    "hentai": ("🔞 Хентай ключ", 15),
    "nohentai": ("🎮 Не хентай ключ", 20),
    "good": ("⭐ Хороший ключ", 40),
    "postal2": ("🔫 Postal 2", 100),
}
ADULT = {"hentai"}

RULES = (
    "📜 <b>Правила</b>\n\n"
    f"1. Нужна подписка на {CHANNEL}.\n"
    f"2. За каждого друга по твоей ссылке: {REF_REWARD} монет (после его подписки).\n"
    "3. Накрутка и фейковые аккаунты запрещены, за это бан.\n"
    "4. Выданные ключи не возвращаются и не меняются без причины.\n"
    "5. Товары с пометкой 🔞 только для 18+.\n"
    "6. Топ-5 по рефералам за месяц получает игры."
)
# =============================================

db = sqlite3.connect(DB_FILE)
db.executescript("""
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, name TEXT, coins INTEGER DEFAULT 0,
    referrer INTEGER, verified_at TEXT, last_daily TEXT, banned INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS keys(
    id INTEGER PRIMARY KEY, item TEXT, value TEXT UNIQUE, owner INTEGER, sold_at TEXT);
""")
db.commit()

dp = Dispatcher()


class Support(StatesGroup):
    waiting = State()


def one(sql, *args):
    return db.execute(sql, args).fetchone()


def run(sql, *args):
    with db:
        return db.execute(sql, args).rowcount


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, **({"url": d} if d.startswith("https://") else {"callback_data": d}))
         for t, d in row] for row in rows])


MENU = kb(
    [("🛒 Магазин", "shop"), ("👤 Профиль", "profile")],
    [("🔗 Рефералы", "ref"), ("🏆 Топ-5", "top")],
    [("🎁 Бонус дня", "daily"), ("🔑 Мои ключи", "mykeys")],
    [("📜 Правила", "rules"), ("🆘 Поддержка", "support")],
)
BACK = kb([("⬅️ Меню", "menu")])
SUB_KB = kb([("📢 Подписаться", f"https://t.me/{CHANNEL.lstrip('@')}")],
            [("✅ Проверить", "check")])


async def subscribed(bot: Bot, user_id: int) -> bool:
    try:
        m = await bot.get_chat_member(CHANNEL, user_id)
    except TelegramAPIError as e:
        logging.warning("Не смог проверить подписку: %s", e)
        return False
    return m.status in ("creator", "administrator", "member")


def is_banned(user_id):
    row = one("SELECT banned FROM users WHERE id=?", user_id)
    return bool(row and row[0])


async def verify(bot: Bot, user_id: int):
    """Отмечает первую подписку и один раз платит пригласившему."""
    now = datetime.now().isoformat(timespec="seconds")
    if not run("UPDATE users SET verified_at=? WHERE id=? AND verified_at IS NULL", now, user_id):
        return
    ref = one("SELECT referrer FROM users WHERE id=?", user_id)[0]
    if ref and run("UPDATE users SET coins=coins+? WHERE id=? AND banned=0", REF_REWARD, ref):
        try:
            await bot.send_message(ref, f"🎉 Новый реферал! +{REF_REWARD} монет.")
        except TelegramAPIError:
            pass


async def gate(bot: Bot, user_id: int, message: Message) -> bool:
    if is_banned(user_id):
        await message.answer("⛔ Ты заблокирован.")
        return False
    if not await subscribed(bot, user_id):
        await message.answer(f"Сначала подпишись на {CHANNEL} 👇", reply_markup=SUB_KB)
        return False
    await verify(bot, user_id)
    return True


def register(user, referrer=None):
    # реферер записывается только новому пользователю
    if one("SELECT 1 FROM users WHERE id=?", user.id):
        run("UPDATE users SET name=? WHERE id=?", user.full_name, user.id)
        return
    if referrer == user.id or not (referrer and one("SELECT 1 FROM users WHERE id=?", referrer)):
        referrer = None
    run("INSERT INTO users(id, name, referrer) VALUES(?,?,?)", user.id, user.full_name, referrer)


@dp.message(CommandStart(), F.chat.type == "private")
async def start(message: Message, command: CommandObject, bot: Bot, state: FSMContext):
    await state.clear()
    arg = command.args or ""
    register(message.from_user, int(arg) if arg.isdecimal() and len(arg) < 16 else None)
    if await gate(bot, message.from_user.id, message):
        await message.answer("👋 Приглашай друзей, копи монеты и бери ключи!", reply_markup=MENU)


@dp.message(Command("id"))
async def my_id(message: Message):
    await message.answer(f"Твой ID: <code>{message.from_user.id}</code>")


# ---------- АДМИН ----------
admin = F.from_user.id == ADMIN_ID


@dp.message(Command("admin"), admin)
async def admin_help(message: Message):
    await message.answer(
        "/addkeys код (ключи с новой строки)\n/stock\n/addcoins ID число\n"
        "/reply ID текст\n/ban ID\n/unban ID\n\nКоды: " + ", ".join(SHOP))


@dp.message(Command("addkeys"), admin)
async def add_keys(message: Message, command: CommandObject):
    parts = (command.args or "").split()
    if len(parts) < 2 or parts[0] not in SHOP:
        await message.answer("Формат:\n/addkeys random\nAAAAA-BBBBB-CCCCC\nDDDDD-EEEEE-FFFFF")
        return
    added = sum(run("INSERT OR IGNORE INTO keys(item, value) VALUES(?,?)", parts[0], k) for k in parts[1:])
    await message.answer(f"Добавлено: {added}, дубликатов: {len(parts) - 1 - added}")


@dp.message(Command("stock"), admin)
async def stock(message: Message):
    lines = [f"{title}: {one('SELECT COUNT(*) FROM keys WHERE item=? AND owner IS NULL', code)[0]}"
             for code, (title, _) in SHOP.items()]
    await message.answer("\n".join(lines))


@dp.message(Command("addcoins"), admin)
async def add_coins(message: Message, command: CommandObject):
    try:
        uid, amount = map(int, command.args.split())
    except (AttributeError, ValueError):
        await message.answer("/addcoins ID число")
        return
    ok = run("UPDATE users SET coins=MAX(0, coins+?) WHERE id=?", amount, uid)
    await message.answer("Готово" if ok else "Нет такого пользователя")


@dp.message(Command("ban", "unban"), admin)
async def ban(message: Message, command: CommandObject):
    if not (command.args or "").isdecimal():
        await message.answer("/ban ID или /unban ID")
        return
    ok = run("UPDATE users SET banned=? WHERE id=?", int(command.command == "ban"), int(command.args))
    await message.answer("Готово" if ok else "Нет такого пользователя")


@dp.message(Command("reply"), admin)
async def reply(message: Message, command: CommandObject, bot: Bot):
    try:
        uid, text = command.args.split(maxsplit=1)
        await bot.send_message(int(uid), "💬 Ответ поддержки:\n" + html.escape(text))
        await message.answer("Отправлено")
    except (AttributeError, ValueError, TelegramAPIError):
        await message.answer("Не отправлено. Формат: /reply ID текст")


# ---------- ПОДДЕРЖКА ----------
@dp.message(Support.waiting, F.text, F.chat.type == "private")
async def support_message(message: Message, bot: Bot, state: FSMContext):
    await state.clear()
    if is_banned(message.from_user.id):
        return
    u = message.from_user
    try:
        await bot.send_message(
            ADMIN_ID, f"🆘 От {html.escape(u.full_name)} (<code>{u.id}</code>):\n"
                      f"{html.escape(message.text[:3500])}")
        await message.answer("✅ Отправлено админу.", reply_markup=MENU)
    except TelegramAPIError:
        await message.answer("Поддержка сейчас недоступна.", reply_markup=MENU)


# ---------- КНОПКИ ----------
def shop_view(uid):
    coins = one("SELECT coins FROM users WHERE id=?", uid)[0]
    rows = []
    for code, (title, price) in SHOP.items():
        left = one("SELECT COUNT(*) FROM keys WHERE item=? AND owner IS NULL", code)[0]
        rows.append([(f"{title}: {price} 🪙 (в наличии {left})", f"item:{code}")])
    rows.append([("⬅️ Меню", "menu")])
    return f"🛒 <b>Магазин</b>\nТвой баланс: {coins} 🪙", kb(*rows)


def purchase(uid, code):
    """Списание монет и выдача ключа одной транзакцией."""
    price = SHOP[code][1]
    with db:
        key = one("SELECT id, value FROM keys WHERE item=? AND owner IS NULL ORDER BY RANDOM() LIMIT 1", code)
        if not key:
            return None, "Ключи закончились 😢"
        paid = db.execute("UPDATE users SET coins=coins-? WHERE id=? AND coins>=?", (price, uid, price))
        if not paid.rowcount:
            return None, "Не хватает монет"
        db.execute("UPDATE keys SET owner=?, sold_at=? WHERE id=?",
                   (uid, datetime.now().isoformat(timespec="seconds"), key[0]))
    return key[1], None


@dp.callback_query()
async def buttons(call: CallbackQuery, bot: Bot, state: FSMContext):
    uid, data = call.from_user.id, call.data
    register(call.from_user)
    await state.clear()
    if not await gate(bot, uid, call.message):
        await call.answer()
        return

    text, markup = "Главное меню", MENU
    if data == "shop":
        text, markup = shop_view(uid)
    elif data.startswith("item:") and data[5:] in SHOP:
        code = data[5:]
        title, price = SHOP[code]
        warn = "\n\n🔞 Нажимая «Купить», ты подтверждаешь, что тебе есть 18." if code in ADULT else ""
        text = f"Купить «{title}» за {price} 🪙?{warn}"
        markup = kb([("✅ Купить", f"buy:{code}"), ("❌ Отмена", "shop")])
    elif data.startswith("buy:") and data[4:] in SHOP:
        key, error = purchase(uid, data[4:])
        if error:
            await call.answer(error, show_alert=True)
            return
        text = f"✅ Твой ключ:\n<code>{html.escape(key)}</code>"
        markup = BACK
    elif data == "profile":
        coins = one("SELECT coins FROM users WHERE id=?", uid)[0]
        refs = one("SELECT COUNT(*) FROM users WHERE referrer=? AND verified_at IS NOT NULL", uid)[0]
        text = f"👤 ID: <code>{uid}</code>\n🪙 Монеты: {coins}\n👥 Рефералы: {refs}"
        markup = BACK
    elif data == "ref":
        me = await bot.me()
        text = (f"🔗 Твоя ссылка:\nhttps://t.me/{me.username}?start={uid}\n\n"
                f"За каждого друга: {REF_REWARD} 🪙")
        markup = BACK
    elif data == "top":
        rows = db.execute(
            "SELECT u.name, COUNT(*) c FROM users r JOIN users u ON u.id=r.referrer "
            "WHERE r.verified_at LIKE ? AND u.banned=0 GROUP BY u.id ORDER BY c DESC LIMIT 5",
            (datetime.now().strftime("%Y-%m") + "%",)).fetchall()
        text = "🏆 <b>Топ-5 за месяц</b>\n\n" + ("\n".join(
            f"{i}. {html.escape(n)}: {c}" for i, (n, c) in enumerate(rows, 1)) or "Пока пусто")
        markup = BACK
    elif data == "daily":
        today = datetime.now().date().isoformat()
        got = DAILY_BONUS and run(
            "UPDATE users SET coins=coins+?, last_daily=? WHERE id=? AND last_daily IS NOT ?",
            DAILY_BONUS, today, uid, today)
        text = f"🎁 +{DAILY_BONUS} 🪙" if got else "Сегодня бонус недоступен, заходи завтра."
        markup = BACK
    elif data == "mykeys":
        rows = db.execute("SELECT item, value FROM keys WHERE owner=? ORDER BY sold_at DESC LIMIT 20",
                          (uid,)).fetchall()
        text = "🔑 <b>Твои ключи</b>\n\n" + ("\n".join(
            f"{SHOP.get(i, (i,))[0]}: <code>{html.escape(v)}</code>" for i, v in rows) or "Пока нет")
        markup = BACK
    elif data == "rules":
        text, markup = RULES, BACK
    elif data == "support":
        await state.set_state(Support.waiting)
        text, markup = "🆘 Напиши свой вопрос одним сообщением.", BACK

    try:
        await call.message.edit_text(text, reply_markup=markup)
    except TelegramAPIError:
        await call.message.answer(text, reply_markup=markup)
    await call.answer()


async def main():
    logging.basicConfig(level=logging.INFO)
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
