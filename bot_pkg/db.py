"""SQLite: подключение, схема, миграции, резервные копии.

Схема снята с рабочей bot.db владельца. Таблица schedule новая (в той базе её не было).
"""
import logging
import os
import sqlite3
from datetime import datetime

from bot_pkg import config

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS masters(
    chat_id INTEGER PRIMARY KEY,
    name TEXT,
    paid_until INTEGER DEFAULT 0,
    info TEXT DEFAULT '',
    morning INTEGER DEFAULT 1,
    morning_hour INTEGER DEFAULT 8,
    morning_last TEXT DEFAULT '',
    rebook_weeks INTEGER DEFAULT 0,
    expiry_warned INTEGER DEFAULT 0,
    phone TEXT DEFAULT '',
    referrer INTEGER DEFAULT 0,
    ref_rewarded INTEGER DEFAULT 0,
    trial_used INTEGER DEFAULT 0,
    trial_until INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS appointments(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    master_id INTEGER,
    client_name TEXT,
    ts INTEGER,
    client_chat INTEGER,
    status TEXT DEFAULT 'new',
    sent24 INTEGER DEFAULT 0,
    sent2 INTEGER DEFAULT 0,
    created INTEGER,
    price INTEGER DEFAULT 0,
    rebook_sent INTEGER DEFAULT 0,
    unlinked_warned INTEGER DEFAULT 0,
    review_sent INTEGER DEFAULT 0,
    duration INTEGER DEFAULT 60,
    service TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS services(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    master_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    price INTEGER DEFAULT 0,
    duration INTEGER DEFAULT 60
);
CREATE TABLE IF NOT EXISTS client_info(
    master_id INTEGER NOT NULL,
    ckey TEXT NOT NULL,
    note TEXT DEFAULT '',
    last_ping INTEGER DEFAULT 0,
    PRIMARY KEY(master_id, ckey)
);
CREATE TABLE IF NOT EXISTS reviews(
    appt_id INTEGER PRIMARY KEY,
    master_id INTEGER,
    client_chat INTEGER,
    rating INTEGER,
    comment TEXT DEFAULT '',
    created INTEGER
);
CREATE TABLE IF NOT EXISTS reschedules(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appt_id INTEGER NOT NULL,
    new_ts INTEGER NOT NULL,
    status TEXT DEFAULT 'pending',
    created INTEGER
);
CREATE TABLE IF NOT EXISTS waitlist(
    master_id INTEGER NOT NULL,
    client_chat INTEGER NOT NULL,
    client_name TEXT DEFAULT '',
    created INTEGER,
    PRIMARY KEY(master_id, client_chat)
);
CREATE TABLE IF NOT EXISTS slot_offers(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    master_id INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    price INTEGER DEFAULT 0,
    duration INTEGER DEFAULT 60,
    skip_chat INTEGER,
    taken_by INTEGER,
    offered INTEGER DEFAULT 0,
    created INTEGER
);
CREATE TABLE IF NOT EXISTS rebook_optout(client_chat INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS payments(
    charge_id TEXT PRIMARY KEY,
    provider_charge_id TEXT,
    chat_id INTEGER,
    amount INTEGER,
    days INTEGER,
    ts INTEGER
);
CREATE TABLE IF NOT EXISTS admins(chat_id INTEGER PRIMARY KEY, name TEXT, added INTEGER);
CREATE TABLE IF NOT EXISTS admin_log(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, admin_id INTEGER, action TEXT
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS schedule(
    master_id INTEGER NOT NULL,
    dow INTEGER NOT NULL,
    enabled INTEGER DEFAULT 1,
    from_h INTEGER DEFAULT 9,
    to_h INTEGER DEFAULT 18,
    PRIMARY KEY(master_id, dow)
);
"""

# Колонки, которых может не быть в базе старой версии (после restore).
_EXTRA_COLUMNS = {
    "masters": [
        ("info", "TEXT DEFAULT ''"), ("morning", "INTEGER DEFAULT 1"),
        ("morning_hour", "INTEGER DEFAULT 8"), ("morning_last", "TEXT DEFAULT ''"),
        ("rebook_weeks", "INTEGER DEFAULT 0"), ("expiry_warned", "INTEGER DEFAULT 0"),
        ("phone", "TEXT DEFAULT ''"), ("referrer", "INTEGER DEFAULT 0"),
        ("ref_rewarded", "INTEGER DEFAULT 0"), ("trial_used", "INTEGER DEFAULT 0"),
        ("trial_until", "INTEGER DEFAULT 0"),
    ],
    "appointments": [
        ("client_chat", "INTEGER"), ("status", "TEXT DEFAULT 'new'"), ("created", "INTEGER"),
        ("sent24", "INTEGER DEFAULT 0"), ("sent2", "INTEGER DEFAULT 0"),
        ("price", "INTEGER DEFAULT 0"), ("rebook_sent", "INTEGER DEFAULT 0"),
        ("unlinked_warned", "INTEGER DEFAULT 0"), ("review_sent", "INTEGER DEFAULT 0"),
        ("duration", "INTEGER DEFAULT 60"), ("service", "TEXT DEFAULT ''"),
    ],
    "slot_offers": [("duration", "INTEGER DEFAULT 60"), ("offered", "INTEGER DEFAULT 0")],
}


def db() -> sqlite3.Connection:
    """Новое подключение с Row-строками (admin_console читает поля по имени)."""
    c = sqlite3.connect(config.DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with db() as c:
        c.executescript(SCHEMA)
        for table, cols in _EXTRA_COLUMNS.items():
            have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            for name, ddl in cols:
                if name not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                    log.info("Миграция: %s.%s добавлена", table, name)
        c.execute("CREATE INDEX IF NOT EXISTS idx_appt_master_ts ON appointments(master_id, ts)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_appt_client ON appointments(client_chat)")
    log.info("База готова: %s", os.path.abspath(config.DB_PATH))


def make_backup() -> str:
    """Консистентная копия базы через sqlite backup API. Возвращает путь к файлу."""
    os.makedirs(config.BACKUP_DIR, exist_ok=True)
    stamp = datetime.now(config.TZ).strftime("%Y%m%d_%H%M%S")
    path = os.path.join(config.BACKUP_DIR, f"bot_backup_{stamp}.db")
    src = db()
    dst = sqlite3.connect(path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    files = sorted(f for f in os.listdir(config.BACKUP_DIR) if f.startswith("bot_backup_"))
    for old in files[:-max(config.BACKUP_KEEP, 1)]:
        try:
            os.remove(os.path.join(config.BACKUP_DIR, old))
        except OSError as e:
            log.warning("Не удалось удалить старую копию %s: %s", old, e)
    return path
