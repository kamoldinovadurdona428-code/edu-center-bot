import asyncio
import csv
import hashlib
import hmac
import html
import io
import json
import logging
import os
import sqlite3
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramRetryAfter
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
DB_FILE = BASE_DIR / "bot.db"

DB_LOCK = asyncio.Lock()
DUPLICATE_WINDOW = timedelta(minutes=10)
RATE_LIMIT_WINDOW = timedelta(minutes=1)

load_dotenv(BASE_DIR / ".env")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()


def _parse_int(raw: str) -> int | None:
    val = raw.strip()
    if val and val.lstrip("-").isdigit():
        return int(val)
    return None


def _parse_admin_config() -> tuple[set[int], int | None]:
    admin_ids: set[int] = set()
    raw_ids = os.getenv("ADMIN_IDS", "")
    for part in raw_ids.split(","):
        parsed = _parse_int(part)
        if parsed and parsed > 0:
            admin_ids.add(parsed)

    legacy_admin = _parse_int(os.getenv("ADMIN_ID", ""))
    if legacy_admin and legacy_admin > 0:
        admin_ids.add(legacy_admin)

    leads_chat_id = _parse_int(os.getenv("LEADS_CHAT_ID", ""))
    if leads_chat_id is None:
        if legacy_admin is not None:
            leads_chat_id = legacy_admin
        elif admin_ids:
            leads_chat_id = next(iter(admin_ids))

    return admin_ids, leads_chat_id


ADMIN_IDS, LEADS_CHAT_ID = _parse_admin_config()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

STATUS_LABELS = {
    "new": "🆕 Yangi",
    "contacted": "✅ Bog‘lanildi",
    "rejected": "❌ Rad etildi",
}

LEAD_TYPE_LABELS = {
    "trial": "📝 Sinov darsi",
    "consultation": "💬 Konsultatsiya",
}

_DATA_CACHE: dict = {"mtime": 0.0, "data": {}}

