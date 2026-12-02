"""The day's Steam store readings: the store page of the games with a page and a Steam app whose
newest store reading is a week old, a SteamStoreReading row each - its reviews, price, Early
Access, release state and Metacritic score.

Meant for cron once a day. Each game is read about once a week: a run reads the games never read,
the most streamed first, then those read longest ago, at most a sixth of all their Steam apps, so
that a day missed is caught up within the week. Games that share an app are read together. It calls the store's endpoint one app at a time, at
PACE_SECONDS apart, since the store turns away a caller who asks too fast. The calls count
against the daily budget in apps.fetch.steam.
"""

import math
import time
from datetime import timedelta

import httpx
from django.db.models import F, OuterRef, Subquery
from django.utils import timezone

from apps.fetch.steam import CallBudget, by_app
from apps.jobs.recording import RecordedCommand
from apps.streams.models import Game, SteamStoreReading
from core.utils.steam_api_client import SteamApiClient, SteamRateLimited, store_facts_of

# A store page is read again once its newest reading is this old.
READ_EVERY = timedelta(days=7)
# A run reads at most this share of all the games' Steam apps: a little more than a day's worth.
DAILY_SHARE = 6

# One call every so many seconds: the store's users report it turning callers away from about
# 200 calls in 5 minutes, and this makes 150.
PACE_SECONDS = 2.0

# When the store turns a call away, the run waits this long and goes on; after MAX_RATE_LIMITED
# times, it stops and keeps what it has.
RATE_LIMIT_PAUSE_SECONDS = 300
MAX_RATE_LIMITED = 3

# Every so many apps, the rows read so far are saved and the counts too, for the admin.
SAVE_EVERY = 100


class Command(RecordedCommand):
    help = (
        "Reads the Steam store pages of the games with a page and a Steam app whose newest store reading"
        " is a week old: reviews, price, Early Access, release state and Metacritic score. Meant for cron"
        " once a day; each game is read about once a week."
    )

    def handle(self, *args, **options):
        today = timezone.now().date()
        newest = SteamStoreReading.objects.filter(game=OuterRef("pk")).order_by("-taken_on").values("taken_on")[:1]
        games = list(
            Game.objects
            .filter(page__isnull=False, steam_app_id__isnull=False)
            .annotate(last_read=Subquery(newest))
            .order_by(F("last_read").asc(nulls_first=True), "-page__streamers", "id")
            .values_list("id", "host_game_id", "steam_app_id", "last_read")
        )
        due = [game[:3] for game in games if game[3] is None or game[3] <= today - READ_EVERY]
        share = math.ceil(len({game[2] for game in games}) / DAILY_SHARE)
        apps = dict(list(by_app(due).items())[:share])
        self.count(games=len(games), due=len(due))
        self.stdout.write(
            f"Reading the store pages of {sum(map(len, apps.values())):,} games ({len(apps):,} Steam apps), of"
            f" {len(due):,} due and {len(games):,} with a Steam app."
        )

        budget = CallBudget(self.run)
        rows, rate_limited = [], 0
        with SteamApiClient() as client:
            for done, app_id in enumerate(apps, 1):
                if not budget.take():
                    self.count(not_read=len(apps) - done + 1)
                    self.stdout.write(self.style.WARNING("Stopped early: the daily call budget was spent."))
                    break
                started = time.monotonic()
                self.count(calls=1)
                try:
                    data = client.app_details(app_id)
                except SteamRateLimited:
                    rate_limited += 1
                    self.count(rate_limited=1)
                    if rate_limited >= MAX_RATE_LIMITED:
                        self.count(not_read=len(apps) - done)
                        self.stdout.write(self.style.WARNING("Stopped early: the store turned too many calls away."))
                        break
                    time.sleep(RATE_LIMIT_PAUSE_SECONDS)
                    continue
                except (httpx.HTTPError, ValueError):
                    self.count(errors=1)
                else:
                    if data is None:
                        self.count(not_on_store=1)
                    else:
                        facts = store_facts_of(data)
                        rows.extend(
                            SteamStoreReading(game_id=game_id, taken_on=today, app_id=app_id, **facts._asdict())
                            for game_id, _ in apps[app_id]
                        )
                if done % SAVE_EVERY == 0:
                    rows = self._save(rows)
                    budget.refresh()
                time.sleep(max(PACE_SECONDS - (time.monotonic() - started), 0))
        self._save(rows)

        counts = self.counts
        self.stdout.write(
            f"Read {counts['read']:,} games' store pages in {counts['calls']:,} calls. {counts['not_on_store']:,}"
            f" apps have no US store page; {counts['errors']:,} calls failed, {counts['rate_limited']:,} were"
            " turned away."
        )

    def _save(self, rows) -> list:
        """Write the rows read so far and the counts; what's left to write next: nothing."""
        if rows:
            SteamStoreReading.objects.bulk_create(rows, batch_size=1000, ignore_conflicts=True)
            self.count(read=len(rows))
        self.save_counts()
        return []
