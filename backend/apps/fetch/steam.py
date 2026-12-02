"""What the Steam jobs share: the games they read, and the daily budget of calls they keep to.

Valve's Steam Web API terms: "You are limited to one hundred thousand (100,000) calls to the Steam
Web API per day." read_steam_players makes nearly all the calls, one per game three times a day;
read_steam_store makes about one per game a week, to the store's own endpoint. Both count every
call in their JobRun's counts, and both stop once the calls of the last 24 hours, the two jobs'
together, reach DAILY_CALL_BUDGET: well below Valve's limit, so a run by hand or a bug can't
reach it. The admin's Steam calls page shows how close they are.
"""

import threading
from datetime import timedelta

from django.utils import timezone

from apps.jobs.models import JobRun
from apps.streams.models import Game

VALVE_DAILY_LIMIT = 100_000
DAILY_CALL_BUDGET = 80_000

PLAYERS_JOB = "read_steam_players"
STORE_JOB = "read_steam_store"
STEAM_JOBS = (PLAYERS_JOB, STORE_JOB)


def calls_since(since, exclude=None) -> int:
    """The calls the Steam jobs' runs started since then made, as far as they've saved their
    counts; less the run `exclude`, a JobRun."""
    runs = JobRun.objects.filter(job__in=STEAM_JOBS, started_at__gte=since)
    if exclude is not None:
        runs = runs.exclude(pk=exclude.pk)
    return sum(int(counts.get("calls", 0)) for counts in runs.values_list("counts", flat=True))


class CallBudget:
    """The calls a run may still make: DAILY_CALL_BUDGET, less the calls of the last 24 hours,
    the run's own included. Shared by the run's threads: take() before each call."""

    def __init__(self, run=None):
        self._run = run
        self._lock = threading.Lock()
        self.calls = 0
        self.others = 0
        self.refresh()

    def refresh(self):
        """Read the other runs' calls again: a run of the other job may be going at once."""
        others = calls_since(timezone.now() - timedelta(hours=24), exclude=self._run)
        with self._lock:
            self.others = others

    def take(self) -> bool:
        """Count one call, or say no once the budget is spent."""
        with self._lock:
            if self.others + self.calls >= DAILY_CALL_BUDGET:
                return False
            self.calls += 1
            return True


def steam_games() -> list[tuple[int, int, int]]:
    """The games with a page and a Steam app, the most streamed first: (game id, Twitch game id,
    Steam app id). Should a run stop early, the quiet games are the ones it leaves unread."""
    return list(
        Game.objects
        .filter(page__isnull=False, steam_app_id__isnull=False)
        .order_by("-page__streamers", "id")
        .values_list("id", "host_game_id", "steam_app_id")
    )


def by_app(games) -> dict[int, list[tuple[int, int]]]:
    """The games grouped by Steam app, in the order given: two games can share one app, as two
    Twitch categories of one game do, and one call serves both."""
    apps = {}
    for game_id, host_game_id, app_id in games:
        apps.setdefault(app_id, []).append((game_id, host_game_id))
    return apps
