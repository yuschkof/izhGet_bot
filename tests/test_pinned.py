"""Закрепление избранного маршрута внизу чата (постоянная reply-клавиатура)."""
from unittest.mock import AsyncMock

import pytest
from aiogram import Dispatcher
from aiogram.types import ReplyKeyboardMarkup, ReplyKeyboardRemove

import db.db as db
from handlers import common, favorite_route, new_route, subscription
from keyboards.keyboards import FavCallback
from middlewares import log_user_action
from request import parser
from tests.helpers import make_bot, callback_update, text_update, button_texts


@pytest.fixture(scope="module")
def dp():
    # Порядок как в main.py (subscription уже подключён в test_subscription_flow,
    # а роутер можно подключить только к одному диспетчеру)
    dispatcher = Dispatcher()
    dispatcher.include_router(favorite_route.pinned_router)
    dispatcher.include_router(common.router)
    dispatcher.include_router(new_route.router)
    dispatcher.include_router(favorite_route.router)
    dispatcher.callback_query.middleware(log_user_action)
    return dispatcher


@pytest.fixture(autouse=True)
def fake_site(monkeypatch):
    async def get_result(**kwargs):
        return f"<b>TT {kwargs['route']}</b>"
    monkeypatch.setattr(favorite_route, "get_result", get_result)
    monkeypatch.setattr(subscription, "get_result", get_result)
    monkeypatch.setattr(common.db, "update_unknown_messages_statistics", lambda user_id: None)


def pin(fav_id):
    return FavCallback(action="pin", id=str(fav_id)).pack()


def unpin(fav_id):
    return FavCallback(action="unpin", id=str(fav_id)).pack()


def reply_rows(markup):
    return [[b.text for b in row] for row in markup.keyboard]


def answers(calls):
    return [c for c in calls if c.method == "AnswerCallbackQuery"]


async def test_pin_shows_bottom_keyboard_and_toggles_button(dp, tmp_db):
    user = 201
    fav = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(user, pin(fav)))

    assert db.is_pinned(user, fav)
    edit = [c for c in calls if c.method == "EditMessageReplyMarkup"][-1]
    assert "📍 Открепить" in button_texts(edit.markup)
    sent = [c for c in calls if c.method == "SendMessage"][-1]
    assert "«Дом» закреплён внизу" in sent.text
    assert isinstance(sent.markup, ReplyKeyboardMarkup)
    assert reply_rows(sent.markup) == [["Дом"]]


async def test_pressing_bottom_button_opens_timetable(dp, tmp_db):
    user = 202
    fav = db.add_favorite_route(user, "3", "1900", "900", "30", "Работа")
    db.set_pinned(user, fav, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, text_update(user, "Работа"))

    assert calls[0].method == "SendMessage" and "Загружаю" in calls[0].text
    edit = [c for c in calls if c.method == "EditMessageText"][-1]
    assert edit.text == "<b>TT 3</b>"
    assert "📍 Открепить" in button_texts(edit.markup)
    assert not any("не понимаю" in (c.text or "") for c in calls)


async def test_other_text_still_gets_stub(dp, tmp_db):
    user = 203
    fav = db.add_favorite_route(user, "3", "1900", "900", "30", "Работа")
    db.set_pinned(user, fav, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, text_update(user, "Привет"))

    assert "не понимаю" in calls[-1].text


async def test_someone_elses_pinned_name_is_not_opened(dp, tmp_db):
    fav = db.add_favorite_route(204, "3", "1900", "900", "30", "Работа")
    db.set_pinned(204, fav, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, text_update(205, "Работа"))

    assert "не понимаю" in calls[-1].text


async def test_pin_limit(dp, tmp_db):
    user = 206
    favs = [db.add_favorite_route(user, str(i), "1900", "900", "30", f"М{i}") for i in range(5)]
    for f in favs[:4]:
        db.set_pinned(user, f, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(user, pin(favs[4])))

    assert not db.is_pinned(user, favs[4])
    assert not [c for c in calls if c.method == "SendMessage"]
    assert answers(calls)


async def test_pin_duplicate_name_rejected(dp, tmp_db):
    user = 207
    a = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    b = db.add_favorite_route(user, "1", "1900", "900", "60", "Дом")
    db.set_pinned(user, a, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(user, pin(b)))

    assert not db.is_pinned(user, b)


