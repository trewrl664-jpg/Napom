"""Записи, лист ожидания и общие тексты. SQL здесь, а не в хендлерах."""
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import TelegramError

from bot_pkg import config
from bot_pkg.db import db
from bot_pkg.utils import fmt_dt, fmt_dt_full, link_code, money, now_ts

log = logging.getLogger(__name__)


# ---------- чтение ----------
def get_master(chat_id: int):
    with db() as c:
        return c.execute("SELECT * FROM masters WHERE chat_id=?", (chat_id,)).fetchone()


def master_name(chat_id: int) -> str:
    m = get_master(chat_id)
    return m["name"] if m and m["name"] else "мастер"


def get_appt(appt_id: int):
    with db() as c:
        return c.execute("SELECT * FROM appointments WHERE id=?", (appt_id,)).fetchone()


def is_client(chat_id: int) -> bool:
    with db() as c:
        return c.execute("SELECT 1 FROM appointments WHERE client_chat=? LIMIT 1", (chat_id,)).fetchone() is not None


def upcoming(master_id: int, limit: int = 30):
    with db() as c:
        return c.execute(
            "SELECT * FROM appointments WHERE master_id=? AND ts>? AND status!='cancelled' "
            "ORDER BY ts LIMIT ?", (master_id, now_ts(), limit)).fetchall()


def between(master_id: int, start: int, end: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM appointments WHERE master_id=? AND ts>=? AND ts<? AND status!='cancelled' "
            "ORDER BY ts", (master_id, start, end)).fetchall()


def client_upcoming(client_chat: int, master_id: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM appointments WHERE client_chat=? AND master_id=? AND ts>? AND status!='cancelled' "
            "ORDER BY ts", (client_chat, master_id, now_ts())).fetchall()


def client_masters(client_chat: int):
    with db() as c:
        return c.execute(
            "SELECT DISTINCT a.master_id, m.name FROM appointments a LEFT JOIN masters m ON m.chat_id=a.master_id "
            "WHERE a.client_chat=?", (client_chat,)).fetchall()


def conflicts(master_id: int, ts: int, duration: int = 60, exclude_id: int | None = None):
    """Записи мастера, пересекающиеся с интервалом [ts, ts+duration)."""
    end = ts + duration * 60
    with db() as c:
        return c.execute(
            "SELECT * FROM appointments WHERE master_id=? AND status!='cancelled' AND id!=? "
            "AND ts<? AND ts+duration*60>?", (master_id, exclude_id or 0, end, ts)).fetchall()


def waitlist(master_id: int, exclude_chat: int | None = None):
    with db() as c:
        return c.execute(
            "SELECT * FROM waitlist WHERE master_id=? AND client_chat!=? ORDER BY created",
            (master_id, exclude_chat or 0)).fetchall()


# ---------- изменение ----------
def create_appt(master_id: int, name: str, ts: int, price: int = 0,
                client_chat: int | None = None, duration: int = 60):
    """Создаёт запись. Возвращает (id, подключён_ли_клиент). Клиента с тем же именем,
    который уже был подключён у этого мастера, привязывает автоматически."""
    now = now_ts()
    with db() as c:
        if client_chat is None:
            key = name.casefold()
            rows = c.execute(
                "SELECT client_name, client_chat FROM appointments WHERE master_id=? AND client_chat IS NOT NULL "
                "ORDER BY id DESC LIMIT 500", (master_id,)).fetchall()
            for r in rows:
                if r["client_name"].casefold() == key:
                    client_chat = r["client_chat"]
                    break
        sent24 = 1 if ts - now <= config.REMIND_FIRST_HOURS * 3600 else 0
        sent2 = 1 if ts - now <= config.REMIND_SECOND_HOURS * 3600 else 0
        cur = c.execute(
            "INSERT INTO appointments(master_id, client_name, ts, client_chat, status, sent24, sent2, price, "
            "duration, created) VALUES(?,?,?,?, 'new', ?,?,?,?,?)",
            (master_id, name, ts, client_chat, sent24, sent2, price, duration, now))
        appt_id = cur.lastrowid
    return appt_id, client_chat is not None


def link_client(appt_id: int, chat_id: int) -> int:
    """Привязывает клиента к записи и к его будущим неподключённым записям с тем же именем.
    Возвращает число привязанных записей."""
    a = get_appt(appt_id)
    if not a:
        return 0
    key = a["client_name"].casefold()
    n = 0
    with db() as c:
        rows = c.execute(
            "SELECT id, client_name FROM appointments WHERE master_id=? AND client_chat IS NULL "
            "AND (id=? OR ts>?) AND status!='cancelled'", (a["master_id"], appt_id, now_ts())).fetchall()
        for r in rows:
            if r["id"] == appt_id or r["client_name"].casefold() == key:
                c.execute("UPDATE appointments SET client_chat=? WHERE id=?", (chat_id, r["id"]))
                n += 1
    return n


