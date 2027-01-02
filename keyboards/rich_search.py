"""Первые два шага личного поиска. Данные кнопок совместимы со старыми сообщениями."""
from aiogram.types import (
    InputRichBlockButtons, InputRichBlockParagraph, InputRichBlockSectionHeading,
    InputRichMessage, RichMessageButton, RichTextButton,
)

from keyboards.keyboards import FavCallback, ROUTES, TransportCallback


def _inline(text, data, style):
    return RichTextButton(button=RichMessageButton(text=text, callback_data=data, style=style))


def _choice(action, value, text, style="primary"):
    data = TransportCallback(action=action, value=value).pack()
    return RichMessageButton(text=text, callback_data=data, style=style)


_DURATIONS = {
    "30": "30 минут", "60": "1 час", "90": "90 минут",
    "360": "6 часов", "720": "12 часов", "1440": "24 часа",
}


def _cancel():
    return InputRichBlockParagraph(text=_inline("Отменить поиск", "route_cancel", "danger"))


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
    choices = [
        _choice("time", value, label, "success" if int(value) <= 90 else "primary")
        for value, label in _DURATIONS.items()
    ]
    blocks.extend([
        InputRichBlockButtons(buttons=choices[:3]),
        InputRichBlockButtons(buttons=choices[3:]),
        _cancel(),
    ])
    return InputRichMessage(blocks=blocks)


def route_screen(minutes):
    blocks = [
        InputRichBlockSectionHeading(text="Выбери маршрут", size=3),
        InputRichBlockParagraph(text=[
            "Показать рейсы на ", _inline(_DURATIONS[minutes] + " ▾", "route_back_time", "success"),
        ]),
    ]
    choices = [
        _choice("route", value, value) if value != "0" else _choice("route", "0", "Все", "success")
        for value in ROUTES
    ]
    for i in range(0, len(choices), 4):
        blocks.append(InputRichBlockButtons(buttons=choices[i:i + 4]))
    blocks.append(_cancel())
    return InputRichMessage(blocks=blocks)


def stations_unavailable(route):
    name = f"Маршрут №{route}" if route != "0" else "Все маршруты"
    return InputRichMessage(blocks=[
        InputRichBlockSectionHeading(text=name, size=3),
        InputRichBlockParagraph(text="Не удалось загрузить остановки ИжГЭТ."),
        InputRichBlockParagraph(text=[
            RichTextButton(button=_choice("route", route, "Повторить")),
            "  ", _inline("Другой маршрут", "route_back_route", "link"),
        ]),
        _cancel(),
    ])