I18N = {
    "uz": {
        "btn_app": "🚀 Tezkor ro‘yxatdan o‘tish (App)",
        "btn_courses": "📚 Kurslar",
        "btn_enroll": "📝 Sinov darsiga yozilish",
        "btn_consult": "💬 Konsultatsiya / Savol",
        "btn_contact": "📍 Manzil va aloqa",
        "btn_about": "ℹ️ Markaz haqida",
        "btn_faq": "❓ Savollar (FAQ)",
        "btn_lang": "🌐 Til: O‘zbekcha / Русский",
        "btn_cancel": "❌ Bekor qilish",
        "btn_skip": "⏭ O‘tkazib yuborish",
        "btn_share_phone": "📱 Telefon raqamni yuborish",
        "btn_enroll_this": "📝 Shu kursga yozilish",
        "btn_all_courses": "⬅️ Barcha kurslar",
        "btn_all_faq": "⬅️ Barcha savollar",
        "cancelled": "Amal bekor qilindi. Asosiy menyu:",
        "choose_course": "👇 O‘zingizni qiziqtirgan kursni tanlang:",
        "enroll_step1": "📝 <b>Bepul sinov darsiga yozilish</b>\n\n1/4. Qaysi kursni tanlaysiz?",
        "enroll_step2": "Tanlangan kurs: <b>{course}</b>\n\n2/4. Ism va familiyangizni kiriting:",
        "enroll_step3": "3/4. Telefon raqamingizni yuboring (tugmani bosing yoki +998901234567 shaklida yozing):",
        "enroll_step4": "4/4. Qo‘shimcha izoh yoki savolingiz bormi? (ixtiyoriy — bo‘lmasa «⏭ O‘tkazib yuborish» ni bosing):",
        "consult_step1": "💬 <b>Bepul konsultatsiya / Savol berish</b>\n\n1/3. Qaysi masala bo‘yicha yordam kerak? Savolingizni qisqacha yozing:",
        "consult_step2": "2/3. Ism va familiyangizni kiriting:",
        "consult_step3": "3/3. Telefon raqamingizni yuboring (tugmani bosing yoki +998901234567 shaklida yozing):",
        "err_text_only": "Iltimos, ma’lumotni matn shaklida kiriting:",
        "err_name": "Iltimos, ismingizni to‘g‘ri va to‘liqroq kiriting (2–80 belgi):",
        "err_note": "Iltimos, savolingizni biroz batafsilroq yozing (kamida 3 belgi):",
        "err_phone": "Telefon raqam noto‘g‘ri ko‘rinadi. Masalan +998901234567 shaklida kiriting yoki tugmani bosing:",
        "err_course_nf": "Kurs topilmadi",
        "err_faq_nf": "Savol topilmadi",
        "err_webapp_bad": "⚠️ Yuborilgan ma’lumotlar to‘liq emas yoki noto‘g‘ri. Iltimos, qaytadan urinib ko‘ring.",
        "err_webapp_parse": "Ma’lumotni o‘qib bo‘lmadi. Qaytadan urinib ko‘ring.",
        "dup_lead": "ℹ️ Siz bu yo‘nalish bo‘yicha yaqinda ariza yuborgansiz. Administratorimiz tez orada siz bilan bog‘lanadi.",
        "rate_limit": "⏳ Iltimos, keyingi ariza yuborishdan oldin 1 daqiqa kuting.",
        "lead_ok_trial": "✅ <b>Arizangiz qabul qilindi!</b>{suffix}\n\n👤 Ism: {name}\n📞 Raqam: {phone}\n📚 Kurs: {course}\n\nAdministratorimiz tez orada siz bilan bog‘lanadi.",
        "lead_ok_consult": "✅ <b>Murojaatingiz qabul qilindi!</b>{suffix}\n\n👤 Ism: {name}\n📞 Raqam: {phone}\n💬 Savol: {note}\n\nMutaxassisimiz tez orada siz bilan bog‘lanadi.",
        "address_lbl": "📍 Manzil",
        "hours_lbl": "🕒 Ish vaqti",
        "phone_lbl": "📞 Telefon",
        "duration_lbl": "⏱ Davomiyligi",
        "price_lbl": "💰 Narxi",
        "faq_prompt": "❓ Savolni tanlang:",
        "fallback": "👇 Kerakli bo‘limni quyidagi menyudan tanlang:",
        "lang_choose": "🌐 Tilni tanlang / Выберите язык:",
        "lang_saved": "✅ Til o‘zbekchaga o‘zgartirildi.",
        "consult_course_name": "Konsultatsiya",
    },
    "ru": {
        "btn_app": "🚀 Быстрая запись (App)",
        "btn_courses": "📚 Курсы",
        "btn_enroll": "📝 Запись на пробный урок",
        "btn_consult": "💬 Консультация / Вопрос",
        "btn_contact": "📍 Адрес и контакты",
        "btn_about": "ℹ️ О центре",
        "btn_faq": "❓ Частые вопросы",
        "btn_lang": "🌐 Til: O‘zbekcha / Русский",
        "btn_cancel": "❌ Отмена",
        "btn_skip": "⏭ Пропустить",
        "btn_share_phone": "📱 Поделиться номером",
        "btn_enroll_this": "📝 Записаться на этот курс",
        "btn_all_courses": "⬅️ Все курсы",
        "btn_all_faq": "⬅️ Все вопросы",
        "cancelled": "Действие отменено. Главное меню:",
        "choose_course": "👇 Выберите интересующий вас курс:",
        "enroll_step1": "📝 <b>Запись на бесплатный пробный урок</b>\n\n1/4. Какой курс вы выбираете?",
        "enroll_step2": "Выбранный курс: <b>{course}</b>\n\n2/4. Введите ваше имя и фамилию:",
        "enroll_step3": "3/4. Отправьте ваш номер телефона (нажмите кнопку или введите в формате +998901234567):",
        "enroll_step4": "4/4. Есть ли дополнительный комментарий или вопрос? (необязательно — нажмите «⏭ Пропустить»):",
        "consult_step1": "💬 <b>Бесплатная консультация / Вопрос</b>\n\n1/3. По какому вопросу вам нужна помощь? Кратко опишите:",
        "consult_step2": "2/3. Введите ваше имя и фамилию:",
        "consult_step3": "3/3. Отправьте ваш номер телефона (нажмите кнопку или введите в формате +998901234567):",
        "err_text_only": "Пожалуйста, введите данные в виде текста:",
        "err_name": "Пожалуйста, введите полное имя (2–80 символов):",
        "err_note": "Пожалуйста, опишите ваш вопрос чуть подробнее (минимум 3 символа):",
        "err_phone": "Номер телефона выглядит некорректно. Введите в формате +998901234567 или нажмите кнопку:",
        "err_course_nf": "Курс не найден",
        "err_faq_nf": "Вопрос не найден",
        "err_webapp_bad": "⚠️ Отправленные данные неполные или некорректные. Попробуйте ещё раз.",
        "err_webapp_parse": "Не удалось прочитать данные. Попробуйте ещё раз.",
        "dup_lead": "ℹ️ Вы недавно уже оставляли заявку по этому направлению. Наш администратор скоро свяжется с вами.",
        "rate_limit": "⏳ Пожалуйста, подождите 1 минуту перед отправкой следующей заявки.",
        "lead_ok_trial": "✅ <b>Ваша заявка принята!</b>{suffix}\n\n👤 Имя: {name}\n📞 Телефон: {phone}\n📚 Курс: {course}\n\nНаш администратор скоро свяжется с вами.",
        "lead_ok_consult": "✅ <b>Ваше обращение принято!</b>{suffix}\n\n👤 Имя: {name}\n📞 Телефон: {phone}\n💬 Вопрос: {note}\n\nНаш специалист скоро свяжется с вами.",
        "address_lbl": "📍 Адрес",
        "hours_lbl": "🕒 Режим работы",
        "phone_lbl": "📞 Телефон",
        "duration_lbl": "⏱ Длительность",
        "price_lbl": "💰 Стоимость",
        "faq_prompt": "❓ Выберите вопрос:",
        "fallback": "👇 Выберите нужный раздел в меню ниже:",
        "lang_choose": "🌐 Tilni tanlang / Выберите язык:",
        "lang_saved": "✅ Язык изменён на русский.",
        "consult_course_name": "Консультация",
    },
}


def t(lang: str, key: str) -> str:
    return I18N.get(lang, I18N["uz"]).get(key, I18N["uz"][key])


