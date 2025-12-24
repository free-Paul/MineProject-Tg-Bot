import os
import asyncio
import logging
import random
import string
import json
from typing import Dict, Any, List, Optional, Tuple
from collections import defaultdict

import aiosqlite
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, FSInputFile
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder

load_dotenv()
# ---------------- CONFIG ----------------
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))  # optional admin id

# change deadline here:
DEADLINE_TEXT = "Дедлайн: 11 января 2026 (23:59)"

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
DB_PATH = os.path.join(DATA_DIR, "contest.db")
os.makedirs(DATA_DIR, exist_ok=True)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

# in-memory per-user menu message (for single-message UI)
# { tg_id: {"chat_id": ..., "message_id": ...} }
user_menu_message: Dict[int, Dict[str, int]] = {}
# per-user asyncio locks to avoid concurrent edits
user_locks: Dict[int, asyncio.Lock] = defaultdict(lambda: asyncio.Lock())

# ---------- persistent flows (stored in DB) ----------
# We'll persist ephemeral flows into a table `user_flows` so that a bot restart won't lose them

# Global DB object (aiosqlite connection)
DB: Optional[aiosqlite.Connection] = None

# ---------- Helpers: DB (async) ----------
async def init_db_connection():
    global DB
    DB = await aiosqlite.connect(DB_PATH)
    await DB.execute("PRAGMA journal_mode=WAL;")  # better concurrency
    await DB.execute("PRAGMA synchronous=NORMAL;")
    await DB.execute("PRAGMA foreign_keys=ON;")
    await init_db()

