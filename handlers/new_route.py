import re

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

import keyboards.keyboards as kb
from keyboards import rich_search, schedule
from keyboards.keyboards import TransportCallback, FavCallback
from request import Schedule, get_result, parser
import db.db as db
import metrics
from handlers.refresh import edit_if_changed, refresh

router = Router()

class RouteOrder(StatesGroup):
    waiting_for_time = State()
    waiting_for_route = State()
    waiting_for_start = State()
    waiting_for_end = State()

async def _get_flow_data(call: CallbackQuery, state: FSMContext, *keys):
    """Данные шага /new. FSM живёт в памяти и теряется при перезапуске бота —
    тогда кнопки старого сообщения сообщают об этом, а не падают с KeyError."""
    data = await state.get_data()
    if all(data.get(k) for k in keys):
        return data
    await state.clear()
    await call.answer()
    metrics.mark(result="stale")
    await edit_if_changed(call.message.edit_text(
        "⌛ Поиск устарел (бот перезапускался). Начните заново: /new", reply_markup=None
    ), result="stale")
    return None

async def _show_time(message, user_id, state, *, edit=False):
    if message.chat.type == "private":
        screen = rich_search.time_screen(db.recent_routes(user_id))
        if edit:
            await edit_if_changed(message.edit_text(rich_message=screen, parse_mode=None))
        else:
            await message.bot.send_rich_message(chat_id=message.chat.id, rich_message=screen)
    else:
        text = "Показать рейсы в ближайшие?"
        if edit:
            await edit_if_changed(message.edit_text(text, reply_markup=kb.get_time_keyboard()))
        else:
            await message.answer(text, reply_markup=kb.get_time_keyboard())
    await state.set_state(RouteOrder.waiting_for_time)


@router.message(Command("new"))
async def cmd_new(message: Message, state: FSMContext):
    await state.clear()
    await _show_time(message, message.from_user.id, state)


