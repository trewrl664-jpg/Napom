import os
import sqlite3
import tempfile
import time

from telegram import Update
from telegram.ext import ContextTypes

ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DB_PATH = ""  # bot.py подставляет путь: restore.DB_PATH = DB_PATH

SQLITE_MAGIC = b"SQLite format 3\x00"
MAX_BYTES = 20 * 1024 * 1024
WAIT_SECONDS = 300


def live_db_path() -> str:
    if not DB_PATH:
        raise RuntimeError("DB_PATH не задан")
    return DB_PATH


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {r[0] for r in rows}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    safe = table.replace('"', '""')
    return {r[1] for r in conn.execute(f'PRAGMA table_info("{safe}")').fetchall()}


def check_backup(uploaded_path: str, live_path: str) -> None:
    with open(uploaded_path, "rb") as f:
        if f.read(16) != SQLITE_MAGIC:
            raise ValueError("Это не файл SQLite.")
    up = sqlite3.connect(uploaded_path)
    live = sqlite3.connect(live_path)
    try:
        if up.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Файл повреждён (integrity_check).")
        up_tables, live_tables = _tables(up), _tables(live)
        missing = live_tables - up_tables
        if missing:
            raise ValueError("В файле нет таблиц: " + ", ".join(sorted(missing)))
        for t in sorted(live_tables):
            lost = _columns(live, t) - _columns(up, t)
            if lost:
                raise ValueError(f"В таблице {t} нет колонок: " + ", ".join(sorted(lost)))
    finally:
        up.close()
        live.close()


def restore_from(uploaded_path: str, live_path: str) -> str:
    check_backup(uploaded_path, live_path)
    safety = live_path + ".before_restore"
    up = sqlite3.connect(uploaded_path)
    live = sqlite3.connect(live_path, timeout=15)
    try:
        safe = sqlite3.connect(safety)
        try:
            live.backup(safe)
        finally:
            safe.close()
        up.backup(live)
    finally:
        up.close()
        live.close()
    return safety


async def restore_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    context.user_data["await_restore_until"] = time.time() + WAIT_SECONDS
    await update.message.reply_text(
        "Пришлите файл бэкапа (.db) документом в течение 5 минут. "
        "Текущая база будет сохранена и вернётся вам файлом."
    )


async def on_restore_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    until = context.user_data.pop("await_restore_until", 0)
    if time.time() > until:
        return
    doc = update.message.document
    if doc.file_size and doc.file_size > MAX_BYTES:
        await update.message.reply_text("Файл слишком большой.")
        return
    tmp = os.path.join(tempfile.gettempdir(), f"restore_{int(time.time())}.db")
    try:
        tg_file = await doc.get_file()
        await tg_file.download_to_drive(tmp)
        safety = restore_from(tmp, live_db_path())
        await update.message.reply_text("✅ База восстановлена. Отправляю копию прежней базы.")
        with open(safety, "rb") as f:
            await update.message.reply_document(f, filename="before_restore.db")
    except Exception as e:
        await update.message.reply_text(f"❌ Не восстановлено: {e}")
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