async def test_unpin_last_removes_keyboard(dp, tmp_db):
    user = 208
    fav = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    db.set_pinned(user, fav, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(user, unpin(fav)))

    assert not db.is_pinned(user, fav)
    edit = [c for c in calls if c.method == "EditMessageReplyMarkup"][-1]
    assert "📌 Закрепить внизу" in button_texts(edit.markup)
    sent = [c for c in calls if c.method == "SendMessage"][-1]
    assert isinstance(sent.markup, ReplyKeyboardRemove)


async def test_pin_someone_elses_favorite(dp, tmp_db):
    fav = db.add_favorite_route(209, "1", "1900", "900", "30", "Дом")
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(210, pin(fav)))

    assert not db.is_pinned(209, fav)
    assert not [c for c in calls if c.method == "SendMessage"]


async def test_rename_pinned_updates_keyboard(dp, tmp_db):
    user = 211
    fav = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    db.set_pinned(user, fav, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(user, FavCallback(action="rename_ask", id=str(fav)).pack()))
    await dp.feed_update(bot, text_update(user, "Домой"))

    confirm = [c for c in calls if c.method == "SendMessage" and "переименован" in (c.text or "")][-1]
    assert reply_rows(confirm.markup) == [["Домой"]]


async def test_rename_pinned_to_other_pinned_name_rejected(dp, tmp_db):
    user = 212
    a = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    b = db.add_favorite_route(user, "2", "1900", "900", "30", "Работа")
    db.set_pinned(user, a, True)
    db.set_pinned(user, b, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(user, FavCallback(action="rename_ask", id=str(b)).pack()))
    await dp.feed_update(bot, text_update(user, "Дом"))

    assert db.get_favorite(user, b)[5] == "Работа"
    assert "уже есть" in calls[-1].text


async def test_delete_pinned_updates_keyboard(dp, tmp_db):
    user = 213
    a = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    b = db.add_favorite_route(user, "2", "1900", "900", "30", "Работа")
    db.set_pinned(user, a, True)
    db.set_pinned(user, b, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(user, FavCallback(action="del", id=str(a)).pack()))

    sent = [c for c in calls if c.method == "SendMessage"][-1]
    assert reply_rows(sent.markup) == [["Работа"]]


async def test_start_restores_keyboard(dp, tmp_db):
    user = 214
    fav = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    bot, calls = make_bot()

    await dp.feed_update(bot, text_update(user, "/start"))
    assert calls[-1].markup is None

    db.set_pinned(user, fav, True)
    await dp.feed_update(bot, text_update(user, "/start"))
    assert reply_rows(calls[-1].markup) == [["Дом"]]


def rename_ask(fav_id):
    return FavCallback(action="rename_ask", id=str(fav_id)).pack()


@pytest.mark.parametrize("command", ["/help", "/new", "/favorites"])
async def test_commands_during_rename_are_not_saved_as_name(dp, tmp_db, command):
    user = 215
    fav = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(user, rename_ask(fav)))
    await dp.feed_update(bot, text_update(user, command))

    assert db.get_favorite(user, fav)[5] == "Дом"


async def test_name_with_slash_rejected(dp, tmp_db):
    user = 216
    fav = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(user, rename_ask(fav)))
    await dp.feed_update(bot, text_update(user, "/дом"))

    assert db.get_favorite(user, fav)[5] == "Дом"


async def test_pin_twice_and_unpin_twice_are_noops(dp, tmp_db):
    user = 217
    fav = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    db.set_pinned(user, fav, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, callback_update(user, pin(fav)))
    assert [c.method for c in calls] == ["AnswerCallbackQuery"]

    db.set_pinned(user, fav, False)
    calls.clear()
    await dp.feed_update(bot, callback_update(user, unpin(fav)))
    assert [c.method for c in calls] == ["AnswerCallbackQuery"]


async def test_pinned_button_ends_support_flow(dp, tmp_db):
    user = 218
    fav = db.add_favorite_route(user, "3", "1900", "900", "30", "Работа")
    db.set_pinned(user, fav, True)
    bot, calls = make_bot()

    await dp.feed_update(bot, text_update(user, "/support"))
    calls.clear()
    await dp.feed_update(bot, text_update(user, "Работа"))

    assert [c for c in calls if c.method == "EditMessageText"][-1].text == "<b>TT 3</b>"
    assert not [c for c in calls if c.method == "CopyMessage"]


