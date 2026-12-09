"""Обработчики клиента: подключение по ссылке, подтверждение, отмена, перенос,
лист ожидания, отзывы и разбор свободного текста."""
import hmac
import logging
import re

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb
from telegram.error import TelegramError

from bot_pkg import access, config, service
from bot_pkg.db import db
from bot_pkg.handlers import master as master_h
from bot_pkg.utils import fmt_dt_full, link_code, money, now_ts, parse_when, safe_edit

log = logging.getLogger(__name__)


async def _notify_master(context, master_id: int, text: str, kb=None):
    try:
        await context.bot.send_message(master_id, text, reply_markup=kb)
    except TelegramError as e:
        log.warning("уведомление мастера %s: %s", master_id, e)


def _client_label(user, appt=None) -> str:
    return appt["client_name"] if appt else (user.full_name or str(user.id))


# ---------- подключение по ссылке ----------
async def link_start(update, context, payload: str):
    user = update.effective_user
    m = re.fullmatch(r"c(\d+)_([0-9a-f]{10})", payload)
    if not m or not hmac.compare_digest(link_code(int(m.group(1))), m.group(2)):
        await update.message.reply_text("Эта ссылка не подходит. Попросите мастера прислать новую.")
        return
    a = service.get_appt(int(m.group(1)))
    if not a:
        await update.message.reply_text("Запись не найдена. Попросите мастера прислать новую ссылку.")
        return
    if a["master_id"] == user.id:
        await update.message.reply_text("Это ссылка для вашего клиента — перешлите её ему.")
        return
    if a["client_chat"] and a["client_chat"] != user.id:
        await update.message.reply_text("Эта запись уже подключена к другому аккаунту.")
        return
    if a["status"] == "cancelled":
        await update.message.reply_text("Эта запись отменена мастером.")
        return
    service.link_client(a["id"], user.id)
    mrow = service.get_master(a["master_id"])
    contact = service.contact_block(mrow)
    await update.message.reply_text(
        f"✅ Готово! Вы записаны к мастеру {service.master_name(a['master_id'])}: {fmt_dt_full(a['ts'])}.\n"
        f"Я напомню о записи за {config.REMIND_FIRST_HOURS} ч и за {config.REMIND_SECOND_HOURS} ч."
        + (f"\n\n{contact}" if contact else ""),
        reply_markup=Kb([[Btn("📅 Мои записи", callback_data=f"my:{a['master_id']}")]]))
    await _notify_master(context, a["master_id"], f"✅ {a['client_name']} подключился(лась) к напоминаниям.")


async def client_home(update, context):
    masters = service.client_masters(update.effective_user.id)
    kb = Kb([[Btn(f"📅 Записи: {r['name'] or 'мастер'}", callback_data=f"my:{r['master_id']}")] for r in masters])
    await update.message.reply_text("Ваши записи — выберите мастера:", reply_markup=kb)


async def my_appointments(update, context):
    q = update.callback_query
    await q.answer()
    master_id = int(q.data.split(":")[1])
    rows = service.client_upcoming(q.from_user.id, master_id)
    name = service.master_name(master_id)
    buttons = []
    if rows:
        text = f"Ваши записи у мастера {name}:\n" + "\n".join(
            f"{'✅' if r['status'] == 'confirmed' else '⏳'} {fmt_dt_full(r['ts'])}" for r in rows)
        for r in rows:
            buttons.append([Btn(f"🔁 Перенести {fmt_dt_full(r['ts'])}", callback_data=f"rs:{r['id']}"),
                            Btn("❌ Отменить", callback_data=f"no:{r['id']}")])
    else:
        text = f"У мастера {name} ближайших записей нет."
    buttons.append([Btn("📝 Хочу записаться", callback_data=f"rb:{master_id}"),
                    Btn("⏳ В лист ожидания", callback_data=f"wl:{master_id}")])
    await safe_edit(q, text, Kb(buttons))


