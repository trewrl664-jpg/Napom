"""Обработчики мастера: запись клиентов, списки, отмена, настройки, график."""
import logging
import re

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, ReplyKeyboardMarkup
from telegram.error import TelegramError
from telegram.ext import ConversationHandler

from bot_pkg import access, config, service
from bot_pkg.db import db
from bot_pkg.menu import BTN_CANCEL, main_menu
from bot_pkg.utils import (
    WEEKDAYS, day_bounds, fmt_date, fmt_dt, fmt_dt_full, fmt_time, mark_handled, money,
    now_ts, once, parse_quick, parse_when, safe_edit,
)

log = logging.getLogger(__name__)

NAME, WHEN, PRICE = range(3)

PROMPT_WHEN = ("Когда запись? Например:\n25.12 15:00\nзавтра 10:30\nили просто 14:00 "
               "(ближайшее такое время)")


def _cancel_kb():
    return ReplyKeyboardMarkup([[BTN_CANCEL]], resize_keyboard=True)


async def no_access_prompt(update):
    uid = update.effective_user.id
    m = service.get_master(uid)
    rows = []
    if not (m and m["trial_used"]):
        rows.append([Btn(f"🎁 Попробовать {config.TRIAL_DAYS} дн. бесплатно", callback_data="trial")])
    rows.append([Btn("💳 Тариф и оплата", callback_data="plan_info")])
    text = "🔒 Доступ закрыт. Чтобы пользоваться ботом, подключите подписку или пробный период."
    msg = update.effective_message
    await msg.reply_text(text, reply_markup=Kb(rows))


async def _gate(update) -> bool:
    if access.has_access(update.effective_user.id):
        return True
    q = update.callback_query
    if q:
        await q.answer("Доступ закрыт. Откройте «Подписка».", show_alert=True)
    else:
        await no_access_prompt(update)
    return False


# ---------- старт, меню, помощь ----------
async def start(update, context):
    chat, user = update.effective_chat, update.effective_user
    if not chat or not user or chat.type != "private":
        return
    payload = context.args[0] if context.args else ""
    if payload.startswith("c") and "_" in payload:
        from bot_pkg.handlers import client
        await client.link_start(update, context, payload)
        return
    if service.is_client(user.id) and not service.get_master(user.id):
        from bot_pkg.handlers import client
        await client.client_home(update, context)
        return
    created = access.ensure_master(user.id, user.full_name)
    if payload.startswith("ref") and payload[3:].isdigit() and created:
        access.set_referrer(user.id, int(payload[3:]))
    context.user_data.pop("wait", None)
    context.user_data.pop("new_appt", None)
    await update.message.reply_text(
        f"Привет, {user.first_name or 'мастер'}! Я напоминаю вашим клиентам о записи за 24 часа "
        "и за 2 часа, собираю подтверждения, переносы и отзывы.\n\n"
        "Как начать: нажмите «➕ Новая запись», добавьте клиента и отправьте ему ссылку, "
        "которую я пришлю. Подробнее — /help.",
        reply_markup=main_menu(user.id))
    if not access.has_access(user.id):
        await no_access_prompt(update)


async def menu_cmd(update, context):
    await update.message.reply_text("Главное меню 👇", reply_markup=main_menu(update.effective_user.id))


async def help_cmd(update, context):
    await update.message.reply_text(
        "Что я умею:\n"
        "• ➕ Новая запись — по шагам или одной строкой: «Анна завтра 15:00 2000» (имя, дата и время, цена).\n"
        "• Клиент один раз открывает вашу ссылку и дальше получает напоминания за 24 ч и за 2 ч "
        "с кнопками «Приду», «Перенести», «Отменить».\n"
        "• 📅 Сегодня, 🗓 Завтра, 📋 Все записи — списки; ❌ Отменить запись — отмена с уведомлением клиента.\n"
        "• 📍 Инфо для клиентов — адрес и контакты, они попадут в напоминания.\n"
        "• ⚙️ Настройки — утренняя сводка, напоминание «пора записаться снова», график работы.\n"
        "• 💳 Подписка — пробный период и оплата.\n\n"
        "Команды: /add /list /today /tomorrow /plan /menu",
        reply_markup=main_menu(update.effective_user.id))