async def init_db():
    """Create tables if they do not exist."""
    assert DB is not None
    await DB.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
          tg_id INTEGER PRIMARY KEY,
          display_name TEXT,
          team_id INTEGER
        )
        """
    )

    await DB.execute(
        """
        CREATE TABLE IF NOT EXISTS teams (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          title TEXT NOT NULL,
          creator_id INTEGER NOT NULL,
          x INTEGER,
          y INTEGER,
          z INTEGER

        )
        """

    )
    # store user flows to survive restarts (simple JSON payload)
    await DB.execute(
        """
        CREATE TABLE IF NOT EXISTS user_flows (
          tg_id INTEGER PRIMARY KEY,
          action TEXT,
          payload TEXT
        )
        """
    )
    await DB.commit()
    logger.info("DB initialized at %s", DB_PATH)

async def set_team_coordinates(team_id: int, x: int, y: int, z: int):
    await db_execute(
        "UPDATE teams SET x = ?, y = ?, z = ? WHERE id = ?",
        (x, y, z, team_id)
    )
    await db_commit()

async def get_team_coordinates(team_id: int):
    return await db_fetchone(
        "SELECT x, y, z FROM teams WHERE id = ?",
        (team_id,)
    )


def is_admin(tg_id: int) -> bool:
    return tg_id == ADMIN_ID

# Convenience wrapper for simple queries
async def db_fetchone(query: str, params: tuple = ()):
    assert DB is not None
    cur = await DB.execute(query, params)
    row = await cur.fetchone()
    await cur.close()
    return row

async def db_fetchall(query: str, params: tuple = ()):
    assert DB is not None
    cur = await DB.execute(query, params)
    rows = await cur.fetchall()
    await cur.close()
    return rows

async def db_execute(query: str, params: tuple = ()):
    assert DB is not None
    cur = await DB.execute(query, params)
    await cur.close()
    return cur

async def db_commit():
    assert DB is not None
    await DB.commit()

# ---------- Utility functions ----------

def generate_code(n: int = 6) -> str:
    return ''.join(random.choices(string.ascii_uppercase + string.digits, k=n))

# ---------- DB-backed domain functions (async) ----------
async def get_user(tg_id: int) -> Optional[Tuple[Any, ...]]:
    return await db_fetchone("SELECT tg_id, display_name, team_id FROM users WHERE tg_id = ?", (tg_id,))

async def user_has_display_name(tg_id: int) -> bool:
    row = await get_user(tg_id)
    return bool(row and row[1])

async def user_team_id(tg_id: int):
    row = await get_user(tg_id)
    return row[2] if row else None

async def user_in_team(tg_id: int) -> bool:
    return (await user_team_id(tg_id)) is not None

async def team_members(team_id: int) -> List[Tuple[int, str]]:
    rows = await db_fetchall("SELECT u.tg_id, u.display_name FROM users u WHERE u.team_id = ?", (team_id,))
    return rows

async def team_exists(team_id: int) -> bool:
    row = await db_fetchone("SELECT id FROM teams WHERE id = ?", (team_id,))
    return row is not None

async def create_team(title: str, creator_id: int) -> int:
    # Make sure title length is reasonable (characters, not bytes)
    title = title.strip()[:60]
    # We perform operations in a transaction to avoid races
    assert DB is not None
    await DB.execute("BEGIN")
    cur = await DB.execute("INSERT INTO teams (title, creator_id) VALUES (?, ?)", (title, creator_id))
    team_id = cur.lastrowid
    await DB.execute("INSERT OR IGNORE INTO users (tg_id, display_name, team_id) VALUES (?, ?, ?)", (creator_id, None, team_id))
    await DB.execute("UPDATE users SET team_id = ? WHERE tg_id = ?", (team_id, creator_id))
    await db_commit()
    return team_id

async def add_user_if_missing(tg_id: int):
    await db_execute("INSERT OR IGNORE INTO users (tg_id, display_name, team_id) VALUES (?, ?, ?)", (tg_id, None, None))
    await db_commit()

async def set_user_display_name(tg_id: int, name: str):
    # store truncated by characters (not bytes)
    name = name.strip()
    if len(name) == 0:
        return
    safe_name = name[:40]
    await add_user_if_missing(tg_id)
    await db_execute("UPDATE users SET display_name = ? WHERE tg_id = ?", (safe_name, tg_id))
    await db_commit()

async def set_user_team(tg_id: int, team_id: int):
    await add_user_if_missing(tg_id)
    await db_execute("UPDATE users SET team_id = ? WHERE tg_id = ?", (team_id, tg_id))
    await db_commit()

async def remove_user_from_team(tg_id: int):
    await db_execute("UPDATE users SET team_id = NULL WHERE tg_id = ?", (tg_id,))
    await db_commit()

async def set_team_creator(team_id: int, new_creator_id: int):
    await db_execute("UPDATE teams SET creator_id = ? WHERE id = ?", (new_creator_id, team_id))
    await db_commit()

async def available_teams_for_join() -> List[Tuple[int, str, int]]:
    # return id, title, cnt
    rows = await db_fetchall(
        """
        SELECT t.id, t.title, COUNT(u.tg_id) as cnt
        FROM teams t
        LEFT JOIN users u ON u.team_id = t.id
        GROUP BY t.id
        HAVING cnt < 2
        ORDER BY t.id
        """
    )
    return rows

async def get_team_title(team_id: int) -> str:
    row = await db_fetchone("SELECT title FROM teams WHERE id = ?", (team_id,))
    return row[0] if row else ""

# ---------- user_flows persistence ----------
async def set_user_flow(tg_id: int, action: str, payload: Optional[Dict[str, Any]] = None):
    payload_text = json.dumps(payload or {})
    await db_execute("INSERT OR REPLACE INTO user_flows (tg_id, action, payload) VALUES (?, ?, ?)", (tg_id, action, payload_text))
    await db_commit()

async def get_user_flow(tg_id: int) -> Optional[Dict[str, Any]]:
    row = await db_fetchone("SELECT action, payload FROM user_flows WHERE tg_id = ?", (tg_id,))
    if not row:
        return None
    action, payload_text = row
    try:
        payload = json.loads(payload_text or "{}")
    except Exception:
        payload = {}
    return {"action": action, **payload}

async def pop_user_flow(tg_id: int):
    await db_execute("DELETE FROM user_flows WHERE tg_id = ?", (tg_id,))
    await db_commit()

# ---------- UI builders ----------

def build_main_menu_for(tg_id: int) -> InlineKeyboardMarkup:
    # Note: this function is sync; it calls async checks elsewhere to decide which menu to show.
    # We'll build a generic menu for users and rely on callers to provide correct state-aware menus.
    kb = InlineKeyboardBuilder()
    # caller will ensure correct buttons are present by choosing from separate builders
    kb.button(text="📝 Регистрация (указать имя)", callback_data="menu:register")
    kb.button(text="🏰 Создать команду", callback_data="menu:create")
    kb.button(text="🤝 Вступить в команду", callback_data="menu:join")
    kb.button(text="📅 Дедлайн", callback_data="menu:deadline")
    kb.button(text="📜 Правила", callback_data="menu:rules")
    kb.adjust(1, 1, 1, 1, 1)
    return kb.as_markup()

async def build_main_menu_dynamic(tg_id: int) -> InlineKeyboardMarkup:
    await add_user_if_missing(tg_id)
    has_name = await user_has_display_name(tg_id)
    in_team = await user_in_team(tg_id)

    kb = InlineKeyboardBuilder()

    if not has_name:
        kb.button(text="📝 Регистрация (указать имя)", callback_data="menu:register")
    else:
        kb.button(text="✏️ Переименоваться", callback_data="menu:rename")

    if has_name and not in_team:
        kb.button(text="🏰 Создать команду", callback_data="menu:create")
        kb.button(text="🤝 Вступить в команду", callback_data="menu:join")

    if in_team:
        kb.button(text="👥 Моя команда", callback_data="menu:my_team")
        kb.button(text="🚪 Покинуть команду", callback_data="team:leave")

    kb.button(text="📅 Дедлайн", callback_data="menu:deadline")
    kb.button(text="📜 Правила", callback_data="menu:rules")

    if is_admin(tg_id):
        kb.button(text="🛠 Админ-панель", callback_data="menu:admin")

    kb.adjust(1)
    return kb.as_markup()


async def build_team_list_menu(tg_id: int) -> InlineKeyboardMarkup:
    rows = await available_teams_for_join()
    kb = InlineKeyboardBuilder()
    if not rows:
        kb.button(text="Нет доступных команд", callback_data="join:none")
    else:
        for team_id, title, cnt in rows:
            members = await team_members(team_id)
            first = members[0][1] if members else "пусто"
            label = f"{title} — {first}"
            kb.button(text=label, callback_data=f"join:team:{team_id}")
    kb.button(text="◀️ Назад", callback_data="menu:main")
    kb.adjust(1)
    return kb.as_markup()

def build_cancel_back() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад", callback_data="menu:main")
    return kb.as_markup()

# ---------- helpers for message cleanup ----------
async def _maybe_delete_callback_message(call: CallbackQuery):
    try:
        tg_id = call.from_user.id
        info = user_menu_message.get(tg_id)
        if call.message and (not info or call.message.message_id != info.get("message_id")):
            try:
                await call.message.delete()
                logger.debug("Deleted old callback.message (not current menu)")
            except Exception as e:
                logger.debug("Can't delete callback.message: %s", e)
    except Exception as e:
        logger.debug("Error in _maybe_delete_callback_message: %s", e)

# ---------- send_or_edit_menu with per-user lock ----------
async def send_or_edit_menu(chat_id: int, tg_id: int, text: str, reply_markup: InlineKeyboardMarkup):
    """Редактируем единственное меню пользователя, либо создаём новое.
    Используем per-user lock, чтобы избежать гонок при быстрых кликах.
    """
    lock = user_locks[tg_id]
    async with lock:
        old_info = user_menu_message.get(tg_id)

        if old_info:
            try:
                await bot.edit_message_text(
                    text,
                    chat_id=old_info["chat_id"],
                    message_id=old_info["message_id"],
                    reply_markup=reply_markup,
                    parse_mode="HTML",
                )
                return
            except Exception as e:
                logger.debug("edit failed, will send new menu: %s", e)

        # send new menu
        msg = await bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode="HTML")
        user_menu_message[tg_id] = {"chat_id": chat_id, "message_id": msg.message_id}

        # try to remove previous main menu if it exists and differs
        if old_info and (old_info.get("chat_id") != msg.chat.id or old_info.get("message_id") != msg.message_id):
            try:
                await bot.delete_message(old_info["chat_id"], old_info["message_id"])
                logger.debug("Deleted previous main menu after creating new one")
            except Exception:
                # ignore if couldn't delete (maybe already deleted)
                pass

# ---------- Handlers ----------
@router.message(Command("start"))
async def cmd_start(message: Message):
    tg_id = message.from_user.id
    text = (
        "<b>❄️ Добро пожаловать на зимний конкурс! ❄️</b>\n\n"
        "Мы запускаем Minecraft-сервер и объявляем конкурс на лучшую постройку замка! 🏰✨"
    )

    await send_or_edit_menu(message.chat.id, tg_id, text, await build_main_menu_dynamic(tg_id))

    try:
        await message.delete()
    except Exception:
        pass

# Menu callbacks (all menu:* handled here, including menu:main)
@router.callback_query(F.data.startswith("menu:"))
async def cb_menu(call: CallbackQuery):
    await _maybe_delete_callback_message(call)

    action = call.data.split(":", 1)[1]
    tg_id = call.from_user.id

    # chat_id: prefer call.message.chat.id, fallback to stored menu chat_id or user's private chat
    chat_id = None
    if call.message and call.message.chat:
        chat_id = call.message.chat.id
    else:
        info = user_menu_message.get(tg_id)
        chat_id = info["chat_id"] if info and "chat_id" in info else tg_id

    if action == "register":
        await set_user_flow(tg_id, "enter_name", {})
        text = "<b>Регистрация</b>\n\nОтправьте, пожалуйста, ваше имя (ник в Minecraft)."
        await send_or_edit_menu(chat_id, tg_id, text, build_cancel_back())
        await call.answer()
        return

    if action == "create":
        await set_user_flow(tg_id, "create_team_title", {})
        text = "<b>Создать команду</b>\n\nОтправьте название команды (максимум 60 символов)."
        await send_or_edit_menu(chat_id, tg_id, text, build_cancel_back())
        await call.answer()
        return

    if action == "join":
        kb = await build_team_list_menu(tg_id)
        text = "<b>Вступить в команду</b>\n\nВыберите команду, в которую хотите вступить:"
        await send_or_edit_menu(chat_id, tg_id, text, kb)
        await call.answer()
        return

    if action == "rename":
        await set_user_flow(tg_id, "rename", {})
        await send_or_edit_menu(
            chat_id,
            tg_id,
            "<b>Переименование</b>\n\nВведите новое имя (ник в Minecraft).:",
            build_cancel_back()
        )
        await call.answer()
        return

    if action == "my_team":
        team_id = await user_team_id(tg_id)
        if not team_id:
            await send_or_edit_menu(chat_id, tg_id, "<b>Вы не в команде.</b>", await build_main_menu_dynamic(tg_id))
            await call.answer()
            return
        members = await team_members(team_id)
        title = await get_team_title(team_id)
        coords = await get_team_coordinates(team_id)
        coord_line = (
            f"📍 Координаты замка: <code>{coords[0]} {coords[1]} {coords[2]}</code>\n"
            if coords and coords[0] is not None else
            "📍 Координаты замка: не заданы\n"
        )

        lines = [f"<b>Команда:</b> {title}", coord_line]

        for idx, (member_tg, display_name) in enumerate(members, start=1):
            try:
                member = await bot.get_chat(member_tg)
                username = ("@" + member.username) if member.username else str(member_tg)
            except Exception:
                username = str(member_tg)
            lines.append(f"{idx}) {username} — {display_name or 'Без имени'}")
        text = "\n".join(lines)
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data="menu:main")

        # кнопка изменения координат — ТОЛЬКО ДЛЯ КАПИТАНА
        row = await db_fetchone("SELECT creator_id FROM teams WHERE id = ?", (team_id,))
        if row and row[0] == tg_id:
            kb.button(text="📍 Изменить координаты", callback_data="team:coords")

        if len(members) < 2 and await user_team_id(tg_id) == team_id:
            kb.button(
                text="Поделиться кодом (скопировать название команды)",
                callback_data="team:share"
            )

        kb.button(text="🚪 Покинуть команду", callback_data="team:leave")

        await send_or_edit_menu(chat_id, tg_id, text, kb.as_markup())
        await call.answer()
        return

    if action == "rules":
        text = (
            "<b>📜 Правила конкурса</b>\n\n"
            "Студенты работают в командах по 2 человека. Создайте свою команду или присоединитесь к существующей. \n"
            "Построить нужно замок любого стиля: классический, средневековый, магический, снежный или что-то совершенно уникальное!\n\n"
            "⭐ Система оценки\n"
            "Победителей определяем по итогам судейства:\n"
            "1️⃣ 1 место — главный приз 🎁\n"
            "2️⃣ 2 место — ценный подарок 🎁\n"
            "3️⃣ 3 место — приятный сувенир 🎁\n\n"
            "👍 Критерии оценки:\n"
            "Красивый и продуманный дизайн\n"
            "Атмосфера зимних праздников\n"
            "Использование деталей и декоративных элементов\n"
            "Оригинальность идеи\n"
            "Общая целостность постройки\n"
            "Использование различных механизмов\n\n"
            "IP сервера и пароль вы можете найти на сайте ссылка в разделе FAQ."  # добавить ссылку
        )
        await send_or_edit_menu(chat_id, tg_id, text, build_cancel_back())
        await call.answer()
        return

    if action == "deadline":
        await send_or_edit_menu(chat_id, tg_id, f"<b>{DEADLINE_TEXT}</b>", build_cancel_back())
        await call.answer()
        return

    if action == "main":
        await send_or_edit_menu(chat_id, tg_id, "<b>Главное меню</b>", await build_main_menu_dynamic(tg_id))
        await call.answer()
        return

    if action == "admin" and is_admin(tg_id):
        kb = InlineKeyboardBuilder()
        kb.button(text="👤 Пользователи", callback_data="admin:users")
        kb.button(text="🏰 Команды", callback_data="admin:teams")
        kb.button(text="◀️ Назад", callback_data="menu:main")
        kb.adjust(1)
        await send_or_edit_menu(chat_id, tg_id, "<b>🛠 Админ-панель</b>", kb.as_markup())
        await call.answer()
        return

    # fallback
    await call.answer()

# Dynamic join callbacks
@router.callback_query(F.data.startswith("join:"))
async def cb_join(call: CallbackQuery):
    await _maybe_delete_callback_message(call)

    parts = call.data.split(":" )
    tg_id = call.from_user.id

    # chat_id fallback:
    chat_id = call.message.chat.id if call.message and call.message.chat else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)

    if parts[1] == "none":
        await send_or_edit_menu(chat_id, tg_id, "<b>Нет доступных команд для вступления</b>", await build_main_menu_dynamic(tg_id))
        await call.answer()
        return

    if parts[1] == "team" and len(parts) >= 3:
        try:
            team_id = int(parts[2])
        except ValueError:
            await call.answer("Неверный идентификатор команды.", show_alert=True)
            return

        if await user_in_team(tg_id):
            await send_or_edit_menu(chat_id, tg_id, "<b>Вы уже в команде.</b>", await build_main_menu_dynamic(tg_id))
            await call.answer()
            return

        members = await team_members(team_id)
        if len(members) >= 2:
            await send_or_edit_menu(chat_id, tg_id, "<b>В эту команду нельзя вступить — заполнена.</b>", await build_team_list_menu(tg_id))
            await call.answer()
            return

        if not await user_has_display_name(tg_id):
            await set_user_flow(tg_id, "pre_join_then_name", {"team_id": team_id})
            text = "<b>Перед вступлением укажите имя</b>\n\nОтправьте, пожалуйста, ваше имя (ник в Minecraft).."
            await send_or_edit_menu(chat_id, tg_id, text, build_cancel_back())
            await call.answer()
            return

        # perform the join inside DB transaction to avoid races
        await DB.execute("BEGIN")
        members = await team_members(team_id)
        if len(members) >= 2:
            await db_commit()
            await send_or_edit_menu(chat_id, tg_id, "<b>В эту команду нельзя вступить — заполнена.</b>", await build_team_list_menu(tg_id))
            await call.answer()
            return

        await set_user_team(tg_id, team_id)
        await send_or_edit_menu(chat_id, tg_id, "<b>Вы успешно вступили в команду.</b>", await build_main_menu_dynamic(tg_id))
        await call.answer()
        return

    await call.answer()

# Handle name/create/rename flows
@router.message(lambda m: True)
async def handle_flows(message: Message):
    """Handles messages that may be part of an ongoing flow."""
    tg_id = message.from_user.id
    flow = await get_user_flow(tg_id)

    # helper для безопасного удаления сообщений пользователя
    async def safe_delete():
        try:
            await message.delete()
        except Exception:
            pass

    if not flow:
        await safe_delete()

        if tg_id in user_menu_message:
            await send_or_edit_menu(
                message.chat.id,
                tg_id,
                "<b>Главное меню</b>",
                await build_main_menu_dynamic(tg_id)
            )
            return

        await message.answer("Напишите /start для начала.")
        return

    text = (message.text or "").strip()
    if not text:
        await safe_delete()
        return

    action = flow.get("action")

    # ================== ВВОД ИМЕНИ (РЕГИСТРАЦИЯ) ==================
    if action == "enter_name":
        name = text[:40]
        await set_user_display_name(tg_id, name)
        await pop_user_flow(tg_id)

        await safe_delete()

        # отправляем GIF
        gif_path = os.path.join(DATA_DIR, "mcmain.gif")
        try:
            if os.path.exists(gif_path):
                await message.answer_animation(FSInputFile(gif_path))
        except Exception as e:
            logger.debug("Не удалось отправить GIF: %s", e)

        await message.answer(
            f"🎉 Регистрация завершена!\n"
            f"Удачной игры! ❄️"
        )

        await send_or_edit_menu(
            message.chat.id,
            tg_id,
            f"Имя сохранено: <b>{name}</b>",
            await build_main_menu_dynamic(tg_id),
        )
        return

    # ================== СОЗДАНИЕ КОМАНДЫ: НАЗВАНИЕ ==================
    if action == "create_team_title":
        title = text[:60]
        await safe_delete()

        await set_user_flow(tg_id, "create_team_coords", {"title": title})

        await send_or_edit_menu(
            message.chat.id,
            tg_id,
            "<b>Координаты замка</b>\n\nВведите координаты в формате:\n<code>X Y Z</code>",
            build_cancel_back()
        )
        return

    # ================== СОЗДАНИЕ КОМАНДЫ: КООРДИНАТЫ ==================
    if action == "create_team_coords":
        parts = text.split()
        if len(parts) != 3:
            await safe_delete()
            await send_or_edit_menu(
                message.chat.id,
                tg_id,
                "<b>Ошибка</b>\n\nВведите координаты строго в формате:\n<code>X Y Z</code>",
                build_cancel_back()
            )
            return

        try:
            x, y, z = map(int, parts)
        except ValueError:
            await safe_delete()
            await send_or_edit_menu(
                message.chat.id,
                tg_id,
                "<b>Ошибка</b>\n\nКоординаты должны быть целыми числами.",
                build_cancel_back()
            )
            return

        title = flow.get("title", "Без названия")
        await safe_delete()

        team_id = await create_team(title, tg_id)
        await set_team_coordinates(team_id, x, y, z)
        await pop_user_flow(tg_id)

        await send_or_edit_menu(
            message.chat.id,
            tg_id,
            (
                f"🏰 Команда создана: <b>{title}</b>\n"
                f"📍 Координаты: <code>{x} {y} {z}</code>\n"
                f"Вы — капитан."
            ),
            await build_main_menu_dynamic(tg_id)
        )
        return

    # ================== ИЗМЕНЕНИЕ КООРДИНАТ ==================
    if action == "change_team_coords":
        parts = text.split()
        if len(parts) != 3:
            await safe_delete()
            await send_or_edit_menu(
                message.chat.id,
                tg_id,
                "<b>Ошибка</b>\n\nВведите координаты строго в формате:\n<code>X Y Z</code>",
                build_cancel_back()
            )
            return

        try:
            x, y, z = map(int, parts)
        except ValueError:
            await safe_delete()
            await send_or_edit_menu(
                message.chat.id,
                tg_id,
                "<b>Ошибка</b>\n\nКоординаты должны быть целыми числами.",
                build_cancel_back()
            )
            return

        team_id = flow["team_id"]
        await set_team_coordinates(team_id, x, y, z)
        await pop_user_flow(tg_id)
        await safe_delete()

        await send_or_edit_menu(
            message.chat.id,
            tg_id,
            f"📍 Координаты обновлены:\n<code>{x} {y} {z}</code>",
            await build_main_menu_dynamic(tg_id)
        )
        return

    # ================== ВСТУПЛЕНИЕ + ИМЯ ==================
    if action == "pre_join_then_name":
        team_id = flow.get("team_id")
        if team_id is None:
            await pop_user_flow(tg_id)
            await safe_delete()
            return

        name = text[:40]
        await set_user_display_name(tg_id, name)

        await safe_delete()

        # race-safe join
        await DB.execute("BEGIN")
        members = await team_members(team_id)

        if len(members) >= 2:
            await db_commit()
            await pop_user_flow(tg_id)

            await send_or_edit_menu(
                message.chat.id,
                tg_id,
                "<b>К сожалению, команда уже заполнена.</b>",
                await build_team_list_menu(tg_id)
            )
            return

        await set_user_team(tg_id, team_id)
        await pop_user_flow(tg_id)

        await send_or_edit_menu(
            message.chat.id,
            tg_id,
            "<b>Вы успешно вступили в команду.</b>",
            await build_main_menu_dynamic(tg_id)
        )
        return

    # ================== ПЕРЕИМЕНОВАНИЕ ==================
    if action == "rename":
        name = text[:40]
        await set_user_display_name(tg_id, name)
        await pop_user_flow(tg_id)

        await safe_delete()

        await send_or_edit_menu(
            message.chat.id,
            tg_id,
            f"Имя обновлено: <b>{name}</b>",
            await build_main_menu_dynamic(tg_id),
        )
        return

    # ================== НЕИЗВЕСТНЫЙ FLOW ==================
    await pop_user_flow(tg_id)
    await safe_delete()

# admin!
@router.callback_query(F.data == "admin:users")
async def admin_users(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return

    rows = await db_fetchall("SELECT tg_id, display_name FROM users")
    kb = InlineKeyboardBuilder()

    for tg_id, name in rows:
        kb.button(
            text=f"{name or 'Без имени'} ({tg_id})",
            callback_data=f"admin:user:delete:{tg_id}"
        )

    kb.button(text="◀️ Назад", callback_data="menu:admin")
    kb.adjust(1)

    await send_or_edit_menu(
        call.message.chat.id,
        call.from_user.id,
        "<b>Пользователи</b>\n\nНажмите для удаления:",
        kb.as_markup()
    )
    await call.answer()

@router.callback_query(F.data.startswith("admin:user:delete:"))
async def admin_delete_user(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return

    target_id = int(call.data.split(":")[-1])

    team_id = await user_team_id(target_id)
    await db_execute("DELETE FROM users WHERE tg_id = ?", (target_id,))
    await db_commit()

    if team_id:
        members = await team_members(team_id)
        if not members:
            await db_execute("DELETE FROM teams WHERE id = ?", (team_id,))
            await db_commit()

    await call.answer("Пользователь удалён", show_alert=True)

@router.callback_query(F.data == "admin:teams")
async def admin_teams(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return

    rows = await db_fetchall("SELECT id, title FROM teams")
    kb = InlineKeyboardBuilder()

    for team_id, title in rows:
        kb.button(
            text=f"{title} (ID {team_id})",
            callback_data=f"admin:team:delete:{team_id}"
        )

    kb.button(text="◀️ Назад", callback_data="menu:admin")
    kb.adjust(1)

    await send_or_edit_menu(
        call.message.chat.id,
        call.from_user.id,
        "<b>Команды</b>\n\nНажмите для удаления:",
        kb.as_markup()
    )
    await call.answer()

@router.callback_query(F.data.startswith("admin:team:delete:"))
async def admin_delete_team(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return

    team_id = int(call.data.split(":")[-1])

    await db_execute("UPDATE users SET team_id = NULL WHERE team_id = ?", (team_id,))
    await db_execute("DELETE FROM teams WHERE id = ?", (team_id,))
    await db_commit()

    await call.answer("Команда удалена", show_alert=True)


# Allow sharing team "code" (we use title) — simple handler
@router.callback_query(F.data == "team:share")
async def cb_team_share(call: CallbackQuery):
    await _maybe_delete_callback_message(call)

    tg_id = call.from_user.id
    team_id = await user_team_id(tg_id)
    if not team_id:
        await call.answer("Вы не в команде.", show_alert=True)
        return
    title = await get_team_title(team_id)
    await call.answer("Копируйте название команды, чтобы дать партнёру.", show_alert=True)
    chat_id = call.message.chat.id if call.message and call.message.chat else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)
    await send_or_edit_menu(chat_id, tg_id, f"<b>Код (название) команды:</b> {title}", build_cancel_back())

@router.callback_query(F.data == "team:coords")
async def cb_team_coords(call: CallbackQuery):
    await _maybe_delete_callback_message(call)

    tg_id = call.from_user.id
    team_id = await user_team_id(tg_id)

    if not team_id:
        await call.answer("Вы не в команде.", show_alert=True)
        return

    # проверка капитана
    row = await db_fetchone("SELECT creator_id FROM teams WHERE id = ?", (team_id,))
    if not row or row[0] != tg_id:
        await call.answer("Только капитан может менять координаты.", show_alert=True)
        return

    await set_user_flow(tg_id, "change_team_coords", {"team_id": team_id})

    chat_id = (
        call.message.chat.id
        if call.message and call.message.chat
        else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)
    )

    await send_or_edit_menu(
        chat_id,
        tg_id,
        "<b>Изменение координат замка</b>\n\nВведите координаты в формате:\n<code>X Y Z</code>",
        build_cancel_back()
    )

    await call.answer()

# ---------- Leave team with confirmation (race-safe) ----------
@router.callback_query(F.data == "team:leave")
async def cb_team_leave(call: CallbackQuery):
    await _maybe_delete_callback_message(call)

    tg_id = call.from_user.id
    team_id = await user_team_id(tg_id)
    if not team_id:
        await call.answer("Вы не в команде.", show_alert=True)
        return

    chat_id = call.message.chat.id if call.message and call.message.chat else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)

    # подтверждение
    kb = InlineKeyboardBuilder()
    kb.button(text="Да, выйти", callback_data="team:leave:confirm")
    kb.button(text="Отмена", callback_data="menu:main")
    kb.adjust(1, 1)

    await send_or_edit_menu(
        chat_id,
        tg_id,
        "<b>Вы действительно хотите выйти из команды?</b>\n\nЕсли вы капитан и команда останется пустой — команда будет удалена.",
        kb.as_markup(),
    )
    await call.answer()

@router.callback_query(F.data == "team:leave:confirm")
async def cb_team_leave_confirm(call: CallbackQuery):
    await _maybe_delete_callback_message(call)

    tg_id = call.from_user.id
    team_id = await user_team_id(tg_id)
    if not team_id:
        await call.answer("Вы не в команде.", show_alert=True)
        chat_id = call.message.chat.id if call.message and call.message.chat else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)
        await send_or_edit_menu(chat_id, tg_id, "<b>Вы не в команде.</b>", await build_main_menu_dynamic(tg_id))
        return

    # perform leave in a transaction to avoid races
    try:
        await DB.execute("BEGIN")
        row = await db_fetchone("SELECT creator_id FROM teams WHERE id = ?", (team_id,))
        creator_id = row[0] if row else None

        members = await team_members(team_id)  # список до удаления

        await remove_user_from_team(tg_id)

        members_after = await team_members(team_id)

        if len(members_after) == 0:
            try:
                await DB.execute("DELETE FROM teams WHERE id = ?", (team_id,))
                await db_commit()
                logger.debug("Deleted empty team %s", team_id)
            except Exception as e:
                logger.debug("Failed to delete empty team: %s", e)
                await db_commit()
        else:
            if creator_id == tg_id:
                new_creator = members_after[0][0]  # tg_id первого оставшегося
                try:
                    await set_team_creator(team_id, new_creator)
                except Exception as e:
                    logger.debug("Failed to set new creator: %s", e)
                    await db_commit()
    except Exception as e:
        logger.exception("Error during team leave transaction: %s", e)
        await db_commit()

    chat_id = call.message.chat.id if call.message and call.message.chat else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)

    await send_or_edit_menu(chat_id, tg_id, "<b>Вы успешно покинули команду.</b>", await build_main_menu_dynamic(tg_id))
    await call.answer("Вы вышли из команды.", show_alert=True)

# fallback message handler (keeps menu tidy)
@router.message()
async def fallback(message: Message):
    tg_id = message.from_user.id
    # only react in private chats to avoid noisy behavior in groups
    if message.chat and getattr(message.chat, "type", "private") != "private":
        return

    if tg_id in user_menu_message:
        await send_or_edit_menu(message.chat.id, tg_id, "<b>Главное меню</b>", await build_main_menu_dynamic(tg_id))
        return
    await message.reply("Напишите /start для начала.")

# startup
async def main():
    await init_db_connection()
    logger.info("Bot starting...")
    try:
        await dp.start_polling(bot)
    finally:
        if DB:
            await DB.close()

if __name__ == "__main__":
    asyncio.run(main())
