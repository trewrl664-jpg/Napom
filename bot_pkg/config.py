"""Настройки бота из переменных окружения."""
import logging
import os
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"Переменная {name} должна быть числом, сейчас: {raw!r}")


TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not TOKEN:
    raise SystemExit("Не задана переменная BOT_TOKEN.")

ADMIN_ID = _env_int("ADMIN_ID", 0)
if ADMIN_ID <= 0:
    raise SystemExit("Не задана переменная ADMIN_ID (числовой Telegram ID владельца).")

# Часовой пояс мастеров. Если переменная не задана, берётся Москва — проверьте, что это ваш случай.
TZ_NAME = os.getenv("TZ_NAME", "").strip()
if not TZ_NAME:
    TZ_NAME = "Europe/Moscow"
    log.warning("TZ_NAME не задана, использую %s. Задайте TZ_NAME, если мастера живут в другом поясе.", TZ_NAME)
TZ = ZoneInfo(TZ_NAME)

DB_PATH = os.getenv("DB_PATH", "bot.db")
BACKUP_DIR = os.getenv("BACKUP_DIR", "backups")
BACKUP_KEEP = _env_int("BACKUP_KEEP", 7)
BACKUP_EVERY_HOURS = _env_int("BACKUP_EVERY_HOURS", 24)

CURRENCY = os.getenv("CURRENCY", "₽")

# Подписка. Цену и реквизиты задаёт владелец в переменных, в коде их нет.
TRIAL_DAYS = _env_int("TRIAL_DAYS", 7)
PLAN_DAYS = _env_int("PLAN_DAYS", 30)
PLAN_PRICE = os.getenv("PLAN_PRICE", "").strip()   # например: "490 ₽ в месяц"
PAY_INFO = os.getenv("PAY_INFO", "").strip()       # реквизиты или ссылка на оплату
REF_BONUS_DAYS = _env_int("REF_BONUS_DAYS", 0)     # 0 = реферальный бонус выключен

# Напоминания и отмена
REMIND_FIRST_HOURS = 24
REMIND_SECOND_HOURS = 2
REVIEW_DELAY_MIN = _env_int("REVIEW_DELAY_MIN", 60)
CANCEL_FREE_HOURS = _env_int("CANCEL_FREE_HOURS", 24)
CANCEL_FEE_PERCENT = _env_int("CANCEL_FEE_PERCENT", 20)