# ---------- добавление записи (диалог) ----------
async def add_start(update, context):
    uid = update.effective_user.id
    first = once(update, context, "add_start")
    if not access.has_access(uid):
        if first:
            await no_access_prompt(update)
        return ConversationHandler.END
    if first:
        context.user_data.pop("wait", None)
        context.user_data["new_appt"] = {}
        await update.effective_message.reply_text("Как зовут клиента?", reply_markup=_cancel_kb())
    return NAME


async def add_name(update, context):
    mark_handled(update, context)
    name = update.message.text.strip()[:60]
    if not name:
        await update.message.reply_text("Напишите имя клиента.")
        return NAME
    context.user_data.setdefault("new_appt", {})["name"] = name
    await update.message.reply_text(PROMPT_WHEN, reply_markup=_cancel_kb())
    return WHEN


async def add_when(update, context):
    mark_handled(update, context)
    dt = parse_when(update.message.text)
    if dt is None:
        await update.message.reply_text("Не понял дату или время (или оно уже прошло).\n" + PROMPT_WHEN)
        return WHEN
    ts = int(dt.timestamp())
    context.user_data.setdefault("new_appt", {})["ts"] = ts
    notes = [service.schedule_warning(update.effective_user.id, ts),
             service.conflict_text(service.conflicts(update.effective_user.id, ts))]
    notes = "\n".join(n for n in notes if n)
    await update.message.reply_text(
        f"🕒 {fmt_dt_full(ts)}\n" + (notes + "\n" if notes else "") +
        "Сколько стоит? Напишите число или 0, если цену не указывать.")
    return PRICE


def _created_text(context, appt_id: int, linked: bool) -> str:
    a = service.get_appt(appt_id)
    head = f"✅ Запись создана: {service.appt_line(a)}."
    if linked:
        return head + "\nКлиент уже подключён, напоминания придут сами."
    link = service.client_link(context.bot.username, appt_id)
    return (head + "\nКлиент пока не подключён. Отправьте ему эту ссылку, один раз, "
            "и он будет получать напоминания:\n" + link)


async def add_price(update, context):
    mark_handled(update, context)
    text = update.message.text.strip().lower()
    m = re.fullmatch(r"(\d{1,7})\s*(?:₽|руб\w*|р\.?)?", text)
    if text in {"-", "нет"}:
        price = 0
    elif m:
        price = int(m.group(1))
    else:
        await update.message.reply_text("Нужно число, например 2000, или 0.")
        return PRICE
    data = context.user_data.pop("new_appt", None) or {}
    if "name" not in data or "ts" not in data:
        await update.message.reply_text("Что-то пошло не так, начните заново: «➕ Новая запись».",
                                        reply_markup=main_menu(update.effective_user.id))
        return ConversationHandler.END
    appt_id, linked = service.create_appt(update.effective_user.id, data["name"], data["ts"], price)
    await update.message.reply_text(_created_text(context, appt_id, linked),
                                    reply_markup=main_menu(update.effective_user.id),
                                    disable_web_page_preview=True)
    return ConversationHandler.END


async def add_cancel(update, context):
    mark_handled(update, context)
    context.user_data.pop("new_appt", None)
    if once(update, context, "cancel"):
        await update.effective_message.reply_text("Отменено.", reply_markup=main_menu(update.effective_user.id))
    return ConversationHandler.END


async def cancel_free(update, context):
    """Кнопка «Отмена» вне диалога (и первая из двух обработок внутри диалога)."""
    mark_handled(update, context)
    for k in ("wait", "new_appt", "quick"):
        context.user_data.pop(k, None)
    if once(update, context, "cancel"):
        await update.effective_message.reply_text("Отменено.", reply_markup=main_menu(update.effective_user.id))


