"""Подписка, триал, оплата, команды владельца."""
import logging
import re
import time

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, ReplyKeyboardRemove
from telegram.error import TelegramError

from bot_pkg import access, config, service
from bot_pkg.db import db, make_backup
from bot_pkg.menu import main_menu
from bot_pkg.utils import fmt_date, now_ts, safe_edit

log = logging.getLogger(__name__)


def _is_owner(uid: int) -> bool:
    return uid == config.ADMIN_ID


def _price_text() -> str:
    return config.PLAN_PRICE or "стоимость уточняйте у владельца"


async def _notify_owner(context, text: str, kb=None):
    try:
        await context.bot.send_message(config.ADMIN_ID, text, reply_markup=kb)
    except TelegramError as e:
        log.warning("уведомление владельца: %s", e)


# ---------- подписка мастера ----------
async def plan(update, context):
    uid = update.effective_user.id
    access.ensure_master(uid, update.effective_user.full_name)
    m = service.get_master(uid)
    until = access.access_until(uid)
    if _is_owner(uid):
        text = "Вы владелец бота: доступ без ограничений."
    elif until > now_ts():
        kind = "подписка" if (m["paid_until"] or 0) > now_ts() else "пробный период"
        text = f"✅ Доступ открыт, {kind} до {fmt_date(until)}."
    else:
        text = "🔒 Доступ закрыт."
    if config.REF_BONUS_DAYS > 0:
        text += (f"\n\n🎁 Приглашайте коллег: за каждого, кто оплатит, вы получите +{config.REF_BONUS_DAYS} дн.\n"
                 f"Ваша ссылка: https://t.me/{context.bot.username}?start=ref{uid}")
    rows = []
    if not _is_owner(uid):
        if not m["trial_used"]:
            rows.append([Btn(f"🎁 Пробный период {config.TRIAL_DAYS} дн.", callback_data="trial")])
        rows.append([Btn("💳 Тариф и оплата", callback_data="plan_info")])
        if (m["paid_until"] or 0) > now_ts():
            rows.append([Btn("🚫 Отключить подписку", callback_data="sub_cancel")])
    await update.effective_message.reply_text(text, reply_markup=Kb(rows) if rows else None,
                                              disable_web_page_preview=True)


async def on_plan_info(update, context):
    q = update.callback_query
    await q.answer()
    text = f"💳 Подписка на {config.PLAN_DAYS} дн.: {_price_text()}."
    if config.PAY_INFO:
        text += f"\n\nКак оплатить:\n{config.PAY_INFO}"
    text += "\n\nПосле оплаты нажмите «Я оплатил(а)», владелец проверит и откроет доступ."
    await safe_edit(q, text, Kb([[Btn("✅ Я оплатил(а)", callback_data="paid")]]))


async def on_trial(update, context):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    access.ensure_master(uid, q.from_user.full_name)
    until = access.start_trial(uid)
    if until is None:
        await safe_edit(q, "Пробный период уже использован. Оформите подписку в разделе «Подписка».")
        return
    await safe_edit(q, f"🎁 Пробный период открыт до {fmt_date(until)}.")
    await context.bot.send_message(uid, "Меню открыто — кнопки внизу экрана 👇", reply_markup=main_menu(uid))
    await _notify_owner(context, f"🎁 Новый пробный период: {q.from_user.full_name} (ID {uid}).")


async def on_paid(update, context):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    last = context.user_data.get("paid_ts", 0)
    if time.time() - last < 600:
        await safe_edit(q, "Заявка уже отправлена владельцу. Подтверждение придёт в этот чат.")
        return
    context.user_data["paid_ts"] = time.time()
    await _notify_owner(
        context, f"💰 {q.from_user.full_name} (ID {uid}) сообщает об оплате. Проверьте поступление.",
        Kb([[Btn(f"✅ Выдать {config.PLAN_DAYS} дн.", callback_data=f"grant:{uid}:{config.PLAN_DAYS}")]]))
    await safe_edit(q, "Передал владельцу. Как только оплату подтвердят, придёт сообщение в этот чат.")


async def _confirm_to_master(context, chat_id: int, until: int):
    try:
        await context.bot.send_message(
            chat_id, f"✅ Оплата подтверждена! Подписка активна до {fmt_date(until)}.\n"
                     "Меню открыто — кнопки внизу экрана 👇", reply_markup=main_menu(chat_id))
    except TelegramError as e:
        log.warning("не удалось уведомить мастера %s: %s", chat_id, e)


