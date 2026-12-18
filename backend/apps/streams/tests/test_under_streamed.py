"""Tests for the under-streamed games: rebuild_under_streamed_games ranks, per page language and
evening window, the games with a page and a Steam app by their Steam players in the middle of the
window against their streams live in that language in the window, over the last 14 days.

Covered here:

  - the order: Steam players per stream, counting one stream more than there were;
  - the rules: 1,000 players, 4 Twitch viewers for every 1,000 of them, at most 10 streams an
    hour in the language, and 10 readings in the window;
  - each window reads its own readings and its own hours;
  - pages sharing a Steam app are listed once, with their streams and viewers added up, under
    the page with the most streams;
  - the run: rows replaced, its JobRun, and rebuild_game_stats running it when it's done;
  - reading a list: its pages, the indie games alone, each language's main window, and the API.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from apps.jobs.models import JobRun
from apps.streams.evening_windows import window_at
from apps.streams.game_pages import INDIE_GENRE_ID
from apps.streams.management.commands.rebuild_game_stats import GAME_STATS_CACHE_KEY
from apps.streams.models import Game, GameGenre, GamePage, GameStats, JsonCache, SteamReading, UnderStreamedGame
from apps.streams.under_streamed import CACHE_KEY, WINDOW_HOURS, read_list

# The Games page's newest hour: 19:00 to 20:00 UTC on 17 December. The 14 days counted run from
# 20:00 on 3 December, so each window has one reading on each of 4-17 December.
NEWEST_HOUR = int(datetime(2026, 12, 17, 19, tzinfo=dt_timezone.utc).timestamp()) // 3600
FIRST_HOUR = NEWEST_HOUR - 14 * 24 + 1
READING_HOURS = {"americas": 3, "asia": 11, "europe": 19}
DAYS = [datetime(2026, 12, 4, tzinfo=dt_timezone.utc) + timedelta(days=day) for day in range(14)]


def window_hours(window):
    """The window's hours in the 14 days, oldest first."""
    return [
        hour for hour in range(FIRST_HOUR, NEWEST_HOUR + 1)
        if window_at(datetime.fromtimestamp(hour * 3600, dt_timezone.utc)).code == window
    ]


class UnderStreamedTestCase(TestCase):
    def setUp(self):
        JsonCache.objects.create(key=GAME_STATS_CACHE_KEY, content={"newest_hour": NEWEST_HOUR})
        self.next_id = 0
        # (game, language) -> {hour: streams}, saved as GameStats rows by _run.
        self.hours = defaultdict(lambda: defaultdict(int))

    def _game(self, app_id, indie=False):
        self.next_id += 1
        game = Game.objects.create(
            host_game_id=900 + self.next_id, host_name=f"Game {self.next_id}", category=Game.Category.ISGAME,
            steam_app_id=app_id,
        )
        GamePage.objects.create(game=game, slug=f"game-{self.next_id}", name=f"Game {self.next_id}")
        if indie:
            genre, _ = GameGenre.objects.get_or_create(
                host_genre_id=INDIE_GENRE_ID, defaults={"host_name": "Indie", "host_url": "", "slug": "indie"},
            )
            game.genres.add(genre)
        return game

    def _readings(self, game, window, players, viewers, days=14):
        """A reading in the middle of the window on each of the last `days` days."""
        for day in DAYS[14 - days:]:
            SteamReading.objects.create(
                game=game, app_id=game.steam_app_id, steam_players=players, twitch_streams=1, twitch_viewers=viewers,
                taken_at=day.replace(hour=READING_HOURS[window], minute=8),
            )

    def _streams(self, game, language, window, stream_hours):
        """`stream_hours` streams spread over the window's hours, one an hour, in the language and in
        all of them."""
        hours = window_hours(window)
        for index in range(stream_hours):
            hour = hours[index % len(hours)]
            self.hours[game, language][hour] += 1
            self.hours[game, "all"][hour] += 1

    def _run(self):
        for (game, language), counts in self.hours.items():
            hours = sorted(counts, reverse=True)
            GameStats.objects.create(
                game=game, language=language, size_group=GameStats.ANY_SIZE, position=1, hours=hours,
                streams=[counts[hour] for hour in hours],
            )
        self.hours.clear()
        call_command("rebuild_under_streamed_games", stdout=StringIO())

    def _list(self, language, window):
        return list(UnderStreamedGame.objects.filter(language=language, window=window).order_by("position"))


