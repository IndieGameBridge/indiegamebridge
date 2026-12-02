"""One Steam reading: how many people play each game with a page and a Steam app on Steam now,
with its streams and viewers on Twitch at the same moment, a SteamReading row per game.

Meant for cron a few minutes past 03:00, 11:00 and 19:00 UTC, the middle of the evening in the
Americas, in Asia & Oceania and in Europe & Africa. It pairs Steam's numbers with the Twitch fetch
that started at the hour, waiting for it to finish if it's still running, and reads Steam right
after, a few calls at a time. A game Steam keeps no count for, or whose call fails, has no row in
that reading. The calls count against the daily budget in apps.fetch.steam.
"""

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import httpx
from django.core.management.base import CommandError
from django.db import connection
from django.utils import timezone

from apps.fetch.models import FetchRun
from apps.fetch.steam import CallBudget, by_app, steam_games
from apps.jobs.recording import RecordedCommand
from apps.streams.models import SteamReading
from core.utils.admin_charts import moment_text
from core.utils.steam_api_client import SteamApiClient, SteamRateLimited

# Calls at once. A call takes about 0.1 to 0.25 seconds, so a reading of 7,000 apps takes a few
# minutes rather than a quarter of an hour.
WORKERS = 4

# The reading pairs with the newest Twitch fetch if it started at most this long ago, waiting at
# most FETCH_WAIT for it to finish, and looking again every FETCH_POLL_SECONDS.
FETCH_MAX_AGE = timedelta(minutes=30)
FETCH_WAIT = timedelta(minutes=20)
FETCH_POLL_SECONDS = 15

# A call Steam turns away waits this long and tries once more; after MAX_RATE_LIMITED such calls,
# the run stops and keeps what it has.
RATE_LIMIT_PAUSE_SECONDS = 30
MAX_RATE_LIMITED = 20

# Every so many apps, the rows read so far are saved and the counts too, for the admin.
SAVE_EVERY = 500

# What a call can come back with besides a count. None is Steam keeping no count for the app.
ERROR, RATE_LIMITED, NOT_READ = "error", "rate_limited", "not_read"

# Each game's streams and viewers in the fetch: its live streams' newest snapshot from it. A
# stream polled again by the next fetch since has its snapshot from this one second to last, and
# one first seen by the next fetch has none from this one.
TWITCH_SQL = """
    WITH seen AS (
        SELECT CASE WHEN (snapshots -> -1 ->> 't')::bigint <= %(until)s THEN snapshots -> -1
                    ELSE snapshots -> -2 END AS snapshot
        FROM streams_stream
        WHERE status = 'live' AND finished_at >= %(started_at)s
    )
    SELECT (snapshot ->> 'g')::bigint, count(*), sum((snapshot ->> 'v')::bigint)
    FROM seen
    WHERE (snapshot ->> 't')::bigint BETWEEN %(since)s AND %(until)s
    GROUP BY 1
"""