# ---------- подтверждение и отмена ----------
async def on_button(update, context):
    q = update.callback_query
    await q.answer()
    action, _, raw = q.data.partition(":")
    a = service.get_appt(int(raw))
    if not a or a["client_chat"] != q.from_user.id:
        await safe_edit(q, "Запись не найдена.")
        return
    if a["status"] == "cancelled":
        await safe_edit(q, "Эта запись уже отменена.")
        return
    if a["ts"] <= now_ts():
        await safe_edit(q, "Это время уже прошло.")
        return
    when = fmt_dt_full(a["ts"])
    if action == "ok":
        with db() as c:
            c.execute("UPDATE appointments SET status='confirmed' WHERE id=?", (a["id"],))
        await safe_edit(q, f"✅ Запись подтверждена: {when}. Ждём вас!")
        await _notify_master(context, a["master_id"], f"✅ {a['client_name']} подтвердил(а) запись на {when}.")
    elif action == "no":
        warn = ""
        if service.late_cancel(a["ts"]) and config.CANCEL_FEE_PERCENT:
            fee = service.fee_amount(a["price"])
            warn = (f"\n\n⚠️ До визита меньше {config.CANCEL_FREE_HOURS} ч: мастер может удержать "
                    f"{config.CANCEL_FEE_PERCENT}% стоимости" + (f" ({money(fee)})" if fee else "") + ".")
        await safe_edit(q, f"Отменить запись на {when}?{warn}", Kb([
            [Btn("Да, отменить", callback_data=f"yes:{a['id']}"),
             Btn("Оставить", callback_data=f"keep:{a['id']}")],
            [Btn("🔁 Лучше перенести", callback_data=f"rs:{a['id']}")]]))
    elif action == "keep":
        await safe_edit(q, f"Хорошо, запись на {when} остаётся.")
    elif action == "yes":
        service.cancel_appt(a["id"])
        late = service.late_cancel(a["ts"])
        await safe_edit(q, f"Запись на {when} отменена. Если захотите записаться снова, напишите мастеру.")
        extra = ""
        if late:
            fee = service.fee_amount(a["price"])
            extra = f"\n⚠️ Поздняя отмена (меньше {config.CANCEL_FREE_HOURS} ч)" + (
                f", {config.CANCEL_FEE_PERCENT}% = {money(fee)}." if fee else ".")
        await _notify_master(context, a["master_id"], f"❌ {a['client_name']} отменил(а) запись на {when}.{extra}")
        await service.offer_freed_slot_prompt(context, a)


# ---------- «пора записаться снова» ----------
async def on_rebook(update, context):
    q = update.callback_query
    await q.answer()
    action, _, raw = q.data.partition(":")
    master_id = int(raw)
    if not service.get_master(master_id):
        await safe_edit(q, "Мастер не найден.")
        return
    if action == "rbn":
        with db() as c:
            c.execute("INSERT OR IGNORE INTO rebook_optout(client_chat) VALUES(?)", (q.from_user.id,))
        await safe_edit(q, "Хорошо, больше не буду напоминать об этом.")
        return
    with db() as c:
        r = c.execute("SELECT client_name FROM appointments WHERE master_id=? AND client_chat=? "
                      "ORDER BY id DESC LIMIT 1", (master_id, q.from_user.id)).fetchone()
    name = r["client_name"] if r else (q.from_user.full_name or str(q.from_user.id))
    await _notify_master(context, master_id, f"📝 {name} хочет записаться снова. Свяжитесь с клиентом и добавьте запись.")
    contact = service.contact_block(service.get_master(master_id))
    await safe_edit(q, "Передал мастеру, он свяжется с вами." + (f"\n\n{contact}" if contact else ""))


# ---------- перенос ----------
async def on_resched(update, context):
    q = update.callback_query
    await q.answer()
    action, _, raw = q.data.partition(":")
    uid = q.from_user.id
    if action == "rs":
        a = service.get_appt(int(raw))
        if not a or a["client_chat"] != uid or a["status"] == "cancelled" or a["ts"] <= now_ts():
            await safe_edit(q, "Запись не найдена или уже неактуальна.")
            return
        context.user_data["wait"] = {"kind": "resched", "appt": a["id"]}
        await safe_edit(q, f"Запись сейчас: {fmt_dt_full(a['ts'])}.\nНапишите новую дату и время, например: "
                           "26.12 16:00 или завтра 11:00.",
                        Kb([[Btn("✖️ Не переносить", callback_data=f"rsx:{a['id']}")]]))
    elif action == "rsx":
        context.user_data.pop("wait", None)
        await safe_edit(q, "Хорошо, запись остаётся как есть.")
    elif action in ("rsy", "rsn"):
        with db() as c:
            r = c.execute("SELECT * FROM reschedules WHERE id=?", (int(raw),)).fetchone()
        a = service.get_appt(r["appt_id"]) if r else None
        if not r or not a or a["master_id"] != uid:
            await safe_edit(q, "Заявка не найдена.")
            return
        if r["status"] != "pending" or a["status"] == "cancelled":
            await safe_edit(q, "Эта заявка уже неактуальна.")
            return
        contact = service.contact_block(service.get_master(uid))
        if action == "rsy":
            if r["new_ts"] <= now_ts():
                await safe_edit(q, "Новое время уже прошло.")
                return
            old = a["ts"]
            service.reschedule_to(a["id"], r["new_ts"])
            with db() as c:
                c.execute("UPDATE reschedules SET status='accepted' WHERE id=?", (r["id"],))
            await safe_edit(q, f"✅ Перенесено: {a['client_name']}, {fmt_dt_full(old)} → {fmt_dt_full(r['new_ts'])}.")
            if a["client_chat"]:
                await _notify_master(context, a["client_chat"], f"✅ Мастер подтвердил перенос: теперь {fmt_dt_full(r['new_ts'])}.")
        else:
            with db() as c:
                c.execute("UPDATE reschedules SET status='declined' WHERE id=?", (r["id"],))
            await safe_edit(q, f"Отклонено: {a['client_name']} останется на {fmt_dt_full(a['ts'])}.")
            if a["client_chat"]:
                await _notify_master(
                    context, a["client_chat"],
                    f"Мастер не может на {fmt_dt_full(r['new_ts'])}. Ваша запись остаётся на {fmt_dt_full(a['ts'])}. "
                    "Можно предложить другое время." + (f"\n\n{contact}" if contact else ""))


