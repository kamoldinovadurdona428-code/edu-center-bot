import asyncio
import csv
import html
import io
import json
import logging
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BufferedInputFile,
    CallbackQuery,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from aiohttp import web
from dotenv import load_dotenv

BASE_DIR = Path(__file__).parent
DATA_FILE = BASE_DIR / "data.json"
LEADS_FILE = BASE_DIR / "leads.json"
USERS_FILE = BASE_DIR / "users.json"
LEADS_LOCK = asyncio.Lock()
USERS_LOCK = asyncio.Lock()
DUPLICATE_WINDOW = timedelta(minutes=10)
RATE_LIMIT_WINDOW = timedelta(minutes=1)

load_dotenv(BASE_DIR / ".env")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
ADMIN_ID = int(ADMIN_ID_RAW) if ADMIN_ID_RAW.lstrip("-").isdigit() else None
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

STATUS_LABELS = {
    "new": "🆕 Yangi",
    "contacted": "✅ Bog‘lanildi",
    "rejected": "❌ Rad etildi",
}


def load_data() -> dict:
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def _read_json_list_sync(path: Path) -> list:
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


def _write_json_list_sync(path: Path, items: list) -> None:
    tmp_file = path.with_suffix(".json.tmp")
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.replace(tmp_file, path)


async def load_leads() -> list:
    async with LEADS_LOCK:
        return _read_json_list_sync(LEADS_FILE)


async def register_user(user_id: int) -> None:
    async with USERS_LOCK:
        users = _read_json_list_sync(USERS_FILE)
        if user_id not in users:
            users.append(user_id)
            _write_json_list_sync(USERS_FILE, users)


async def load_users() -> list[int]:
    async with USERS_LOCK:
        return [int(uid) for uid in _read_json_list_sync(USERS_FILE) if isinstance(uid, int)]


async def check_lead_spam(user_id: int, course: str) -> str | None:
    now = datetime.now()
    dup_cutoff = now - DUPLICATE_WINDOW
    rate_cutoff = now - RATE_LIMIT_WINDOW
    async with LEADS_LOCK:
        leads = _read_json_list_sync(LEADS_FILE)
        for item in reversed(leads):
            if item.get("user_id") != user_id:
                continue
            raw_time = item.get("time", "")
            try:
                lead_time = datetime.strptime(raw_time, "%Y-%m-%d %H:%M")
            except ValueError:
                continue
            if item.get("course") == course and lead_time >= dup_cutoff:
                return "ℹ️ Siz bu kursga yaqinda ariza yuborgansiz. Administratorimiz tez orada siz bilan bog‘lanadi."
            if lead_time >= rate_cutoff:
                return "⏳ Iltimos, keyingi ariza yuborishdan oldin 1 daqiqa kuting."
    return None


async def save_lead(lead: dict) -> None:
    async with LEADS_LOCK:
        leads = _read_json_list_sync(LEADS_FILE)
        leads.append(lead)
        _write_json_list_sync(LEADS_FILE, leads)


async def update_lead_status(lead_id: str, new_status: str) -> dict | None:
    async with LEADS_LOCK:
        leads = _read_json_list_sync(LEADS_FILE)
        updated = None
        for item in leads:
            if item.get("id") == lead_id:
                item["status"] = new_status
                updated = item
                break
        if updated is not None:
            _write_json_list_sync(LEADS_FILE, leads)
        return updated


def is_admin(user_id: int | None) -> bool:
    return bool(ADMIN_ID and user_id == ADMIN_ID)


def normalize_phone(raw: str) -> str | None:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not (9 <= len(digits) <= 15):
        return None
    if len(set(digits)) == 1:
        return None
    if len(digits) == 9:
        digits = "998" + digits
    if digits.startswith("998") and len(digits) == 12 and len(set(digits[3:])) == 1:
        return None
    return f"+{digits}"


class EnrollState(StatesGroup):
    course = State()
    name = State()
    phone = State()


class BroadcastState(StatesGroup):
    waiting_message = State()


def main_menu() -> ReplyKeyboardMarkup:
    rows = []
    if WEBAPP_URL:
        rows.append([KeyboardButton(text="🚀 Tezkor ro‘yxatdan o‘tish (App)", web_app=WebAppInfo(url=WEBAPP_URL))])
    rows.extend(
        [
            [KeyboardButton(text="📚 Kurslar"), KeyboardButton(text="📝 Sinov darsiga yozilish")],
            [KeyboardButton(text="📍 Manzil va aloqa"), KeyboardButton(text="ℹ️ Markaz haqida")],
            [KeyboardButton(text="❓ Ko‘p beriladigan savollar")],
        ]
    )
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def courses_keyboard(courses: list, prefix: str = "course:") -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=c["title"], callback_data=f"{prefix}{c['id']}")]
        for c in courses
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def phone_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 Telefon raqamni yuborish", request_contact=True)],
            [KeyboardButton(text="❌ Bekor qilish")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def cancel_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ Bekor qilish")]],
        resize_keyboard=True,
    )