def load_data() -> dict:
    try:
        mtime = DATA_FILE.stat().st_mtime
    except OSError:
        mtime = 0.0
    if mtime != _DATA_CACHE["mtime"] or not _DATA_CACHE["data"]:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            _DATA_CACHE["data"] = json.load(f)
            _DATA_CACHE["mtime"] = mtime
    return _DATA_CACHE["data"]


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def _normalize_timestamp(raw: str) -> str:
    raw = (raw or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _init_db_sync() -> None:
    with _get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                lang TEXT NOT NULL DEFAULT 'uz',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS leads (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                source TEXT NOT NULL,
                lead_type TEXT NOT NULL DEFAULT 'trial',
                status TEXT NOT NULL DEFAULT 'new',
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                name TEXT NOT NULL,
                phone TEXT NOT NULL,
                course TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT ''
            )
            """
        )

        # Migrate legacy users.json if users table is empty
        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if user_count == 0 and USERS_FILE.exists():
            try:
                raw_users = json.loads(USERS_FILE.read_text(encoding="utf-8"))
                if isinstance(raw_users, list):
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    for uid in raw_users:
                        if isinstance(uid, int):
                            conn.execute(
                                "INSERT OR IGNORE INTO users (user_id, lang, created_at) VALUES (?, 'uz', ?)",
                                (uid, now_str),
                            )
            except (json.JSONDecodeError, OSError):
                pass

        # Migrate legacy leads.json if leads table is empty
        lead_count = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
        if lead_count == 0 and LEADS_FILE.exists():
            try:
                raw_leads = json.loads(LEADS_FILE.read_text(encoding="utf-8"))
                if isinstance(raw_leads, list):
                    for item in raw_leads:
                        if not isinstance(item, dict):
                            continue
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO leads
                            (id, created_at, source, lead_type, status, user_id, username, name, phone, course, note)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                str(item.get("id") or uuid.uuid4().hex[:8]),
                                _normalize_timestamp(str(item.get("time", ""))),
                                str(item.get("source", "Bot")),
                                str(item.get("lead_type", "trial")),
                                str(item.get("status", "new")),
                                int(item.get("user_id", 0)),
                                str(item.get("username", "yo‘q")),
                                str(item.get("name", "")),
                                str(item.get("phone", "")),
                                str(item.get("course", "")),
                                str(item.get("note", "")),
                            ),
                        )
            except (json.JSONDecodeError, OSError, ValueError):
                pass
        conn.commit()


async def init_db() -> None:
    async with DB_LOCK:
        await asyncio.to_thread(_init_db_sync)


def _register_user_sync(user_id: int) -> None:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id, lang, created_at) VALUES (?, 'uz', ?)",
            (user_id, now_str),
        )
        conn.commit()


async def register_user(user_id: int) -> None:
    async with DB_LOCK:
        await asyncio.to_thread(_register_user_sync, user_id)


def _get_user_lang_sync(user_id: int) -> str:
    with _get_conn() as conn:
        row = conn.execute("SELECT lang FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if row and row["lang"] in ("uz", "ru"):
            return row["lang"]
        return "uz"


async def get_user_lang(user_id: int) -> str:
    async with DB_LOCK:
        return await asyncio.to_thread(_get_user_lang_sync, user_id)


def _set_user_lang_sync(user_id: int, lang: str) -> None:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _get_conn() as conn:
        conn.execute(
            """
            INSERT INTO users (user_id, lang, created_at) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET lang = excluded.lang
            """,
            (user_id, lang, now_str),
        )
        conn.commit()


async def set_user_lang(user_id: int, lang: str) -> None:
    async with DB_LOCK:
        await asyncio.to_thread(_set_user_lang_sync, user_id, lang)


def _load_users_sync() -> list[int]:
    with _get_conn() as conn:
        rows = conn.execute("SELECT user_id FROM users").fetchall()
        return [int(r["user_id"]) for r in rows]


async def load_users() -> list[int]:
    async with DB_LOCK:
        return await asyncio.to_thread(_load_users_sync)


def _load_leads_sync() -> list[dict]:
    with _get_conn() as conn:
        rows = conn.execute("SELECT * FROM leads ORDER BY rowid ASC").fetchall()
        return [dict(r) for r in rows]


async def load_leads() -> list[dict]:
    async with DB_LOCK:
        return await asyncio.to_thread(_load_leads_sync)


def _check_lead_spam_sync(user_id: int, course: str) -> str | None:
    now = datetime.now()
    dup_cutoff = (now - DUPLICATE_WINDOW).strftime("%Y-%m-%d %H:%M:%S")
    rate_cutoff = (now - RATE_LIMIT_WINDOW).strftime("%Y-%m-%d %H:%M:%S")
    with _get_conn() as conn:
        dup_row = conn.execute(
            "SELECT 1 FROM leads WHERE user_id = ? AND course = ? AND created_at >= ? LIMIT 1",
            (user_id, course, dup_cutoff),
        ).fetchone()
        if dup_row:
            return "dup_lead"
        rate_row = conn.execute(
            "SELECT 1 FROM leads WHERE user_id = ? AND created_at >= ? LIMIT 1",
            (user_id, rate_cutoff),
        ).fetchone()
        if rate_row:
            return "rate_limit"
    return None


async def check_lead_spam(user_id: int, course: str, lang: str) -> str | None:
    async with DB_LOCK:
        key = await asyncio.to_thread(_check_lead_spam_sync, user_id, course)
        return t(lang, key) if key else None


def _save_lead_sync(lead: dict) -> None:
    with _get_conn() as conn:
        conn.execute(
            """
            INSERT INTO leads
            (id, created_at, source, lead_type, status, user_id, username, name, phone, course, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lead["id"],
                lead["created_at"],
                lead["source"],
                lead["lead_type"],
                lead["status"],
                lead["user_id"],
                lead["username"],
                lead["name"],
                lead["phone"],
                lead["course"],
                lead["note"],
            ),
        )
        conn.commit()


async def save_lead(lead: dict) -> None:
    async with DB_LOCK:
        await asyncio.to_thread(_save_lead_sync, lead)


def _update_lead_status_sync(lead_id: str, new_status: str) -> dict | None:
    with _get_conn() as conn:
        cur = conn.execute("UPDATE leads SET status = ? WHERE id = ?", (new_status, lead_id))
        conn.commit()
        if cur.rowcount == 0:
            return None
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return dict(row) if row else None


async def update_lead_status(lead_id: str, new_status: str) -> dict | None:
    async with DB_LOCK:
        return await asyncio.to_thread(_update_lead_status_sync, lead_id, new_status)


def is_admin(user_id: int | None) -> bool:
    return bool(user_id and user_id in ADMIN_IDS)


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


