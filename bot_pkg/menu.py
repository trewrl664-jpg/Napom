"""Кнопки главного меню. Тексты без спецсимволов регулярных выражений: bot.py вставляет их в Regex."""
from telegram import ReplyKeyboardMarkup
from telegram.ext import filters

from bot_pkg import config
from bot_pkg.access import has_access

BTN_ADD = "➕ Новая запись"
BTN_LIST = "📋 Все записи"
BTN_TODAY = "📅 Сегодня"
BTN_TOMORROW = "🗓 Завтра"
BTN_MCANCEL = "❌ Отменить запись"
BTN_INFO = "📍 Инфо для клиентов"
BTN_SETTINGS = "⚙️ Настройки"
BTN_PLAN = "💳 Подписка"
BTN_SUBS = "👥 Подписчики"
BTN_CANCEL = "✖️ Отмена"
BTN_MENU = "🏠 Меню"

_ALL = [BTN_ADD, BTN_LIST, BTN_TODAY, BTN_TOMORROW, BTN_MCANCEL, BTN_INFO,
        BTN_SETTINGS, BTN_PLAN, BTN_SUBS, BTN_CANCEL, BTN_MENU]
MENU_TEXTS = filters.Text(_ALL)


def main_menu(chat_id: int) -> ReplyKeyboardMarkup:
    if not has_access(chat_id):
        return ReplyKeyboardMarkup([[BTN_PLAN]], resize_keyboard=True)
    rows = [
        [BTN_ADD, BTN_LIST],
        [BTN_TODAY, BTN_TOMORROW],
        [BTN_MCANCEL, BTN_INFO],
        [BTN_SETTINGS, BTN_PLAN],
    ]
    if chat_id == config.ADMIN_ID:
        rows.append([BTN_SUBS])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)