# ---------- быстрый ввод одной строкой ----------
async def handle_quick_text(update, context):
    uid = update.effective_user.id
    parsed = parse_quick(update.message.text)
    if not parsed:
        await update.message.reply_text(
            "Не понял. Чтобы записать клиента одной строкой, напишите имя, дату и время, цену, например:\n"
            "Анна завтра 15:00 2000\nили нажмите «➕ Новая запись».")
        return
    name, dt, price = parsed
    ts = int(dt.timestamp())
    context.user_data["quick"] = {"name": name, "ts": ts, "price": price}
    notes = "\n".join(n for n in (service.schedule_warning(uid, ts),
                                  service.conflict_text(service.conflicts(uid, ts))) if n)
    text = (f"Записать так?\n👤 {name}\n🕒 {fmt_dt_full(ts)}\n"
            f"💰 {money(price) if price else 'без цены'}" + (f"\n{notes}" if notes else ""))
    await update.message.reply_text(text, reply_markup=Kb([[
        Btn("✅ Записать", callback_data="ai_ok"), Btn("✖️ Нет", callback_data="ai_no")]]))


async def on_ai_confirm(update, context):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    data = context.user_data.pop("quick", None)
    if q.data == "ai_no":
        await safe_edit(q, "Хорошо, не записываю.")
        return
    if not data or not access.has_access(uid):
        await safe_edit(q, "Заявка устарела, отправьте строку ещё раз.")
        return
    if data["ts"] <= now_ts():
        await safe_edit(q, "Это время уже прошло, отправьте строку заново.")
        return
    appt_id, linked = service.create_appt(uid, data["name"], data["ts"], data["price"])
    await safe_edit(q, _created_text(context, appt_id, linked))


# ---------- списки ----------
def _line(r, with_date=True) -> str:
    icon = "✅" if r["status"] == "confirmed" else "⏳"
    when = fmt_dt(r["ts"]) if with_date else fmt_time(r["ts"])
    extra = f", {money(r['price'])}" if r["price"] else ""
    warn = "" if r["client_chat"] else " ⚠️"
    return f"{icon} {when} — {r['client_name']}{extra}{warn}"


_LEGEND = "\n\n✅ подтвердил, ⏳ ждёт подтверждения, ⚠️ клиент не подключён"


async def list_all(update, context):
    uid = update.effective_user.id
    if not await _gate(update):
        return
    rows = service.upcoming(uid, 30)
    if not rows:
        await update.effective_message.reply_text("Предстоящих записей нет.")
        return
    lines, cur = ["📋 Ближайшие записи:"], None
    for r in rows:
        day = fmt_date(r["ts"])
        if day != cur:
            cur = day
            lines.append(f"\n📅 {fmt_dt_full(r['ts'])[:8]}")
        lines.append(_line(r, with_date=False))
    await update.effective_message.reply_text("\n".join(lines) + _LEGEND)


async def _day(update, offset: int, title: str):
    uid = update.effective_user.id
    if not await _gate(update):
        return
    start, end = day_bounds(offset)
    rows = service.between(uid, start, end)
    if not rows:
        await update.effective_message.reply_text(f"{title}: записей нет.")
        return
    total = sum(r["price"] or 0 for r in rows)
    text = f"{title}: записей {len(rows)}" + (f", на сумму {money(total)}" if total else "")
    await update.effective_message.reply_text(
        text + "\n\n" + "\n".join(_line(r, with_date=False) for r in rows) + _LEGEND)


async def today(update, context):
    await _day(update, 0, "📅 Сегодня")


async def tomorrow(update, context):
    await _day(update, 1, "🗓 Завтра")


# ---------- отмена мастером ----------
async def mcancel_list(update, context):
    if not await _gate(update):
        return
    rows = service.upcoming(update.effective_user.id, 20)
    if not rows:
        await update.effective_message.reply_text("Отменять нечего: предстоящих записей нет.")
        return
    kb = Kb([[Btn(f"{fmt_dt(r['ts'])} {r['client_name']}", callback_data=f"mc:{r['id']}")] for r in rows])
    await update.effective_message.reply_text("Какую запись отменить?", reply_markup=kb)


