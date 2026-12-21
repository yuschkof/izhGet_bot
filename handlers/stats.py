"""Личная панель администратора. Каждая кнопка содержит раздел и период."""
import asyncio

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

import reports
from handlers.admin import ADMIN_ID

router = Router()
PERIODS = {1: "Сегодня", 7: "7 дней", 30: "30 дней"}


def keyboard(page, days):
    kb = InlineKeyboardBuilder()
    for n, label in PERIODS.items():
        kb.button(text=("✓ " if days == n else "") + label, callback_data=f"stat:{page}:{n}")
    for key, label in reports.PAGES.items():
        kb.button(text=("• " if page == key else "") + label, callback_data=f"stat:{key}:{days}")
    kb.adjust(3, 2)
    return kb.as_markup()


async def render(page, days):
    lines = await asyncio.to_thread(reports.report, page, days)
    return "\n".join([f"{reports.PAGES[page]} · {PERIODS[days]}", "", *lines])


@router.message(Command("stat"))
async def cmd_stat(message: Message):
    if message.chat.type == "private" and message.from_user.id == ADMIN_ID:
        await message.answer(await render("home", 7), reply_markup=keyboard("home", 7), parse_mode=None)


@router.callback_query(F.data.startswith("stat:"))
async def stat_page(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID or not call.message or call.message.chat.type != "private":
        await call.answer()
        return
    page, _, period = call.data.removeprefix("stat:").partition(":")
    if page not in reports.PAGES or period not in ("1", "7", "30"):
        await call.answer("Откройте /stat заново")
        return
    await call.answer()
    days = int(period)
    if page == "csv":
        content = await asyncio.to_thread(reports.report, page, days)
        if not content:
            await call.message.answer("За период пока нет событий.")
        elif len(content) > 49_000_000:
            await call.message.answer("Файл слишком большой. Выберите меньший период.")
        else:
            file = BufferedInputFile(content, filename=f"events-{days}d.csv")
            await call.message.answer_document(file, protect_content=True)
        return
    try:
        await call.message.edit_text(await render(page, days), reply_markup=keyboard(page, days), parse_mode=None)
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message:
            raise