async def on_sub_cancel(update, context):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if q.data == "sub_cancel":
        await safe_edit(q, "Отключить подписку сейчас? Доступ закроется сразу, остаток срока не вернётся.",
                        Kb([[Btn("Да, отключить", callback_data="sub_cancel_yes"),
                             Btn("Нет", callback_data="sub_cancel_no")]]))
    elif q.data == "sub_cancel_no":
        await safe_edit(q, "Подписка остаётся.")
    elif q.data == "sub_cancel_yes":
        access.revoke_access(uid)
        await safe_edit(q, "Подписка отключена. Вернуться можно в любой момент через «Подписка».")
        await context.bot.send_message(uid, "Доступ закрыт.", reply_markup=main_menu(uid))
        await _notify_owner(context, f"🚫 {q.from_user.full_name} (ID {uid}) отключил(а) подписку сам(а).")


# ---------- владелец ----------
async def grant(update, context):
    if not _is_owner(update.effective_user.id):
        return
    m = re.fullmatch(r"\s*(\d+)\s+(\d{1,3})\s*", " ".join(context.args or []))
    if not m or not 1 <= int(m.group(2)) <= 365:
        await update.message.reply_text("Формат: /grant ID_мастера дни (1–365), например:\n/grant 123456789 30")
        return
    chat_id, days = int(m.group(1)), int(m.group(2))
    until = access.grant_access(chat_id, days)
    await _confirm_to_master(context, chat_id, until)
    await update.message.reply_text(f"✅ Доступ для {chat_id} открыт до {fmt_date(until)}.")


async def on_grant_button(update, context):
    q = update.callback_query
    if not _is_owner(q.from_user.id):
        await q.answer()
        return
    await q.answer()
    _, cid, days = q.data.split(":")
    until = access.grant_access(int(cid), int(days))
    await _confirm_to_master(context, int(cid), until)
    await safe_edit(q, f"✅ Доступ для {cid} открыт до {fmt_date(until)}.")


async def subs_list(update, context):
    if not _is_owner(update.effective_user.id):
        return
    now = now_ts()
    with db() as c:
        rows = c.execute("SELECT chat_id, name, paid_until FROM masters WHERE paid_until>? AND chat_id!=? "
                         "ORDER BY paid_until LIMIT 30", (now, config.ADMIN_ID)).fetchall()
    if not rows:
        await update.effective_message.reply_text("Активных подписчиков нет.")
        return
    lines = [f"👥 Подписчиков: {len(rows)}\n"]
    buttons = []
    for i, r in enumerate(rows, 1):
        name = r["name"] or "без имени"
        lines.append(f"{i}. {name} (ID {r['chat_id']}) — до {fmt_date(r['paid_until'])}")
        buttons.append([Btn(f"🚫 Отключить: {name}", callback_data=f"revoke:{r['chat_id']}")])
    await update.effective_message.reply_text("\n".join(lines), reply_markup=Kb(buttons))


async def on_revoke(update, context):
    q = update.callback_query
    await q.answer()
    if not _is_owner(q.from_user.id):
        return
    action, _, raw = q.data.partition(":")
    cid = int(raw)
    if action == "revoke":
        await safe_edit(q, f"Отключить подписку мастера ID {cid}? Доступ закроется сразу.",
                        Kb([[Btn("Да, отключить", callback_data=f"revokey:{cid}"),
                             Btn("Нет", callback_data=f"revoken:{cid}")]]))
    elif action == "revoken":
        await safe_edit(q, "Отменено.")
    elif action == "revokey":
        access.revoke_access(cid)
        await safe_edit(q, f"✅ Подписка мастера ID {cid} отключена.")
        try:
            await context.bot.send_message(cid, "Ваша подписка отключена администратором. "
                                                "Если это ошибка — свяжитесь с владельцем.",
                                           reply_markup=ReplyKeyboardRemove())
        except TelegramError as e:
            log.warning("не удалось уведомить мастера %s: %s", cid, e)


async def backup_cmd(update, context):
    if not _is_owner(update.effective_user.id):
        return
    try:
        path = make_backup()
        with open(path, "rb") as f:
            await update.message.reply_document(f, filename=path.replace("\\", "/").split("/")[-1],
                                                caption="Копия базы данных")
    except (OSError, TelegramError) as e:
        log.exception("backup")
        await update.message.reply_text(f"Не удалось сделать копию: {e}")