def verify_webapp_init_data(init_data: str, bot_token: str, max_age_seconds: int = 86400) -> dict | None:
    if not init_data or not bot_token:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    except ValueError:
        return None

    received_hash = pairs.pop("hash", None)
    if not received_hash:
        return None

    auth_date_raw = pairs.get("auth_date", "")
    if not auth_date_raw.isdigit():
        return None
    if abs(int(time.time()) - int(auth_date_raw)) > max_age_seconds:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        return None

    user_raw = pairs.get("user")
    if not user_raw:
        return None
    try:
        user_obj = json.loads(user_raw)
        return user_obj if isinstance(user_obj, dict) and user_obj.get("id") else None
    except json.JSONDecodeError:
        return None


class EnrollState(StatesGroup):
    course = State()
    name = State()
    phone = State()
    note = State()


class ConsultState(StatesGroup):
    note = State()
    name = State()
    phone = State()


class BroadcastState(StatesGroup):
    waiting_message = State()


def main_menu(lang: str = "uz") -> ReplyKeyboardMarkup:
    rows = []
    if WEBAPP_URL:
        rows.append([KeyboardButton(text=t(lang, "btn_app"), web_app=WebAppInfo(url=WEBAPP_URL))])
    rows.extend(
        [
            [KeyboardButton(text=t(lang, "btn_courses")), KeyboardButton(text=t(lang, "btn_enroll"))],
            [KeyboardButton(text=t(lang, "btn_consult")), KeyboardButton(text=t(lang, "btn_contact"))],
            [KeyboardButton(text=t(lang, "btn_about")), KeyboardButton(text=t(lang, "btn_faq"))],
            [KeyboardButton(text=t(lang, "btn_lang"))],
        ]
    )
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def courses_keyboard(courses: list, prefix: str = "course:", lang: str = "uz") -> InlineKeyboardMarkup:
    rows = []
    for c in courses:
        title = c.get("title_ru") or c["title"] if lang == "ru" else c["title"]
        rows.append([InlineKeyboardButton(text=title, callback_data=f"{prefix}{c['id']}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def phone_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=t(lang, "btn_share_phone"), request_contact=True)],
            [KeyboardButton(text=t(lang, "btn_cancel"))],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def cancel_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t(lang, "btn_cancel"))]],
        resize_keyboard=True,
    )


def note_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=t(lang, "btn_skip"))],
            [KeyboardButton(text=t(lang, "btn_cancel"))],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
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
    lead_type_label = LEAD_TYPE_LABELS.get(lead.get("lead_type", "trial"), "📝 Sinov darsi")
    course = html.escape(lead.get("course", ""))
    name = html.escape(lead.get("name", ""))
    phone = html.escape(lead.get("phone", ""))
    username = html.escape(lead.get("username", "yo‘q"))
    note = html.escape(lead.get("note", "").strip())
    status_label = STATUS_LABELS.get(lead.get("status", "new"), "🆕 Yangi")

    lines = [
        f"🔥 <b>Yangi ariza ({source})!</b>",
        "",
        f"🏷 Turi: <b>{lead_type_label}</b>",
        f"📚 Yo‘nalish: <b>{course}</b>",
        f"👤 Ism: {name}",
        f"📞 Telefon: {phone}",
        f"💬 Telegram: {username} (<code>{lead['user_id']}</code>)",
    ]
    if note:
        lines.append(f"📝 Izoh/Savol: <i>{note}</i>")
    lines.append(f"🕒 Vaqt: {html.escape(lead.get('created_at', ''))}")
    lines.append(f"📌 Holat: <b>{status_label}</b>")
    return "\n".join(lines)


async def create_and_notify_lead(
    bot: Bot,
    user_id: int,
    username: str | None,
    name: str,
    phone: str,
    course: str,
    source: str,
    lead_type: str = "trial",
    note: str = "",
    lang: str = "uz",
) -> tuple[bool, str, dict | None]:
    await register_user(user_id)
    spam_msg = await check_lead_spam(user_id, course, lang)
    if spam_msg:
        return False, spam_msg, None

    lead = {
        "id": uuid.uuid4().hex[:8],
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "lead_type": lead_type,
        "status": "new",
        "user_id": user_id,
        "username": f"@{username}" if username else "yo‘q",
        "name": name,
        "phone": phone,
        "course": course,
        "note": note.strip()[:500],
    }
    await save_lead(lead)

    if LEADS_CHAT_ID:
        try:
            await bot.send_message(
                LEADS_CHAT_ID,
                format_admin_lead_text(lead),
                reply_markup=admin_lead_keyboard(lead),
            )
        except Exception as exc:
            logger.warning("Adminga xabar yuborib bo‘lmadi: %s", exc)

    suffix = " (Mini App)" if source == "Mini App" else ""
    safe_name = html.escape(lead["name"])
    safe_phone = html.escape(lead["phone"])
    safe_course = html.escape(lead["course"])
    safe_note = html.escape(lead["note"])

    if lead_type == "consultation":
        confirm_text = t(lang, "lead_ok_consult").format(
            suffix=suffix,
            name=safe_name,
            phone=safe_phone,
            note=safe_note or safe_course,
        )
    else:
        confirm_text = t(lang, "lead_ok_trial").format(
            suffix=suffix,
            name=safe_name,
            phone=safe_phone,
            course=safe_course,
        )
    return True, confirm_text, lead


dp = Dispatcher(storage=MemoryStorage())


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await register_user(message.from_user.id)
    lang = await get_user_lang(message.from_user.id)
    data = load_data()
    key = "welcome_text_ru" if lang == "ru" and data.get("welcome_text_ru") else "welcome_text"
    text = data[key].format(center_name=html.escape(data["center_name"]))
    await message.answer(text, reply_markup=main_menu(lang))


