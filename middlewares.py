from datetime import datetime

import pytz
from aiogram import BaseMiddleware
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.types import TelegramObject
import db.db as db

class UserRegisterMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler,
        event: TelegramObject,
        data: dict
    ):
        user = data.get("event_from_user")
        if user:
            date_str = datetime.now(pytz.timezone('Europe/Samara')).strftime("%d.%m.%Y")

            is_new = db.add_user({
                'user_id': user.id,
                'user_name': user.username,
                'first_name': user.first_name,
                'last_name': user.last_name,
                'is_premium': user.is_premium
            })
            if is_new:
                db.update_new_user_statistics(date_str)

            db.track_daily_active(user.id, date_str)
        result = await handler(event, data)
        if user and result is UNHANDLED:
            db.log_action(user.id, 'unhandled_' + event.event_type)
        return result


async def log_user_action(handler, event, data):
    # После фильтров известно имя обработчика. Текст сообщений и callback_data не сохраняем.
    user = data.get('event_from_user')
    if user:
        db.log_action(user.id, data['handler'].callback.__name__)
    return await handler(event, data)
