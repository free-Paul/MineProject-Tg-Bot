import os
from dotenv import load_dotenv
import asyncio
import logging
import sqlite3
import random
import string
from typing import Dict, Any, List, Tuple, Optional

from aiogram import Bot, Dispatcher, Router, F
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    FSInputFile
)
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
# ephemeral flows per user
user_flow: Dict[int, Dict[str, Any]] = {}

# ---------- DB ----------
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
      tg_id INTEGER PRIMARY KEY,
      display_name TEXT,
      team_id INTEGER
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS teams (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      title TEXT NOT NULL,
      creator_id INTEGER NOT NULL
    )""")
    conn.commit()
    conn.close()

def db_conn():
    return sqlite3.connect(DB_PATH, check_same_thread=False)

def generate_code(n: int = 6) -> str:
    return ''.join(random.choices(string.ascii_uppercase + string.digits, k=n))

# ---------- helpers ----------
def get_user(tg_id: int) -> Optional[Tuple[Any, ...]]:
    conn = db_conn(); cur = conn.cursor()
    cur.execute("SELECT tg_id, display_name, team_id FROM users WHERE tg_id = ?", (tg_id,))
    row = cur.fetchone(); conn.close()
    return row

def user_has_display_name(tg_id:int) -> bool:
    row = get_user(tg_id)
    return bool(row and row[1])

def user_team_id(tg_id:int):
    row = get_user(tg_id)
    return row[2] if row else None

def user_in_team(tg_id:int) -> bool:
    return user_team_id(tg_id) is not None

def team_members(team_id:int) -> List[Tuple[int,str]]:
    conn = db_conn(); cur = conn.cursor()
    cur.execute("SELECT u.tg_id, u.display_name FROM users u WHERE u.team_id = ?", (team_id,))
    rows = cur.fetchall(); conn.close()
    return rows

def team_exists(team_id:int) -> bool:
    conn = db_conn(); cur = conn.cursor()
    cur.execute("SELECT id FROM teams WHERE id = ?", (team_id,))
    ok = cur.fetchone() is not None
    conn.close()
    return ok

def create_team(title:str, creator_id:int) -> int:
    conn = db_conn(); cur = conn.cursor()
    cur.execute("INSERT INTO teams (title, creator_id) VALUES (?, ?)", (title, creator_id))
    team_id = cur.lastrowid
    cur.execute("INSERT OR IGNORE INTO users (tg_id, display_name, team_id) VALUES (?, ?, ?)",
                (creator_id, None, team_id))
    cur.execute("UPDATE users SET team_id = ? WHERE tg_id = ?", (team_id, creator_id))
    conn.commit(); conn.close()
    return team_id

def add_user_if_missing(tg_id:int):
    conn = db_conn(); cur = conn.cursor()
    cur.execute("INSERT OR IGNORE INTO users (tg_id, display_name, team_id) VALUES (?, ?, ?)", (tg_id, None, None))
    conn.commit(); conn.close()

def set_user_display_name(tg_id:int, name:str):
    add_user_if_missing(tg_id)
    conn = db_conn(); cur = conn.cursor()
    cur.execute("UPDATE users SET display_name = ? WHERE tg_id = ?", (name, tg_id))
    conn.commit(); conn.close()

def set_user_team(tg_id:int, team_id:int):
    add_user_if_missing(tg_id)
    conn = db_conn(); cur = conn.cursor()
    cur.execute("UPDATE users SET team_id = ? WHERE tg_id = ?", (team_id, tg_id))
    conn.commit(); conn.close()

def remove_user_from_team(tg_id:int):
    conn = db_conn(); cur = conn.cursor()
    cur.execute("UPDATE users SET team_id = NULL WHERE tg_id = ?", (tg_id,))
    conn.commit(); conn.close()

def set_team_creator(team_id:int, new_creator_id:int):
    conn = db_conn(); cur = conn.cursor()
    cur.execute("UPDATE teams SET creator_id = ? WHERE id = ?", (new_creator_id, team_id))
    conn.commit(); conn.close()
# <<< end added

def available_teams_for_join() -> List[Tuple[int,str,int]]:
    conn = db_conn(); cur = conn.cursor()
    cur.execute("""
      SELECT t.id, t.title, COUNT(u.tg_id) as cnt
      FROM teams t
      LEFT JOIN users u ON u.team_id = t.id
      GROUP BY t.id
      HAVING cnt < 2
      ORDER BY t.id
    """)
    rows = cur.fetchall(); conn.close()
    return rows

def get_team_title(team_id:int) -> str:
    conn = db_conn(); cur = conn.cursor()
    cur.execute("SELECT title FROM teams WHERE id = ?", (team_id,))
    row = cur.fetchone(); conn.close()
    return row[0] if row else ""

# ---------- UI builders ----------
def build_main_menu_for(tg_id:int) -> InlineKeyboardMarkup:
    add_user_if_missing(tg_id)
    has_name = user_has_display_name(tg_id)
    in_team = user_in_team(tg_id)

    kb = InlineKeyboardBuilder()

    if not has_name:
        kb.button(text="📝 Регистрация (указать имя)", callback_data="menu:register")
        kb.button(text="📅 Дедлайн", callback_data="menu:deadline")
        kb.button(text="📜 Правила", callback_data="menu:rules")
        kb.adjust(1,1,1)
        return kb.as_markup()

    if not in_team:
        kb.button(text="🏰 Создать команду", callback_data="menu:create")
        kb.button(text="🤝 Вступить в команду", callback_data="menu:join")
        kb.button(text="📅 Дедлайн", callback_data="menu:deadline")
        kb.button(text="📜 Правила", callback_data="menu:rules")
        kb.adjust(1,1,1,1)
        return kb.as_markup()

    # --- пользователь В КОМАНДЕ: показываем кнопку покинуть ---
    kb.button(text="👥 Посмотреть состав команды", callback_data="menu:my_team")
    kb.button(text="🚪 Покинуть команду", callback_data="team:leave")   # ← кнопка покинуть
    kb.button(text="📅 Дедлайн", callback_data="menu:deadline")
    kb.button(text="📜 Правила", callback_data="menu:rules")
    kb.adjust(1,1,1,1)
    return kb.as_markup()


def build_team_list_menu(tg_id:int) -> InlineKeyboardMarkup:
    rows = available_teams_for_join()
    kb = InlineKeyboardBuilder()
    if not rows:
        kb.button(text="Нет доступных команд", callback_data="join:none")
    else:
        for team_id, title, cnt in rows:
            members = team_members(team_id)
            first = members[0][1] if members else "пусто"
            label = f"{title} — {first}"
            kb.button(text=label, callback_data=f"join:team:{team_id}")
    kb.button(text="◀️ Назад", callback_data="menu:main")
    kb.adjust(1)
    return kb.as_markup()

def build_cancel_back():
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад", callback_data="menu:main")
    return kb.as_markup()

# ---------- helpers for message cleanup ----------
async def _maybe_delete_callback_message(call: CallbackQuery):
    """
    Если callback пришёл от сообщения, которое НЕ является текущим меню — удаляем его.
    """
    try:
        tg_id = call.from_user.id
        info = user_menu_message.get(tg_id)
        # call.message may be None (deleted already)
        if call.message and (not info or call.message.message_id != info.get("message_id")):
            try:
                await call.message.delete()
                logger.debug("Deleted old callback.message (not current menu)")
            except Exception as e:
                logger.debug("Can't delete callback.message: %s", e)
    except Exception as e:
        logger.debug("Error in _maybe_delete_callback_message: %s", e)

# ---------- send_or_edit_menu ----------
async def send_or_edit_menu(chat_id:int, tg_id:int, text:str, reply_markup:InlineKeyboardMarkup):
    """
    Редактируем единственное меню пользователя, либо создаём новое.
    Если при попытке редактирования пришлось создать новое сообщение — удаляем старое основное меню,
    чтобы не оставлять дубликаты.
    """
    old_info = user_menu_message.get(tg_id)

    if old_info:
        try:
            await bot.edit_message_text(
                text,
                chat_id=old_info["chat_id"],
                message_id=old_info["message_id"],
                reply_markup=reply_markup,
                parse_mode="HTML"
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
async def cmd_start(message:Message):
    tg_id = message.from_user.id
    text = ("<b>❄️ Добро пожаловать на зимний конкурс! ❄️</b>\n\n"
            "Мы запускаем Minecraft-сервер и объявляем конкурс на лучшую постройку замка! 🏰✨")

    await send_or_edit_menu(message.chat.id, tg_id, text, build_main_menu_for(tg_id))

    try:
        await message.delete()
    except:
        pass

# Menu callbacks (all menu:* handled here, including menu:main)
@router.callback_query(F.data.startswith("menu:"))
async def cb_menu(call:CallbackQuery):
    # try to remove temporary callback message if it isn't the stored main menu
    await _maybe_delete_callback_message(call)

    action = call.data.split(":",1)[1]
    tg_id = call.from_user.id

    # chat_id: prefer call.message.chat.id, fallback to stored menu chat_id or user's private chat
    chat_id = None
    if call.message and call.message.chat:
        chat_id = call.message.chat.id
    else:
        info = user_menu_message.get(tg_id)
        chat_id = info["chat_id"] if info and "chat_id" in info else tg_id

    if action == "register":
        user_flow[tg_id] = {"action":"enter_name"}
        text = "<b>Регистрация</b>\n\nОтправьте, пожалуйста, ваше имя (как вы хотите, чтобы вас называли в команде)."
        await send_or_edit_menu(chat_id, tg_id, text, build_cancel_back())
        await call.answer()
        return

    if action == "create":
        user_flow[tg_id] = {"action":"create_team"}
        text = "<b>Создать команду</b>\n\nОтправьте название команды (максимум 40 символов)."
        await send_or_edit_menu(chat_id, tg_id, text, build_cancel_back())
        await call.answer()
        return

    if action == "join":
        kb = build_team_list_menu(tg_id)
        text = "<b>Вступить в команду</b>\n\nВыберите команду, в которую хотите вступить:"
        await send_or_edit_menu(chat_id, tg_id, text, kb)
        await call.answer()
        return

    if action == "my_team":
        team_id = user_team_id(tg_id)
        if not team_id:
            await send_or_edit_menu(chat_id, tg_id, "<b>Вы не в команде.</b>", build_main_menu_for(tg_id))
            await call.answer()
            return
        members = team_members(team_id)
        title = get_team_title(team_id)
        lines = [f"<b>Команда:</b> {title}\n"]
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
        # показываем кнопку "Поделиться" и "Покинуть команду"
        if len(members) < 2 and user_team_id(tg_id) == team_id:
            kb.button(text="Поделиться кодом (скопировать название команды)", callback_data="team:share")
        kb.button(text="🚪 Покинуть команду", callback_data="team:leave")
        await send_or_edit_menu(chat_id, tg_id, text, kb.as_markup())
        await call.answer()
        return

    if action == "rules":
        text = (
            "<b>📜 Правила конкурса</b>\n\n"
            "Студенты работают в командах по 2 человека. Создайте свою команду или присоеденитесь к существующей. \n"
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
            "IP сервера и пароль выдаёт бот после регистрации. Желаем удачи!"
        )
        await send_or_edit_menu(chat_id, tg_id, text, build_cancel_back())
        await call.answer()
        return


    if action == "deadline":
        await send_or_edit_menu(chat_id, tg_id, f"<b>{DEADLINE_TEXT}</b>", build_cancel_back())
        await call.answer()
        return

    if action == "main":
        await send_or_edit_menu(chat_id, tg_id, "<b>Главное меню</b>", build_main_menu_for(tg_id))
        await call.answer()
        return

    # fallback
    await call.answer()

# Dynamic join callbacks
@router.callback_query(F.data.startswith("join:"))
async def cb_join(call:CallbackQuery):
    await _maybe_delete_callback_message(call)

    parts = call.data.split(":")
    tg_id = call.from_user.id

    # chat_id fallback:
    chat_id = call.message.chat.id if call.message and call.message.chat else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)

    if parts[1] == "none":
        await send_or_edit_menu(chat_id, tg_id, "<b>Нет доступных команд для вступления</b>", build_main_menu_for(tg_id))
        await call.answer()
        return

    if parts[1] == "team" and len(parts) >= 3:
        team_id = int(parts[2])
        if user_in_team(tg_id):
            await send_or_edit_menu(chat_id, tg_id, "<b>Вы уже в команде.</b>", build_main_menu_for(tg_id))
            await call.answer()
            return
        members = team_members(team_id)
        if len(members) >= 2:
            await send_or_edit_menu(chat_id, tg_id, "<b>В эту команду нельзя вступить — заполнена.</b>", build_team_list_menu(tg_id))
            await call.answer()
            return
        if not user_has_display_name(tg_id):
            user_flow[tg_id] = {"action":"pre_join_then_name", "team_id":team_id}
            text = "<b>Перед вступлением укажите имя</b>\n\nОтправьте, пожалуйста, ваше имя."
            await send_or_edit_menu(chat_id, tg_id, text, build_cancel_back())
            await call.answer()
            return
        set_user_team(tg_id, team_id)
        await send_or_edit_menu(chat_id, tg_id, "<b>Вы успешно вступили в команду.</b>", build_main_menu_for(tg_id))
        await call.answer()
        return

    await call.answer()

# Handle name/create/rename flows
@router.message(lambda m: user_flow.get(m.from_user.id, {}).get("action") in ("enter_name", "create_team", "pre_join_then_name"))
async def handle_flows(message:Message):
    tg_id = message.from_user.id
    flow = user_flow.get(tg_id)
    if not flow:
        await message.reply("Внутренняя ошибка. Попробуйте снова.")
        return
    text = (message.text or "").strip()
    if not text:
        await message.reply("Пустой ввод. Попробуйте ещё раз.")
        return
    action = flow["action"]

    if action == "enter_name":
        set_user_display_name(tg_id, text[:40])
        user_flow.pop(tg_id, None)

        try:
            gif = FSInputFile("mcmain.gif")  # put your GIF name here
            await message.answer_animation(gif)
        except Exception as e:
            print(f"Не удалось отправить GIF: {e}")

        # --- отправка IP и пароля ---
        server_ip = "192.168.0.25"
        server_pass = "Qwerty123"

        await message.answer(
            f"🎉 Регистрация завершена!\n\n"
            f"🌐 IP сервера: {server_ip}\n"
            f"🔑 Пароль: {server_pass}\n\n"
            f"Удачной игры! ❄️"
        )

        # --- возвращаем пользователя в меню ---
        await send_or_edit_menu(
            message.chat.id,
            tg_id,
            f"Имя сохранено: <b>{text[:40]}</b>",
            build_main_menu_for(tg_id)
        )
        return

    if action == "create_team":
        title = text[:40] or "Без названия"
        team_id = create_team(title, tg_id)
        user_flow.pop(tg_id, None)
        await send_or_edit_menu(message.chat.id, tg_id, f"Команда создана: <b>{title}</b>\nВы — капитан.", build_main_menu_for(tg_id))
        return

    if action == "pre_join_then_name":
        team_id = flow.get("team_id")
        set_user_display_name(tg_id, text[:40])
        members = team_members(team_id)
        if len(members) >= 2:
            user_flow.pop(tg_id, None)
            await send_or_edit_menu(message.chat.id, tg_id, "<b>К сожалению, команда уже заполнена.</b>", build_team_list_menu(tg_id))
            return
        set_user_team(tg_id, team_id)
        user_flow.pop(tg_id, None)
        await send_or_edit_menu(message.chat.id, tg_id, "<b>Вы успешно вступили в команду.</b>", build_main_menu_for(tg_id))
        return

# Allow sharing team "code" (we use title) — simple handler
@router.callback_query(F.data == "team:share")
async def cb_team_share(call:CallbackQuery):
    await _maybe_delete_callback_message(call)

    tg_id = call.from_user.id
    team_id = user_team_id(tg_id)
    if not team_id:
        await call.answer("Вы не в команде.", show_alert=True)
        return
    title = get_team_title(team_id)
    await call.answer("Копируйте название команды, чтобы дать партнёру.", show_alert=True)
    chat_id = call.message.chat.id if call.message and call.message.chat else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)
    await send_or_edit_menu(chat_id, tg_id, f"<b>Код (название) команды:</b> {title}", build_cancel_back())

# ---------- НОВЫЕ ХЕНДЛЕРЫ: покинуть команду с подтверждением ----------
@router.callback_query(F.data == "team:leave")
async def cb_team_leave(call:CallbackQuery):
    # удаляем временное callback message (если это не текущее меню)
    await _maybe_delete_callback_message(call)

    tg_id = call.from_user.id
    team_id = user_team_id(tg_id)
    if not team_id:
        await call.answer("Вы не в команде.", show_alert=True)
        return

    chat_id = call.message.chat.id if call.message and call.message.chat else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)

    # подтверждение
    kb = InlineKeyboardBuilder()
    kb.button(text="Да, выйти", callback_data="team:leave:confirm")
    kb.button(text="Отмена", callback_data="menu:main")
    kb.adjust(1,1)

    await send_or_edit_menu(
        chat_id,
        tg_id,
        "<b>Вы действительно хотите выйти из команды?</b>\n\nЕсли вы капитан и команда останется пустой — команда будет удалена.",
        kb.as_markup()
    )
    await call.answer()

@router.callback_query(F.data == "team:leave:confirm")
async def cb_team_leave_confirm(call:CallbackQuery):
    await _maybe_delete_callback_message(call)

    tg_id = call.from_user.id
    team_id = user_team_id(tg_id)
    if not team_id:
        await call.answer("Вы не в команде.", show_alert=True)
        # вернуть в главное меню
        chat_id = call.message.chat.id if call.message and call.message.chat else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)
        await send_or_edit_menu(chat_id, tg_id, "<b>Вы не в команде.</b>", build_main_menu_for(tg_id))
        return

    # Получаем состав и creator_id
    conn = db_conn(); cur = conn.cursor()
    cur.execute("SELECT creator_id FROM teams WHERE id = ?", (team_id,))
    row = cur.fetchone()
    creator_id = row[0] if row else None

    members = team_members(team_id)  # список до удаления

    # Удаляем пользователя из команды
    remove_user_from_team(tg_id)

    # Снова запросим состав после удаления
    members_after = team_members(team_id)

    # Если команда пуста — удаляем её
    if len(members_after) == 0:
        try:
            cur.execute("DELETE FROM teams WHERE id = ?", (team_id,))
            conn.commit()
            logger.debug("Deleted empty team %s", team_id)
        except Exception as e:
            logger.debug("Failed to delete empty team: %s", e)
    else:
        # Если ушёл капитан — передадим роль первому оставшемуся
        if creator_id == tg_id:
            new_creator = members_after[0][0]  # tg_id первого оставшегося
            try:
                set_team_creator(team_id, new_creator)
            except Exception as e:
                logger.debug("Failed to set new creator: %s", e)

    conn.close()

    chat_id = call.message.chat.id if call.message and call.message.chat else user_menu_message.get(tg_id, {}).get("chat_id", tg_id)

    await send_or_edit_menu(chat_id, tg_id, "<b>Вы успешно покинули команду.</b>", build_main_menu_for(tg_id))
    await call.answer("Вы вышли из команды.", show_alert=True)

# fallback message handler (keeps menu tidy)
@router.message()
async def fallback(message:Message):
    tg_id = message.from_user.id
    if tg_id in user_menu_message:
        await send_or_edit_menu(message.chat.id, tg_id, "<b>Главное меню</b>", build_main_menu_for(tg_id))
        return
    await message.reply("Напишите /start для начала.")

# startup
async def main():
    init_db()
    logger.info("DB initialized at %s", DB_PATH)
    logger.info("Bot starting...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