async def _handle_resched_text(update, context, wait):
    uid = update.effective_user.id
    dt = parse_when(update.message.text)
    if dt is None:
        await update.message.reply_text("Не понял дату или время (или оно уже прошло). Пример: 26.12 16:00 или завтра 11:00.")
        return
    context.user_data.pop("wait", None)
    a = service.get_appt(wait["appt"])
    if not a or a["client_chat"] != uid or a["status"] == "cancelled":
        await update.message.reply_text("Запись уже неактуальна.")
        return
    new_ts = int(dt.timestamp())
    with db() as c:
        c.execute("UPDATE reschedules SET status='void' WHERE appt_id=? AND status='pending'", (a["id"],))
        cur = c.execute("INSERT INTO reschedules(appt_id, new_ts, status, created) VALUES(?,?, 'pending', ?)",
                        (a["id"], new_ts, now_ts()))
        rid = cur.lastrowid
    clash = service.conflict_text(service.conflicts(a["master_id"], new_ts, a["duration"] or 60, a["id"]))
    await _notify_master(
        context, a["master_id"],
        f"🔁 {a['client_name']} просит перенести запись с {fmt_dt_full(a['ts'])} на {fmt_dt_full(new_ts)}."
        + (f"\n{clash}" if clash else ""),
        Kb([[Btn("✅ Перенести", callback_data=f"rsy:{rid}"), Btn("✖️ Отклонить", callback_data=f"rsn:{rid}")]]))
    await update.message.reply_text(f"Отправил мастеру просьбу перенести на {fmt_dt_full(new_ts)}. Сообщу, что он ответит.")


# ---------- лист ожидания и освободившееся время ----------
async def on_slots(update, context):
    q = update.callback_query
    await q.answer()
    action, _, raw = q.data.partition(":")
    uid = q.from_user.id
    if action == "wl":
        master_id = int(raw)
        if not service.get_master(master_id):
            await safe_edit(q, "Мастер не найден.")
            return
        with db() as c:
            r = c.execute("SELECT client_name FROM appointments WHERE master_id=? AND client_chat=? "
                          "ORDER BY id DESC LIMIT 1", (master_id, uid)).fetchone()
            c.execute("INSERT OR REPLACE INTO waitlist(master_id, client_chat, client_name, created) VALUES(?,?,?,?)",
                      (master_id, uid, r["client_name"] if r else (q.from_user.full_name or str(uid)), now_ts()))
        await safe_edit(q, "Добавил в лист ожидания. Если у мастера освободится время, напишу сразу.")
    elif action in ("so", "sc"):
        a = service.get_appt(int(raw))
        if not a or a["master_id"] != uid:
            await safe_edit(q, "Запись не найдена.")
            return
        if action == "sc":
            await safe_edit(q, "Хорошо, не предлагаю.")
            return
        if a["ts"] <= now_ts():
            await safe_edit(q, "Это время уже прошло.")
            return
        waiting = service.waitlist(uid, a["client_chat"])[:50]
        with db() as c:
            cur = c.execute("INSERT INTO slot_offers(master_id, ts, price, duration, skip_chat, offered, created) "
                            "VALUES(?,?,?,?,?,?,?)",
                            (uid, a["ts"], a["price"], a["duration"] or 60, a["client_chat"], len(waiting), now_ts()))
            oid = cur.lastrowid
        sent = 0
        for w in waiting:
            try:
                await context.bot.send_message(
                    w["client_chat"],
                    f"Освободилось время у мастера {service.master_name(uid)}: {fmt_dt_full(a['ts'])}. Хотите занять?",
                    reply_markup=Kb([[Btn("✅ Занять", callback_data=f"sl:{oid}")]]))
                sent += 1
            except TelegramError as e:
                log.warning("предложение времени %s: %s", w["client_chat"], e)
        await safe_edit(q, f"📣 Предложил {fmt_dt_full(a['ts'])} клиентам из листа ожидания: {sent}.")
    elif action == "sl":
        with db() as c:
            o = c.execute("SELECT * FROM slot_offers WHERE id=?", (int(raw),)).fetchone()
            if not o or o["ts"] <= now_ts():
                await safe_edit(q, "Это время уже неактуально.")
                return
            cur = c.execute("UPDATE slot_offers SET taken_by=? WHERE id=? AND taken_by IS NULL", (uid, o["id"]))
            if cur.rowcount != 1:
                await safe_edit(q, "Это время уже заняли, но вы остаётесь в листе ожидания.")
                return
            w = c.execute("SELECT client_name FROM waitlist WHERE master_id=? AND client_chat=?",
                          (o["master_id"], uid)).fetchone()
            c.execute("DELETE FROM waitlist WHERE master_id=? AND client_chat=?", (o["master_id"], uid))
        name = w["client_name"] if w and w["client_name"] else (q.from_user.full_name or str(uid))
        appt_id, _ = service.create_appt(o["master_id"], name, o["ts"], o["price"], client_chat=uid,
                                         duration=o["duration"] or 60)
        await safe_edit(q, f"✅ Вы записаны: {fmt_dt_full(o['ts'])}. Напомню заранее.")
        await _notify_master(context, o["master_id"], f"✅ {name} занял(а) освободившееся время {fmt_dt_full(o['ts'])}.")


