"""Фоновые задачи (JobQueue). Каждая задача изолирует ошибки отдельных сообщений."""
import logging
from datetime import datetime

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb
from telegram.error import Forbidden, TelegramError

from bot_pkg import access, config, service
from bot_pkg.db import db, make_backup
from bot_pkg.utils import fmt_date, fmt_dt_full, fmt_time, money, day_bounds, now_ts

log = logging.getLogger(__name__)
DAY = 86400


async def _send(context, chat_id: int, text: str, kb=None) -> bool:
    try:
        await context.bot.send_message(chat_id, text, reply_markup=kb)
        return True
    except Forbidden:
        log.info("чат %s заблокировал бота", chat_id)
    except TelegramError as e:
        log.warning("send %s: %s", chat_id, e)
    return False


# ---------- напоминания клиентам ----------
async def remind(context):
    now = now_ts()
    first = config.REMIND_FIRST_HOURS * 3600
    second = config.REMIND_SECOND_HOURS * 3600
    with db() as c:
        rows = c.execute(
            "SELECT a.*, m.info AS m_info, m.phone AS m_phone, m.name AS m_name FROM appointments a "
            "JOIN masters m ON m.chat_id=a.master_id "
            "WHERE a.status!='cancelled' AND a.ts>? AND "
            "((a.sent24=0 AND a.ts-?<=?) OR (a.sent2=0 AND a.ts-?<=?))",
            (now, now, first, now, second)).fetchall()
    for a in rows:
        if not access.has_access(a["master_id"]):
            continue
        stage2 = a["ts"] - now <= second
        flags = "sent24=1, sent2=1" if stage2 else "sent24=1"
        if not a["client_chat"]:
            if not a["unlinked_warned"]:
                link = service.client_link(context.bot.username, a["id"])
                await _send(context, a["master_id"],
                            f"⚠️ {a['client_name']} не подключён, напоминание о записи {fmt_dt_full(a['ts'])} "
                            f"не отправлено. Отправьте клиенту ссылку:\n{link}")
                with db() as c:
                    c.execute(f"UPDATE appointments SET unlinked_warned=1, {flags} WHERE id=?", (a["id"],))
            else:
                with db() as c:
                    c.execute(f"UPDATE appointments SET {flags} WHERE id=?", (a["id"],))
            continue
        contact = "\n".join(x for x in (a["m_info"], f"📞 {a['m_phone']}" if a["m_phone"] else "") if x)
        head = (f"⏰ Через {config.REMIND_SECOND_HOURS} ч запись" if stage2 else "🔔 Напоминание о записи")
        text = (f"{head} к мастеру {a['m_name'] or 'мастер'}\n📅 {fmt_dt_full(a['ts'])}"
                + (f"\n💰 {money(a['price'])}" if a["price"] else "")
                + (f"\n\n{contact}" if contact else ""))
        kb = Kb([[Btn("✅ Приду", callback_data=f"ok:{a['id']}"), Btn("❌ Отменить", callback_data=f"no:{a['id']}")],
                 [Btn("🔁 Перенести", callback_data=f"rs:{a['id']}")]])
        ok = await _send(context, a["client_chat"], text, kb)
        with db() as c:
            c.execute(f"UPDATE appointments SET {flags} WHERE id=?", (a["id"],))
        if not ok and not a["unlinked_warned"]:
            await _send(context, a["master_id"], f"⚠️ Не удалось отправить напоминание клиенту {a['client_name']}: "
                                                 "возможно, он заблокировал бота. Напомните сами.")
            with db() as c:
                c.execute("UPDATE appointments SET unlinked_warned=1 WHERE id=?", (a["id"],))


# ---------- утренняя сводка мастеру ----------
async def morning_job(context):
    now = datetime.now(config.TZ)
    today_s = now.strftime("%Y-%m-%d")
    with db() as c:
        masters = c.execute("SELECT chat_id, morning_hour FROM masters WHERE morning=1 AND "
                            "COALESCE(morning_last,'')!=?", (today_s,)).fetchall()
    start, end = day_bounds(0)
    for m in masters:
        h = m["morning_hour"] if m["morning_hour"] is not None else 8
        if not (h <= now.hour < h + 3) or not access.has_access(m["chat_id"]):
            continue
        rows = service.between(m["chat_id"], start, end)
        if rows:
            total = sum(r["price"] or 0 for r in rows)
            lines = [f"{'✅' if r['status'] == 'confirmed' else '⏳'} {fmt_time(r['ts'])} — {r['client_name']}"
                     + (f", {money(r['price'])}" if r["price"] else "") for r in rows]
            text = (f"☀️ Доброе утро! Сегодня записей: {len(rows)}"
                    + (f", на сумму {money(total)}" if total else "") + "\n\n" + "\n".join(lines))
            await _send(context, m["chat_id"], text)
        with db() as c:
            c.execute("UPDATE masters SET morning_last=? WHERE chat_id=?", (today_s, m["chat_id"]))


