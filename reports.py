"""Отчёты по календарным дням Ижевска. Чтение и расчёты запускаются вне event loop."""
import csv
import io
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from statistics import mean
import pytz

import db.db as db

TZ = pytz.timezone("Europe/Samara")
PAGES = {
    "home": "📊 Обзор", "users": "👥 Пользователи", "funnel": "📉 Воронка",
    "paths": "🔀 Пути", "routes": "🚋 Маршруты", "stops": "🚏 Остановки",
    "favorites": "⭐ Избранное", "alerts": "🔔 Уведомления", "activity": "🕐 Активность",
    "retention": "🔄 Возвраты", "errors": "⚠️ Ошибки", "speed": "⚡ Скорость",
    "days": "📅 По дням", "csv": "📥 CSV",
}

ACTION_NAMES = {
    "on_pin": "Закрепить", "on_unpin": "Открепить",
    "on_rename_ask": "Переименовать", "on_new_name_input": "Ввод названия",
    "on_rename_cancel": "Отмена переименования", "on_favorite_delete": "Удалить маршрут",
    "on_back_to_favorites": "Назад в избранное", "on_ignore_callback": "Кнопка-заглушка",
    "on_support_message": "Обращение", "cancel_support": "Отмена обращения",
    "cancel_support_callback": "Отмена обращения кнопкой",
    "on_sub_ask": "Подписка", "on_sub_edit": "Изменить подписку",
    "on_sub_mode": "Режим подписки", "on_sub_days": "Дни подписки",
    "on_sub_lead": "За сколько напомнить", "on_sub_time_input": "Время подписки",
    "on_sub_delete": "Удалить подписку", "on_sub_back": "Назад в подписке",
    "on_chosen_inline_result": "Выбор в чате", "on_inline_refresh": "Обновить в чате",
    "unhandled_callback_query": "Неизвестная кнопка",
    "on_time_selected": "Интервал", "on_route_selected": "Маршрут",
    "on_start_selected": "Откуда", "on_end_selected": "Куда",
    "on_refresh_schedule": "Обновить", "on_add_favorite": "В избранное",
    "on_favorite_click": "Из избранного", "on_pinned_button": "Из закреплённых",
    "on_unknown_message": "Неизвестное сообщение", "cancel_route_flow": "Отмена поиска",
    "back_to_time": "Назад к интервалу", "back_to_route": "Назад к маршруту",
    "back_to_station": "Назад к остановке", "inline_search": "Поиск в чате",
}


def action_name(action):
    if action.startswith("cmd_"):
        return "/" + action[4:]
    return ACTION_NAMES.get(action, action)


def midnight(day):
    return TZ.localize(datetime.combine(day, time.min)).timestamp()


def percent(n, total):
    return f"{n / total:.1%}" if total else "—"


def top(values, limit=10):
    return [f"{value} — {n}" for value, n in Counter(values).most_common(limit)] or ["Нет данных"]


def load_events(start):
    with db.connection_db() as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            "SELECT * FROM events WHERE at >= ? ORDER BY at, id", (midnight(start),)
        )]


def sessions(events):
    """Границы считаем внутри периода. Пауза более 30 минут начинает новую сессию."""
    groups = defaultdict(list)
    last = {}
    for e in events:
        e.update(session=None, previous=None, gap_s=None)
        if e["source"] in ("scheduler", "membership"):
            continue
        prev = last.get(e["actor"])
        if prev and e["at"] - prev["at"] <= 1800:
            e.update(session=prev["session"], previous=prev["action"],
                     gap_s=round(e["at"] - prev["at"], 2))
        else:
            e["session"] = e["id"]
        groups[e["session"]].append(e)
        last[e["actor"]] = e
    return list(groups.values())


def export(events):
    out = io.StringIO()
    if not events:
        return b""
    writer = csv.DictWriter(out, fieldnames=[*events[0], "local_time"], delimiter=";")
    writer.writeheader()
    for e in events:
        writer.writerow(dict(e, local_time=datetime.fromtimestamp(e["at"], TZ).isoformat()))
    return out.getvalue().encode("utf-8-sig")


def shown(e):
    return e["trips"] is not None and e["trips"] > 0 and e["result"] in ("ok", "fallback")