async def test_recent_reverse_and_interval(dp, tmp_db, fixture_html, monkeypatch):
    user = 310
    bot, calls = make_bot()
    post = AsyncMock(return_value=fixture_html("timetable_trips.html"))
    monkeypatch.setattr(parser, "_post", post)
    db.remember_stations({"1900": "Вуз", "900": "Линия"})
    for route in range(4):
        db.remember_route(user, route, 1900, 900, 30)
    db.remember_route(user, 1, 1900, 900, 60)
    await dp.feed_update(bot, text_update(user, "/new"))
    rows = calls[-1].rich.blocks[1:4]
    assert [row.text[0].button.text for row in rows] == ["№1", "№3", "№2"]
    assert all("Вуз → Линия" in row.text[1] for row in rows)
    recent = rows[0].text[0].button.callback_data
    await dp.feed_update(bot, callback_update(311, recent))
    post.assert_not_called()
    await dp.feed_update(bot, callback_update(user, recent))
    assert post.call_args.args[1]["timeint"] == "60"
    await dp.feed_update(bot, callback_update(user, "fav:reverse:1_1900_900_60"))
    data = post.call_args.args[1]
    assert (data["route"], data["stn"], data["dstn"], data["timeint"]) == ("1", "900", "1900", "60")
    await dp.feed_update(bot, callback_update(user, "fav:interval:1_900_1900_60"))
    assert "✓ 60 мин." in button_texts(calls[-1].markup)
    await dp.feed_update(bot, callback_update(user, "fav:change:1_900_1900_90"))
    assert post.call_args.args[1]["timeint"] == "90"
    assert [(r["snt"], r["timeint"]) for r in db.recent_routes(user)] == [
        ("900", "90"), ("1900", "60"), ("1900", "30")]
    await dp.feed_update(bot, callback_update(user, "clear_recent"))
    assert not db.recent_routes(user)
    assert calls[-1].rich.blocks[0].text == "Поиск рейсов"


async def test_private_rich_search(dp, tmp_db):
    from keyboards.keyboards import INTERVALS, ROUTES

    user = 314
    bot, calls = make_bot()
    await dp.feed_update(bot, text_update(user, "/new"))
    assert calls[-1].method == "SendRichMessage" and calls[-1].markup is None
    blocks = calls[-1].rich.blocks
    assert [len(row.buttons) for row in blocks[1:3]] == [3, 3]
    choices = blocks[1].buttons + blocks[2].buttons
    assert [b.style for b in choices] == ["success"] * 3 + ["primary"] * 3
    assert [b.callback_data for b in choices] == ["tr:time:" + m for m in INTERVALS]
    assert blocks[-1].text.button.style == "danger"
    await dp.feed_update(bot, callback_update(user, choices[1].callback_data))
    assert calls[-2].method == "AnswerCallbackQuery"
    assert calls[-1].method == "EditMessageText"
    routes = calls[-1].rich.blocks
    assert [len(row.buttons) for row in routes[2:5]] == [4, 4, 4]
    numbers = [b for row in routes[2:5] for b in row.buttons]
    assert [b.callback_data for b in numbers] == ["tr:route:" + r for r in ROUTES]
    assert numbers[-1].text == "Все" and numbers[-1].style == "success"
    change = routes[1].text[1].button
    assert change.text == "1 час ▾"
    await dp.feed_update(bot, callback_update(user, change.callback_data))
    assert calls[-1].rich.blocks == blocks
    await dp.feed_update(bot, callback_update(user, blocks[-1].text.button.callback_data))
    assert calls[-3].method == "DeleteMessage"


async def test_favorite_interval_back_and_empty_reverse(dp, tmp_db, fixture_html, monkeypatch):
    user = 312
    fav = db.add_favorite_route(user, "0", "1900", "900", "30", "Дом")
    db.add_subscription(user, fav, "07:00")
    db.set_pinned(user, fav, True)
    post = AsyncMock(return_value=fixture_html("timetable_no_trips.html"))
    monkeypatch.setattr(parser, "_post", post)
    bot, calls = make_bot()
    for action in ("interval", "restore"):
        await dp.feed_update(bot, callback_update(user, f"fav:{action}:{fav}"))
    assert "📍 Открепить" in button_texts(calls[-1].markup)
    post.assert_not_called()
    await dp.feed_update(bot, callback_update(user, f"fav:reverse:{fav}"))
    blocks = calls[-2].rich.blocks
    assert blocks[1].text[2].button.callback_data == "fav:reverse:0_900_1900_30"
    empty = next(b.text for b in blocks if isinstance(getattr(b, "text", None), list)
                 and b.text[0] == "Нет рейсов за выбранное время.")
    assert empty[-1].button.callback_data == "fav:change:0_900_1900_60"
    assert not db.recent_routes(user)
    assert db.get_favorite(user, fav)[1:5] == ("0", "1900", "900", "30")
    assert db.get_subscription(user, fav)[3:5] == ("07:00", 1)


