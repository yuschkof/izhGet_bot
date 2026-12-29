"""Одна запись на действие. ContextVar разделяет одновременные запросы aiogram."""
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import db.db as db

_current = ContextVar("event", default=None)
_key = (os.getenv("ANALYTICS_KEY") or os.getenv("BOT_TOKEN") or secrets.token_hex()).encode()


def build_id():
    # В Docker нет .git. Если не задан SHA, используем отпечаток исходников.
    version = os.getenv("BOT_VERSION", "")
    if re.fullmatch("[a-fA-F0-9]{7,40}", version):
        return version[:12]
    digest = hashlib.sha256()
    root = Path(__file__).parent
    for pattern in ("*.py", "handlers/*.py", "db/*.py", "keyboards/*.py"):
        for path in sorted(root.glob(pattern)):
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


VERSION = build_id()


def mark(**fields):
    event = _current.get()
    if event is not None:
        event.update(fields)


def transport(route=None, origin=None, destination=None, minutes=None):
    # Только числовые коды. Не копируем callback, содержимое FSM или сообщения.
    for field, value in (("route", route), ("origin", origin),
                         ("destination", destination), ("minutes", minutes)):
        if re.fullmatch(r"[0-9]{1,9}", str(value)):
            mark(**{field: int(value)})


def failure(exc):
    mark(result="error", error=type(exc).__name__)


@contextmanager
def track(user_id, action, source, new_user=False):
    actor = hmac.digest(_key, f"usage:{user_id}".encode(), "sha256").hex()[:24]
    event = dict(at=time.time(), actor=actor, action=action, source=source,
                 version=VERSION, new_user=new_user, result="ok")
    token = _current.set(event)
    start = time.monotonic()
    try:
        yield event
    except Exception as exc:
        failure(exc)
        raise
    finally:
        _current.reset(token)
        event["duration_ms"] = round((time.monotonic() - start) * 1000)
        try:
            db.save_event(event)
        except sqlite3.Error:
            logging.warning("Не удалось записать событие аналитики")


def cache_hit():
    return bool((_current.get() or {}).get("cache_hits"))


def site_request(elapsed, error=None, cached=False):
    event = _current.get()
    if event is None:
        return
    if cached:
        event["cache_hits"] = event.get("cache_hits", 0) + 1
    else:
        event["requests"] = event.get("requests", 0) + 1
        event["site_ms"] = event.get("site_ms", 0) + round(elapsed * 1000)
    if error:
        mark(site_error=error)


def timetable(departures):
    if departures is None:
        mark(result="unavailable")
    else:
        mark(trips=len(departures), result="ok" if departures else "empty")


def remember_stations(stations):
    if _current.get() is not None:
        try:
            db.remember_stations(stations)
        except sqlite3.Error:
            logging.warning("Не удалось обновить справочник остановок")