def admin_lead_keyboard(lead: dict) -> InlineKeyboardMarkup:
    lead_id = lead["id"]
    username = str(lead.get("username", ""))
    if username.startswith("@") and len(username) > 1:
        contact_url = f"https://t.me/{username[1:]}"
    else:
        contact_url = f"tg://user?id={lead['user_id']}"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Bog‘lanildi", callback_data=f"lead_status:{lead_id}:contacted"),
                InlineKeyboardButton(text="❌ Rad etildi", callback_data=f"lead_status:{lead_id}:rejected"),
            ],
            [InlineKeyboardButton(text="💬 Mijozga yozish", url=contact_url)],
        ]
    )


def format_admin_lead_text(lead: dict) -> str:
    source = html.escape(lead.get("source", "Bot"))
    course = html.escape(lead.get("course", ""))
    name = html.escape(lead.get("name", ""))
    phone = html.escape(lead.get("phone", ""))
    username = html.escape(lead.get("username", "yo‘q"))
    status_label = STATUS_LABELS.get(lead.get("status", "new"), "🆕 Yangi")

    return (
        f"🔥 <b>Yangi ariza ({source})!</b>\n\n"
        f"📚 Kurs: <b>{course}</b>\n"
        f"👤 Ism: {name}\n"
        f"📞 Telefon: {phone}\n"
        f"💬 Telegram: {username} (<code>{lead['user_id']}</code>)\n"
        f"🕒 Vaqt: {html.escape(lead.get('time', ''))}\n"
        f"📌 Holat: <b>{status_label}</b>"
    )


async def process_new_lead(
    message: Message,
    bot: Bot,
    name: str,
    phone: str,
    course: str,
    source: str,
) -> None:
    await register_user(message.from_user.id)
    spam_msg = await check_lead_spam(message.from_user.id, course)
    if spam_msg:
        await message.answer(spam_msg, reply_markup=main_menu())
        return

    lead = {
        "id": uuid.uuid4().hex[:8],
        "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source": source,
        "status": "new",
        "user_id": message.from_user.id,
        "username": f"@{message.from_user.username}" if message.from_user.username else "yo‘q",
        "name": name,
        "phone": phone,
        "course": course,
    }
    await save_lead(lead)

    safe_name = html.escape(lead["name"])
    safe_phone = html.escape(lead["phone"])
    safe_course = html.escape(lead["course"])
    suffix = " (Mini App)" if source == "Mini App" else ""

    await message.answer(
        f"✅ <b>Arizangiz qabul qilindi!</b>{suffix}\n\n"
        f"👤 Ism: {safe_name}\n"
        f"📞 Raqam: {safe_phone}\n"
        f"📚 Kurs: {safe_course}\n\n"
        "Administratorimiz tez orada siz bilan bog‘lanadi.",
        reply_markup=main_menu(),
    )

    if ADMIN_ID:
        try:
            await bot.send_message(
                ADMIN_ID,
                format_admin_lead_text(lead),
                reply_markup=admin_lead_keyboard(lead),
            )
        except Exception as exc:
            logger.warning("Adminga xabar yuborib bo‘lmadi: %s", exc)


dp = Dispatcher(storage=MemoryStorage())


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await register_user(message.from_user.id)
    data = load_data()
    text = data["welcome_text"].format(center_name=html.escape(data["center_name"]))
    await message.answer(text, reply_markup=main_menu())