async def test_group_does_not_read_or_update_history(dp, tmp_db, fixture_html, monkeypatch):
    user = 313
    db.remember_route(user, 1, 1900, 900, 30)
    bot, calls = make_bot()
    monkeypatch.setattr(parser, "_post", AsyncMock(return_value=fixture_html("timetable_trips.html")))
    group = {"id": -100, "type": "group"}
    update = text_update(user, "/new").model_dump()
    update["message"]["chat"] = group
    await dp.feed_raw_update(bot, update)
    assert len(button_texts(calls[-1].markup)) == 7
    update = callback_update(user, "fav:reverse:1_1900_900_30").model_dump()
    update["callback_query"]["message"]["chat"] = group
    await dp.feed_raw_update(bot, update)
    assert calls[-2].method == "EditMessageText"
    assert [r["snt"] for r in db.recent_routes(user)] == ["1900"]


async def test_retry_stations_keeps_interval(dp, tmp_db, monkeypatch):
    user = 351
    bot, calls = make_bot()
    fetch = AsyncMock(side_effect=[{}, {}, {"1900": "Центр"}])
    monkeypatch.setattr(parser, "get_stations", fetch)
    for data in ("tr:time:360", "tr:route:10"):
        await dp.feed_update(bot, callback_update(user, data))
    retry, _, back = calls[-1].rich.blocks[2].text
    await dp.feed_update(bot, callback_update(user, back.button.callback_data))
    assert calls[-1].rich.blocks[1].text[1].button.text == "6 часов ▾"
    await dp.feed_update(bot, callback_update(user, "tr:route:10"))
    await dp.feed_update(bot, callback_update(user, retry.button.callback_data))
    assert "Центр" in button_texts(calls[-1].markup)
    assert [c.kwargs["route"] for c in fetch.call_args_list] == ["10"] * 3


async def test_rich_schedule_controls(dp, tmp_db, fixture_html, monkeypatch):
    from aiogram.types import RichMessage

    user = 450
    bot, calls = make_bot()
    post = AsyncMock(return_value=fixture_html("timetable_trips.html"))
    monkeypatch.setattr(parser, "_post", post)
    fav = db.add_favorite_route(user, "1", "1900", "900", "30", "Дом")
    db.add_subscription(user, fav, "07:00")
    await dp.feed_update(bot, callback_update(user, "fav:refresh:1_1900_900_30"))
    screen = calls[-2]
    assert any("07:00" in label for label in button_texts(screen.markup))
    assert all("Обратно" not in label for label in button_texts(screen.markup))
    assert "Аграрный университет" in screen.rich.blocks[0].text
    table = next(b for b in screen.rich.blocks if b.type == "table")
    assert [cell.text for cell in table.cells[1]] == ["1", "08:07", "08:27"]
    assert len(table.cells) == 7
    for action in ("expand", "collapse", "expand"):
        data = screen.rich.blocks[1].text[0].button.callback_data
        assert data == f"fav:{action}:1_1900_900_30"
        update = callback_update(user, data)
        rich = RichMessage.model_validate(screen.rich.model_dump(mode="json", exclude_none=True))
        msg = update.callback_query.message.model_copy(update={"rich_message": rich, "reply_markup": screen.markup})
        query = update.callback_query.model_copy(update={"message": msg})
        await dp.feed_update(bot, update.model_copy(update={"callback_query": query}))
        screen = calls[-1]
        assert screen.method == "EditMessageText"
        assert any("07:00" in label for label in button_texts(screen.markup))
        assert any(b == table for b in screen.rich.blocks)
    assert post.await_count == 1
    change = screen.rich.blocks[2].buttons[1].callback_data
    await dp.feed_update(bot, callback_update(user, change))
    assert post.call_args.args[1]["timeint"] == "60"
    assert "60" in calls[-2].rich.blocks[1].text[4].button.callback_data
    assert db.get_favorite(user, fav)[4] == "30"
    assert db.get_subscription(user, fav)[3:5] == ("07:00", 1)
