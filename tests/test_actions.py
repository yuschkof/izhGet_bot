import asyncio
from datetime import datetime, timedelta

import pytest
from aiogram import Dispatcher, F
from aiogram.filters import Command

import db.db as db
import metrics
import reports
import scheduler
from handlers import common, stats
from middlewares import UserRegisterMiddleware, log_user_action, telegram_errors
from tests.helpers import callback_update, make_bot, text_update


async def test_admin_panel_and_private_input(tmp_db, monkeypatch):
    monkeypatch.setattr(stats, "ADMIN_ID", 9)
    bot, calls = make_bot()
    bot.session.middleware(telegram_errors)
    dp = Dispatcher()
    dp.update.outer_middleware(UserRegisterMiddleware())
    dp.message.register(stats.cmd_stat, Command("stat"))
    dp.message.register(common.on_unknown_message)
    dp.callback_query.register(stats.stat_page, F.data.startswith("stat:"))
    dp.callback_query.register(common.on_ignore_callback, F.data == "ignore")
    for kind in dp.resolve_used_update_types():
        dp.observers[kind].middleware(log_user_action)

    await dp.feed_update(bot, text_update(1, "/stat private"))
    assert not calls
    await dp.feed_update(bot, callback_update(1, "stat:csv:7"))
    assert [c.method for c in calls] == ["AnswerCallbackQuery"]
    await dp.feed_update(bot, text_update(123456789, "секретный текст"))
    await dp.feed_update(bot, callback_update(2, "секретная кнопка"))
    await dp.feed_update(bot, callback_update(123456789, "ignore"))
    await dp.feed_update(bot, text_update(9, "/stat"))
    assert "Действий — 3" in calls[-1].text
    assert calls[-1].markup.inline_keyboard[0][2].callback_data == "stat:home:30"
    await dp.feed_update(bot, callback_update(9, "stat:paths:30"))
    assert "Неизвестное сообщение → Кнопка-заглушка" in calls[-1].text
    await dp.feed_update(bot, callback_update(9, "stat:csv:7"))
    assert calls[-1].method == "SendDocument"
    csv = reports.report("csv", 7).decode("utf-8-sig")
    assert "секрет" not in csv and "123456789" not in csv and "private" not in csv
    assert "unhandled_callback_query" in csv
    assert len(csv.splitlines()) == 4


async def test_concurrent_events_and_errors(tmp_db):
    async def query(route):
        with metrics.track(route, "on_end_selected", "search"):
            metrics.transport(route, 101, 102, 30)
            await asyncio.sleep(0)
            metrics.timetable([1] * route)

    await asyncio.gather(query(1), query(2))
    with pytest.raises(ValueError):
        with metrics.track(3, "on_new_name_input", "message"):
            raise ValueError("личное название")
    with db.connection_db() as conn:
        assert conn.execute("SELECT route, trips FROM events WHERE trips IS NOT NULL ORDER BY route").fetchall() == [(1, 1), (2, 2)]
    assert "ValueError" in str(reports.report("errors", 1))
    assert "личное" not in reports.report("csv", 1).decode()


def test_funnel_and_sessions(tmp_db):
    with metrics.track(5, "cmd_new", "message"):
        metrics.remember_stations({"1": "Площадь"})
    for action in ("on_time_selected", "on_route_selected", "on_start_selected", "on_end_selected", "on_add_favorite"):
        with metrics.track(5, action, "search"):
            if action in ("on_end_selected", "on_add_favorite"):
                metrics.transport(3, 1, 2, 30)
                if action == "on_end_selected":
                    metrics.timetable([1])
                else:
                    metrics.mark(saved="favorite")
    assert "В избранное — 1 · 100.0%" in reports.report("funnel", 7)
    assert "Площадь — 1" in reports.report("stops", 7)
    for page in reports.PAGES:
        assert reports.report(page, 7) is not None
    with db.connection_db() as conn:
        conn.execute("UPDATE events SET at = at - 1801 WHERE action = 'cmd_new'")
        conn.commit()
    assert "В избранное — 0 · 0.0%" in reports.report("funnel", 7)


def test_retention_and_cleanup(tmp_db):
    today = datetime.now(reports.TZ).date()
    for age in (91, 8, 1):
        with db.connection_db() as conn:
            conn.execute("""INSERT INTO events(at,actor,action,source,version,result,new_user)
                VALUES (?, 'a','cmd_start','message','test','ok',?)""",
                (reports.midnight(today - timedelta(days=age)), age == 8))
            conn.commit()
    db.create_tables()
    assert "D7 — 1/1 · 100.0%" in reports.report("retention", 7)
    with db.connection_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2


async def test_notification_not_a_visit(tmp_db):
    bot, _ = make_bot()
    with metrics.track(1, "schedule", "scheduler"):
        await scheduler._send(bot, 1, "личное", None)
    assert "Расписание · отправлено — 1" in reports.report("alerts", 7)
    assert "Активных — 0 · сессий — 0" in reports.report("home", 7)


async def test_failed_notification_keeps_only_error_type(tmp_db, monkeypatch):
    bot, _ = make_bot()

    async def fail(**kwargs):
        raise TimeoutError("личный текст напоминания")

    monkeypatch.setattr(bot, "send_rich_message", fail)
    with pytest.raises(TimeoutError):
        with metrics.track(42, "reminder", "scheduler"):
            await scheduler._send(bot, 42, "личный текст", None)
    assert "Напоминание · ошибка — 1" in reports.report("alerts", 7)
    assert "TimeoutError — 1" in reports.report("errors", 7)
    assert "личный" not in reports.report("csv", 7).decode()


async def test_site_cache_and_invalid_response(tmp_db, monkeypatch, fixture_html):
    from tests.test_parser import FakeHttp, FakeResponse, _parser_with

    http = FakeHttp(FakeResponse(200, fixture_html("timetable_trips.html")))
    parser = _parser_with(monkeypatch, http)
    with metrics.track(1, "on_end_selected", "search"):
        await parser.get_timetable("3", "101", "102", "30")
        await parser.get_timetable("3", "101", "102", "30")
    with db.connection_db() as conn:
        assert conn.execute("SELECT requests, cache_hits, trips FROM events").fetchone() == (1, 1, 6)
    parser = _parser_with(monkeypatch, FakeHttp(FakeResponse(200, "<html/>")))
    with metrics.track(1, "on_refresh_schedule", "refresh"):
        await parser.get_timetable("3", "101", "102", "30")
    assert "ParseTimetable — 1" in reports.report("errors", 7)