@dp.message(F.text == "❌ Bekor qilish")
async def cancel_action(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Amal bekor qilindi. Asosiy menyu:", reply_markup=main_menu())


@dp.message(F.text == "📚 Kurslar")
async def show_courses(message: Message, state: FSMContext) -> None:
    await state.clear()
    data = load_data()
    await message.answer(
        "👇 O‘zingizni qiziqtirgan kursni tanlang:",
        reply_markup=courses_keyboard(data["courses"], prefix="course:"),
    )


@dp.message(F.text == "📝 Sinov darsiga yozilish")
async def start_enroll(message: Message, state: FSMContext) -> None:
    await state.clear()
    data = load_data()
    await state.set_state(EnrollState.course)
    await message.answer(
        "📝 <b>Bepul sinov darsiga yozilish</b>\n\n1/3. Qaysi kursni tanlaysiz?",
        reply_markup=courses_keyboard(data["courses"], prefix="enroll:"),
    )


@dp.message(F.text == "📍 Manzil va aloqa")
async def show_contact(message: Message, state: FSMContext) -> None:
    await state.clear()
    data = load_data()
    text = (
        f"<b>{html.escape(data['center_name'])}</b>\n\n"
        f"📍 Manzil: {html.escape(data['address'])}\n"
        f"🕒 Ish vaqti: {html.escape(data['working_hours'])}\n"
        f"📞 Telefon: {html.escape(data['phone'])}"
    )
    buttons = []
    if data.get("instagram"):
        buttons.append(InlineKeyboardButton(text="📸 Instagram", url=data["instagram"]))
    if data.get("telegram_channel"):
        buttons.append(InlineKeyboardButton(text="📢 Telegram kanal", url=data["telegram_channel"]))
    kb = InlineKeyboardMarkup(inline_keyboard=[buttons]) if buttons else None

    await message.answer(text, reply_markup=kb)
    loc = data.get("location")
    if loc and loc.get("latitude") and loc.get("longitude"):
        await message.answer_location(latitude=loc["latitude"], longitude=loc["longitude"])


@dp.message(F.text == "ℹ️ Markaz haqida")
async def show_about(message: Message, state: FSMContext) -> None:
    await state.clear()
    data = load_data()
    await message.answer(data["about_text"].format(center_name=html.escape(data["center_name"])))


@dp.message(F.text == "❓ Ko‘p beriladigan savollar")
async def show_faq(message: Message, state: FSMContext) -> None:
    await state.clear()
    data = load_data()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=item["q"], callback_data=f"faq:{idx}")]
            for idx, item in enumerate(data["faq"])
        ]
    )
    await message.answer("❓ Savolni tanlang:", reply_markup=kb)


@dp.message(Command("stats"))
async def cmd_stats(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    leads = await load_leads()
    by_status = {"new": 0, "contacted": 0, "rejected": 0}
    for item in leads:
        st = item.get("status", "new")
        by_status[st] = by_status.get(st, 0) + 1
    await message.answer(
        f"📊 <b>Arizalar statistikasi</b>\n\n"
        f"Jami: <b>{len(leads)}</b>\n"
        f"🆕 Yangi: <b>{by_status['new']}</b>\n"
        f"✅ Bog‘lanildi: <b>{by_status['contacted']}</b>\n"
        f"❌ Rad etildi: <b>{by_status['rejected']}</b>"
    )


@dp.message(Command("leads"))
async def cmd_leads(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    leads = await load_leads()
    if not leads:
        await message.answer("Hozircha arizalar yo‘q.")
        return
    last = leads[-10:][::-1]
    lines = ["📋 <b>Oxirgi arizalar:</b>\n"]
    for i, item in enumerate(last, 1):
        st = STATUS_LABELS.get(item.get("status", "new"), "🆕 Yangi")
        name = html.escape(item.get("name", ""))
        phone = html.escape(item.get("phone", ""))
        course = html.escape(item.get("course", ""))
        lead_time = html.escape(item.get("time", ""))
        lines.append(f"{i}. {st} | <b>{name}</b> | {phone} | {course} ({lead_time})")
    await message.answer("\n".join(lines))


@dp.message(Command("export"))
async def cmd_export(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    leads = await load_leads()
    if not leads:
        await message.answer("Eksport qilish uchun arizalar yo‘q.")
        return

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "Vaqt", "Manba", "Holat", "Kurs", "Ism", "Telefon", "Telegram", "User ID"])
    for item in leads:
        writer.writerow(
            [
                item.get("id", ""),
                item.get("time", ""),
                item.get("source", "Bot"),
                item.get("status", "new"),
                item.get("course", ""),
                item.get("name", ""),
                item.get("phone", ""),
                item.get("username", ""),
                item.get("user_id", ""),
            ]
        )

    csv_bytes = buf.getvalue().encode("utf-8-sig")
    filename = f"arizalar_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    await message.answer_document(
        BufferedInputFile(csv_bytes, filename=filename),
        caption=f"📁 Jami {len(leads)} ta ariza eksport qilindi.",
    )


