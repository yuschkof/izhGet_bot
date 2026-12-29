from datetime import datetime, timedelta

import pytest

import db.db as db
import reports
from handlers import stats


NOW = reports.TZ.localize(datetime(2026, 12, 29, 13, 0))
BASE = NOW.timestamp()


def event(step, action="cmd_new", actor="a", **fields):
    row = dict(id=step + 1, actor=actor, action=action, at=BASE + step, source="message",
               result="ok", trips=None, duration_ms=500, saved=None, choice=None, version="v1")
    row.update(fields)
    return row


def hit(step, actor="a", **fields):
    return event(step, "on_end_selected", actor, source="search", trips=3,
                 route=1, origin=23, destination=45, **fields)


def test_first_result_and_repeats():
    rows = [event(0), event(1, actor="b"), hit(2), event(3, "on_time_selected", "b"),
            hit(5, "b"), hit(7), hit(2000, minutes=60), event(2001, source="scheduler", trips=2)]
    groups = reports.sessions(rows)
    actions = [e for e in rows if e["session"]]
    report = reports.search_report(actions, groups)
    assert "Повторных ручных поисков с рейсами — 2" in report
    assert "Повторяли поиск — 1 чел." in report
    assert "Медиана до рейсов — 2.5 с" in report
    assert "За 1–2 шага · люди — 50.0%" in report


def test_periods_match_local_cutoff(tmp_db):
    start = NOW.date() - timedelta(days=6)
    assert "Нет данных за прошлый период" in reports.period_report(start, 7, NOW)
    for offset in (-14 * 86400, -7 * 86400 - 1, -7 * 86400 + 1, -120, -60):
        row = event(offset, actor=str(offset))
        row.pop("id")
        with db.connection_db() as conn:
            conn.execute("""INSERT INTO events(at,actor,action,source,version,result)
                          VALUES (:at,:actor,:action,:source,:version,:result)""", row)
            conn.commit()
    assert "Активные — 1 → 2" in reports.period_report(start, 7, NOW)


def test_versions_and_feature_counts():
    rows = [event(0), event(1, version="v2"), event(2, "on_pin", version="v2"),
            event(3, "on_pin", version="v2")]
    assert "две версии" in reports.version_report(rows[:1])[0]
    assert "Закрепить — 2 / 1" in reports.version_report(rows)
    assert "Закрепить — 2 / 1" in reports.feature_report(rows)
    assert "Закрепить — 2 / 1" not in reports.version_report(rows + [event(4)])


def test_midnight_empty_failure_and_fallback():
    midnight = reports.midnight(NOW.date())
    rows = [hit(i, result=result) for i, result in enumerate(["empty", "unavailable", "fallback"])]
    for i, e in enumerate(rows):
        e.update(at=midnight - 1 + i, trips=[0, None, 2][i])
    lines = reports.activity_chart(rows)
    assert next(s for s in lines if s.startswith("23 ")).endswith("1 / 1 / 0 / 0")
    assert next(s for s in lines if s.startswith("00 ")).endswith("2 / 0 / 1 / 1")


def test_subscription_modes_and_cancel():
    def setup(mode):
        return [event(0, "on_sub_ask"), event(1, "on_sub_mode", choice=mode),
                event(2, "on_sub_days", choice="all")]
    save = event(5, "on_sub_time_input", saved="subscription")
    groups = [setup("schedule") + [event(4, "on_sub_time_input", result="invalid"), save],
              setup("remind") + [event(3, "on_sub_lead", choice="10"), save],
              setup("remind") + [event(4, "on_sub_back"), save]]
    lines = reports.subscription_funnel(groups)
    assert "Задали за сколько напомнить — 1 из 2 для напоминаний" in lines
    assert "Сохранили — 2 · 66.7%" in lines


@pytest.mark.parametrize("days", [1, 7, 30])
async def test_empty_panel(tmp_db, days):
    buttons = stats.keyboard("home", days).inline_keyboard
    targets = {b.callback_data for row in buttons for b in row}
    for key in reports.PAGES:
        assert f"stat:{key}:{days}" in targets
        if key != "csv":
            assert 0 < len(await stats.render(key, days)) < 4096