@dp.message(F.text.in_({I18N["uz"]["btn_cancel"], I18N["ru"]["btn_cancel"]}))
async def cancel_action(message: Message, state: FSMContext) -> None:
    await state.clear()
    lang = await get_user_lang(message.from_user.id)
    await message.answer(t(lang, "cancelled"), reply_markup=main_menu(lang))


@dp.message(F.text == I18N["uz"]["btn_lang"])
@dp.message(Command("lang"))
async def choose_language(message: Message, state: FSMContext) -> None:
    await state.clear()
    await register_user(message.from_user.id)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇺🇿 O‘zbekcha", callback_data="set_lang:uz"),
                InlineKeyboardButton(text="🇷🇺 Русский", callback_data="set_lang:ru"),
            ]
        ]
    )
    await message.answer(t("uz", "lang_choose"), reply_markup=kb)


@dp.callback_query(F.data.startswith("set_lang:"))
async def apply_language(callback: CallbackQuery) -> None:
    new_lang = callback.data.split(":", 1)[1]
    if new_lang not in ("uz", "ru"):
        await callback.answer()
        return
    await set_user_lang(callback.from_user.id, new_lang)
    await callback.message.answer(t(new_lang, "lang_saved"), reply_markup=main_menu(new_lang))
    await callback.answer()


@dp.message(F.text.in_({I18N["uz"]["btn_courses"], I18N["ru"]["btn_courses"]}))
async def show_courses(message: Message, state: FSMContext) -> None:
    await state.clear()
    await register_user(message.from_user.id)
    lang = await get_user_lang(message.from_user.id)
    data = load_data()
    await message.answer(
        t(lang, "choose_course"),
        reply_markup=courses_keyboard(data["courses"], prefix="course:", lang=lang),
    )


@dp.message(F.text.in_({I18N["uz"]["btn_enroll"], I18N["ru"]["btn_enroll"]}))
async def start_enroll(message: Message, state: FSMContext) -> None:
    await state.clear()
    await register_user(message.from_user.id)
    lang = await get_user_lang(message.from_user.id)
    data = load_data()
    await state.set_state(EnrollState.course)
    await message.answer(
        t(lang, "enroll_step1"),
        reply_markup=courses_keyboard(data["courses"], prefix="enroll:", lang=lang),
    )


@dp.message(F.text.in_({I18N["uz"]["btn_consult"], I18N["ru"]["btn_consult"]}))
async def start_consult(message: Message, state: FSMContext) -> None:
    await state.clear()
    await register_user(message.from_user.id)
    lang = await get_user_lang(message.from_user.id)
    await state.set_state(ConsultState.note)
    await message.answer(t(lang, "consult_step1"), reply_markup=cancel_keyboard(lang))


@dp.message(ConsultState.note)
async def consult_note_entered(message: Message, state: FSMContext) -> None:
    lang = await get_user_lang(message.from_user.id)
    if not message.text:
        await message.answer(t(lang, "err_text_only"))
        return
    note = message.text.strip()
    if len(note) < 3:
        await message.answer(t(lang, "err_note"))
        return
    await state.update_data(note=note[:500])
    await state.set_state(ConsultState.name)
    await message.answer(t(lang, "consult_step2"), reply_markup=cancel_keyboard(lang))


@dp.message(ConsultState.name)
async def consult_name_entered(message: Message, state: FSMContext) -> None:
    lang = await get_user_lang(message.from_user.id)
    if not message.text:
        await message.answer(t(lang, "err_text_only"))
        return
    name = message.text.strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer(t(lang, "err_name"))
        return
    await state.update_data(name=name)
    await state.set_state(ConsultState.phone)
    await message.answer(t(lang, "consult_step3"), reply_markup=phone_keyboard(lang))


@dp.message(ConsultState.phone)
async def consult_phone_entered(message: Message, state: FSMContext, bot: Bot) -> None:
    lang = await get_user_lang(message.from_user.id)
    raw_phone = message.contact.phone_number if message.contact else (message.text.strip() if message.text else "")
    if not raw_phone:
        await message.answer(t(lang, "err_phone"))
        return
    phone = normalize_phone(raw_phone)
    if not phone:
        await message.answer(t(lang, "err_phone"))
        return

    user_data = await state.get_data()
    await state.clear()

    _, reply_text, _ = await create_and_notify_lead(
        bot=bot,
        user_id=message.from_user.id,
        username=message.from_user.username,
        name=user_data["name"],
        phone=phone,
        course=t(lang, "consult_course_name"),
        source="Bot",
        lead_type="consultation",
        note=user_data.get("note", ""),
        lang=lang,
    )
    await message.answer(reply_text, reply_markup=main_menu(lang))


@dp.message(F.text.in_({I18N["uz"]["btn_contact"], I18N["ru"]["btn_contact"]}))
async def show_contact(message: Message, state: FSMContext) -> None:
    await state.clear()
    await register_user(message.from_user.id)
    lang = await get_user_lang(message.from_user.id)
    data = load_data()
    addr = data.get("address_ru") or data["address"] if lang == "ru" else data["address"]
    hours = data.get("working_hours_ru") or data["working_hours"] if lang == "ru" else data["working_hours"]

    text = (
        f"<b>{html.escape(data['center_name'])}</b>\n\n"
        f"{t(lang, 'address_lbl')}: {html.escape(addr)}\n"
        f"{t(lang, 'hours_lbl')}: {html.escape(hours)}\n"
        f"{t(lang, 'phone_lbl')}: {html.escape(data['phone'])}"
    )
    buttons = []
    if data.get("instagram"):
        buttons.append(InlineKeyboardButton(text="📸 Instagram", url=data["instagram"]))
    if data.get("telegram_channel"):
        buttons.append(InlineKeyboardButton(text="📢 Telegram", url=data["telegram_channel"]))
    kb = InlineKeyboardMarkup(inline_keyboard=[buttons]) if buttons else None

    await message.answer(text, reply_markup=kb)
    loc = data.get("location")
    if loc and loc.get("latitude") and loc.get("longitude"):
        await message.answer_location(latitude=loc["latitude"], longitude=loc["longitude"])


