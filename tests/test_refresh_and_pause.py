from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

import db.db as db
import metrics
import reports
import scheduler
from handlers import common
from handlers.refresh import refresh, edit_if_changed
from middlewares import membership, telegram_errors
from request import parser
from tests.helpers import make_bot, callback_update, text_update
from tests.test_parser import FakeHttp, FakeResponse


def subscription(user=5):
    fav = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    return fav, db.add_subscription(user, fav, "07:30")


def test_orphans_and_wrong_owner_never_resume(tmp_db):
    fav, _ = subscription()
    db.add_subscription(6, fav, "07:30")
    db.add_subscription(5, 999, "07:30")
    db.create_tables()
    db.create_tables()
    assert db.subscription_counts() == (3, 1, 2)
    assert db.get_due_schedule_subscriptions("07:30") == [(1, 5, fav, "all")]
    db.pause_blocked(5)
    assert db.blocked_subscriptions(5, resume=True) == 1
    assert db.blocked_subscriptions(6, resume=True) == 0
    assert not db.get_subscription(5, 999)[4]


async def test_block_resume_and_planned_jobs(tmp_db):
    fav, sub = subscription()
    subscription(6)
    db.add_subscription(5, fav, "08:00", mode="remind", lead_min=5)
    db.add_run(sub, 5, "2026-12-21", "07:55", "08:00", "1", None, "planned")
    event = SimpleNamespace(chat=SimpleNamespace(type="private", id=5),
                            new_chat_member=SimpleNamespace(status="kicked"))
    await membership(event)
    event.new_chat_member.status = "member"
    await membership(event)
    assert db.get_due_runs("2026-12-21", "07:55") == []
    assert not db.claim_run(db.get_run(sub, "2026-12-21")[0], "sending")
    assert db.get_subscriptions_count() == 1
    bot, calls = make_bot()
    await common.cmd_start(text_update(5, "/start").message.as_(bot))
    assert "Возобновить" in calls[-1].text
    for user, choice in [(6, "alerts_resume"), (5, "alerts_keep"), (5, "alerts_resume")]:
        call = callback_update(user, choice).callback_query.as_(bot)
        call.message.as_(bot)
        await common.paused_alerts(call)
        assert db.get_subscription(5, fav)[4] == (user == 5 and choice == "alerts_resume")


@pytest.mark.parametrize("reason,active", [("Forbidden: bot was blocked by the user", 0),
                                          ("Forbidden: not enough rights", 1)])
async def test_forbidden(tmp_db, reason, active):
    fav, _ = subscription()
    bot = AsyncMock()
    bot.send_rich_message.side_effect = TelegramForbiddenError(method=None, message=reason)
    with pytest.raises(TelegramForbiddenError):
        await scheduler._send(bot, 5, "test", None)
    assert db.get_subscription(5, fav)[4] == active


async def test_pause_during_request(tmp_db, monkeypatch):
    fav, sub = subscription()

    async def fetch(**kwargs):
        db.pause_blocked(5)
        return "test"
    monkeypatch.setattr(scheduler, "get_result", fetch)
    bot = AsyncMock()
    with metrics.track(5, "schedule", "scheduler"):
        await scheduler._send_schedule(bot, (sub, 5, fav, "all"))
    bot.send_rich_message.assert_not_awaited()
    assert "Пропущено — 1" in reports.report("alerts", 7)


@pytest.mark.parametrize("inline", [True, False])
async def test_unchanged_not_an_error(tmp_db, monkeypatch, inline):
    bot, calls = make_bot()
    bot.session.middleware(telegram_errors)
    call = callback_update(5, "refresh").callback_query.as_(bot)
    if inline:
        call = call.model_copy(update={"inline_message_id": "abc", "message": None}).as_(bot)
    original = bot.session.make_request

    async def request(bot, method, **kwargs):
        if method.__class__.__name__ == "EditMessageText":
            assert bool(method.inline_message_id) == inline
            raise TelegramBadRequest(method=method, message="Bad Request: message is not modified")
        return await original(bot, method, **kwargs)
    monkeypatch.setattr(bot.session, "make_request", request)

    async def cached(*args, **kwargs):
        metrics.site_request(0, cached=True)
        return "test"
    monkeypatch.setattr(parser, "get_timetable", cached)
    with metrics.track(5, "on_refresh_schedule", "refresh"):
        await refresh(call, "1", "1900", "900", "30", None)
    assert len(calls) == 1 and "кеша" in calls[0].text
    with db.connection_db() as conn:
        assert conn.execute("SELECT result, error FROM events").fetchone() == ("unchanged", None)


async def test_refresh_preserves_message_when_site_down(tmp_db, monkeypatch):
    bot, calls = make_bot()
    call = callback_update(5, "refresh").callback_query.as_(bot)
    monkeypatch.setattr(parser, "_responses", {})
    monkeypatch.setattr(parser, "_get_session", AsyncMock(return_value=FakeHttp(FakeResponse(503, ""))))
    with metrics.track(5, "on_refresh_schedule", "refresh"):
        await refresh(call, "1", "1900", "900", "30", None)
    assert [c.method for c in calls] == ["AnswerCallbackQuery"]
    assert "Не удалось" in calls[0].text


async def test_stale_button_only_ignores_unchanged():
    edit = AsyncMock(side_effect=TelegramBadRequest(method=None, message="message is not modified"))
    assert not await edit_if_changed(edit(), result="stale")
    edit.side_effect = TelegramBadRequest(method=None, message="message to edit not found")
    with pytest.raises(TelegramBadRequest):
        await edit_if_changed(edit(), result="stale")


async def test_changed_schedule_updates_only_original_message(tmp_db, monkeypatch, fixture_html):
    bot, calls = make_bot()
    call = callback_update(5, "refresh").callback_query.as_(bot)
    monkeypatch.setattr(parser, "_responses", {})
    monkeypatch.setattr(parser, "_last_timetable", {})
    http = FakeHttp(FakeResponse(200, fixture_html("timetable_trips.html")))
    monkeypatch.setattr(parser, "_get_session", AsyncMock(return_value=http))
    with metrics.track(5, "on_refresh_schedule", "refresh"):
        await refresh(call, "1", "1900", "900", "30", None)
    assert [c.method for c in calls] == ["EditMessageText", "AnswerCallbackQuery"]
    assert calls[0].chat_id == 5 and "<table" in calls[0].text
    assert "обновлено" in calls[1].text


async def test_timeout_does_not_pause(tmp_db):
    fav, _ = subscription()
    bot = AsyncMock()
    bot.send_rich_message.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        await scheduler._send(bot, 5, "test", None)
    assert db.get_subscription(5, fav)[4] == 1