class RankTests(UnderStreamedTestCase):
    def test_ranks_by_steam_players_per_stream_counting_one_more(self):
        streamed = self._game(100)
        self._readings(streamed, "europe", players=10_000, viewers=50)
        self._streams(streamed, "en", "europe", stream_hours=WINDOW_HOURS)  # 1 an hour
        unstreamed = self._game(200)
        self._readings(unstreamed, "europe", players=6_000, viewers=30)
        self._run()

        first, second = self._list("en", "europe")
        self.assertEqual((first.game_id, first.position, first.players_per_stream), (unstreamed.id, 1, 6_000))
        self.assertEqual(first.streams_per_hour, 0)
        self.assertEqual((second.game_id, second.position, second.players_per_stream), (streamed.id, 2, 5_000))
        self.assertEqual(second.streams_per_hour, 1)
        self.assertEqual((second.steam_players, second.twitch_viewers, second.steam_app_id), (10_000, 50, 100))

        cache = JsonCache.objects.get(key=CACHE_KEY).content
        self.assertEqual(cache["from"], "2026-12-03T20:00:00+00:00")
        self.assertEqual(cache["to"], "2026-12-17T20:00:00+00:00")
        self.assertEqual(cache["readings"], {"europe": 14})

    def test_lists_every_page_language_and_counts_each_ones_streams(self):
        game = self._game(100)
        self._readings(game, "europe", players=9_000, viewers=40)
        self._streams(game, "de", "europe", stream_hours=2 * WINDOW_HOURS)
        self._run()

        german = self._list("de", "europe")[0]
        english = self._list("en", "europe")[0]
        self.assertEqual((german.streams_per_hour, german.players_per_stream), (2, 3_000))
        self.assertEqual((english.streams_per_hour, english.players_per_stream), (0, 9_000))
        self.assertEqual(UnderStreamedGame.objects.filter(window="europe").count(), 13)
        self.assertFalse(UnderStreamedGame.objects.filter(language="all").exists())

    def test_each_window_reads_its_own_readings_and_hours(self):
        game = self._game(100)
        self._readings(game, "europe", players=20_000, viewers=100)
        self._readings(game, "americas", players=500, viewers=100)
        # Streams in the Americas' evening don't count against Europe's.
        self._streams(game, "en", "americas", stream_hours=20 * WINDOW_HOURS)
        self._run()

        self.assertEqual(self._list("en", "europe")[0].streams_per_hour, 0)
        self.assertEqual(self._list("en", "americas"), [])

    def test_marks_indie_games(self):
        indie = self._game(100, indie=True)
        other = self._game(200)
        for game in (indie, other):
            self._readings(game, "asia", players=5_000, viewers=20)
        self._run()

        self.assertEqual({row.game_id: row.indie for row in self._list("en", "asia")}, {indie.id: True, other.id: False})