class Command(RecordedCommand):
    help = (
        "Takes a Steam reading: the Steam players of every game with a page and a Steam app, with its"
        " Twitch streams and viewers in the Twitch fetch just before. Meant for cron a few minutes past 03:00,"
        " 11:00 and 19:00 UTC; it waits for that hour's fetch to finish."
    )

    def handle(self, *args, **options):
        fetch = self._fetch_to_pair_with()
        twitch = self._twitch_numbers(fetch)
        games = steam_games()
        apps = by_app(games)
        self.count(games=len(games))
        self.stdout.write(
            f"Reading the Steam players of {len(games):,} games ({len(apps):,} Steam apps), paired with the"
            f" Twitch fetch of {moment_text(fetch.started_at)}: {sum(streams for streams, _ in twitch.values()):,}"
            " streams live."
        )

        self._budget = CallBudget(self.run)
        self._stop = threading.Event()
        self._local = threading.local()
        self._lock = threading.Lock()
        self._clients, self._rate_limited = [], 0
        taken_at = timezone.now()
        rows = []
        try:
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                for done, (app_id, result, calls) in enumerate(pool.map(self._read_app, apps), 1):
                    self.count(calls=calls)
                    if isinstance(result, int):
                        for game_id, host_game_id in apps[app_id]:
                            streams, viewers = twitch.get(host_game_id, (0, 0))
                            rows.append(SteamReading(
                                game_id=game_id, taken_at=taken_at, app_id=app_id,
                                steam_players=result, twitch_streams=streams, twitch_viewers=viewers,
                            ))
                    elif result is None:
                        self.count(no_count=1)
                    elif result == ERROR:
                        self.count(errors=1)
                    elif result == RATE_LIMITED:
                        self.count(rate_limited=1)
                    else:
                        self.count(not_read=1)
                    if done % SAVE_EVERY == 0:
                        rows = self._save(rows)
                        self._budget.refresh()
        finally:
            self._save(rows)
            for client in self._clients:
                client.close()

        self._report(len(apps))

    def _fetch_to_pair_with(self) -> FetchRun:
        """The newest Twitch fetch, once it has finished: the one this hour's cron line follows."""
        give_up_at = time.monotonic() + FETCH_WAIT.total_seconds()
        while True:
            fetch = FetchRun.objects.order_by("-started_at").first()
            if fetch is None or timezone.now() - fetch.started_at > FETCH_MAX_AGE:
                raise CommandError(
                    f"No Twitch fetch started in the last {FETCH_MAX_AGE.seconds // 60} minutes to pair the Steam"
                    " reading with, so none was taken."
                )
            if fetch.finished_at is not None:
                return fetch
            if time.monotonic() >= give_up_at:
                raise CommandError(
                    f"The Twitch fetch of {moment_text(fetch.started_at)} was still running after"
                    f" {FETCH_WAIT.seconds // 60} minutes, so no Steam reading was taken."
                )
            time.sleep(FETCH_POLL_SECONDS)

    @staticmethod
    def _twitch_numbers(fetch: FetchRun) -> dict[int, tuple[int, int]]:
        """Each Twitch game's live streams and their viewers in the fetch, by Twitch game id."""
        with connection.cursor() as cursor:
            cursor.execute(TWITCH_SQL, {
                "started_at": fetch.started_at,
                "since": math.floor(fetch.started_at.timestamp()),
                "until": math.ceil(fetch.finished_at.timestamp()),
            })
            return {game: (streams, viewers) for game, streams, viewers in cursor.fetchall()}

    def _client(self) -> SteamApiClient:
        """The calling thread's own client."""
        client = getattr(self._local, "client", None)
        if client is None:
            client = self._local.client = SteamApiClient()
            with self._lock:
                self._clients.append(client)
        return client

    def _read_app(self, app_id) -> tuple[int, int | str | None, int]:
        """One app's players now, in a pool thread: (app id, what came back, calls made). A call
        Steam turns away is tried once more after a pause; the run stops once the budget is spent
        or MAX_RATE_LIMITED apps were turned away twice."""
        calls = 0
        while True:
            if self._stop.is_set():
                return app_id, NOT_READ, calls
            if not self._budget.take():
                self._stop.set()
                return app_id, NOT_READ, calls
            calls += 1
            try:
                return app_id, self._client().current_players(app_id), calls
            except SteamRateLimited:
                if calls == 1:
                    time.sleep(RATE_LIMIT_PAUSE_SECONDS)
                    continue
                with self._lock:
                    self._rate_limited += 1
                    if self._rate_limited >= MAX_RATE_LIMITED:
                        self._stop.set()
                return app_id, RATE_LIMITED, calls
            except (httpx.HTTPError, ValueError):
                return app_id, ERROR, calls

    def _save(self, rows) -> list:
        """Write the rows read so far and the counts; what's left to write next: nothing."""
        if rows:
            SteamReading.objects.bulk_create(rows, batch_size=2000, ignore_conflicts=True)
            self.count(read=len(rows))
        self.save_counts()
        return []

    def _report(self, apps):
        counts = self.counts
        self.stdout.write(
            f"Read {counts['read']:,} of {counts['games']:,} games in {counts['calls']:,} calls."
            f" Steam keeps no count for {counts['no_count']:,} apps; {counts['errors']:,} calls failed,"
            f" {counts['rate_limited']:,} were turned away."
        )
        if counts["not_read"]:
            reason = (
                "too many calls were turned away" if counts["rate_limited"] >= MAX_RATE_LIMITED
                else "the daily call budget was spent"
            )
            self.stdout.write(self.style.WARNING(
                f"Stopped early, {reason}: {counts['not_read']:,} of {apps:,} apps left unread."
            ))
