"""Минутный планировщик подписок: расписание в заданное время и «напомни, когда выходить»."""
import asyncio
import html
import logging
from datetime import datetime, timedelta

import pytz
from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import InputRichMessage

import db.db as db
import metrics
import keyboards.keyboards as kb
import reminders
from request import parser, get_result

logger = logging.getLogger(__name__)

TZ = pytz.timezone('Europe/Samara')
# Сколько подписок обрабатываем одновременно (каждая — запрос к сайту ИжГЭТ)
CONCURRENCY = 5
# Если планировщик отстал (сон ноутбука, долгая пауза), догоняем не больше стольких минут
MAX_CATCH_UP = timedelta(minutes=10)


# Общий лимит на все одновременно идущие минуты (при догоне их может быть несколько)
_semaphore = asyncio.Semaphore(CONCURRENCY)
# Подписки, которые планируются прямо сейчас: параллельная минута не должна повторно ходить на сайт
# (помечает и снимает пометку process_minute)
_planning: set[int] = set()


async def _run_limited(items, worker, action):
    """worker(item) для каждого элемента, не больше CONCURRENCY одновременно; ошибки — в лог."""
    async def one(item):
        async with _semaphore:
            try:
                with metrics.track(item[1], action, "scheduler"):
                    await worker(item)
            except Exception:
                logger.warning("Ошибка обработки подписки %s", action)

    await asyncio.gather(*(one(item) for item in items))


async def _send(bot: Bot, user_id: int, html_text: str, markup):
    metrics.mark(delivery="failed")
    try:
        await bot.send_rich_message(chat_id=user_id, rich_message=InputRichMessage(html=html_text), reply_markup=markup)
    except TelegramForbiddenError as exc:
        if "blocked by the user" in exc.message.lower():
            db.pause_blocked(user_id)
        raise
    metrics.mark(delivery="sent")


async def _send_schedule(bot: Bot, sub):
    _, user_id, fav_id, _ = sub
    fav = db.get_favorite(user_id, fav_id)
    if not fav:
        metrics.mark(delivery="skipped")
        return
    _, route, snt, dsnt, timeint, custom_name = fav
    html_text = await get_result(timeint=timeint, snt=snt, dsnt=dsnt, route=route)
    # За время запроса к сайту пользователь мог отключить подписку.
    current = db.get_subscription(user_id, fav_id)
    if not current or current[0] != sub[0] or not current[4] or current[5] != "schedule":
        metrics.mark(delivery="skipped")
        return
    name = html.escape(reminders.route_name(custom_name, route))
    await _send(bot, user_id, f"🔔 <b>{name}</b><br><br>{html_text}", kb.get_donate_kb())


async def _plan_reminder(bot: Bot, sub, now: str, today):
    sub_id, user_id, fav_id, notify_time, _, lead_min = sub
    fav = db.get_favorite(user_id, fav_id)
    if not fav:
        metrics.mark(delivery="skipped")
        return
    _, route, snt, dsnt, _, custom_name = fav
    metrics.transport(route, snt, dsnt)
    day = today.isoformat()
    departures = await parser.get_departures(route, snt, dsnt, today.strftime('%d.%m.%Y'),
                                             notify_time, reminders.PLAN_WINDOW_MIN)
    metrics.timetable(departures)
    current = db.get_subscription(user_id, fav_id)
    if current != (sub_id, user_id, fav_id, notify_time, 1, "remind", sub[4], lead_min):
        metrics.mark(delivery="skipped")
        return
    if departures is None:
        # Сайт не ответил — следующая минута попробует снова; к моменту «цель − N» сдаёмся и предупреждаем
        give_up_at = reminders.fire_time(notify_time, lead_min)
        if reminders.to_minutes(now) >= reminders.to_minutes(give_up_at):
            if db.add_run(sub_id, user_id, day, now, None, None, None, 'skipped'):
                name = reminders.route_name(custom_name, route)
                await _send(bot, user_id, reminders.site_error_text(name), kb.get_reminder_kb(fav_id))
        return

    first, following = reminders.pick_trips(departures, notify_time)
    if first:
        db.add_run(sub_id, user_id, day, reminders.fire_time(first.departure, lead_min),
                   first.departure, first.route, following.departure if following else None, 'planned')
    else:
        db.add_run(sub_id, user_id, day, reminders.fire_time(notify_time, lead_min), None, None, None, 'planned')


