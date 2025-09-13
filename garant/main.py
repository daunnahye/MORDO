import asyncio
import logging
import sqlite3
import re
import string
import random
import os
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.exceptions import TelegramBadRequest

from aiohttp import web

# ==========================
# LOAD ENV
# ==========================
load_dotenv()

# ==========================
# CONFIG
# ==========================
logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("❌ Не указан BOT_TOKEN в переменных окружения!")

ADMINS = os.getenv("ADMINS", "6501546894")
try:
    ADMINS = [int(x.strip()) for x in ADMINS.split(",") if x.strip()]
except ValueError:
    raise ValueError("❌ Переменная ADMINS должна содержать числа через запятую!")

GROUP_CHAT_ID = os.getenv("GROUP_CHAT_ID")
if not GROUP_CHAT_ID:
    raise ValueError("❌ Не указан GROUP_CHAT_ID!")
try:
    GROUP_CHAT_ID = int(GROUP_CHAT_ID)
except ValueError:
    raise ValueError("❌ GROUP_CHAT_ID должен быть числом!")

LOGO_FILE_ID = os.getenv("LOGO_FILE_ID", "")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# ==========================
# UTILS
# ==========================
def generate_unique_deal_id(length: int = 8) -> str:
    return ''.join(random.choices(string.ascii_lowercase + string.digits, k=length))

# ==========================
# DATABASE
# ==========================
DB_FILE = "bot.db"

def db_connect():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn

def db_init():
    """Создаёт таблицы, если их нет"""
    conn = db_connect()
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            card TEXT,
            wallet TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS deals (
            id TEXT PRIMARY KEY,
            seller_id INTEGER,
            seller_username TEXT,
            buyer_id INTEGER,
            buyer_username TEXT,
            description TEXT,
            amount REAL,
            currency TEXT,
            status TEXT,
            created_at TEXT
        )
    """)
    conn.commit()
    conn.close()

db_init()

# ==========================
# DB HELPERS
# ==========================
def register_user(user_id: int, username: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO users (user_id, username) VALUES (?, ?)", (user_id, username))
    conn.commit()
    conn.close()

def get_user(user_id: int):
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    return row

def update_user_card(user_id: int, card: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("UPDATE users SET card = ? WHERE user_id = ?", (card, user_id))
    conn.commit()
    conn.close()

def update_user_wallet(user_id: int, wallet: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("UPDATE users SET wallet = ? WHERE user_id = ?", (wallet, user_id))
    conn.commit()
    conn.close()

def get_deal(deal_id: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM deals WHERE id = ?", (deal_id,))
    row = c.fetchone()
    conn.close()
    return row

def update_deal_status(deal_id: str, status: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("UPDATE deals SET status = ? WHERE id = ?", (status, deal_id))
    conn.commit()
    conn.close()

def set_buyer(deal_id: str, buyer_id: int, buyer_username: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("UPDATE deals SET buyer_id=?, buyer_username=? WHERE id=?", (buyer_id, buyer_username, deal_id))
    conn.commit()
    conn.close()

def clear_old_deals(days: int = 30):
    conn = db_connect()
    c = conn.cursor()
    threshold = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    c.execute("DELETE FROM deals WHERE status='confirmed' AND created_at < ?", (threshold,))
    conn.commit()
    conn.close()

# ==========================
# FSM
# ==========================
class CreateDeal(StatesGroup):
    description = State()
    amount = State()
    currency = State()

class BindCard(StatesGroup):
    waiting_card = State()

class BindWallet(StatesGroup):
    waiting_wallet = State()

# ==========================
# HELPERS
# ==========================
async def safe_edit_message(chat_id: int, msg_id: int, text: str, reply_markup=None):
    try:
        await bot.edit_message_text(chat_id=chat_id, message_id=msg_id, text=text, reply_markup=reply_markup)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise

async def send_group_deal(deal):
    try:
        await bot.send_message(
            GROUP_CHAT_ID,
            f"🆕 Сделка #{deal['id']}\n"
            f"Статус: {deal['status']}\n"
            f"Продавец: @{deal['seller_username']}\n"
            f"Покупатель: @{deal['buyer_username'] if deal['buyer_username'] else 'не выбран'}\n"
            f"Описание: {deal['description']}\n"
            f"Сумма: {deal['amount']} {deal['currency']}\n"
            f"Время: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}"
        )
    except Exception as e:
        logging.error(f"Ошибка при отправке в группу: {e}")

# ==========================
# START
# ==========================
@dp.message(Command("start"))
async def start_cmd(m: Message, state: FSMContext):
    register_user(m.from_user.id, m.from_user.username or f"id{m.from_user.id}")

    if m.text and m.text.startswith("/start deal_"):
        deal_id = m.text.split("_")[1]
        deal = get_deal(deal_id)
        if not deal:
            return await m.answer("❌ Сделка не найдена.")

        if not deal["buyer_id"]:
            set_buyer(deal_id, m.from_user.id, m.from_user.username)
            deal = get_deal(deal_id)
            await send_group_deal(deal)

        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="💳 Подтвердить оплату", callback_data=f"pay:{deal_id}")]]
        )
        return await m.answer(
            f"🧾 Сделка #{deal_id}\n"
            f"Продавец: @{deal['seller_username']}\n"
            f"Покупатель: @{deal['buyer_username'] if deal['buyer_username'] else 'не выбран'}\n"
            f"Описание: {deal['description']}\n"
            f"Сумма: {deal['amount']} {deal['currency']}\n"
            f"Статус: {deal['status']}",
            reply_markup=kb
        )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📄 Создать сделку", callback_data="create_deal")],
        [InlineKeyboardButton(text="💳 Привязать Банковскую карту", callback_data="bind_card")],
        [InlineKeyboardButton(text="🌐 Привязать TON/USDT кошелек", callback_data="bind_ton")],
        [InlineKeyboardButton(text="🔗 Реферальная ссылка", callback_data="ref_link")],
        [InlineKeyboardButton(text="🛠 Поддержка", url="https://t.me/wavenftsupport")],
        [InlineKeyboardButton(text="🌍 Change language", callback_data="change_lang")],
    ])

    await m.answer_photo(
        photo=LOGO_FILE_ID,
        caption=(
            "Добро пожаловать в NFT Wave – надежный P2P-гарант!\n\n"
            "💼 Покупайте и продавайте всё, что угодно – безопасно!\n"
            "От Telegram-подарков и NFT до токенов и фиата – сделки проходят легко и без риска.\n\n"
            "🔹 Удобное управление кошельками\n"
            "🔹 Реферальная система\n\n"
            "Выберите нужный раздел ниже:"
        ),
        reply_markup=kb
    )

# ==========================
# CREATE DEAL
# ==========================
@dp.callback_query(F.data == "create_deal")
async def cb_create_deal(c: CallbackQuery, state: FSMContext):
    user = get_user(c.from_user.id)
    if not user or (not user["card"] and not user["wallet"]):
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💳 Привязать карту", callback_data="bind_card")],
            [InlineKeyboardButton(text="🌐 Привязать TON/USDT кошелек", callback_data="bind_ton")]
        ])
        return await c.message.answer("⚠️ Привяжите хотя бы карту или кошелек.", reply_markup=kb)

    msg = await c.message.answer("Введите описание сделки:")
    await state.set_state(CreateDeal.description)
    await state.update_data(fsm_message_id=msg.message_id)

@dp.message(CreateDeal.description)
async def cd_description(m: Message, state: FSMContext):
    await state.update_data(description=m.text.strip())
    data = await state.get_data()
    await state.set_state(CreateDeal.amount)
    await safe_edit_message(m.chat.id, data["fsm_message_id"], "Введите сумму сделки:")

@dp.message(CreateDeal.amount)
async def cd_amount(m: Message, state: FSMContext):
    try:
        amount = float(m.text.strip())
        if amount <= 0:
            return await m.answer("Сумма должна быть больше 0.")
    except ValueError:
        return await m.answer("Введите число.")
    await state.update_data(amount=amount)
    data = await state.get_data()
    await state.set_state(CreateDeal.currency)
    await safe_edit_message(m.chat.id, data["fsm_message_id"], "Введите валюту (например USDT, RUB, UAH, TON, STARS):")

@dp.message(CreateDeal.currency)
async def cd_currency(m: Message, state: FSMContext):
    currency = m.text.strip().upper()
    if not re.fullmatch(r"[A-Z]{3,5}", currency):
        return await m.answer("Неверный код валюты.")
    data = await state.get_data()
    deal_code = generate_unique_deal_id()
    conn = db_connect()
    c = conn.cursor()
    c.execute(
        "INSERT INTO deals (id, seller_id, seller_username, buyer_id, buyer_username, description, amount, currency, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (deal_code, m.from_user.id, m.from_user.username, None, None, data['description'], data['amount'], currency, "created", datetime.now(timezone.utc).isoformat())
    )
    conn.commit()
    conn.close()
    await state.clear()
    link = f"https://t.me/{(await bot.me()).username}?start=deal_{deal_code}"
    await m.answer(f"✅ Сделка создана!\nОтправьте эту ссылку покупателю:\n\n{link}")

# ==========================
# BIND CARD / WALLET
# ==========================
@dp.callback_query(F.data == "bind_card")
async def cb_bind_card(c: CallbackQuery, state: FSMContext):
    await state.set_state(BindCard.waiting_card)
    await c.message.answer("Введите номер карты:")

@dp.message(BindCard.waiting_card)
async def set_card(m: Message, state: FSMContext):
    update_user_card(m.from_user.id, m.text.strip())
    await state.clear()
    await m.answer(f"✅ Карта {m.text.strip()} привязана!")

@dp.callback_query(F.data == "bind_ton")
async def cb_bind_wallet(c: CallbackQuery, state: FSMContext):
    await state.set_state(BindWallet.waiting_wallet)
    await c.message.answer("Введите адрес TON/USDT кошелька:")

@dp.message(BindWallet.waiting_wallet)
async def set_wallet(m: Message, state: FSMContext):
    update_user_wallet(m.from_user.id, m.text.strip())
    await state.clear()
    await m.answer(f"✅ Кошелек {m.text.strip()} привязан!")

# ==========================
# PAY / DELIVERED / CONFIRM
# ==========================
@dp.callback_query(F.data.startswith("pay:"))
async def pay_deal(c: CallbackQuery):
    deal_id = c.data.split(":")[1]
    deal = get_deal(deal_id)
    if not deal:
        return await c.answer("❌ Сделка не найдена.", show_alert=True)
    if c.from_user.id != deal["buyer_id"]:
        return await c.answer("Только покупатель может оплатить.", show_alert=True)

    update_deal_status(deal_id, "paid")
    kb_delivered = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📦 Я передал(а) NFT", callback_data=f"delivered:{deal_id}")]])
    await safe_edit_message(c.message.chat.id, c.message.message_id, f"✅ Оплата подтверждена.\nСделка #{deal_id}")
    await bot.send_message(deal["seller_id"], f"💰 Оплата по сделке #{deal_id} получена!\nПередайте NFT:", reply_markup=kb_delivered)

@dp.callback_query(F.data.startswith("delivered:"))
async def delivered(c: CallbackQuery):
    deal_id = c.data.split(":")[1]
    deal = get_deal(deal_id)
    if not deal:
        return await c.answer("❌ Сделка не найдена.", show_alert=True)
    update_deal_status(deal_id, "delivered")
    kb_confirm = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ Подтвердить получение", callback_data=f"confirm:{deal_id}")]])
    await safe_edit_message(c.message.chat.id, c.message.message_id, "📦 Передача NFT отмечена, ждите подтверждения.")
    for admin in ADMINS:
        await bot.send_message(admin, f"📦 Продавец передал NFT по сделке #{deal_id}", reply_markup=kb_confirm)

@dp.callback_query(F.data.startswith("confirm:"))
async def confirm(c: CallbackQuery):
    deal_id = c.data.split(":")[1]
    deal = get_deal(deal_id)
    if not deal:
        return await c.answer("❌ Сделка не найдена.", show_alert=True)
    if c.from_user.id != deal["buyer_id"]:
        return await c.answer("Только покупатель может подтвердить.", show_alert=True)

    update_deal_status(deal_id, "confirmed")
    await safe_edit_message(c.message.chat.id, c.message.message_id, f"✅ Сделка #{deal_id} завершена!")
    await bot.send_message(deal["seller_id"], f"✅ Сделка #{deal_id} завершена! Покупатель подтвердил получение NFT.")
    await send_group_deal(get_deal(deal_id))

# ==========================
# PLACEHOLDERS
# ==========================
@dp.callback_query(F.data == "ref_link")
async def ref_link(c: CallbackQuery):
    await c.answer("🔗 Реферальная система в разработке", show_alert=True)

@dp.callback_query(F.data == "change_lang")
async def change_lang(c: CallbackQuery):
    await c.answer("🌍 Выбор языка скоро будет доступен", show_alert=True)

@dp.message(F.photo)
async def get_file_id(m: Message):
    await m.answer(f"📎 file_id этой картинки:\n<code>{m.photo[-1].file_id}</code>", parse_mode="HTML")

# ==========================
# WEB-SERVER ДЛЯ RAILWAY
# ==========================
async def handle(request):
    return web.Response(text="Bot is running ✅")

app = web.Application()
app.router.add_get("/", handle)

# ==========================
# RUN
# ==========================
async def start_bot():
    clear_old_deals(30)
    await dp.start_polling(bot)

if __name__ == "__main__":
    loop = asyncio.get_event_loop()
    loop.create_task(start_bot())
    web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
