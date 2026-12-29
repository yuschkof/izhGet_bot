from datetime import datetime

import pytz
from aiogram import BaseMiddleware
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.types import TelegramObject
import db.db as db
import metrics

class UserRegisterMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler,
        event: TelegramObject,
        data: dict
    ):
        user = data.get("event_from_user")
        if user and event.event_type != "my_chat_member":
            date_str = datetime.now(pytz.timezone('Europe/Samara')).strftime("%d.%m.%Y")

            is_new = db.add_user({
                'user_id': user.id,
                'user_name': user.username,
                'first_name': user.first_name,
                'last_name': user.last_name,
                'is_premium': user.is_premium
            })
            data["new_user"] = is_new
            if is_new:
                db.update_new_user_statistics(date_str)

            db.track_daily_active(user.id, date_str)
        result = await handler(event, data)
        if user and result is UNHANDLED:
            with metrics.track(user.id, "unhandled_" + event.event_type, event.event_type,
                               data.get("new_user", False)):
                metrics.mark(result="unhandled")
        return result


async def log_user_action(handler, event, data):
    user = data.get("event_from_user")
    action = data["handler"].callback.__name__
    if not user or action in ("cmd_stat", "stat_page", "membership"):
        return await handler(event, data)

    source = {
        "on_pinned_button": "pinned", "on_favorite_click": "favorites",
        "on_end_selected": "search", "on_refresh_schedule": "refresh",
        "on_inline_refresh": "inline", "on_chosen_inline_result": "inline",
    }.get(action, data["event_update"].event_type)
    with metrics.track(user.id, action, source, data.get("new_user", False)):
        return await handler(event, data)


async def membership(event):
    if event.chat.type != "private":
        return
    status = event.new_chat_member.status
    if status in ("kicked", "member"):
        action = "blocked" if status == "kicked" else "unblocked"
        with metrics.track(event.chat.id, action, "membership"):
            if status == "kicked":
                db.pause_blocked(event.chat.id)


async def telegram_errors(make_request, bot, method):
    try:
        return await make_request(bot, method)
    except Exception as exc:
        metrics.failure(exc)
        raise
