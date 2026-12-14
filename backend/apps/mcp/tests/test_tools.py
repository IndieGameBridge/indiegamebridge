"""Tests for the MCP server's tools, apps.mcp.tools: what they answer, through the site's own code.

Covered here:

  - search_games reads the Games list as the Games page does: its order, its filters by language,
    size, genre, year and name, its pages, and each game's page address;
  - get_game finds a page by its slug, its address or its game's name, and asks which one when a
    name matches several;
  - a game page's answer holds what the page shows, the totals only for a game few streamers
    played;
  - what a tool can't take comes back as its result, marked as an error.
"""

from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings

from apps.mcp import tools
from apps.streams.game_pages import page_content
from apps.streams.game_search import GameSearch
from apps.streams.management.commands.rebuild_game_stats import GAME_STATS_CACHE_KEY
from apps.streams.models import Game, GameGenre, GamePage, GameStats, JsonCache, SteamReading
from apps.streams.tests.test_game_pages import BASELINES, NUMBERS

SITE = "https://example.test"
NEWEST_HOUR = int(datetime(2026, 12, 14, 9, tzinfo=dt_timezone.utc).timestamp()) // 3600


@override_settings(FRONTEND_URL=SITE)
class ToolsTestCase(TestCase):
    def setUp(self):
        cache.clear()
        GameSearch.get_filters_config.cache_clear()
        self.next_id = 0
        self.indie = GameGenre.objects.create(host_genre_id=32, host_name="Indie", host_url="", slug="indie")
        self.platform = GameGenre.objects.create(host_genre_id=8, host_name="Platform", host_url="", slug="platform")

    def _game(self, name, genres=(), year=None, **fields):
        self.next_id += 1
        game = Game.objects.create(
            host_game_id=1000 + self.next_id, host_name=name, category=Game.Category.ISGAME,
            release_date=date(year, 3, 1) if year else None, **fields,
        )
        game.genres.set(genres)
        return game

    def _call(self, tool, **arguments) -> dict:
        result = tools.call(tool, arguments)
        self.assertFalse(result["isError"], result["content"][0]["text"])
        return result["structuredContent"]

    def _error(self, tool, **arguments) -> str:
        result = tools.call(tool, arguments)
        self.assertTrue(result["isError"])
        return result["content"][0]["text"]


class SearchGamesTests(ToolsTestCase):
    def setUp(self):
        super().setUp()
        JsonCache.objects.create(key=GAME_STATS_CACHE_KEY, content={"newest_hour": NEWEST_HOUR})
        self.silksong = self._game("Hollow Knight: Silksong", [self.indie, self.platform], 2025)
        self.chess = self._game("Chess", year=1475)
        self.celeste = self._game("Celeste", [self.indie, self.platform], 2018)
        GamePage.objects.create(game=self.silksong, slug="hollow-knight-silksong", streamers=900)
        for position, (game, streams) in enumerate(((self.silksong, 50), (self.chess, 20), (self.celeste, 3)), 1):
            GameStats.objects.create(game=game, language="all", size_group=GameStats.ANY_SIZE, position=position,
                                     hours=[NEWEST_HOUR, NEWEST_HOUR - 5], streams=[streams, 1])
        # English, and English's small streamers (11-20, the second size group), in other orders.
        GameStats.objects.create(game=self.chess, language="en", size_group=GameStats.ANY_SIZE, position=1,
                                 hours=[NEWEST_HOUR], streams=[15])
        GameStats.objects.create(game=self.celeste, language="en", size_group=2, position=1,
                                 hours=[NEWEST_HOUR - 2], streams=[2])

    def test_the_most_streamed_games_first(self):
        answer = self._call("search_games")
        self.assertEqual(answer["filters"], {"Language": "All languages"})
        self.assertEqual(answer["newest_hour_utc"], "2026-12-14T09:00:00Z")
        self.assertEqual((answer["total"], answer["page"], answer["pages"], answer["page_size"]), (3, 1, 1, 50))
        self.assertEqual(answer["games"][0], {
            "place": 1,
            "name": "Hollow Knight: Silksong",
            "release_year": 2025,
            "genres": ["Indie", "Platform"],
            "live_streams": 50,
            "page_slug": "hollow-knight-silksong",
            "page_url": f"{SITE}/game/hollow-knight-silksong",
        })
        self.assertEqual([game["name"] for game in answer["games"]], ["Hollow Knight: Silksong", "Chess", "Celeste"])
        self.assertIsNone(answer["games"][1]["page_url"])

    def test_a_name_keeps_each_games_place(self):
        answer = self._call("search_games", name="celeste")
        self.assertEqual([(game["place"], game["name"]) for game in answer["games"]], [(3, "Celeste")])
        self.assertEqual(self._call("search_games", name="KNIGHT hollow")["games"][0]["name"], "Hollow Knight: Silksong")

    def test_the_filters(self):
        self.assertEqual([game["name"] for game in self._call("search_games", language="en")["games"]], ["Chess"])
        self.assertEqual([game["name"] for game in self._call("search_games", language="English")["games"]], ["Chess"])
        small = self._call("search_games", language="en", streamer_size="11-20")
        self.assertEqual([game["name"] for game in small["games"]], ["Celeste"])
        self.assertEqual(small["filters"]["Max Viewers"], "11-20")
        indie = self._call("search_games", genres=["indie", "PLATFORM"])
        self.assertEqual([game["name"] for game in indie["games"]], ["Hollow Knight: Silksong", "Celeste"])
        self.assertEqual([game["name"] for game in self._call("search_games", release_year=2018)["games"]], ["Celeste"])

    def test_a_page_past_the_last_reads_as_the_last(self):
        self.assertEqual(self._call("search_games", page=9)["page"], 1)

    def test_what_it_cant_take(self):
        self.assertIn("Unknown language 'xx'", self._error("search_games", language="xx"))
        self.assertIn("Unknown streamer size '5-6'", self._error("search_games", streamer_size="5-6"))
        message = self._error("search_games", genres=["Shooter"])
        self.assertIn("Unknown genre 'Shooter'. The genres are: Indie, Platform.", message)
        self.assertIn("No game IndieGameBridge knows came out in 1990.", self._error("search_games", release_year=1990))
        self.assertIn("whole number", self._error("search_games", release_year="2018"))
        self.assertIn("page must be", self._error("search_games", page=0))
        self.assertIn("up to 3", self._error("search_games", genres=["Indie"] * 4))
        self.assertIn("Unknown argument 'sort'", self._error("search_games", sort="name"))
        self.assertIn("name is empty", self._error("search_games", name="   "))


