from aiogram import Dispatcher, F
from aiogram.filters import Command

import db.db as db
from handlers import common
from middlewares import UserRegisterMiddleware, log_user_action
from tests.helpers import callback_update, make_bot, text_update


async def test_action_log_and_admin_report(tmp_db, monkeypatch):
    monkeypatch.setattr(common, "ADMIN_ID", 9)
    bot, calls = make_bot()
    dp = Dispatcher()
    dp.update.outer_middleware(UserRegisterMiddleware())
    dp.message.register(common.cmd_stat, Command("stat"))
    dp.callback_query.register(common.on_ignore_callback, F.data == "ignore")
    for event_type in dp.resolve_used_update_types():
        dp.observers[event_type].middleware(log_user_action)

    await dp.feed_update(bot, text_update(1, "/stat private"))
    assert not calls
    await dp.feed_update(bot, callback_update(2, "secret"))
    await dp.feed_update(bot, callback_update(1, "ignore"))
    with db.connection_db() as conn:
        assert conn.execute("SELECT user_id, action FROM user_actions ORDER BY id").fetchall() == [
            (1, "cmd_stat"), (2, "unhandled_callback_query"), (1, "on_ignore_callback")
        ]
    await dp.feed_update(bot, text_update(9, "/stat"))
    assert "/stat — действий 2, чел. 2" in calls[-1].text
    assert "/stat → Кнопка-заглушка — 1" in calls[-1].text


def test_action_window_and_pause(tmp_db):
    db.create_tables()
    with db.connection_db() as conn:
        conn.executemany("""
            INSERT INTO user_actions(user_id, action, created_at)
            VALUES (1, 'cmd_new', datetime('now', ?))
        """, [('-11 days',), ('-32 minutes',), ('-1 minute',), ('0 minutes',)])
        conn.commit()
    assert db.get_action_stats() == ([('cmd_new', 3, 1)], [('cmd_new', 'cmd_new', 1)])