# ---------- отзывы ----------
async def on_review(update, context):
    q = update.callback_query
    await q.answer()
    _, raw, rate = q.data.split(":")
    a = service.get_appt(int(raw))
    if not a or a["client_chat"] != q.from_user.id:
        await safe_edit(q, "Запись не найдена.")
        return
    rating = int(rate)
    with db() as c:
        cur = c.execute("INSERT OR IGNORE INTO reviews(appt_id, master_id, client_chat, rating, created) "
                        "VALUES(?,?,?,?,?)", (a["id"], a["master_id"], q.from_user.id, rating, now_ts()))
    if cur.rowcount != 1:
        await safe_edit(q, "Спасибо, оценка уже учтена!")
        return
    await _notify_master(context, a["master_id"], f"⭐ {a['client_name']} оценил(а) визит {rating} из 5.")
    if rating <= 3:
        context.user_data["wait"] = {"kind": "rv_comment", "appt": a["id"]}
        await safe_edit(q, "Спасибо! Что можно улучшить? Напишите одним сообщением, я передам мастеру.",
                        Kb([[Btn("Пропустить", callback_data=f"rvs:{a['id']}")]]))
    else:
        await safe_edit(q, "Спасибо за оценку! 🙌")


async def on_review_skip(update, context):
    q = update.callback_query
    await q.answer()
    context.user_data.pop("wait", None)
    await safe_edit(q, "Хорошо, спасибо!")


async def _handle_review_comment(update, context, wait):
    context.user_data.pop("wait", None)
    a = service.get_appt(wait["appt"])
    if not a or a["client_chat"] != update.effective_user.id:
        return
    text = update.message.text.strip()[:500]
    with db() as c:
        c.execute("UPDATE reviews SET comment=? WHERE appt_id=?", (text, a["id"]))
    await _notify_master(context, a["master_id"], f"💬 Комментарий от {a['client_name']}:\n{text}")
    await update.message.reply_text("Передал мастеру, спасибо!")


# ---------- свободный текст (последний обработчик, group=3) ----------
async def on_free_text(update, context):
    if not update.effective_chat or update.effective_chat.type != "private" or not update.message:
        return
    if context.user_data.get("_handled_uid") == update.update_id:
        return   # этот текст уже забрал диалог добавления записи или админ-консоль
    uid = update.effective_user.id
    wait = context.user_data.get("wait")
    if wait:
        kind = wait.get("kind")
        if kind == "info" and access.has_access(uid):
            await master_h.handle_info_text(update, context)
            return
        if kind == "resched":
            await _handle_resched_text(update, context, wait)
            return
        if kind == "rv_comment":
            await _handle_review_comment(update, context, wait)
            return
    if access.has_access(uid):
        await master_h.handle_quick_text(update, context)
        return
    if service.get_master(uid):
        await master_h.no_access_prompt(update)
        return
    if service.is_client(uid):
        await client_home(update, context)
        return
    await update.message.reply_text("Нажмите /start, чтобы начать.")
