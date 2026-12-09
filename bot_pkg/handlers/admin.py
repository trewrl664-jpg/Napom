"""Подключение админ-консоли (admin_console.py лежит в корне проекта)."""
from bot_pkg.db import db


def setup_admin(app, *, owner_id: int, tz, main_menu):
    import admin_console
    admin_console.setup(app, db=db, owner_id=owner_id, tz=tz, main_menu=main_menu)