@dp.message(F.text.in_({I18N["uz"]["btn_about"], I18N["ru"]["btn_about"]}))
async def show_about(message: Message, state: FSMContext) -> None:
    await state.clear()
    await register_user(message.from_user.id)
    lang = await get_user_lang(message.from_user.id)
    data = load_data()
    key = "about_text_ru" if lang == "ru" and data.get("about_text_ru") else "about_text"
    await message.answer(data[key].format(center_name=html.escape(data["center_name"])))


@dp.message(F.text.in_({I18N["uz"]["btn_faq"], I18N["ru"]["btn_faq"]}))
async def show_faq(message: Message, state: FSMContext) -> None:
    await state.clear()
    await register_user(message.from_user.id)
    lang = await get_user_lang(message.from_user.id)
    data = load_data()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=(item.get("q_ru") or item["q"] if lang == "ru" else item["q"]),
                    callback_data=f"faq:{idx}",
                )
            ]
            for idx, item in enumerate(data["faq"])
        ]
    )
    await message.answer(t(lang, "faq_prompt"), reply_markup=kb)


@dp.message(Command("stats"))
async def cmd_stats(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    leads = await load_leads()
    users = await load_users()
    by_status = {"new": 0, "contacted": 0, "rejected": 0}
    by_source = {"Bot": 0, "Mini App": 0}
    by_type = {"trial": 0, "consultation": 0}
    for item in leads:
        st = item.get("status", "new")
        by_status[st] = by_status.get(st, 0) + 1
        src = item.get("source", "Bot")
        by_source[src] = by_source.get(src, 0) + 1
        lt = item.get("lead_type", "trial")
        by_type[lt] = by_type.get(lt, 0) + 1

    conv = f"{(len(leads) / len(users) * 100):.1f}%" if users else "0%"
    await message.answer(
        f"📊 <b>Bot statistikasi</b>\n\n"
        f"👥 Foydalanuvchilar: <b>{len(users)}</b>\n"
        f"📥 Jami arizalar: <b>{len(leads)}</b> (Konversiya: <b>{conv}</b>)\n\n"
        f"<b>Holat bo‘yicha:</b>\n"
        f"🆕 Yangi: <b>{by_status['new']}</b>\n"
        f"✅ Bog‘lanildi: <b>{by_status['contacted']}</b>\n"
        f"❌ Rad etildi: <b>{by_status['rejected']}</b>\n\n"
        f"<b>Manba / Tur bo‘yicha:</b>\n"
        f"🤖 Bot: <b>{by_source.get('Bot', 0)}</b> | 📱 Mini App: <b>{by_source.get('Mini App', 0)}</b>\n"
        f"📝 Sinov darsi: <b>{by_type.get('trial', 0)}</b> | 💬 Konsultatsiya: <b>{by_type.get('consultation', 0)}</b>"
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
    lines = ["📋 <b>Oxirgi 10 ta ariza:</b>\n"]
    for i, item in enumerate(last, 1):
        st = STATUS_LABELS.get(item.get("status", "new"), "🆕 Yangi")
        src = html.escape(item.get("source", "Bot"))
        name = html.escape(item.get("name", ""))
        phone = html.escape(item.get("phone", ""))
        course = html.escape(item.get("course", ""))
        lead_time = html.escape(item.get("created_at", ""))
        lines.append(f"{i}. {st} [{src}] | <b>{name}</b> | {phone} | {course} ({lead_time})")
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
    writer.writerow(["ID", "Vaqt", "Manba", "Tur", "Holat", "Kurs", "Ism", "Telefon", "Izoh", "Telegram", "User ID"])
    for item in leads:
        writer.writerow(
            [
                item.get("id", ""),
                item.get("created_at", ""),
                item.get("source", "Bot"),
                item.get("lead_type", "trial"),
                item.get("status", "new"),
                item.get("course", ""),
                item.get("name", ""),
                item.get("phone", ""),
                item.get("note", ""),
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
        reply_markup=cancel_keyboard("uz"),
    )


@dp.message(BroadcastState.waiting_message)
async def process_broadcast(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    await state.clear()
    users = await load_users()
    if not users:
        await message.answer("Hozircha foydalanuvchilar bazasi bo‘sh.", reply_markup=main_menu("uz"))
        return

    sent = 0
    failed = 0
    for uid in users:
        try:
            await message.copy_to(chat_id=uid)
            sent += 1
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 0.5)
            try:
                await message.copy_to(chat_id=uid)
                sent += 1
            except Exception:
                failed += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    await message.answer(
        f"✅ <b>E’lon tarqatish yakunlandi!</b>\n\n"
        f"📨 Yetib bordi: <b>{sent}</b>\n"
        f"⚠️ Yetib bormadi: <b>{failed}</b>",
        reply_markup=main_menu("uz"),
    )


@dp.callback_query(F.data.startswith("course:"))
async def course_detail(callback: CallbackQuery) -> None:
    lang = await get_user_lang(callback.from_user.id)
    course_id = callback.data.split(":", 1)[1]
    data = load_data()
    course = next((c for c in data["courses"] if c["id"] == course_id), None)
    if not course:
        await callback.answer(t(lang, "err_course_nf"), show_alert=True)
        return

    title = course.get("title_ru") or course["title"] if lang == "ru" else course["title"]
    desc = course.get("description_ru") or course["description"] if lang == "ru" else course["description"]
    dur = course.get("duration_ru") or course["duration"] if lang == "ru" else course["duration"]
    price = course.get("price_ru") or course["price"] if lang == "ru" else course["price"]

    text = (
        f"<b>{html.escape(title)}</b>\n\n"
        f"{html.escape(desc)}\n\n"
        f"{t(lang, 'duration_lbl')}: {html.escape(dur)}\n"
        f"{t(lang, 'price_lbl')}: <b>{html.escape(price)}</b>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t(lang, "btn_enroll_this"), callback_data=f"enroll:{course['id']}")],
            [InlineKeyboardButton(text=t(lang, "btn_all_courses"), callback_data="back:courses")],
        ]
    )
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data == "back:courses")
async def back_to_courses(callback: CallbackQuery) -> None:
    lang = await get_user_lang(callback.from_user.id)
    data = load_data()
    await callback.message.edit_text(
        t(lang, "choose_course"),
        reply_markup=courses_keyboard(data["courses"], prefix="course:", lang=lang),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("enroll:"))
async def enroll_course_chosen(callback: CallbackQuery, state: FSMContext) -> None:
    lang = await get_user_lang(callback.from_user.id)
    course_id = callback.data.split(":", 1)[1]
    data = load_data()
    course = next((c for c in data["courses"] if c["id"] == course_id), None)
    if not course:
        await callback.answer(t(lang, "err_course_nf"), show_alert=True)
        return

    title = course.get("title_ru") or course["title"] if lang == "ru" else course["title"]
    await state.update_data(course_title=title)
    await state.set_state(EnrollState.name)
    await callback.message.answer(
        t(lang, "enroll_step2").format(course=html.escape(title)),
        reply_markup=cancel_keyboard(lang),
    )
    await callback.answer()


@dp.message(EnrollState.name)
async def enroll_name_entered(message: Message, state: FSMContext) -> None:
    lang = await get_user_lang(message.from_user.id)
    if not message.text:
        await message.answer(t(lang, "err_text_only"))
        return
    name = message.text.strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer(t(lang, "err_name"))
        return
    await state.update_data(name=name)
    await state.set_state(EnrollState.phone)
    await message.answer(t(lang, "enroll_step3"), reply_markup=phone_keyboard(lang))


@dp.message(EnrollState.phone)
async def enroll_phone_entered(message: Message, state: FSMContext) -> None:
    lang = await get_user_lang(message.from_user.id)
    raw_phone = message.contact.phone_number if message.contact else (message.text.strip() if message.text else "")
    if not raw_phone:
        await message.answer(t(lang, "err_phone"))
        return

    phone = normalize_phone(raw_phone)
    if not phone:
        await message.answer(t(lang, "err_phone"))
        return

    await state.update_data(phone=phone)
    await state.set_state(EnrollState.note)
    await message.answer(t(lang, "enroll_step4"), reply_markup=note_keyboard(lang))


@dp.message(EnrollState.note)
async def enroll_note_entered(message: Message, state: FSMContext, bot: Bot) -> None:
    lang = await get_user_lang(message.from_user.id)
    if not message.text:
        await message.answer(t(lang, "err_text_only"))
        return

    raw_note = message.text.strip()
    note = "" if raw_note in (I18N["uz"]["btn_skip"], I18N["ru"]["btn_skip"]) else raw_note[:500]

    user_data = await state.get_data()
    await state.clear()

    _, reply_text, _ = await create_and_notify_lead(
        bot=bot,
        user_id=message.from_user.id,
        username=message.from_user.username,
        name=user_data["name"],
        phone=user_data["phone"],
        course=user_data["course_title"],
        source="Bot",
        lead_type="trial",
        note=note,
        lang=lang,
    )
    await message.answer(reply_text, reply_markup=main_menu(lang))


@dp.callback_query(F.data.startswith("faq:"))
async def faq_answer(callback: CallbackQuery) -> None:
    lang = await get_user_lang(callback.from_user.id)
    raw_idx = callback.data.split(":", 1)[1]
    try:
        idx = int(raw_idx)
    except ValueError:
        await callback.answer(t(lang, "err_faq_nf"), show_alert=True)
        return

    data = load_data()
    faq_list = data.get("faq", [])
    if idx < 0 or idx >= len(faq_list):
        await callback.answer(t(lang, "err_faq_nf"), show_alert=True)
        return

    item = faq_list[idx]
    q_text = item.get("q_ru") or item["q"] if lang == "ru" else item["q"]
    a_text = item.get("a_ru") or item["a"] if lang == "ru" else item["a"]
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t(lang, "btn_all_faq"), callback_data="back:faq")]]
    )
    await callback.message.edit_text(
        f"<b>{html.escape(q_text)}</b>\n\n{html.escape(a_text)}",
        reply_markup=kb,
    )
    await callback.answer()