async def _send_reminder(bot: Bot, run, now: str):
    run_id, user_id, fire_at, dep_time, route, next_dep, fav_id, notify_time = run
    action = reminders.run_action(now, fire_at, dep_time, target=notify_time)
    if action == 'wait':
        return
    # Захват до отправки: параллельный проход (догон минут) не отправит второй раз,
    # а ошибка Telegram не приведёт к повтору каждую минуту
    if action == "skip":
        if db.claim_run(run_id, "skipped"):
            metrics.mark(delivery="skipped")
        return
    if not db.claim_run(run_id, "sending"):
        return
    fav = db.get_favorite(user_id, fav_id)
    if not fav:
        db.finish_run(run_id, "skipped")
        metrics.mark(delivery="skipped")
        return
    name = reminders.route_name(fav[5], fav[1])
    if dep_time:
        text = reminders.reminder_text(name, route, dep_time, next_dep, now)
    else:
        text = reminders.no_trips_text(name, notify_time)
    try:
        await _send(bot, user_id, text, kb.get_reminder_kb(fav_id))
    except Exception:
        db.finish_run(run_id, "failed")
        raise
    db.finish_run(run_id, "sent")


async def process_minute(bot: Bot, moment: datetime, send_due: bool = True):
    """Всё, что нужно сделать в минуту moment (aware datetime в TZ).

    send_due=False — для догоняемых минут: напоминания отправляет только проход текущей минуты,
    иначе устаревшее «сейчас» дало бы неверное «через N мин»."""
    now = moment.strftime('%H:%M')
    today = moment.date()
    day = today.isoformat()

    schedule_subs = [s for s in db.get_due_schedule_subscriptions(now) if reminders.day_matches(s[3], today)]

    db.cleanup_runs((today - timedelta(days=2)).isoformat())
    remind_subs = [s for s in db.get_remind_subscriptions()
                   if reminders.day_matches(s[4], today)
                   and reminders.should_plan(now, s[3])
                   and s[0] not in _planning
                   and db.get_run(s[0], day) is None]

    # Уже наступившие напоминания уходят сразу, не дожидаясь (возможно медленного) планирования
    if send_due:
        await _run_limited(db.get_due_runs(day, now), lambda r: _send_reminder(bot, r, now), "reminder")

    planning_ids = [s[0] for s in remind_subs]
    _planning.update(planning_ids)
    try:
        await asyncio.gather(
            _run_limited(schedule_subs, lambda s: _send_schedule(bot, s), "schedule"),
            _run_limited(remind_subs, lambda s: _plan_reminder(bot, s, now, today), "plan"),
        )
    finally:
        _planning.difference_update(planning_ids)
    # После планирования: напоминание, чей момент наступил только сейчас, уходит в ту же минуту
    # (повторная отправка исключена: claim_run)
    if send_due:
        await _run_limited(db.get_due_runs(day, now), lambda r: _send_reminder(bot, r, now), "reminder")


def _missed_minutes(last_minute: datetime, now_minute: datetime) -> list:
    """Минуты после last_minute до now_minute включительно, самая новая первой (не больше MAX_CATCH_UP).

    Новая минута идёт первой: только она отправляет напоминания и держит подписку в _planning,
    поэтому старая минута со своим «сейчас» не должна перехватить планирование раньше неё."""
    if now_minute - last_minute > MAX_CATCH_UP:
        logger.warning("Планировщик подписок отстал, пропускаю минуты до %s", now_minute - MAX_CATCH_UP)
        last_minute = now_minute - MAX_CATCH_UP
    minutes = []
    minute = now_minute
    while minute > last_minute:
        minutes.append(minute)
        minute -= timedelta(minutes=1)
    return minutes


def _log_task_error(task: asyncio.Task):
    if not task.cancelled() and task.exception():
        logger.error("Ошибка обработки минуты", exc_info=task.exception())


async def run(bot: Bot):
    """Раз в минуту запускает process_minute.

    Обработка идёт в фоне, поэтому медленный сайт ИжГЭТ не задерживает следующую минуту.
    Минуты, пропущенные из-за задержек, догоняются (но не больше MAX_CATCH_UP).
    """
    running = set()  # держим ссылки на задачи, чтобы их не собрал GC
    last_minute = datetime.now(TZ).replace(second=0, microsecond=0) - timedelta(minutes=1)
    while True:
        try:
            now_minute = datetime.now(TZ).replace(second=0, microsecond=0)
            for minute in _missed_minutes(last_minute, now_minute):
                task = asyncio.create_task(process_minute(bot, minute, send_due=(minute == now_minute)))
                running.add(task)
                task.add_done_callback(_log_task_error)
                task.add_done_callback(running.discard)
            last_minute = max(last_minute, now_minute)
        except Exception:
            logger.exception("Ошибка в планировщике подписок")
        await asyncio.sleep(10)
