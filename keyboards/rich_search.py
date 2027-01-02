"""Первые два шага личного поиска. Данные кнопок совместимы со старыми сообщениями."""
from aiogram.types import (
    InputRichBlockButtons, InputRichBlockParagraph, InputRichBlockSectionHeading,
    InputRichMessage, RichMessageButton, RichTextButton,
)

from keyboards.keyboards import FavCallback, INTERVALS, ROUTES, TransportCallback


def _inline(text, data, style):
    return RichTextButton(button=RichMessageButton(text=text, callback_data=data, style=style))


def _choice(action, value, text, style="primary"):
    data = TransportCallback(action=action, value=value).pack()
    return RichMessageButton(text=text, callback_data=data, style=style)


def _cancel():
    return RichMessageButton(text="Отменить поиск", callback_data="route_cancel", style="danger")


def time_screen(recent):
    blocks = []
    if recent:
        blocks.append(InputRichBlockSectionHeading(text="Недавние поездки", size=3))
        for trip in recent:
            number = "Все" if trip["route"] == "0" else "№" + trip["route"]
            data = FavCallback(action="recent", id=str(trip["id"])).pack()
            blocks.append(InputRichBlockParagraph(text=[
                _inline(number, data, "success"), f'  {trip["origin"]} → {trip["destination"]}',
            ]))
        blocks.append(InputRichBlockParagraph(text=_inline("Очистить историю", "clear_recent", "link")))
    blocks.append(InputRichBlockSectionHeading(text="Поиск рейсов", size=3))
    blocks.append(InputRichBlockParagraph(text=[
        "На ближайшие ",
        RichTextButton(button=_choice("time", "30", "30 минут", "success")),
        " или ",
        RichTextButton(button=_choice("time", "60", "час", "success")),
    ]))
    blocks.append(InputRichBlockParagraph(text="На более долгий срок"))
    blocks.append(InputRichBlockButtons(buttons=[
        _choice("time", value, text) for value, text in INTERVALS.items() if value not in ("30", "60")
    ]))
    blocks.append(InputRichBlockButtons(buttons=[_cancel()]))
    return InputRichMessage(blocks=blocks)


def route_screen(minutes):
    blocks = [
        InputRichBlockSectionHeading(text="Выбери маршрут", size=3),
        InputRichBlockParagraph(text=[
            f"Интервал {INTERVALS[minutes]}  ", _inline("Изменить", "route_back_time", "link"),
        ]),
    ]
    choices = [_choice("route", value, value) for value in ROUTES if value != "0"]
    for i in range(0, len(choices), 4):
        blocks.append(InputRichBlockButtons(buttons=choices[i:i + 4]))
    blocks.append(InputRichBlockParagraph(text=[
        "Подойдёт любой? ", RichTextButton(button=_choice("route", "0", "Все маршруты", "success")),
    ]))
    blocks.append(InputRichBlockButtons(buttons=[_cancel()]))
    return InputRichMessage(blocks=blocks)
