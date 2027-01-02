"""Интерактивное расписание для личных чатов."""
from aiogram.types import (
    InputRichBlockButtons, InputRichBlockParagraph, InputRichBlockSectionHeading,
    InputRichBlockTable, InputRichMessage, RichBlockTableCell, RichMessageButton,
    RichTextButton,
)

import db.db as db
from keyboards import keyboards as kb
from keyboards.rich_search import _DURATIONS, _inline
from request import Schedule


def _cell(value, header=False):
    return RichBlockTableCell(text=value, align="center", valign="middle", is_header=header)


def _action(name, trip):
    return kb.FavCallback(action=name, id=kb.make_fav_add_data(*trip)).pack()


def _controls(trip, expanded=False):
    minutes = str(trip[-1])
    return InputRichBlockParagraph(text=[
        _inline(_DURATIONS.get(minutes, f"{minutes} мин") + (" ▴" if expanded else " ▾"),
                _action("collapse" if expanded else "expand", trip), "success"),
        "  ", _inline("⇄ Обратно", _action("reverse", trip), "primary"),
        "  ", _inline("Обновить", _action("refresh", trip), "link"),
    ])


def _heading(trip):
    route, origin, destination, _ = trip
    with db.connection_db() as conn:
        names = dict(conn.execute("SELECT CAST(code AS TEXT), name FROM station_names WHERE code IN (?, ?)",
                                  (origin, destination)))
    if origin in names and destination in names:
        return f"{names[origin]} → {names[destination]}"
    return "Все маршруты" if route == "0" else f"Маршрут №{route}"


def timetable(result, trip):
    if not isinstance(result, Schedule):
        return InputRichMessage(html=result)
    heading, _, stamp = result.heading.partition(" по состоянию на ")
    if heading.startswith('Рейсы от "') and heading.endswith('"') and '" до "' in heading:
        heading = heading.removeprefix('Рейсы от "').removesuffix('"').replace('" до "', ' → ')
    blocks = [
        InputRichBlockSectionHeading(text=heading or _heading(trip), size=3),
        _controls(trip),
    ]
    for warning in (result.warning, result.notice):
        if warning:
            blocks.append(InputRichBlockParagraph(text="⚠️ " + warning))
    if result.trips:
        rows = [[_cell(label, True) for label in ("№", "Отправление", "Прибытие")]]
        rows.extend([_cell(d.route), _cell(d.departure), _cell(d.arrival)] for d in result.trips)
        blocks.append(InputRichBlockTable(cells=rows, is_compact=True, is_striped=True, is_bordered=True))
    else:
        text = ["Нет рейсов за выбранное время."]
        longer = next((m for m in _DURATIONS if int(m) > int(trip[-1])), None)
        if longer:
            text += [" Показать на ", _inline(_DURATIONS[longer], _action("change", (*trip[:3], longer)), "primary")]
        blocks.append(InputRichBlockParagraph(text=text))
    blocks.append(InputRichBlockParagraph(text="Время Ижевска" + (" · " + stamp if stamp else "")))
    return InputRichMessage(blocks=blocks)


def has_controls(message):
    rich = getattr(message, "rich_message", None)
    if not rich or len(rich.blocks) < 2:
        return False
    text = getattr(rich.blocks[1], "text", None)
    return isinstance(text, list) and any(isinstance(item, RichTextButton) and
            (item.button.callback_data or "").startswith(("fav:expand:", "fav:collapse:")) for item in text)


def toggle_intervals(message, trip, expanded):
    # Кнопки меняются на месте. Таблица и отметка времени остаются прежними.
    blocks = [block.model_dump(mode="json", exclude_none=True) for block in message.rich_message.blocks]
    blocks[1] = _controls(trip, expanded)
    while len(blocks) > 2 and blocks[2]["type"] == "buttons":
        blocks.pop(2)
    if expanded:
        choices = [
            RichMessageButton(text=("✓ " if m == trip[-1] else "") + label,
                              style="success" if m == trip[-1] else "primary",
                              callback_data=_action("change", (*trip[:3], m)))
            for m, label in _DURATIONS.items()
        ]
        blocks[2:2] = [InputRichBlockButtons(buttons=choices[:3]), InputRichBlockButtons(buttons=choices[3:])]
    return InputRichMessage(blocks=blocks)


def actions(user_id, trip, *, compact):
    if compact:
        fav_id = next((f[0] for f in db.get_favorite_routes(user_id) if tuple(f[1:5]) == tuple(trip)), None)
        if fav_id:
            return kb.get_delete_kb(fav_id, db.get_subscription(user_id, fav_id),
                                    db.is_pinned(user_id, fav_id), compact=True)
    return kb.get_after_result_kb(*trip, compact=compact)