# ---------- «пора записаться снова» ----------
async def rebook_job(context):
    now = now_ts()
    with db() as c:
        rows = c.execute(
            "SELECT a.id, a.master_id, a.client_chat, m.rebook_weeks, m.name AS m_name FROM appointments a "
            "JOIN masters m ON m.chat_id=a.master_id "
            "WHERE m.rebook_weeks>0 AND a.status!='cancelled' AND a.rebook_sent=0 AND a.client_chat IS NOT NULL "
            "AND a.ts + m.rebook_weeks*7*86400 <= ? AND a.ts > ? "
            "AND NOT EXISTS (SELECT 1 FROM appointments b WHERE b.master_id=a.master_id AND b.client_chat=a.client_chat "
            "AND b.status!='cancelled' AND b.ts>a.ts) "
            "AND NOT EXISTS (SELECT 1 FROM rebook_optout o WHERE o.client_chat=a.client_chat)",
            (now, now - 120 * DAY)).fetchall()
    for a in rows:
        if access.has_access(a["master_id"]):
            await _send(context, a["client_chat"],
                        f"Прошло уже {a['rebook_weeks']} нед. с визита к мастеру {a['m_name'] or 'мастер'}. "
                        "Пора записаться снова?",
                        Kb([[Btn("📝 Записаться", callback_data=f"rb:{a['master_id']}"),
                             Btn("Не напоминать", callback_data=f"rbn:{a['master_id']}")]]))
        with db() as c:
            c.execute("UPDATE appointments SET rebook_sent=1 WHERE id=?", (a["id"],))


# ---------- запрос отзыва ----------
async def review_job(context):
    now = now_ts()
    with db() as c:
        rows = c.execute(
            "SELECT a.id, a.master_id, a.client_chat, m.name AS m_name FROM appointments a "
            "JOIN masters m ON m.chat_id=a.master_id "
            "WHERE a.status!='cancelled' AND a.review_sent=0 AND a.client_chat IS NOT NULL "
            "AND a.ts + COALESCE(a.duration,60)*60 + ? <= ? AND a.ts > ? "
            "AND NOT EXISTS (SELECT 1 FROM reviews r WHERE r.appt_id=a.id)",
            (config.REVIEW_DELAY_MIN * 60, now, now - 3 * DAY)).fetchall()
    for a in rows:
        if access.has_access(a["master_id"]):
            stars = [Btn("⭐" * n if n < 3 else f"{n}⭐", callback_data=f"rv:{a['id']}:{n}") for n in range(1, 6)]
            await _send(context, a["client_chat"],
                        f"Как прошёл визит к мастеру {a['m_name'] or 'мастер'}? Оцените, это займёт секунду.",
                        Kb([stars, [Btn("Пропустить", callback_data=f"rvs:{a['id']}")]]))
        with db() as c:
            c.execute("UPDATE appointments SET review_sent=1 WHERE id=?", (a["id"],))


# ---------- окончание подписки и триала ----------
async def trial_end_job(context):
    now = now_ts()
    with db() as c:
        rows = c.execute("SELECT chat_id, paid_until, trial_until, expiry_warned FROM masters WHERE chat_id!=?",
                         (config.ADMIN_ID,)).fetchall()
    kb = Kb([[Btn("💳 Тариф и оплата", callback_data="plan_info")]])
    for m in rows:
        end = max(m["paid_until"] or 0, m["trial_until"] or 0)
        if end <= 0:
            continue
        warned = m["expiry_warned"] or 0
        if end > now and end - now <= 3 * DAY and warned < 1:
            await _send(context, m["chat_id"], f"⏳ Доступ заканчивается {fmt_date(end)}. Продлите, чтобы "
                                               "напоминания клиентам не прервались.", kb)
            new = 1
        elif end <= now and warned < 2:
            await _send(context, m["chat_id"], "🔒 Доступ закончился. Записи сохранены, но напоминания клиентам "
                                               "не отправляются. Продлите в разделе «Подписка».", kb)
            new = 2
        else:
            continue
        with db() as c:
            c.execute("UPDATE masters SET expiry_warned=? WHERE chat_id=?", (new, m["chat_id"]))


# ---------- копия базы владельцу ----------
async def backup_job(context):
    now = now_ts()
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key='last_backup_ts'").fetchone()
    if r and now - int(r["value"]) < config.BACKUP_EVERY_HOURS * 3600:
        return
    try:
        path = make_backup()
    except Exception:
        log.exception("backup_job: не удалось создать копию")
        return
    with db() as c:
        c.execute("INSERT INTO settings(key, value) VALUES('last_backup_ts', ?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(now),))
    try:
        with open(path, "rb") as f:
            await context.bot.send_document(config.ADMIN_ID, f, filename=path.replace("\\", "/").split("/")[-1],
                                            caption="Ежедневная копия базы")
    except (OSError, TelegramError) as e:
        log.warning("backup_job: копия создана, но не отправлена: %s", e)


# ---------- уборка ----------
async def cleanup_job(context):
    now = now_ts()
    with db() as c:
        c.execute("DELETE FROM slot_offers WHERE created<?", (now - 3 * DAY,))
        c.execute("DELETE FROM reschedules WHERE created<?", (now - 30 * DAY,))
        c.execute("UPDATE reschedules SET status='void' WHERE status='pending' AND new_ts<?", (now,))