async def on_mcancel(update, context):
    q = update.callback_query
    await q.answer()
    action, _, raw = q.data.partition(":")
    a = service.get_appt(int(raw))
    if not a or a["master_id"] != q.from_user.id:
        await safe_edit(q, "Запись не найдена.")
        return
    if a["status"] == "cancelled":
        await safe_edit(q, "Эта запись уже отменена.")
        return
    if action == "mc":
        await safe_edit(q, f"Отменить запись: {service.appt_line(a)}?",
                        Kb([[Btn("Да, отменить", callback_data=f"mcy:{a['id']}"),
                             Btn("Нет", callback_data=f"mcn:{a['id']}")]]))
    elif action == "mcn":
        await safe_edit(q, "Запись оставлена.")
    elif action == "mcy":
        service.cancel_appt(a["id"])
        note = ""
        if a["client_chat"]:
            try:
                await context.bot.send_message(
                    a["client_chat"],
                    f"Мастер {service.master_name(a['master_id'])} отменил вашу запись на {fmt_dt_full(a['ts'])}. "
                    "Если нужно новое время, свяжитесь с мастером.")
            except TelegramError as e:
                log.warning("уведомление клиента об отмене: %s", e)
                note = " Клиента уведомить не удалось."
        else:
            note = " Клиент не был подключён, сообщите ему сами."
        await safe_edit(q, f"✅ Запись отменена: {service.appt_line(a)}.{note}")
        await service.offer_freed_slot_prompt(context, a)


# ---------- инфо для клиентов ----------
async def set_info_start(update, context):
    if not await _gate(update):
        return
    m = service.get_master(update.effective_user.id)
    cur = f"\n\nСейчас указано:\n{m['info']}" if m and m["info"] else ""
    context.user_data["wait"] = {"kind": "info"}
    await update.effective_message.reply_text(
        "Напишите, что видят клиенты в напоминаниях: адрес, как найти, телефон (до 500 символов). "
        "«-» очистит текст." + cur, reply_markup=_cancel_kb())


async def handle_info_text(update, context):
    context.user_data.pop("wait", None)
    text = update.message.text.strip()
    info = "" if text == "-" else text[:500]
    with db() as c:
        c.execute("UPDATE masters SET info=? WHERE chat_id=?", (info, update.effective_user.id))
    await update.message.reply_text("✅ Сохранено." if info else "Текст очищен.",
                                    reply_markup=main_menu(update.effective_user.id))


# ---------- настройки ----------
_HOURS = [7, 8, 9, 10, 11, 12]
_REBOOK = [(0, "Выкл"), (2, "2 нед."), (3, "3 нед."), (4, "4 нед."), (6, "6 нед."), (8, "8 нед.")]


def _settings_view(chat_id: int):
    m = service.get_master(chat_id)
    waiting = len(service.waitlist(chat_id))
    morning = bool(m["morning"])
    text = (
        "⚙️ Настройки\n\n"
        f"☀️ Утренняя сводка: {'включена' if morning else 'выключена'}"
        + (f", в {m['morning_hour']}:00" if morning else "") + "\n"
        f"🔁 Напоминать клиенту записаться снова: "
        + (f"через {m['rebook_weeks']} нед. после визита" if m["rebook_weeks"] else "выключено") + "\n"
        f"⏳ В листе ожидания: {waiting}"
    )
    mark = lambda ok, s: ("✅ " if ok else "") + s
    rows = [[Btn("☀️ Сводка: " + ("выключить" if morning else "включить"), callback_data="set:morning")]]
    rows.append([Btn(mark(m["morning_hour"] == h, f"{h}:00"), callback_data=f"set:hour:{h}") for h in _HOURS[:3]])
    rows.append([Btn(mark(m["morning_hour"] == h, f"{h}:00"), callback_data=f"set:hour:{h}") for h in _HOURS[3:]])
    rows.append([Btn(mark(m["rebook_weeks"] == w, label), callback_data=f"set:rebook:{w}") for w, label in _REBOOK[:3]])
    rows.append([Btn(mark(m["rebook_weeks"] == w, label), callback_data=f"set:rebook:{w}") for w, label in _REBOOK[3:]])
    rows.append([Btn("🗓 График работы", callback_data="sch:open")])
    if waiting:
        rows.append([Btn(f"🧹 Очистить лист ожидания ({waiting})", callback_data="set:clearwait")])
    return text, Kb(rows)