class GetGameTests(ToolsTestCase):
    def setUp(self):
        super().setUp()
        self.game = self._game(
            "Tower", [self.indie], 2024, host_url="https://www.igdb.com/games/tower", steam_app_id=413150,
            developers=["Small Studio"], publishers=["Small Studio"], platforms=["PC (Microsoft Windows)"],
        )
        self.page = GamePage.objects.create(game=self.game, slug="tower", streamers=100, numbers=NUMBERS)
        now = datetime.now(dt_timezone.utc)
        SteamReading.objects.create(
            game=self.game, taken_at=datetime.combine((now - timedelta(days=1)).date(), time(19, 5), tzinfo=dt_timezone.utc),
            app_id=413150, steam_players=2000, twitch_streams=40, twitch_viewers=900,
        )
        patcher = mock.patch("apps.streams.game_pages.baselines", return_value=BASELINES)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_by_slug_address_or_name(self):
        for text in ("tower", "TOWER", f"{SITE}/game/tower", "/game/tower/", "Tower"):
            with self.subTest(text=text):
                self.assertEqual(self._call("get_game", game=text)["page_slug"], "tower")

    def test_by_words_of_the_name(self):
        GamePage.objects.create(game=self._game("Hollow Knight: Silksong"), slug="hollow-knight-silksong", streamers=9)
        self.assertEqual(self._call("get_game", game="silksong")["page_slug"], "hollow-knight-silksong")

    def test_a_name_matching_several_asks_which(self):
        for name, slug in (("Star Fox", "star-fox"), ("Star Wars", "star-wars")):
            GamePage.objects.create(game=self._game(name), slug=slug, streamers=5)
        message = self._error("get_game", game="star")
        self.assertIn("Star Fox (slug star-fox); Star Wars (slug star-wars)", message)

    def test_a_game_without_a_page(self):
        message = self._error("get_game", game="Nothing Like It")
        self.assertIn("no page for a game called 'Nothing Like It'", message)
        self.assertIn("10 different streamers", message)
        self.assertIn("game is missing", self._error("get_game"))

    def test_the_answer_holds_what_the_page_shows(self):
        answer = self._call("get_game", game="tower")
        content = page_content(self.page)
        self.assertEqual(answer["name"], "Tower")
        self.assertEqual(answer["page_url"], f"{SITE}/game/tower")
        self.assertEqual(answer["summary"], content["summary"]["paragraphs"])
        self.assertEqual(answer["last_4_weeks"], {"streamers": 100, "streams": 7180, "hours_played": 19600})
        sizes = answer["streamer_sizes"]
        self.assertEqual(sizes["compared_with"], "indie games")
        self.assertEqual(sizes["shares"][0], {"size": "3-10", "share": "61%", "share_for_comparison": "64%"})
        self.assertEqual(answer["languages"]["shares"][0]["language"], "English")
        hours = answer["hours_of_day_utc"]["share_of_its_streaming_by_hour"]
        self.assertEqual((len(hours), hours["00:00"], hours["09:00"]), (24, "3%", "0%"))
        self.assertEqual(answer["streamers_by_week"][0], {"week": "Last week", "streamers": 967})
        self.assertEqual(answer["its_streamers_also_played"]["games"][0], {
            "name": "Hollow Knight", "page_url": f"{SITE}/game/hollow-knight", "streamers": 267, "times_as_often": 33,
        })
        steam = answer["steam_players_and_twitch_streams"]
        evening = steam["by_evening"][0]
        self.assertEqual(evening["evening_in"], "Europe & Africa")
        self.assertEqual((evening["steam_players"], evening["twitch_streams"], evening["players_per_stream"]), ("2,000", "40", "50"))
        self.assertTrue(evening["read_at"].startswith("read at about"))
        self.assertEqual(answer["about_the_game"]["facts"]["Developer"], "Small Studio")
        self.assertEqual(answer["about_the_game"]["links"]["Steam store page"], "https://store.steampowered.com/app/413150/")
        self.assertTrue(answer["how_its_counted"])

    def test_a_game_few_streamers_played_gives_totals_only(self):
        self.page.streamers = 3
        self.page.save()
        answer = self._call("get_game", game="tower")
        self.assertEqual(answer["last_4_weeks"]["streamers"], 3)
        for section in ("streamer_sizes", "languages", "hours_of_day_utc", "streamers_by_week", "its_streamers_also_played"):
            self.assertNotIn(section, answer)