def funnel(groups):
    # Один поиск от /new до следующего /new, отмены или конца сессии.
    steps = ["cmd_new", "on_time_selected", "on_route_selected", "on_start_selected", "on_end_selected"]
    labels = ["Поиск", "Интервал", "Маршрут", "Откуда", "Куда", "Есть рейсы", "В избранное", "Подписка"]
    counts = [0] * len(labels)
    for group in groups:
        route = None
        stage = 0
        for e in group:
            if e["action"] in ("cmd_new", "cancel_route_flow"):
                stage = 0
                route = None
            if e["result"] in ("error", "stale", "invalid"):
                continue
            if stage < len(steps) and e["action"] == steps[stage]:
                counts[stage] += 1
                stage += 1
            selected = (e["route"], e["origin"], e["destination"], e["minutes"])
            if stage == 5 and e["action"] == "on_end_selected":
                route = selected
            if stage == 5 and route == selected and shown(e) and e["source"] in ("search", "refresh"):
                counts[5] += 1
                stage = 6
            if stage == 6 and e["saved"] == "favorite" and route == selected:
                counts[6] += 1
                stage = 7
            if stage == 7 and e["saved"] == "subscription" and route == selected:
                counts[7] += 1
                stage = 8
    return ["От начала поиска, в одной сессии"] + [
        f"{label} — {n} · {percent(n, counts[0])}" for label, n in zip(labels, counts)
    ] + [f"Без выбора конечной — {percent(counts[0] - counts[4], counts[0])}"]


def retention(today, days):
    # Для каждого Dn берём только полностью завершившиеся дни возврата.
    visits = defaultdict(set)
    joined = {}
    with db.connection_db() as conn:
        for actor, at, new in conn.execute("""
            SELECT actor, at, new_user FROM events
            WHERE at >= ? AND source NOT IN ('scheduler', 'membership')
        """, (midnight(today - timedelta(days=days + 30)),)):
            day = datetime.fromtimestamp(at, TZ).date()
            visits[actor].add(day)
            if new:
                joined[actor] = day

    lines = ["Возврат точно на N-й день после регистрации.",
             f"Дни возврата — последние {days} полных суток."]
    for n in (1, 7, 30):
        due = [day + timedelta(days=n) in visits[actor] for actor, day in joined.items()
               if n < (today - day).days <= n + days]
        lines.append(f"D{n} — {sum(due)}/{len(due)} · {percent(sum(due), len(due))}")
    return lines


LABELS = {
    "ok": "успех", "empty": "пусто", "fallback": "резерв", "unavailable": "нет данных",
    "error": "ошибка", "stale": "устарело", "invalid": "некорректный ввод",
    "unhandled": "без обработчика", "duplicate": "повтор", "limit": "лимит",
    "favorites": "Избранное", "pinned": "Закреплённые", "search": "Поиск",
    "inline": "В чате", "refresh": "Обновление", "callback_query": "Другие кнопки",
    "schedule": "Расписание", "remind": "Напоминание", "reminder": "Напоминание",
    "plan": "Предупреждение", "sent": "отправлено", "failed": "ошибка",
    "weekdays": "Будни", "weekends": "Выходные", "all": "Ежедневно",
}


def label(value):
    return LABELS.get(value, value)


def report(page, days):
    today = datetime.now(TZ).date()
    start = today - timedelta(days=days - 1)
    if page == "retention":
        return retention(today, days)
    if page == "days":
        return ["Запросы · люди · новые · непонятные сообщения"] + [
            f"{date}   {uses} · {dau} · {new} · {unknown}"
            for date, uses, unknown, new, dau in db.get_statistics()
            if datetime.strptime(date, "%d.%m.%Y").date() >= start
        ]
    events = load_events(start)
    groups = sessions(events)
    if page == "csv":
        return export(events)
    actions = [e for e in events if e["session"]]
    counts = Counter(e["action"] for e in actions)
    if page == "home":
        return home_report(actions, groups, start, today, counts)
    if page == "users":
        return users_report(actions, events, today)
    if page == "funnel":
        return funnel(groups)
    if page == "paths":
        return paths_report(actions, groups)
    queries = [e for e in actions if e["destination"] is not None
               and e["action"] not in ("on_add_favorite", "on_sub_time_input")]
    if page == "routes":
        return ["Запросы расписания", *top(e["route"] or "Все" for e in queries),
                "", "Интервал, мин", *top(e["minutes"] for e in queries),
                "", "Откуда открыли", *top(label(e["source"]) for e in queries)]
    if page == "stops":
        with db.connection_db() as conn:
            names = dict(conn.execute("SELECT code, name FROM station_names"))
        return ["Начальные", *top(names.get(e["origin"], e["origin"]) for e in queries),
                "", "Конечные", *top(names.get(e["destination"], e["destination"]) for e in queries)]
    if page == "favorites":
        return [f"Сохранено — {sum(e['saved'] == 'favorite' for e in actions)}",
                f"Открыто из списка — {counts['on_favorite_click']}",
                f"Из закреплённых — {counts['on_pinned_button']}",
                f"Удалений — {counts['on_favorite_delete']}", "",
                "Сохранённые маршруты", *top(e["route"] or "Все" for e in actions if e["saved"] == "favorite")]
    if page == "alerts":
        return [f"Настроено или изменено — {sum(e['saved'] == 'subscription' for e in actions)}",
                "Выбор режима, дней и минут до выхода",
                *top(label(e["choice"]) for e in actions if e["choice"] and not e["saved"]),
                "", "Доставка уведомлений", *top(f"{label(e['action'])} · {label(e['delivery'])}" for e in events if e["delivery"])]
    if page == "activity":
        return activity_report(actions, groups)
    if page == "errors":
        return [f"Устаревшие кнопки — {sum(e['result'] == 'stale' for e in actions)}",
                f"Без обработчика — {sum(e['result'] == 'unhandled' for e in actions)}",
                f"Расписание без рейсов — {sum(e['trips'] == 0 for e in queries)}",
                f"Запасные ответы — {sum(e['result'] == 'fallback' for e in actions)}",
                "", "Ошибки, включая планировщик",
                *top(code for e in events for code in (e["error"], e["site_error"]) if code)]
    if page == "speed":
        requests = sum(e["requests"] for e in events)
        elapsed = sum(e["site_ms"] for e in events)
        return [f"Среднее время обработки — {mean(e['duration_ms'] for e in actions):.0f} мс" if actions else "Нет действий",
                f"Обращения к сайту — {requests}",
                f"Средний ответ ИжГЭТ — {elapsed / requests:.0f} мс" if requests else "Нет запросов",
                f"Из кеша — {sum(e['cache_hits'] for e in events)}", "",
                "Версии · число событий", *top(e["version"] for e in events)]