async def settings(update, context):
    if not await _gate(update):
        return
    text, kb = _settings_view(update.effective_user.id)
    await update.effective_message.reply_text(text, reply_markup=kb)


async def on_settings(update, context):
    q = update.callback_query
    uid = q.from_user.id
    if not access.has_access(uid):
        await q.answer("Доступ закрыт.", show_alert=True)
        return
    await q.answer()
    parts = q.data.split(":")
    with db() as c:
        if parts[1] == "morning":
            c.execute("UPDATE masters SET morning=1-COALESCE(morning,0), morning_last='' WHERE chat_id=?", (uid,))
        elif parts[1] == "hour" and 0 <= int(parts[2]) <= 23:
            c.execute("UPDATE masters SET morning_hour=?, morning_last='' WHERE chat_id=?", (int(parts[2]), uid))
        elif parts[1] == "rebook" and 0 <= int(parts[2]) <= 52:
            c.execute("UPDATE masters SET rebook_weeks=? WHERE chat_id=?", (int(parts[2]), uid))
        elif parts[1] == "clearwait":
            c.execute("DELETE FROM waitlist WHERE master_id=?", (uid,))
    text, kb = _settings_view(uid)
    await safe_edit(q, text, kb)


# ---------- график работы ----------
_FROM = [7, 8, 9, 10, 11, 12]
_TO = [17, 18, 19, 20, 21, 22]


def _schedule_view(chat_id: int, sel: int):
    sch = service.ensure_schedule(chat_id)
    lines = ["🗓 График работы (по нему я предупреждаю, если запись выпадает из рабочих часов):\n"]
    for d in range(7):
        en, f, t = sch.get(d, (0, 9, 18))
        lines.append(f"{'▶ ' if d == sel else ''}{WEEKDAYS[d]}: " + (f"{f}:00–{t}:00" if en else "выходной"))
    en, f, t = sch.get(sel, (0, 9, 18))
    rows = [[Btn(("✅" if d == sel else "") + WEEKDAYS[d], callback_data=f"sch:day:{d}") for d in range(7)]]
    rows.append([Btn("Сделать рабочим" if not en else "Сделать выходным", callback_data="sch:toggle")])
    rows.append([Btn("С:", callback_data="sch:noop")] +
                [Btn(("✅" if h == f else "") + str(h), callback_data=f"sch:from:{h}") for h in _FROM])
    rows.append([Btn("До:", callback_data="sch:noop")] +
                [Btn(("✅" if h == t else "") + str(h), callback_data=f"sch:to:{h}") for h in _TO])
    rows.append([Btn("⬅️ Назад", callback_data="sch:back")])
    return "\n".join(lines) + f"\n\nРедактируете: {WEEKDAYS[sel]}", Kb(rows)


async def on_schedule(update, context):
    q = update.callback_query
    uid = q.from_user.id
    if not access.has_access(uid):
        await q.answer("Доступ закрыт.", show_alert=True)
        return
    parts = q.data.split(":")
    action = parts[1]
    sel = context.user_data.get("sch_day", 0)
    if action == "noop":
        await q.answer()
        return
    if action == "back":
        await q.answer()
        text, kb = _settings_view(uid)
        await safe_edit(q, text, kb)
        return
    sch = service.ensure_schedule(uid)
    if action == "day":
        sel = int(parts[2])
        if not 0 <= sel <= 6:
            await q.answer()
            return
        context.user_data["sch_day"] = sel
    elif action == "toggle":
        with db() as c:
            c.execute("UPDATE schedule SET enabled=1-enabled WHERE master_id=? AND dow=?", (uid, sel))
    elif action in ("from", "to"):
        en, f, t = sch.get(sel, (1, 9, 18))
        h = int(parts[2])
        nf, nt = (h, t) if action == "from" else (f, h)
        if nf >= nt:
            await q.answer("Начало должно быть раньше конца.", show_alert=True)
            return
        with db() as c:
            c.execute("UPDATE schedule SET from_h=?, to_h=? WHERE master_id=? AND dow=?", (nf, nt, uid, sel))
    await q.answer()
    text, kb = _schedule_view(uid, sel)
    await safe_edit(q, text, kb)
