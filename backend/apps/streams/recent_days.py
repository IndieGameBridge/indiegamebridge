"""The days a streamer's recent numbers cover, on their profile and in the search alike: the UTC day
they're counted on and the 27 before it, each stream counted on the day it started. A profile's day
by day chart shows the same days, so its days add up to the numbers above it."""

from datetime import date, datetime, time, timedelta, timezone as dt_timezone

RECENT_DAYS = 28


def recent_days(now: datetime) -> tuple[date, date]:
    """The first and the last of the days counted at `now`: the last is now's own UTC day."""
    last = now.astimezone(dt_timezone.utc).date()
    return last - timedelta(days=RECENT_DAYS - 1), last


def recent_start(now: datetime) -> datetime:
    """When the first of those days began, at midnight UTC: a stream that started then or later counts."""
    first, _ = recent_days(now)
    return datetime.combine(first, time.min, tzinfo=dt_timezone.utc)