@dp.message(Command("broadcast"))
async def cmd_broadcast(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    users = await load_users()
    await state.set_state(BroadcastState.waiting_message)
    await message.answer(
        f"📢 <b>E’lon tarqatish</b>\n\n"
        f"Bazadagi foydalanuvchilar: <b>{len(users)} ta</b>\n"
        "Yubormoqchi bo‘lgan xabaringizni (matn, rasm yoki video) yuboring:",
        reply_markup=cancel_keyboard(),
    )


@dp.message(BroadcastState.waiting_message)
async def process_broadcast(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    await state.clear()
    users = await load_users()
    if not users:
        await message.answer("Hozircha foydalanuvchilar bazasi bo‘sh.", reply_markup=main_menu())
        return

    sent = 0
    failed = 0
    for uid in users:
        try:
            await message.copy_to(chat_id=uid)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    await message.answer(
        f"✅ <b>E’lon tarqatish yakunlandi!</b>\n\n"
        f"📨 Yetib bordi: <b>{sent}</b>\n"
        f"⚠️ Yetib bormadi: <b>{failed}</b>",
        reply_markup=main_menu(),
    )


@dp.callback_query(F.data.startswith("course:"))
async def course_detail(callback: CallbackQuery) -> None:
    course_id = callback.data.split(":", 1)[1]
    data = load_data()
    course = next((c for c in data["courses"] if c["id"] == course_id), None)
    if not course:
        await callback.answer("Kurs topilmadi", show_alert=True)
        return

    text = (
        f"<b>{html.escape(course['title'])}</b>\n\n"
        f"{html.escape(course['description'])}\n\n"
        f"⏱ Davomiyligi: {html.escape(course['duration'])}\n"
        f"💰 Narxi: <b>{html.escape(course['price'])}</b>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📝 Shu kursga yozilish", callback_data=f"enroll:{course['id']}")],
            [InlineKeyboardButton(text="⬅️ Barcha kurslar", callback_data="back:courses")],
        ]
    )
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data == "back:courses")
async def back_to_courses(callback: CallbackQuery) -> None:
    data = load_data()
    await callback.message.edit_text(
        "👇 O‘zingizni qiziqtirgan kursni tanlang:",
        reply_markup=courses_keyboard(data["courses"], prefix="course:"),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("enroll:"))
async def enroll_course_chosen(callback: CallbackQuery, state: FSMContext) -> None:
    course_id = callback.data.split(":", 1)[1]
    data = load_data()
    course = next((c for c in data["courses"] if c["id"] == course_id), None)
    if not course:
        await callback.answer("Kurs topilmadi", show_alert=True)
        return

    await state.update_data(course_title=course["title"])
    await state.set_state(EnrollState.name)
    await callback.message.answer(
        f"Tanlangan kurs: <b>{html.escape(course['title'])}</b>\n\n2/3. Ism va familiyangizni kiriting:",
        reply_markup=cancel_keyboard(),
    )
    await callback.answer()


@dp.message(EnrollState.name)
async def enroll_name_entered(message: Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("Iltimos, ism va familiyangizni matn shaklida kiriting:")
        return
    name = message.text.strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer("Iltimos, ismingizni to‘g‘ri va to‘liqroq kiriting (2–80 belgi):")
        return
    await state.update_data(name=name)
    await state.set_state(EnrollState.phone)
    await message.answer(
        "3/3. Telefon raqamingizni yuboring (tugmani bosing yoki +998901234567 shaklida yozing):",
        reply_markup=phone_keyboard(),
    )


@dp.message(EnrollState.phone)
async def enroll_phone_entered(message: Message, state: FSMContext, bot: Bot) -> None:
    if message.contact:
        raw_phone = message.contact.phone_number
    elif message.text:
        raw_phone = message.text.strip()
    else:
        await message.answer("Iltimos, telefon raqamni yuboring yoki matn shaklida kiriting:")
        return

    phone = normalize_phone(raw_phone)
    if not phone:
        await message.answer(
            "Telefon raqam noto‘g‘ri ko‘rinadi. Masalan +998901234567 shaklida kiriting yoki tugmani bosing:"
        )
        return

    user_data = await state.get_data()
    await state.clear()

    await process_new_lead(
        message=message,
        bot=bot,
        name=user_data["name"],
        phone=phone,
        course=user_data["course_title"],
        source="Bot",
    )


@dp.callback_query(F.data.startswith("faq:"))
async def faq_answer(callback: CallbackQuery) -> None:
    raw_idx = callback.data.split(":", 1)[1]
    try:
        idx = int(raw_idx)
    except ValueError:
        await callback.answer("Savol topilmadi", show_alert=True)
        return

    data = load_data()
    faq_list = data.get("faq", [])
    if idx < 0 or idx >= len(faq_list):
        await callback.answer("Savol topilmadi", show_alert=True)
        return

    item = faq_list[idx]
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Barcha savollar", callback_data="back:faq")]]
    )
    await callback.message.edit_text(
        f"<b>{html.escape(item['q'])}</b>\n\n{html.escape(item['a'])}",
        reply_markup=kb,
    )
    await callback.answer()