@dp.callback_query(F.data == "back:faq")
async def back_to_faq(callback: CallbackQuery) -> None:
    lang = await get_user_lang(callback.from_user.id)
    data = load_data()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=(item.get("q_ru") or item["q"] if lang == "ru" else item["q"]),
                    callback_data=f"faq:{idx}",
                )
            ]
            for idx, item in enumerate(data["faq"])
        ]
    )
    await callback.message.edit_text(t(lang, "faq_prompt"), reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data.startswith("lead_status:"))
async def change_lead_status(callback: CallbackQuery) -> None:
    is_allowed = is_admin(callback.from_user.id) or (
        LEADS_CHAT_ID is not None and callback.message and callback.message.chat.id == LEADS_CHAT_ID
    )
    if not is_allowed:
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
    lang = await get_user_lang(message.from_user.id)
    try:
        payload = json.loads(message.web_app_data.data)
    except json.JSONDecodeError:
        await message.answer(t(lang, "err_webapp_parse"))
        return

    if not isinstance(payload, dict) or payload.get("action") != "enroll":
        return

    payload_lang = payload.get("lang") if payload.get("lang") in ("uz", "ru") else lang
    lead_type = payload.get("lead_type") if payload.get("lead_type") in ("trial", "consultation") else "trial"
    name = str(payload.get("name", "")).strip()
    course = str(payload.get("course", "")).strip() or t(payload_lang, "consult_course_name")
    note = str(payload.get("note", "")).strip()
    phone = normalize_phone(str(payload.get("phone", "")).strip())

    if len(name) < 2 or len(name) > 80 or not phone:
        await message.answer(t(payload_lang, "err_webapp_bad"), reply_markup=main_menu(payload_lang))
        return

    _, reply_text, _ = await create_and_notify_lead(
        bot=bot,
        user_id=message.from_user.id,
        username=message.from_user.username,
        name=name,
        phone=phone,
        course=course,
        source="Mini App",
        lead_type=lead_type,
        note=note,
        lang=payload_lang,
    )
    await message.answer(reply_text, reply_markup=main_menu(payload_lang))