@router.callback_query(F.data == "route_cancel")
async def cancel_route_flow(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.delete()
    await call.answer("Отменено")
    await call.message.answer("Поиск расписания отменен.")

@router.callback_query(F.data == "route_back_time")
async def back_to_time(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await _show_time(call.message, call.from_user.id, state, edit=True)


@router.callback_query(F.data == "clear_recent", F.message.chat.type == "private")
async def clear_recent(call: CallbackQuery, state: FSMContext):
    db.clear_recent(call.from_user.id)
    await call.answer("Недавние маршруты удалены")
    await _show_time(call.message, call.from_user.id, state, edit=True)


@router.callback_query(FavCallback.filter(F.action == "recent"), F.message.chat.type == "private")
async def on_recent(call: CallbackQuery, callback_data: FavCallback, state: FSMContext):
    for r in db.recent_routes(call.from_user.id):
        if str(r["id"]) == callback_data.id:
            await state.clear()
            await _show_trip(call, r["route"], r["snt"], r["dsnt"], r["timeint"])
            return
    metrics.mark(result="stale")
    await call.answer("Список изменился. Выберите маршрут ещё раз.")
    await _show_time(call.message, call.from_user.id, state, edit=True)


async def _show_routes(call, state, minutes):
    await call.answer()
    if call.message.chat.type == "private":
        await edit_if_changed(call.message.edit_text(
            rich_message=rich_search.route_screen(minutes), parse_mode=None))
    else:
        await call.message.edit_text("Выберите маршрут:", reply_markup=kb.get_routes_keyboard())
    await state.set_state(RouteOrder.waiting_for_route)


@router.callback_query(F.data == "route_back_route")
async def back_to_route(call: CallbackQuery, state: FSMContext):
    data = await _get_flow_data(call, state, "timeint")
    if data:
        await _show_routes(call, state, data["timeint"])


@router.callback_query(F.data == "route_back_station")
async def back_to_station(call: CallbackQuery, state: FSMContext):
    data = await _get_flow_data(call, state, 'route')
    if data is None:
        return
    await call.answer()
    await _show_stations(call, state, data["route"])


async def _show_stations(call, state, route):
    await call.message.edit_text("⏳ Загружаю список остановок...", reply_markup=None)
    current_dt = parser._get_current_datetime()['date']
    stations = await parser.get_stations(route=route, dt=current_dt)
    if not stations:
        if call.message.chat.type == "private":
            await call.message.edit_text(rich_message=rich_search.stations_unavailable(route), parse_mode=None)
            await state.set_state(RouteOrder.waiting_for_route)
            return
        await call.message.edit_text("🚫 Не удалось загрузить остановки. Попробуйте позже.")
        await state.clear()
        return
    markup = kb.get_dynamic_stations_kb(stations, action='station')
    await call.message.edit_text("Выберите начальную остановку:", reply_markup=markup)
    await state.set_state(RouteOrder.waiting_for_start)

@router.callback_query(TransportCallback.filter(F.action == "time"))
async def on_time_selected(call: CallbackQuery, callback_data: TransportCallback, state: FSMContext):
    if callback_data.value not in kb.INTERVALS:
        await call.answer("Выберите интервал заново через /new")
        return
    metrics.transport(minutes=callback_data.value)
    await state.update_data(timeint=callback_data.value)
    await _show_routes(call, state, callback_data.value)


@router.callback_query(TransportCallback.filter(F.action == "route"))
async def on_route_selected(call: CallbackQuery, callback_data: TransportCallback, state: FSMContext):
    if not await _get_flow_data(call, state, "timeint"):
        return
    await call.answer()
    route = callback_data.value
    metrics.transport(route)
    await state.update_data(route=route)
    await _show_stations(call, state, route)


@router.callback_query(TransportCallback.filter(F.action == "station"))
async def on_start_selected(call: CallbackQuery, callback_data: TransportCallback, state: FSMContext):
    data = await _get_flow_data(call, state, 'route')
    if data is None:
        return
    snt = callback_data.value
    metrics.transport(data["route"], snt)
    await state.update_data(snt=snt)

    await call.message.edit_text("⏳ Загружаю конечные остановки...", reply_markup=None)
    current_dt = parser._get_current_datetime()['date']
    destinations = await parser.get_destinations(route=data['route'], dt=current_dt, stn=snt)
    if not destinations:
        await call.message.edit_text("🚫 Не удалось загрузить конечные остановки. Попробуйте позже.")
        await state.clear()
        return
    markup = kb.get_dynamic_stations_kb(destinations, action='dest_station')
    await call.message.edit_text("Выберите конечную остановку:", reply_markup=markup)
    await state.set_state(RouteOrder.waiting_for_end)

	
@router.callback_query(TransportCallback.filter(F.action == "dest_station"))
async def on_end_selected(call: CallbackQuery, callback_data: TransportCallback, state: FSMContext):
    dsnt = callback_data.value
    data = await _get_flow_data(call, state, 'timeint', 'route', 'snt')
    if data is None:
        return

    await call.message.edit_text("⏳ Получаю расписание...", reply_markup=None)
    
    trip = (data["route"], data["snt"], dsnt, data["timeint"])
    result = await get_result(route=trip[0], snt=trip[1], dsnt=trip[2], timeint=trip[3],
                              structured=call.message.chat.type == "private")
    await call.message.edit_text(
        rich_message=schedule.timetable(result, trip), parse_mode=None,
        reply_markup=schedule.actions(call.from_user.id, trip, compact=isinstance(result, Schedule))
    )
    await state.clear()


async def _show_trip(call, route, snt, dsnt, timeint):
    await refresh(call, route, snt, dsnt, timeint, interactive=call.message.chat.type == "private")


async def _trip(call, data):
    # У избранного в кнопке только id. Проверяем, что маршрут принадлежит пользователю.
    if data.isdecimal():
        fav = db.get_favorite(call.from_user.id, data)
        if fav:
            return fav[1:5]
    elif re.fullmatch(r"[0-9]{1,9}(_[0-9]{1,9}){3}", data):
        route, snt, dsnt, minutes = data.split("_")
        if minutes in kb.INTERVALS:
            return route, snt, dsnt, minutes
    metrics.mark(result="stale")
    await call.answer("Маршрут не найден. Начните заново через /new", show_alert=True)


@router.callback_query(FavCallback.filter(F.action == "refresh"))
async def on_refresh_schedule(call: CallbackQuery, callback_data: FavCallback):
    trip = await _trip(call, callback_data.id)
    if trip:
        await _show_trip(call, *trip)


@router.callback_query(FavCallback.filter(F.action == "reverse"))
async def on_reverse(call: CallbackQuery, callback_data: FavCallback):
    trip = await _trip(call, callback_data.id)
    if trip:
        route, snt, dsnt, minutes = trip
        await _show_trip(call, route, dsnt, snt, minutes)


@router.callback_query(FavCallback.filter(F.action.in_({"expand", "collapse"})), F.message.chat.type == "private")
async def toggle_intervals(call: CallbackQuery, callback_data: FavCallback):
    trip = await _trip(call, callback_data.id)
    if not trip:
        return
    if not schedule.has_controls(call.message):
        await call.answer("Откройте расписание заново через /new")
        return
    await call.answer()
    screen = schedule.toggle_intervals(call.message, trip, callback_data.action == "expand")
    await edit_if_changed(call.message.edit_text(
        rich_message=screen, parse_mode=None, reply_markup=call.message.reply_markup))


@router.callback_query(FavCallback.filter(F.action == "interval"))
async def on_interval(call: CallbackQuery, callback_data: FavCallback):
    trip = await _trip(call, callback_data.id)
    if trip:
        await call.answer()
        markup = kb.get_interval_kb(*trip, back_id=callback_data.id)
        await edit_if_changed(call.message.edit_reply_markup(reply_markup=markup))


@router.callback_query(FavCallback.filter(F.action == "change"))
async def on_change_interval(call: CallbackQuery, callback_data: FavCallback):
    trip = await _trip(call, callback_data.id)
    if trip:
        await _show_trip(call, *trip)


@router.callback_query(FavCallback.filter(F.action == "restore"))
async def on_restore(call: CallbackQuery, callback_data: FavCallback):
    trip = await _trip(call, callback_data.id)
    if not trip:
        return
    await call.answer()
    if callback_data.id.isdecimal():
        user_id, fav_id = call.from_user.id, callback_data.id
        markup = kb.get_delete_kb(fav_id, db.get_subscription(user_id, fav_id), db.is_pinned(user_id, fav_id))
    else:
        markup = kb.get_after_result_kb(*trip)
    await edit_if_changed(call.message.edit_reply_markup(reply_markup=markup))


@router.callback_query(FavCallback.filter(F.action == "add"))
async def on_add_favorite(call: CallbackQuery, callback_data: FavCallback):
    try:
        await call.answer("Сохраняю маршрут...", show_alert=False)
        route, snt, dsnt, timeint = callback_data.id.split('_') 
        metrics.transport(route, snt, dsnt, timeint)
        user_id = call.from_user.id
        current_dt = parser._get_current_datetime()['date']
        
        # Получаем названия с сайта
        stations = await parser.get_stations(route=route, dt=current_dt)
        destinations = await parser.get_destinations(route=route, dt=current_dt, stn=snt)
        
        snt_name = stations.get(snt, "Неизвестная остановка")
        dsnt_name = destinations.get(dsnt, "Неизвестная остановка")
        
        # === ФОРМИРУЕМ НАЗВАНИЕ КНОПКИ ===
        default_name = f"🚌 {route}: {snt_name} ➝ {dsnt_name}"
        
        # Функция теперь возвращает ID записи или None
        fav_id = db.add_favorite_route(user_id, route, snt, dsnt, timeint, custom_name=default_name)
        
        if fav_id is not None:
            metrics.mark(saved="favorite")
            # Получаем клавиатуру управления по ID
            markup = kb.get_delete_kb(fav_id, compact=schedule.has_controls(call.message))
            
            # Меняем только кнопки! Текст расписания не трогаем.
            await call.message.edit_reply_markup(reply_markup=markup)
            
            # Всплывающее уведомление об успехе
            await call.answer("✅ Маршрут сохранен!", show_alert=False)
        else:
            metrics.mark(result="duplicate")
            await call.answer("❌ Этот маршрут уже есть в избранном.", show_alert=True)
            
    except Exception as e:
        metrics.failure(e)
        await call.answer("🚫 Ошибка обработки данных", show_alert=True)