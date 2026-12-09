"""Форматирование, разбор даты, ссылки клиентов и защита от двойных вызовов."""
import hashlib
import hmac
import logging
import re
import time
from datetime import date, datetime, timedelta, time as dtime

from telegram.error import BadRequest

from bot_pkg import config

log = logging.getLogger(__name__)

WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def now_ts() -> int:
    return int(time.time())


def _dt(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, config.TZ)


def fmt_date(ts: int) -> str:
    return _dt(ts).strftime("%d.%m.%Y")


def fmt_dt(ts: int) -> str:
    return _dt(ts).strftime("%d.%m %H:%M")


def fmt_time(ts: int) -> str:
    return _dt(ts).strftime("%H:%M")


def fmt_dt_full(ts: int) -> str:
    d = _dt(ts)
    return f"{WEEKDAYS[d.weekday()]} {d:%d.%m %H:%M}"


def money(n: int) -> str:
    return f"{n} {config.CURRENCY}"


def day_bounds(offset_days: int = 0):
    """Границы локальных суток (start_ts, end_ts); offset_days=0 сегодня, 1 завтра."""
    today = datetime.now(config.TZ).date() + timedelta(days=offset_days)
    start = datetime.combine(today, dtime.min, tzinfo=config.TZ)
    end = datetime.combine(today + timedelta(days=1), dtime.min, tzinfo=config.TZ)
    return int(start.timestamp()), int(end.timestamp())


def link_code(appt_id: int) -> str:
    """Короткий код в ссылке клиента, чтобы нельзя было подобрать чужую запись по номеру."""
    mac = hmac.new(config.TOKEN.encode(), f"link:{appt_id}".encode(), hashlib.sha256)
    return mac.hexdigest()[:10]


# ---------- разбор даты и времени ----------
_WORD_RE = re.compile(r"\b(послезавтра|завтра|сегодня)\b", re.IGNORECASE)
_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?(?!\d)")
_TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
_WORDS = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
_PRICE_RE = re.compile(r"(?<!\d)(\d{1,7})\s*(?:₽|руб\w*|р\.?)?\s*$", re.IGNORECASE)


def _build_date(day: int, month: int, year_s, today: date):
    try:
        if year_s:
            y = int(year_s)
            return date(y + 2000 if y < 100 else y, month, day)
        d = date(today.year, month, day)
    except ValueError:
        return None
    if d < today:
        if (today - d).days > 90:   # давно прошло — значит, имеется в виду следующий год
            try:
                return date(today.year + 1, month, day)
            except ValueError:
                return None
        return None                 # недавняя прошедшая дата: скорее опечатка
    return d


def _extract_when(text: str, now: datetime):
    """Возвращает (datetime | None, остаток текста без даты и времени)."""
    spans = []
    day = None
    mw = _WORD_RE.search(text)
    if mw:
        day = (now + timedelta(days=_WORDS[mw.group(1).lower()])).date()
        spans.append(mw.span())
    else:
        md = _DATE_RE.search(text)
        if md:
            day = _build_date(int(md.group(1)), int(md.group(2)), md.group(3), now.date())
            if day is None:
                return None, text
            spans.append(md.span())
    mt = _TIME_RE.search(text)
    if not mt:
        return None, text
    spans.append(mt.span())
    h, mi = int(mt.group(1)), int(mt.group(2))
    if day is None:   # только время: ближайшее такое время
        cand = datetime.combine(now.date(), dtime(h, mi), tzinfo=config.TZ)
        if cand <= now:
            cand += timedelta(days=1)
    else:
        cand = datetime.combine(day, dtime(h, mi), tzinfo=config.TZ)
        if cand <= now:
            return None, text
    rest = text
    for s, e in sorted(spans, reverse=True):
        rest = rest[:s] + " " + rest[e:]
    rest = re.sub(r"\s+", " ", rest).strip(" ,;:-–—")
    return cand, rest


def parse_when(text: str, now: datetime | None = None):
    """'25.12 15:00', '25.12.2026 15:00', 'завтра 10:30', '14:00' -> aware datetime или None."""
    now = now or datetime.now(config.TZ)
    dt, _ = _extract_when(text, now)
    return dt


def parse_quick(text: str, now: datetime | None = None):
    """'Анна завтра 15:00 2000' -> (имя, datetime, цена) или None."""
    now = now or datetime.now(config.TZ)
    dt, rest = _extract_when(text, now)
    if dt is None:
        return None
    price = 0
    m = _PRICE_RE.search(rest)
    if m:
        price = int(m.group(1))
        rest = rest[:m.start()]
    rest = re.sub(r"\s+(в|на|к)$", "", rest.strip(" ,;:-–—"), flags=re.IGNORECASE).strip()
    if not rest:
        return None
    return rest[:60], dt, price


# ---------- защита от двойной обработки одного сообщения ----------
def once(update, context, key: str) -> bool:
    """True только при первом вызове с ключом key для этого update (bot.py регистрирует
    кнопки меню и в group=0, и в ConversationHandler, так что обработчик вызывается дважды)."""
    k = f"_once_{key}"
    if context.user_data.get(k) == update.update_id:
        return False
    context.user_data[k] = update.update_id
    return True


def mark_handled(update, context):
    """Метка для on_free_text: этот текст уже обработан диалогом."""
    context.user_data["_handled_uid"] = update.update_id


async def safe_edit(q, text: str, kb=None):
    try:
        await q.edit_message_text(text, reply_markup=kb)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            log.warning("edit_message_text: %s", e)
