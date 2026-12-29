"""Отчёты по календарным дням Ижевска. Чтение и расчёты запускаются вне event loop."""
import csv
import io
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from itertools import groupby
from statistics import mean, median
import pytz

import db.db as db

TZ = pytz.timezone("Europe/Samara")
PAGES = {
    "home": "📊 Обзор", "users": "👥 Пользователи", "funnel": "📉 Воронка",
    "paths": "🔀 Пути", "routes": "🚋 Маршруты", "stops": "🚏 Остановки",
    "favorites": "⭐ Избранное", "alerts": "🔔 Уведомления", "activity": "🕐 Активность",
    "retention": "🔄 Возвраты", "errors": "⚠️ Ошибки", "speed": "⚡ Скорость",
    "compare": "📊 Сравнение", "chart": "📈 Часы и дни",
    "search": "🔎 Поиск", "setup": "🔔 Настройка",
    "features": "🧩 Функции", "versions": "🆚 Версии",
    "days": "📅 По дням", "csv": "📥 CSV",
}

ACTION_NAMES = {
    "paused_alerts": "Настройка паузы",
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
    "on_recent": "Из недавних", "clear_recent": "Очистить недавние", "on_reverse": "Обратно",
    "on_interval": "Выбор интервала", "on_change_interval": "Смена интервала",
    "on_restore": "Назад к расписанию",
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
    "unchanged": "без изменений", "skipped": "пропуск",
    "ok": "успех", "empty": "пусто", "fallback": "резерв", "unavailable": "нет данных",
    "error": "ошибка", "stale": "устарело", "invalid": "некорректный ввод",
    "unhandled": "без обработчика", "duplicate": "повтор", "limit": "лимит",
    "favorites": "Избранное", "pinned": "Закреплённые", "search": "Поиск",
    "recent": "Недавние", "reverse": "Обратно", "interval": "Смена интервала",
    "inline": "В чате", "refresh": "Обновление", "callback_query": "Другие кнопки",
    "schedule": "Расписание", "remind": "Напоминание", "reminder": "Напоминание",
    "plan": "Предупреждение", "sent": "отправлено", "failed": "ошибка",
    "weekdays": "Будни", "weekends": "Выходные", "all": "Ежедневно",
}


def label(value):
    return LABELS.get(value, value)