@dp.callback_query(F.data == "back:faq")
async def back_to_faq(callback: CallbackQuery) -> None:
    data = load_data()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=item["q"], callback_data=f"faq:{idx}")]
            for idx, item in enumerate(data["faq"])
        ]
    )
    await callback.message.edit_text("❓ Savolni tanlang:", reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data.startswith("lead_status:"))
async def change_lead_status(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return

    parts = callback.data.split(":")
    if len(parts) != 3:
        await callback.answer("Noto‘g‘ri buyruq", show_alert=True)
        return

    _, lead_id, new_status = parts
    if new_status not in STATUS_LABELS:
        await callback.answer("Noto‘g‘ri holat", show_alert=True)
        return

    updated = await update_lead_status(lead_id, new_status)
    if not updated:
        await callback.answer("Ariza topilmadi", show_alert=True)
        return

    await callback.message.edit_text(
        format_admin_lead_text(updated),
        reply_markup=admin_lead_keyboard(updated),
    )
    await callback.answer(f"Holat yangilandi: {STATUS_LABELS[new_status]}")


@dp.message(F.web_app_data)
async def handle_webapp_data(message: Message, bot: Bot) -> None:
    try:
        payload = json.loads(message.web_app_data.data)
    except json.JSONDecodeError:
        await message.answer("Ma’lumotni o‘qib bo‘lmadi. Qaytadan urinib ko‘ring.")
        return

    if not isinstance(payload, dict) or payload.get("action") != "enroll":
        return

    name = str(payload.get("name", "")).strip()
    course = str(payload.get("course", "")).strip()
    phone = normalize_phone(str(payload.get("phone", "")).strip())

    if len(name) < 2 or len(name) > 80 or not course or not phone:
        await message.answer(
            "⚠️ Yuborilgan ma’lumotlar to‘liq emas yoki noto‘g‘ri. Iltimos, qaytadan urinib ko‘ring.",
            reply_markup=main_menu(),
        )
        return

    await process_new_lead(
        message=message,
        bot=bot,
        name=name,
        phone=phone,
        course=course,
        source="Mini App",
    )


@dp.message()
async def fallback_message(message: Message) -> None:
    await message.answer(
        "👇 Kerakli bo‘limni quyidagi menyudan tanlang:",
        reply_markup=main_menu(),
    )


@dp.error()
async def global_error_handler(event: ErrorEvent, bot: Bot) -> None:
    logger.exception("Kutilmagan xatolik: %s", event.exception)
    if ADMIN_ID:
        err_text = html.escape(str(event.exception)[:300])
        try:
            await bot.send_message(ADMIN_ID, f"⚠️ <b>Bot xatoligi:</b>\n<code>{err_text}</code>")
        except Exception:
            pass


async def setup_bot_commands(bot: Bot) -> None:
    await bot.set_my_commands([BotCommand(command="start", description="Asosiy menyu")])
    if ADMIN_ID:
        try:
            await bot.set_my_commands(
                [
                    BotCommand(command="start", description="Asosiy menyu"),
                    BotCommand(command="stats", description="Arizalar statistikasi"),
                    BotCommand(command="leads", description="Oxirgi 10 ta ariza"),
                    BotCommand(command="export", description="Arizalarni CSV yuklash"),
                    BotCommand(command="broadcast", description="Hammaga e’lon yuborish"),
                ],
                scope=BotCommandScopeChat(chat_id=ADMIN_ID),
            )
        except Exception as exc:
            logger.warning("Admin buyruqlarini sozlab bo‘lmadi: %s", exc)


async def health_handler(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


async def index_handler(_request: web.Request) -> web.StreamResponse:
    return web.FileResponse(BASE_DIR / "webapp" / "index.html")


async def data_handler(_request: web.Request) -> web.StreamResponse:
    return web.FileResponse(DATA_FILE)


async def start_web_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/health", health_handler)
    app.router.add_get("/", index_handler)
    app.router.add_get("/webapp/index.html", index_handler)
    app.router.add_get("/data.json", data_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Web server 0.0.0.0:%s portida ishga tushdi", port)
    return runner


async def main() -> None:
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOTFATHER_TOKEN_HERE":
        raise RuntimeError(
            ".env faylida BOT_TOKEN ni kiriting! (.env.example dan nusxa oling)"
        )
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await setup_bot_commands(bot)
    runner = await start_web_server()
    try:
        logger.info("Bot ishga tushmoqda...")
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
