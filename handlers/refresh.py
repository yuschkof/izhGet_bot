"""Обновление расписания в обычном и inline-сообщении."""
import asyncio

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InputRichMessage

import metrics
from request import parser


async def edit_if_changed(edit, *, result="unchanged"):
    try:
        await edit
        return True
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message.lower():
            raise
        # middleware Telegram уже записал ошибку. Здесь это штатный исход.
        metrics.mark(result=result, error=None)
        return False


async def refresh(call, route, origin, destination, minutes, markup):
    # У callback ограничен срок жизни. Оставляем время для ответа Telegram.
    try:
        text = await asyncio.wait_for(
            parser.get_timetable(route, origin, destination, minutes, keep_previous=True), timeout=8
        )
    except asyncio.TimeoutError:
        metrics.mark(result="unavailable", site_error="TimeoutError")
        text = None
    if text is None:
        await call.answer("Не удалось обновить расписание. Попробуйте позже.")
        return

    if call.inline_message_id:
        target = {"inline_message_id": call.inline_message_id}
    else:
        target = {"chat_id": call.message.chat.id, "message_id": call.message.message_id}
    changed = await edit_if_changed(call.bot.edit_message_text(
        **target, rich_message=InputRichMessage(html=text), reply_markup=markup
    ))
    if metrics.cache_hit():
        await call.answer("Из кеша за последнюю минуту." if changed else "Без изменений. Данные из кеша за последнюю минуту.")
    else:
        await call.answer("Расписание обновлено." if changed else "Расписание не изменилось.")