class RuleTests(UnderStreamedTestCase):
    def test_needs_a_thousand_steam_players(self):
        few = self._game(100)
        self._readings(few, "europe", players=999, viewers=10)
        enough = self._game(200)
        self._readings(enough, "europe", players=1_000, viewers=10)
        self._run()

        self.assertEqual([row.game_id for row in self._list("en", "europe")], [enough.id])

    def test_needs_four_twitch_viewers_for_every_thousand_steam_players(self):
        # An idle game: many leave it running, few watch it.
        idle = self._game(100)
        self._readings(idle, "europe", players=50_000, viewers=199)
        watched = self._game(200)
        self._readings(watched, "europe", players=50_000, viewers=200)
        self._run()

        self.assertEqual([row.game_id for row in self._list("en", "europe")], [watched.id])

    def test_leaves_a_language_out_above_ten_streams_an_hour(self):
        game = self._game(100)
        self._readings(game, "europe", players=200_000, viewers=5_000)
        self._streams(game, "en", "europe", stream_hours=10 * WINDOW_HOURS + 1)
        self._streams(game, "de", "europe", stream_hours=10 * WINDOW_HOURS)
        self._run()

        self.assertEqual(self._list("en", "europe"), [])
        self.assertEqual(self._list("de", "europe")[0].streams_per_hour, 10)

    def test_needs_ten_readings_in_the_window(self):
        new = self._game(100)
        self._readings(new, "europe", players=8_000, viewers=40, days=9)
        steady = self._game(200)
        self._readings(steady, "europe", players=8_000, viewers=40, days=10)
        self._run()

        self.assertEqual([row.game_id for row in self._list("en", "europe")], [steady.id])

    def test_takes_the_median_reading(self):
        game = self._game(100)
        self._readings(game, "europe", players=4_000, viewers=20)
        # One evening of a big sale or a streamer's raid moves the median nowhere.
        first = SteamReading.objects.filter(game=game).order_by("taken_at").first()
        SteamReading.objects.filter(pk=first.pk).update(steam_players=400_000, twitch_viewers=9_000)
        self._run()

        row = self._list("en", "europe")[0]
        self.assertEqual((row.steam_players, row.twitch_viewers), (4_000, 20))

    def test_leaves_out_readings_of_an_app_the_game_no_longer_has(self):
        game = self._game(100)
        self._readings(game, "europe", players=8_000, viewers=40)
        game.steam_app_id = 300
        game.save(update_fields=["steam_app_id"])
        self._run()

        self.assertFalse(UnderStreamedGame.objects.exists())


