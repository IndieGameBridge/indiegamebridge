"""Tests for read_steam_store: each game's Steam store page, read about once a week."""

from contextlib import nullcontext
from datetime import timedelta
from io import StringIO
from unittest import mock

import httpx
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.jobs.models import JobRun
from apps.streams.models import Game, GamePage, SteamStoreReading
from core.utils.steam_api_client import SteamRateLimited

COMMAND = "apps.fetch.management.commands.read_steam_store"

STARDEW = {
    "is_free": False,
    "price_overview": {"initial": 1499, "final": 1499, "discount_percent": 0},
    "recommendations": {"total": 909135},
    "metacritic": {"score": 89},
    "release_date": {"coming_soon": False},
    "genres": [{"id": "23", "description": "Indie"}],
}


class ReadSteamStoreTests(TestCase):
    def setUp(self):
        self.today = timezone.now().date()
        # What the store answers for each app: its data, None, an exception, or a list of them in turn.
        self.answers = {}
        self.calls = []
        self.next_id = 0

    def _game(self, app_id, streamers=10, read_days_ago=None):
        self.next_id += 1
        game = Game.objects.create(
            host_game_id=500 + self.next_id, host_name=f"Game {self.next_id}", category=Game.Category.ISGAME,
            steam_app_id=app_id,
        )
        GamePage.objects.create(game=game, slug=f"game-{self.next_id}", streamers=streamers)
        if read_days_ago is not None:
            SteamStoreReading.objects.create(
                game=game, taken_on=self.today - timedelta(days=read_days_ago), app_id=app_id,
            )
        return game

    def _answer(self, app_id):
        self.calls.append(app_id)
        answer = self.answers.get(app_id, STARDEW)
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def _run(self, **settings):
        client = mock.MagicMock()
        client.__enter__.return_value = client
        client.app_details.side_effect = self._answer
        out = StringIO()
        with mock.patch(f"{COMMAND}.SteamApiClient", return_value=client), \
                mock.patch(f"{COMMAND}.time.sleep") as self.sleep, \
                mock.patch.multiple(COMMAND, **settings) if settings else nullcontext():
            call_command("read_steam_store", stdout=out)
        return out.getvalue()

    @staticmethod
    def _counts():
        return JobRun.objects.filter(job="read_steam_store").latest("started_at").counts

    def _read_today(self):
        return list(
            SteamStoreReading.objects.filter(taken_on=self.today).order_by("game_id").values_list("game_id", flat=True)
        )

    def test_reads_the_never_read_first_then_the_oldest_a_sixth_at_most(self):
        never = self._game(100, streamers=1)
        oldest = self._game(200, streamers=100, read_days_ago=10)
        self._game(300, streamers=200, read_days_ago=7)
        for app in (400, 500, 600, 700):
            self._game(app, read_days_ago=3)

        self._run()

        # 7 apps: a sixth of them is 2, of the 3 due.
        self.assertEqual(self.calls, [100, 200])
        self.assertEqual(self._read_today(), [never.id, oldest.id])
        self.assertEqual(self._counts(), {"games": 7, "due": 3, "calls": 2, "read": 2})

    def test_the_most_streamed_first_among_the_never_read(self):
        for app, streamers in ((100, 5), (200, 50), (300, 20)):
            self._game(app, streamers=streamers)

        self._run(DAILY_SHARE=1)

        self.assertEqual(self.calls, [200, 300, 100])

    def test_keeps_the_store_facts(self):
        game = self._game(413150)

        self._run()

        reading = SteamStoreReading.objects.get()
        self.assertEqual(
            (reading.game_id, reading.taken_on, reading.app_id, reading.reviews, reading.price_cents,
             reading.discount_percent, reading.is_free, reading.early_access, reading.coming_soon, reading.metacritic),
            (game.id, self.today, 413150, 909135, 1499, 0, False, False, False, 89),
        )

    def test_two_games_of_one_app_share_a_call(self):
        first, second = self._game(100, streamers=20), self._game(100, streamers=10)

        self._run()

        self.assertEqual(self.calls, [100])
        self.assertEqual(self._read_today(), [first.id, second.id])

    def test_an_app_with_no_store_page_or_a_failed_call_has_no_row(self):
        self._game(100), self._game(200)
        read = self._game(300)
        self.answers = {100: None, 200: httpx.ReadTimeout("slow")}

        out = self._run(DAILY_SHARE=1)

        self.assertEqual(self._read_today(), [read.id])
        self.assertEqual(self._counts(), {"games": 3, "due": 3, "calls": 3, "read": 1, "not_on_store": 1, "errors": 1})
        self.assertIn("1 apps have no US store page; 1 calls failed, 0 were turned away.", out)

    def test_paces_its_calls(self):
        self._game(100), self._game(200)

        self._run(DAILY_SHARE=1)

        self.assertEqual(self.sleep.call_count, 2)
        for call in self.sleep.call_args_list:
            self.assertTrue(1.5 < call.args[0] <= 2.0)

    def test_stops_after_three_calls_turned_away(self):
        for app in (100, 200, 300, 400, 500):
            self._game(app)
            self.answers[app] = SteamRateLimited("403")

        out = self._run(DAILY_SHARE=1)

        self.assertEqual(self.calls, [100, 200, 300])
        self.assertEqual(self._counts(), {"games": 5, "due": 5, "calls": 3, "rate_limited": 3, "not_read": 2})
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [300, 300])
        self.assertIn("Stopped early: the store turned too many calls away.", out)

    def test_stops_once_the_daily_budget_is_spent(self):
        JobRun.objects.create(job="read_steam_players", started_at=timezone.now() - timedelta(hours=2),
                              counts={"calls": 79_999})
        self._game(100, streamers=20), self._game(200), self._game(300)

        out = self._run(DAILY_SHARE=1)

        self.assertEqual(self.calls, [100])
        self.assertEqual(self._counts(), {"games": 3, "due": 3, "calls": 1, "read": 1, "not_read": 2})
        self.assertIn("Stopped early: the daily call budget was spent.", out)

    def test_nothing_due(self):
        self._game(100, read_days_ago=1)

        out = self._run()

        self.assertEqual(self.calls, [])
        self.assertIn("Reading the store pages of 0 games (0 Steam apps), of 0 due and 1 with a Steam app.", out)
