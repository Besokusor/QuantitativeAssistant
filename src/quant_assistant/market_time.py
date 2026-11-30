"""Shanghai market time shared by daily screens and their data caches."""

from datetime import date, datetime, timedelta, timezone


SHANGHAI = timezone(timedelta(hours=8))


def shanghai_today() -> date:
    return datetime.now(SHANGHAI).date()