def cancel_appt(appt_id: int):
    with db() as c:
        c.execute("UPDATE appointments SET status='cancelled' WHERE id=?", (appt_id,))
        c.execute("UPDATE reschedules SET status='void' WHERE appt_id=? AND status='pending'", (appt_id,))


def reschedule_to(appt_id: int, new_ts: int):
    """Переносит запись и заново настраивает напоминания."""
    now = now_ts()
    with db() as c:
        c.execute(
            "UPDATE appointments SET ts=?, status='new', sent24=?, sent2=?, review_sent=0, rebook_sent=0 WHERE id=?",
            (new_ts, 1 if new_ts - now <= config.REMIND_FIRST_HOURS * 3600 else 0,
             1 if new_ts - now <= config.REMIND_SECOND_HOURS * 3600 else 0, appt_id))


# ---------- расписание мастера ----------
DEFAULT_DAYS = {0: (1, 9, 18), 1: (1, 9, 18), 2: (1, 9, 18), 3: (1, 9, 18), 4: (1, 9, 18),
                5: (0, 9, 18), 6: (0, 9, 18)}


def get_schedule(master_id: int) -> dict:
    with db() as c:
        rows = c.execute("SELECT dow, enabled, from_h, to_h FROM schedule WHERE master_id=?", (master_id,)).fetchall()
    return {r["dow"]: (r["enabled"], r["from_h"], r["to_h"]) for r in rows}


def ensure_schedule(master_id: int) -> dict:
    sch = get_schedule(master_id)
    if not sch:
        with db() as c:
            for dow, (en, f, t) in DEFAULT_DAYS.items():
                c.execute("INSERT OR IGNORE INTO schedule(master_id, dow, enabled, from_h, to_h) VALUES(?,?,?,?,?)",
                          (master_id, dow, en, f, t))
        sch = get_schedule(master_id)
    return sch


def schedule_warning(master_id: int, ts: int) -> str:
    """Пустая строка, если запись внутри графика или график не задан."""
    from datetime import datetime
    sch = get_schedule(master_id)
    if not sch:
        return ""
    d = datetime.fromtimestamp(ts, config.TZ)
    en, f, t = sch.get(d.weekday(), (0, 9, 18))
    if not en:
        return "⚠️ Это выходной день по вашему графику."
    minutes = d.hour * 60 + d.minute
    if minutes < f * 60 or minutes >= t * 60:
        return f"⚠️ Это вне вашего графика ({f}:00–{t}:00)."
    return ""


# ---------- тексты и ссылки ----------
def late_cancel(appt_ts: int, now: int | None = None) -> bool:
    return appt_ts - (now or now_ts()) < config.CANCEL_FREE_HOURS * 3600


def fee_amount(price: int) -> int:
    return round(price * config.CANCEL_FEE_PERCENT / 100) if price else 0


def client_link(bot_username: str, appt_id: int) -> str:
    return f"https://t.me/{bot_username}?start=c{appt_id}_{link_code(appt_id)}"


def contact_block(master_row) -> str:
    if not master_row:
        return ""
    parts = []
    if master_row["info"]:
        parts.append(master_row["info"])
    if master_row["phone"]:
        parts.append(f"📞 {master_row['phone']}")
    return "\n".join(parts)


def appt_line(r) -> str:
    extra = f", {money(r['price'])}" if r["price"] else ""
    return f"{r['client_name']} — {fmt_dt_full(r['ts'])}{extra}"


def conflict_text(rows) -> str:
    if not rows:
        return ""
    return "⚠️ В это время уже есть запись: " + "; ".join(f"{r['client_name']} {fmt_dt(r['ts'])}" for r in rows)


async def offer_freed_slot_prompt(context, appt):
    """После отмены спрашивает мастера, предложить ли освободившееся время листу ожидания."""
    if appt["ts"] <= now_ts():
        return
    if not waitlist(appt["master_id"], appt["client_chat"]):
        return
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("📣 Предложить ожидающим", callback_data=f"so:{appt['id']}"),
        InlineKeyboardButton("Не нужно", callback_data=f"sc:{appt['id']}"),
    ]])
    try:
        await context.bot.send_message(
            appt["master_id"],
            f"Освободилось время {fmt_dt_full(appt['ts'])}. В листе ожидания есть клиенты — предложить им?",
            reply_markup=kb)
    except TelegramError as e:
        log.warning("freed slot prompt: %s", e)