class SharedAppTests(UnderStreamedTestCase):
    def test_lists_an_app_once_under_its_page_with_the_most_streams(self):
        original = self._game(100)
        remaster = self._game(100)
        for game in (original, remaster):
            # Steam answers once for the app: every page sharing it gets the same players.
            self._readings(game, "europe", players=60_000, viewers=120)
        self._streams(original, "en", "europe", stream_hours=WINDOW_HOURS // 2)
        self._streams(remaster, "en", "europe", stream_hours=WINDOW_HOURS * 3 // 2)
        self._run()

        [row] = self._list("en", "europe")
        self.assertEqual(row.game_id, remaster.id)
        # 0.5 and 1.5 streams an hour add up to 2; 120 viewers on each page, to 240, which passes the
        # rule that neither page's 120 would.
        self.assertEqual((row.streams_per_hour, row.players_per_stream, row.twitch_viewers), (2, 20_000, 240))


class RunTests(UnderStreamedTestCase):
    def test_replaces_the_rows_and_records_its_run(self):
        game = self._game(100)
        self._readings(game, "europe", players=3_000, viewers=20)
        self._run()
        self._run()

        self.assertEqual(UnderStreamedGame.objects.filter(language="en").count(), 1)
        run = JobRun.objects.filter(job="rebuild_under_streamed_games").latest("started_at")
        self.assertEqual(run.counts, {"rows": 13, "games": 1})
        self.assertEqual(run.error, "")

    def test_needs_the_games_page_hours(self):
        JsonCache.objects.filter(key=GAME_STATS_CACHE_KEY).delete()

        with self.assertRaises(CommandError):
            call_command("rebuild_under_streamed_games", stdout=StringIO())

    def test_rebuild_game_stats_runs_it_when_done(self):
        out = StringIO()
        call_command("rebuild_game_stats", stdout=out)

        self.assertEqual(
            list(JobRun.objects.order_by("started_at").values_list("job", flat=True)),
            ["rebuild_game_stats", "rebuild_under_streamed_games"],
        )
        self.assertIn("Ranked the under-streamed games", out.getvalue())
        self.assertIn("Ranked the under-streamed games", JobRun.objects.get(job="rebuild_game_stats").output)


class AdminTests(UnderStreamedTestCase):
    def test_lists_one_language_and_window_in_order(self):
        game = self._game(100)
        self._readings(game, "europe", players=3_000, viewers=20)
        self._run()
        admin_user = get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        self.client.force_login(admin_user)

        response = self.client.get(
            reverse("admin:streams_understreamedgame_changelist"), {"window": "europe", "language": "en"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, game.page.name)
        self.assertContains(response, "Under-streamed games")


class MainWindowTests(UnderStreamedTestCase):
    def test_keeps_each_languages_main_window(self):
        game = self._game(100)
        self._readings(game, "europe", players=3_000, viewers=20)
        self._streams(game, "de", "europe", stream_hours=30)
        self._streams(game, "de", "americas", stream_hours=10)
        self._streams(game, "ja", "asia", stream_hours=5)
        self._run()

        windows = JsonCache.objects.get(key=CACHE_KEY).content["main_windows"]
        # Polish has no streams: the first window, west to east.
        self.assertEqual((windows["de"], windows["ja"], windows["pl"]), ("europe", "asia", "americas"))


class ReadListTests(UnderStreamedTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()  # the throttle counters live there
        # 9,000, 8,000 and 7,000 players in Europe's evening; the second game is indie.
        self.games = []
        for number in range(3):
            game = self._game(100 + number, indie=number == 1)
            self._readings(game, "europe", players=9_000 - number * 1_000, viewers=50)
            self.games.append(game)
        # German streams in Europe's evening make it German's main window.
        self._streams(self.games[0], "de", "europe", stream_hours=WINDOW_HOURS)
        self._run()

    def test_reads_a_list_from_the_top(self):
        listing = read_list("en", "europe")

        self.assertEqual((listing.language, listing.window, listing.indie_only, listing.total), ("en", "europe", False, 3))
        self.assertEqual((listing.page, listing.pages, listing.evening.label), (1, 1, "Europe & Africa"))
        self.assertEqual([game["slug"] for game in listing.games], ["game-1", "game-2", "game-3"])
        self.assertEqual(listing.games[0], {
            "position": 1, "name": "Game 1", "slug": "game-1", "steam_players": 9_000, "streams_per_hour": 0,
            "players_per_stream": 9_000, "twitch_viewers": 50, "indie": False,
        })

    def test_reads_a_list_a_page_at_a_time(self):
        with mock.patch("apps.streams.under_streamed.LIST_SIZE", 2):
            first, second, past = (read_list("en", "europe", page=page) for page in (1, 2, 9))

        self.assertEqual((first.page, first.pages, first.total), (1, 2, 3))
        self.assertEqual([game["slug"] for game in first.games], ["game-1", "game-2"])
        self.assertEqual((second.page, [game["position"] for game in second.games]), (2, [3]))
        # A page past the last reads as the last.
        self.assertEqual((past.page, past.games), (2, second.games))

    def test_indie_games_keep_their_place_in_the_whole_list(self):
        listing = read_list("en", "europe", indie_only=True)

        self.assertEqual(listing.total, 1)
        self.assertEqual([(game["position"], game["slug"]) for game in listing.games], [(2, "game-2")])

    def test_an_unknown_language_reads_as_english_and_no_window_as_the_main_one(self):
        english = read_list("xx", None)
        german = read_list("de", "nowhere")

        # English has no streams here, so its main window is the first, the Americas'.
        self.assertEqual((english.language, english.window, english.total), ("en", "americas", 0))
        self.assertEqual((german.language, german.window, german.total), ("de", "europe", 3))

    def test_says_what_the_numbers_are(self):
        self.assertEqual(
            read_list("de", "europe").about,
            "Counted over the 14 days to 20:00 UTC on 17 December 2026: Steam players and Twitch viewers at about"
            " 19:00 UTC each day, and German streams live from 15:00 to 23:00 UTC.",
        )

    def test_says_nothing_before_the_first_rebuild(self):
        JsonCache.objects.filter(key=CACHE_KEY).delete()

        listing = read_list("en", "europe")

        self.assertIsNone(listing.about)
        self.assertEqual(listing.window, "europe")

    def test_the_api_gives_one_list(self):
        response = self.client.get("/games/under-streamed/", {"lang": "en", "window": "europe", "indie": "1"})

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual((data["language"], data["window"], data["indie"], data["total"]), ("en", "europe", True, 1))
        self.assertEqual([game["name"] for game in data["games"]], ["Game 2"])
        self.assertTrue(data["about"].startswith("Counted over the 14 days to 20:00 UTC"))

    def test_the_api_opens_a_language_on_its_main_window(self):
        data = self.client.get("/games/under-streamed/", {"lang": "de"}).json()

        self.assertEqual((data["language"], data["window"], data["indie"], data["total"]), ("de", "europe", False, 3))