def report(page, days):
    now = datetime.now(TZ)
    today = now.date()
    start = today - timedelta(days=days - 1)
    if page == "compare":
        return period_report(start, days, now)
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
    if page == "chart":
        return activity_chart(actions)
    if page == "search":
        return search_report(actions, groups)
    if page == "setup":
        return subscription_funnel(groups)
    if page == "versions":
        return version_report(actions)
    if page == "features":
        return feature_report(actions)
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
        total, active, missing = db.subscription_counts()
        delivery = Counter(e["delivery"] for e in events if e["source"] == "scheduler")
        sent, failed = delivery["sent"], delivery["failed"]
        return [f"Всего подписок — {total} · активных с маршрутом — {active}",
                f"Без маршрута — {missing} · на паузе с маршрутом — {total - active - missing}",
                f"Успешность отправок — {percent(sent, sent + failed)} ({sent}/{sent + failed})",
                f"Пропущено — {delivery['skipped']}",
                f"Настроено или изменено — {sum(e['saved'] == 'subscription' for e in actions)}",
                "Выбор режима, дней и минут до выхода",
                *top(label(e["choice"]) for e in actions if e["choice"] and not e["saved"]),
                "", "Доставка уведомлений", *top(f"{label(e['action'])} · {label(e['delivery'])}" for e in events if e["delivery"])]
    if page == "activity":
        return activity_report(actions, groups)
    if page == "errors":
        return [f"Обновлений без изменений — {sum(e['result'] == 'unchanged' for e in actions)}",
                f"Устаревшие кнопки — {sum(e['result'] == 'stale' for e in actions)}",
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


def first_results(groups):
    """Один результат на сессию. Время включает обработку последнего действия."""
    for group in groups:
        for step, event in enumerate(group, 1):
            if shown(event):
                elapsed = event["at"] - group[0]["at"] + (event["duration_ms"] or 0) / 1000
                yield group[0]["action"], step, elapsed, event["actor"]
                break


def overview(actions, groups):
    results = list(first_results(groups))
    people = {e["actor"] for e in actions}
    fast = {actor for _, step, _, actor in results if step <= 2}
    latency = f"{median(r[2] for r in results):.1f} с" if results else "—"
    return [
        ("Активные", len(people)), ("Сессии", len(groups)),
        ("Сессии с рейсами", percent(len(results), len(groups))),
        ("Медиана до рейсов", latency),
        ("За 1–2 шага · люди", percent(len(fast), len(people))),
        ("Ошибки на действие", percent(sum(e["result"] == "error" for e in actions), len(actions))),
    ]


def summarize(events):
    groups = sessions(events)
    return overview([e for e in events if e["session"]], groups)


def compare(before, after):
    return [f"{name} — {old} → {new}" for (name, old), (_, new) in zip(before, after)]


def period_summary(start, end):
    # Для 30-дневного сравнения не держим в памяти два полных журнала.
    with db.connection_db() as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT id, at, actor, action, source, result, trips, duration_ms FROM events
            WHERE at >= ? AND at < ? ORDER BY at, id
        """, (midnight(start), end))
        events = [dict(row) for row in rows]
    return summarize(events)


def period_report(start, days, now):
    # У предыдущего периода последний день обрезаем в то же местное время.
    delta = timedelta(days=days)
    previous = start - delta
    cutoff = (now - delta).timestamp()
    with db.connection_db() as conn:
        first = conn.execute("SELECT MIN(at) FROM events").fetchone()[0]
    lines = [f"{previous:%d.%m}–{(start - timedelta(days=1)):%d.%m} → {start:%d.%m}–{now:%d.%m}",
             f"Оба периода до {now:%H:%M} последнего дня"]
    if first is None or first >= cutoff:
        return lines + ["Нет данных за прошлый период"]
    if first > midnight(previous):
        lines.append("⚠️ История за прошлый период неполная")
    return lines + compare(period_summary(previous, cutoff), period_summary(start, now.timestamp()))


def version_report(actions):
    # Сравниваем два соседних запуска разных версий, в том числе при откате.
    runs = [list(run) for _, run in groupby(actions, key=lambda e: e["version"])]
    if len(runs) < 2:
        return ["Для сравнения нужны две версии в выбранном периоде"]
    old, new = runs[-2:]
    lines = ["Последняя смена версии · до → после"]
    for run in (old, new):
        start = datetime.fromtimestamp(run[0]["at"], TZ)
        end = datetime.fromtimestamp(run[-1]["at"], TZ)
        lines.append(f"{run[0]['version']} · {start:%d.%m %H:%M}–{end:%d.%m %H:%M}")
    known = {e["action"] for e in old}
    return lines + compare(summarize(old), summarize(new)) + ["", "Действия, встреченные только после обновления",
        *feature_report([e for e in new if e["action"] not in known])]


def feature_report(actions):
    people = defaultdict(set)
    counts = Counter()
    for e in actions:
        people[e["action"]].add(e["actor"])
        counts[e["action"]] += 1
    if not actions:
        return ["Нет данных"]
    return ["Действие · раз / человек"] + [
        f"{action_name(key)[:42]} — {count} / {len(people[key])}" for key, count in counts.most_common(50)
    ]


def search_report(actions, groups):
    seen = set()
    repeats = Counter()
    for e in actions:
        if e["source"] != "search" or not shown(e):
            continue
        key = (e["actor"], e["route"], e["origin"], e["destination"])
        if None in key:
            continue
        if key in seen:
            repeats[e["actor"]] += 1
        seen.add(key)
    lines = [f"Повторных ручных поисков с рейсами — {sum(repeats.values())}",
             f"Повторяли поиск — {len(repeats)} чел.", "Тот же маршрут и остановки, любой интервал",
             "", "От начала сессии", *[f"{name} — {value}" for name, value in overview(actions, groups)],
             "", "Первый шаг · медиана до рейсов / сессий с рейсами"]
    times = defaultdict(list)
    for action, _, delay, _ in first_results(groups):
        times[action].append(delay)
    return lines + [f"{action_name(key)} — {median(values):.1f} с / {len(values)}"
                    for key, values in sorted(times.items(), key=lambda pair: -len(pair[1]))[:10]]


def activity_chart(actions):
    hours, weekdays = Counter(), Counter()
    responses = defaultdict(Counter)
    for e in actions:
        local = datetime.fromtimestamp(e["at"], TZ)
        hours[local.hour] += 1
        weekdays[local.weekday()] += 1
        if e["trips"] is not None or e["result"] == "unavailable":
            responses[local.hour][e["result"]] += 1

    def bar(value, counts):
        return "▰" * max(1, round(8 * value / max(counts.values()))) if value else "·"

    lines = ["Действия по дням недели · сумма за период"]
    for i, name in enumerate("Пн Вт Ср Чт Пт Сб Вс".split()):
        lines.append(f"{name} {bar(weekdays[i], weekdays)} {weekdays[i]}")
    lines += ["", "Ижевск · час и действия", "Справа — запросы / пусто / сбой источника / резерв"]
    for hour in range(24):
        r = responses[hour]
        lines.append(f"{hour:02} {bar(hours[hour], hours)} {hours[hour]} · "
                     f"{sum(r.values())} / {r['empty']} / {r['unavailable']} / {r['fallback']}")
    return lines


def subscription_funnel(groups):
    counts = Counter()
    for group in groups:
        stage = 0
        remind = False
        for e in group:
            action = e["action"]
            if action in ("on_sub_back", "on_sub_delete", "cmd_new", "cmd_favorites", "cmd_start"):
                stage = 0
            if e["result"] in ("error", "stale", "invalid") and not e["saved"]:
                continue
            if action in ("on_sub_ask", "on_sub_edit"):
                if action == "on_sub_ask" or not stage:
                    counts["open"] += 1
                stage = 1
            elif stage == 1 and action == "on_sub_mode" and e["choice"]:
                counts["mode"] += 1
                remind = e["choice"] == "remind"
                stage = 2
            elif stage == 2 and action == "on_sub_days" and e["choice"]:
                counts["days"] += 1
                counts["remind"] += remind
                stage = 3 if remind else 4
            elif stage == 3 and action == "on_sub_lead" and e["choice"]:
                counts["lead"] += 1
                stage = 4
            elif stage == 4 and e["saved"] == "subscription":
                counts["saved"] += 1
                stage = 0
    return ["В одной сессии, включая редактирование",
            f"Открыли подписку — {counts['open']}", f"Выбрали режим — {counts['mode']}",
            f"Выбрали дни — {counts['days']}",
            f"Задали за сколько напомнить — {counts['lead']} из {counts['remind']} для напоминаний",
            f"Сохранили — {counts['saved']} · {percent(counts['saved'], counts['open'])}"]