def activity_report(actions, groups):
    if not groups:
        return ["Нет данных"]
    first = {}
    delays = []
    for e in actions:
        if e["action"] == "cmd_start" and e["actor"] not in first:
            first[e["actor"]] = e["at"]
        if shown(e) and first.get(e["actor"]) is not None:
            delays.append(e["at"] - first[e["actor"]] + e["duration_ms"] / 1000)
            first[e["actor"]] = None
    back = sum(e["action"].startswith(("back_to_", "on_back_to_", "on_sub_back")) for e in actions)
    return [f"Средняя сессия — {mean(g[-1]['at'] - g[0]['at'] for g in groups):.0f} с",
            f"Действий за сессию — {len(actions) / len(groups):.1f}",
            f"От /start до рейсов — {mean(delays):.0f} с" if delays else "От /start до рейсов — нет данных",
            f"Назад — {back}",
            f"Повтор шага подряд — {sum(e['previous'] == e['action'] for e in actions)}",
            "", "Часы пик · Ижевск", *top(datetime.fromtimestamp(e["at"], TZ).strftime("%H:00") for e in actions)]


def paths_report(actions, groups):
    pairs = [f"{action_name(e['previous'])} → {action_name(e['action'])}"
             for e in actions if e["previous"]]
    lines = ["Переходы · пауза до 30 мин", *top(pairs)]
    if groups:
        last = max(groups, key=lambda g: g[-1]["at"])
        lines += ["", "Последняя сессия · до 15 последних шагов"]
        for e in last[-15:]:
            stamp = datetime.fromtimestamp(e["at"], TZ)
            lines.append(f"{stamp:%H:%M:%S}  {action_name(e['action'])} · {label(e['result'])}")
    return lines


def users_report(actions, events, today):
    lines = [f"Новых за период — {sum(e['new_user'] for e in actions)}"]
    with db.connection_db() as conn:
        for n, name in ((1, "DAU"), (7, "WAU"), (30, "MAU")):
            count = conn.execute("""SELECT COUNT(DISTINCT actor) FROM events
                WHERE at >= ? AND source NOT IN ('membership','scheduler')""",
                (midnight(today - timedelta(days=n - 1)),)).fetchone()[0]
            lines.append(f"{name} — {count}")
    status = {e["actor"]: e["action"] for e in events if e["source"] == "membership"}
    blocked = sum(value == "blocked" for value in status.values())
    lines += [f"Блокировки за период без последующей разблокировки — {blocked}",
              f"Доля от всех зарегистрированных — {percent(blocked, db.get_users_count())}"]
    return lines


def home_report(actions, groups, start, today, counts):
    users = {e["actor"] for e in actions}
    return [f"Пользователей всего — {db.get_users_count()}",
            f"Сохранённых маршрутов — {db.get_favorites_count()}",
            f"Активных подписок — {db.get_subscriptions_count()}",
            "", f"За период · {start:%d.%m} – {today:%d.%m}",
            f"Активных — {len(users)} · сессий — {len(groups)}",
            f"Действий — {len(actions)} · показов с рейсами — {sum(map(shown, actions))}",
            "", "Частые действия · раз / человек"] + [
                f"{action_name(a)} — {n} / {len({e['actor'] for e in actions if e['action'] == a})}"
                for a, n in counts.most_common(10)]