@dp.message()
async def fallback_message(message: Message) -> None:
    await register_user(message.from_user.id)
    lang = await get_user_lang(message.from_user.id)
    await message.answer(t(lang, "fallback"), reply_markup=main_menu(lang))


@dp.error()
async def global_error_handler(event: ErrorEvent, bot: Bot) -> None:
    logger.exception("Kutilmagan xatolik: %s", event.exception)
    target = next(iter(ADMIN_IDS), LEADS_CHAT_ID)
    if target:
        err_text = html.escape(str(event.exception)[:300])
        try:
            await bot.send_message(target, f"⚠️ <b>Bot xatoligi:</b>\n<code>{err_text}</code>")
        except Exception:
            pass


async def setup_bot_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Asosiy menyu / Главное меню"),
            BotCommand(command="lang", description="Tilni tanlash / Выбрать язык"),
        ]
    )
    admin_cmds = [
        BotCommand(command="start", description="Asosiy menyu"),
        BotCommand(command="lang", description="Tilni tanlash"),
        BotCommand(command="stats", description="Bot statistikasi"),
        BotCommand(command="leads", description="Oxirgi 10 ta ariza"),
        BotCommand(command="export", description="Arizalarni CSV yuklash"),
        BotCommand(command="broadcast", description="Hammaga e’lon yuborish"),
    ]
    for admin_id in ADMIN_IDS:
        try:
            await bot.set_my_commands(admin_cmds, scope=BotCommandScopeChat(chat_id=admin_id))
        except Exception as exc:
            logger.warning("Admin buyruqlarini sozlab bo‘lmadi (%s): %s", admin_id, exc)


async def health_handler(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


async def index_handler(_request: web.Request) -> web.StreamResponse:
    return web.FileResponse(BASE_DIR / "webapp" / "index.html")


async def data_handler(_request: web.Request) -> web.StreamResponse:
    return web.FileResponse(DATA_FILE)


async def api_enroll_handler(request: web.Request) -> web.Response:
    bot: Bot | None = request.app.get("bot")
    if not bot:
        return web.json_response({"ok": False, "error": "Bot tayyor emas"}, status=503)

    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Noto‘g‘ri JSON"}, status=400)

    if not isinstance(payload, dict):
        return web.json_response({"ok": False, "error": "Noto‘g‘ri so‘rov"}, status=400)

    init_data = str(payload.get("initData", ""))
    tg_user = verify_webapp_init_data(init_data, BOT_TOKEN)
    if not tg_user:
        return web.json_response({"ok": False, "error": "Telegram avtorizatsiyasi tasdiqlanmadi"}, status=401)

    lang = payload.get("lang") if payload.get("lang") in ("uz", "ru") else "uz"
    lead_type = payload.get("lead_type") if payload.get("lead_type") in ("trial", "consultation") else "trial"
    name = str(payload.get("name", "")).strip()
    course = str(payload.get("course", "")).strip() or t(lang, "consult_course_name")
    note = str(payload.get("note", "")).strip()
    phone = normalize_phone(str(payload.get("phone", "")).strip())

    if len(name) < 2 or len(name) > 80 or not phone:
        return web.json_response({"ok": False, "error": t(lang, "err_webapp_bad")}, status=400)

    user_id = int(tg_user["id"])
    username = tg_user.get("username")
    ok, msg_text, lead = await create_and_notify_lead(
        bot=bot,
        user_id=user_id,
        username=username,
        name=name,
        phone=phone,
        course=course,
        source="Mini App",
        lead_type=lead_type,
        note=note,
        lang=lang,
    )
    if not ok:
        return web.json_response({"ok": False, "error": msg_text}, status=429)

    try:
        await bot.send_message(user_id, msg_text, reply_markup=main_menu(lang))
    except Exception:
        pass

    return web.json_response({"ok": True, "lead_id": lead["id"] if lead else ""})


async def start_web_server(bot: Bot) -> web.AppRunner:
    app = web.Application()
    app["bot"] = bot
    app.router.add_get("/health", health_handler)
    app.router.add_get("/", index_handler)
    app.router.add_get("/webapp/index.html", index_handler)
    app.router.add_get("/data.json", data_handler)
    app.router.add_post("/api/enroll", api_enroll_handler)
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
    await init_db()
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await setup_bot_commands(bot)
    runner = await start_web_server(bot)
    try:
        logger.info("Bot ishga tushmoqda...")
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
