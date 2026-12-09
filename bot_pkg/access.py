"""Доступ к боту: оплаченная подписка, триал, выдача и отзыв."""
import logging
import time

from bot_pkg import config
from bot_pkg.db import db
from bot_pkg.utils import now_ts

log = logging.getLogger(__name__)
DAY = 86400


def ensure_master(chat_id: int, name: str = "") -> bool:
    """Создаёт строку мастера, если её нет. True, если создана сейчас."""
    with db() as c:
        cur = c.execute("INSERT OR IGNORE INTO masters(chat_id, name) VALUES(?,?)", (chat_id, name or ""))
        created = cur.rowcount == 1
        if not created and name:
            c.execute("UPDATE masters SET name=? WHERE chat_id=? AND (name IS NULL OR name!=?)",
                      (name, chat_id, name))
    return created


def set_referrer(chat_id: int, referrer: int):
    if referrer == chat_id:
        return
    with db() as c:
        if c.execute("SELECT 1 FROM masters WHERE chat_id=?", (referrer,)).fetchone():
            c.execute("UPDATE masters SET referrer=? WHERE chat_id=? AND referrer=0", (referrer, chat_id))


def access_until(chat_id: int) -> int:
    with db() as c:
        r = c.execute("SELECT paid_until, trial_until FROM masters WHERE chat_id=?", (chat_id,)).fetchone()
    if not r:
        return 0
    return max(r["paid_until"] or 0, r["trial_until"] or 0)


def has_access(chat_id: int) -> bool:
    return chat_id == config.ADMIN_ID or access_until(chat_id) > now_ts()


def _extend(c, chat_id: int, days: int) -> int:
    c.execute("INSERT OR IGNORE INTO masters(chat_id, name) VALUES(?, '')", (chat_id,))
    row = c.execute("SELECT paid_until FROM masters WHERE chat_id=?", (chat_id,)).fetchone()
    now = now_ts()
    new_until = max(now, row["paid_until"] or 0) + days * DAY
    c.execute("UPDATE masters SET paid_until=?, expiry_warned=0 WHERE chat_id=?", (new_until, chat_id))
    return new_until


def grant_access(chat_id: int, days: int) -> int:
    """Продлевает подписку на days дней от большего из (сейчас, текущий срок). Возвращает новый срок."""
    with db() as c:
        new_until = _extend(c, chat_id, days)
        r = c.execute("SELECT referrer, ref_rewarded FROM masters WHERE chat_id=?", (chat_id,)).fetchone()
        if r and r["referrer"] and not r["ref_rewarded"] and config.REF_BONUS_DAYS > 0:
            _extend(c, r["referrer"], config.REF_BONUS_DAYS)
            c.execute("UPDATE masters SET ref_rewarded=1 WHERE chat_id=?", (chat_id,))
            log.info("Реферальный бонус %s дн. мастеру %s", config.REF_BONUS_DAYS, r["referrer"])
        c.execute("INSERT OR IGNORE INTO payments(charge_id, provider_charge_id, chat_id, amount, days, ts) "
                  "VALUES(?,?,?,?,?,?)", (f"manual-{chat_id}-{time.time_ns()}", "", chat_id, 0, days, now_ts()))
    return new_until


def revoke_access(chat_id: int):
    with db() as c:
        c.execute("UPDATE masters SET paid_until=0, trial_until=0 WHERE chat_id=?", (chat_id,))


def start_trial(chat_id: int):
    """Запускает триал. Возвращает срок окончания или None, если триал уже использован."""
    with db() as c:
        c.execute("INSERT OR IGNORE INTO masters(chat_id, name) VALUES(?, '')", (chat_id,))
        r = c.execute("SELECT trial_used FROM masters WHERE chat_id=?", (chat_id,)).fetchone()
        if r["trial_used"]:
            return None
        until = now_ts() + config.TRIAL_DAYS * DAY
        c.execute("UPDATE masters SET trial_used=1, trial_until=?, expiry_warned=0 WHERE chat_id=?",
                  (until, chat_id))
    return until
