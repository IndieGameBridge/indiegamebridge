"""Tests for read_steam_players: each game's Steam players, paired with its Twitch streams and
viewers in the Twitch fetch just before, and the daily budget of Steam calls."""

from contextlib import nullcontext
from datetime import timedelta
from io import StringIO
from unittest import mock

import httpx
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from apps.fetch.models import FetchRun
from apps.fetch.steam import CallBudget, calls_since
from apps.jobs.models import JobRun
from apps.streams.models import Game, GamePage, SteamReading, Stream, StreamerProfile
from core.utils.steam_api_client import SteamRateLimited

COMMAND = "apps.fetch.management.commands.read_steam_players"


class SteamReadingTestCase(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.fetch = FetchRun.objects.create(
            started_at=self.now - timedelta(minutes=5), finished_at=self.now - timedelta(minutes=2),
            status=FetchRun.Status.SUCCEEDED,
        )
        # What Steam answers for each app: a count, None, an exception, or a list of them in turn.
        self.answers = {}
        self.calls = []
        self.next_id = 0

    def _id(self):
        self.next_id += 1
        return self.next_id

    def _game(self, app_id, streamers=10):
        number = self._id()
        game = Game.objects.create(
            host_game_id=500 + number, host_name=f"Game {number}", category=Game.Category.ISGAME, steam_app_id=app_id,
        )
        GamePage.objects.create(game=game, slug=f"game-{number}", streamers=streamers)
        return game

    def _in_fetch(self):
        return int(self.fetch.started_at.timestamp()) + 60

    def _after_fetch(self):
        return int(self.fetch.finished_at.timestamp()) + 600

    def _live(self, *snapshots, finished_at=None, status=Stream.Status.LIVE):
        """A stream with these snapshots, each (game, viewers, unix time)."""
        number = self._id()
        profile = StreamerProfile.objects.create(
            host=StreamerProfile.Host.TWITCH, host_user_id=number, host_login=f"login{number}",
            host_display_name=f"Display{number}",
        )
        Stream.objects.create(
            streamer_profile=profile, host_stream_id=number, status=status, language="en",
            started_at=self.now - timedelta(hours=1), finished_at=finished_at or self.fetch.finished_at,
            snapshots=[{"g": game.host_game_id, "v": viewers, "t": at} for game, viewers, at in snapshots],
        )

    def _answer(self, app_id):
        self.calls.append(app_id)
        answer = self.answers.get(app_id, 0)
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def _run(self, **settings):
        """Run the command against the fake Steam, with any of its settings changed."""
        client = mock.MagicMock()
        client.current_players.side_effect = self._answer
        out = StringIO()
        with mock.patch(f"{COMMAND}.SteamApiClient", return_value=client), \
                mock.patch(f"{COMMAND}.time.sleep") as self.sleep, \
                mock.patch.multiple(COMMAND, **settings) if settings else nullcontext():
            call_command("read_steam_players", stdout=out)
        return out.getvalue()

    @staticmethod
    def _rows():
        return {
            reading.game_id: (reading.app_id, reading.steam_players, reading.twitch_streams, reading.twitch_viewers)
            for reading in SteamReading.objects.all()
        }

    @staticmethod
    def _counts():
        return JobRun.objects.filter(job="read_steam_players").latest("started_at").counts


class ReadSteamPlayersTests(SteamReadingTestCase):
    def test_pairs_each_games_steam_players_with_its_twitch_numbers(self):
        busy, quiet = self._game(100, streamers=50), self._game(200, streamers=5)
        self._live((busy, 10, self._in_fetch()))
        self._live((busy, 5, self._in_fetch()))
        self.answers = {100: 1234, 200: 7}

        out = self._run()

        self.assertEqual(self._rows(), {busy.id: (100, 1234, 2, 15), quiet.id: (200, 7, 0, 0)})
        self.assertEqual(SteamReading.objects.values("taken_at").distinct().count(), 1)
        self.assertEqual(self._counts(), {"games": 2, "calls": 2, "read": 2})
        self.assertIn("Read 2 of 2 games in 2 calls.", out)

    def test_counts_each_stream_by_its_snapshot_from_the_fetch(self):
        game, other = self._game(100), self._game(200)
        # Polled again by the next fetch since, on another game by then: it counts for this one.
        self._live((game, 10, self._in_fetch()), (other, 20, self._after_fetch()))
        # First seen by the next fetch.
        self._live((game, 99, self._after_fetch()))
        # Last seen by the fetch before.
        self._live((game, 50, self._in_fetch() - 3600), finished_at=self.fetch.started_at - timedelta(minutes=50))
        # Ended and approved since.
        self._live((game, 70, self._in_fetch()), status=Stream.Status.APPROVED)
        self.answers = {100: 5, 200: 6}

        self._run()

        self.assertEqual(self._rows(), {game.id: (100, 5, 1, 10), other.id: (200, 6, 0, 0)})

    def test_two_games_of_one_app_share_a_call(self):
        first, second = self._game(100, streamers=20), self._game(100, streamers=10)
        self._live((second, 4, self._in_fetch()))
        self.answers = {100: 300}

        self._run()

        self.assertEqual(self.calls, [100])
        self.assertEqual(self._rows(), {first.id: (100, 300, 0, 0), second.id: (100, 300, 1, 4)})

    def test_an_app_without_a_count_or_a_failed_call_has_no_row(self):
        self._game(100), self._game(200)
        read = self._game(300)
        self.answers = {100: None, 200: httpx.ConnectError("down"), 300: 0}

        out = self._run()

        self.assertEqual(self._rows(), {read.id: (300, 0, 0, 0)})
        self.assertEqual(self._counts(), {"games": 3, "calls": 3, "read": 1, "no_count": 1, "errors": 1})
        self.assertIn("Steam keeps no count for 1 apps; 1 calls failed, 0 were turned away.", out)

    def test_a_call_turned_away_waits_and_tries_once_more(self):
        again, twice = self._game(100, streamers=20), self._game(200, streamers=10)
        self.answers = {100: [SteamRateLimited("429"), 42], 200: [SteamRateLimited("429"), SteamRateLimited("429")]}

        self._run()

        self.assertEqual(self._rows(), {again.id: (100, 42, 0, 0)})
        self.assertEqual(self._counts(), {"games": 2, "calls": 4, "read": 1, "rate_limited": 1})
        self.sleep.assert_called_with(30)

    def test_stops_after_too_many_apps_turned_away(self):
        for app in (100, 200, 300, 400, 500):
            self._game(app)
            self.answers[app] = [SteamRateLimited("429"), SteamRateLimited("429")]

        out = self._run(WORKERS=1, MAX_RATE_LIMITED=2)

        self.assertEqual(self.calls, [100, 100, 200, 200])
        self.assertEqual(self._counts(), {"games": 5, "calls": 4, "rate_limited": 2, "not_read": 3})
        self.assertIn("Stopped early, too many calls were turned away: 3 of 5 apps left unread.", out)

    def test_stops_once_the_daily_budget_is_spent(self):
        JobRun.objects.create(job="read_steam_store", started_at=self.now - timedelta(hours=1), counts={"calls": 79_998})
        JobRun.objects.create(job="read_steam_players", started_at=self.now - timedelta(hours=25), counts={"calls": 80_000})
        games = [self._game(app, streamers=100 - app // 100) for app in (100, 200, 300, 400)]

        out = self._run(WORKERS=1)

        self.assertEqual(self.calls, [100, 200])
        self.assertEqual(set(self._rows()), {games[0].id, games[1].id})
        self.assertEqual(self._counts(), {"games": 4, "calls": 2, "read": 2, "not_read": 2})
        self.assertIn("Stopped early, the daily call budget was spent: 2 of 4 apps left unread.", out)


class FetchToPairWithTests(SteamReadingTestCase):
    def test_waits_for_the_fetch_to_finish(self):
        game = self._game(100)
        self.fetch.finished_at = None
        self.fetch.save()

        def fetch_finishes(seconds):
            FetchRun.objects.update(finished_at=timezone.now())

        client = mock.MagicMock()
        client.current_players.return_value = 9
        with mock.patch(f"{COMMAND}.SteamApiClient", return_value=client), \
                mock.patch(f"{COMMAND}.time.sleep", side_effect=fetch_finishes) as sleep:
            call_command("read_steam_players", stdout=StringIO())

        sleep.assert_called_once_with(15)
        self.assertEqual(self._rows(), {game.id: (100, 9, 0, 0)})

    def test_gives_up_on_a_fetch_still_running(self):
        self._game(100)
        self.fetch.finished_at = None
        self.fetch.save()

        with self.assertRaisesMessage(CommandError, "was still running after 0 minutes"):
            self._run(FETCH_WAIT=timedelta(0))

        self.assertFalse(SteamReading.objects.exists())
        self.assertIn("CommandError", JobRun.objects.get().error)

    def test_takes_no_reading_without_a_fetch_in_the_last_30_minutes(self):
        self._game(100)
        FetchRun.objects.update(started_at=self.now - timedelta(minutes=40))

        with self.assertRaisesMessage(CommandError, "No Twitch fetch started in the last 30 minutes"):
            self._run()

        self.assertEqual(self.calls, [])
        self.assertFalse(SteamReading.objects.exists())


class CallBudgetTests(TestCase):
    def setUp(self):
        self.now = timezone.now()

    def _run(self, job, hours_ago, calls):
        return JobRun.objects.create(job=job, started_at=self.now - timedelta(hours=hours_ago), counts={"calls": calls})

    def test_counts_both_steam_jobs_of_the_last_24_hours(self):
        self._run("read_steam_store", 2, 100)
        self._run("read_steam_players", 23, 50)
        self._run("read_steam_players", 25, 1000)
        self._run("approve_streams", 1, 999)
        own = self._run("read_steam_players", 0, 70)

        self.assertEqual(calls_since(self.now - timedelta(hours=24)), 220)
        self.assertEqual(CallBudget(own).others, 150)

    def test_says_no_once_spent(self):
        self._run("read_steam_store", 1, 1)
        with mock.patch("apps.fetch.steam.DAILY_CALL_BUDGET", 3):
            budget = CallBudget()
            self.assertEqual([budget.take() for _ in range(3)], [True, True, False])
        self.assertEqual(budget.calls, 2)
