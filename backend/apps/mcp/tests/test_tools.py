"""Tests for the MCP server's tools, apps.mcp.tools: what they answer, through the site's own code.

Covered here:

  - search_streamers runs the site's streamer search: one language, every filter left out
    narrowing nothing, the form's own values only, its pages and cap, and its rate, counted in
    the site's own bucket;
  - get_streamer reads a streamer's profile by login, "@login" or channel link;
  - both say when their numbers were counted and which days they cover;
  - search_games reads the Games list as the Games page does: its order, its filters by language,
    size, genre, year and name, its pages, and each game's page address;
  - get_game finds a page by its slug, its address or its game's name, and asks which one when a
    name matches several;
  - a game page's answer holds what the page shows, the totals only for a game few streamers
    played;
  - get_under_streamed_games reads the under-streamed games a language and evening at a time, as
    their page lists them;
  - the lists tools read the user's own lists only, and make and fill them within the site's
    limits, counted in the site's own bucket;
  - what a tool can't take comes back as its result, marked as an error;
  - every tool described has its handler and the scope it needs.
"""

from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.jobs.models import JobRun
from apps.mcp import tools
from apps.streams.game_pages import page_content
from apps.streams.game_search import GameSearch
from apps.streams.management.commands.rebuild_game_stats import GAME_STATS_CACHE_KEY
from apps.streams.models import (
    Game,
    GameGenre,
    GamePage,
    GameStats,
    JsonCache,
    SteamReading,
    Stream,
    StreamerProfile,
    StreamerSearchStats,
    UnderStreamedGame,
)
from apps.streams.search import StreamerSearch
from apps.streams.tests.test_game_pages import BASELINES, NUMBERS
from apps.streams.under_streamed import CACHE_KEY as UNDER_STREAMED_CACHE_KEY
from apps.userlists.models import StreamerInList, UserLabelForListOfStreamers, UserListOfStreamers
from apps.users.models import User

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


class StreamersTestCase(ToolsTestCase):
    def setUp(self):
        super().setUp()
        StreamerSearch.get_filters_config.cache_clear()
        StreamerSearch._genre_name_map.cache_clear()
        self.hades = self._game("Hades", [self.indie], 2020)
        GamePage.objects.create(game=self.hades, slug="hades", streamers=50)
        self.today = int(timezone.now().timestamp()) // 86400

    def _streamer(self, login, peak, avg=5, streams=8, hours=10, genres=(), games=(), days=(), evening="", language="en"):
        self.next_id += 1
        profile = StreamerProfile.objects.create(
            host=StreamerProfile.Host.TWITCH, host_user_id=500 + self.next_id, host_login=login,
            host_display_name=login.title(),
        )
        StreamerSearchStats.objects.create(
            streamer_profile=profile, language=language, peak_viewers=peak, avg_viewers=avg,
            total_duration_seconds=hours * 3600, streams_count=streams, genre_ids=list(genres), game_ids=list(games),
            active_days=list(days), evening_window=evening, host_login=login, host_display_name=login.title(),
        )
        return profile


class SearchStreamersTests(StreamersTestCase):
    def setUp(self):
        super().setUp()
        self._streamer("bigstreamer", peak=300, avg=150, streams=20, hours=60, genres=[32],
                       games=[self.hades.host_game_id], days=[self.today, self.today - 1], evening="europe")
        self._streamer("smallone", peak=15, avg=8, streams=4, hours=6, genres=[8], days=[self.today - 3],
                       evening="americas")
        self._streamer("deutsch", peak=40, avg=20, language="de")

    def _logins(self, **arguments) -> list[str]:
        return [row["login"] for row in self._call("search_streamers", **arguments)["streamers"]]

    def test_a_language_with_nothing_else_narrowing_it(self):
        answer = self._call("search_streamers")
        self.assertEqual(answer["filters"]["Language"], "English")
        self.assertNotIn("Max Viewers", answer["filters"])
        self.assertEqual((answer["total"], answer["capped"], answer["page"], answer["pages"]), (2, False, 1, 1))
        self.assertIsNone(answer["game"])
        self.assertEqual(answer["streamers"][0], {
            "login": "bigstreamer",
            "display_name": "Bigstreamer",
            "profile_url": f"{SITE}/streamers/bigstreamer",
            "twitch_url": "https://www.twitch.tv/bigstreamer",
            "peak_viewers": 300,
            "avg_viewers": 150,
            "streams": 20,
            "time_streamed": "60 h 0 min",
            "genres": ["Indie"],
            "days_streamed": 2,
            "streamed_days_ago": [0, 1],
        })
        self.assertEqual([row["login"] for row in answer["streamers"]], ["bigstreamer", "smallone"])

    def test_the_filters(self):
        self.assertEqual(self._logins(streamer_size="201+"), ["bigstreamer"])
        self.assertEqual(self._logins(avg_viewers_min=100), ["bigstreamer"])
        self.assertEqual(self._logins(avg_viewers_max=10), ["smallone"])
        self.assertEqual(self._logins(streams_max=4), ["smallone"])
        self.assertEqual(self._logins(hours_min=50), ["bigstreamer"])
        self.assertEqual(self._logins(genres=["platform"]), ["smallone"])
        self.assertEqual(self._logins(evening=["americas", "asia"]), ["smallone"])
        self.assertEqual(self._logins(language="German"), ["deutsch"])
        self.assertEqual(self._logins(language="de"), ["deutsch"])

    def test_a_game_by_its_page_its_name_or_its_id(self):
        for game in ("hades", "Hades", f"{SITE}/game/hades", str(self.hades.host_game_id)):
            with self.subTest(game=game):
                answer = self._call("search_streamers", game=game)
                self.assertEqual([row["login"] for row in answer["streamers"]], ["bigstreamer"])
                self.assertEqual(answer["game"], {"name": "Hades", "page_url": f"{SITE}/game/hades"})
                self.assertEqual(answer["filters"]["Game"], "Hades")
        # A game with no page of its own, by its exact name.
        quiet = self._game("Quiet Game")
        self._streamer("quietone", peak=5, games=[quiet.host_game_id])
        answer = self._call("search_streamers", game="quiet game")
        self.assertEqual([row["login"] for row in answer["streamers"]], ["quietone"])
        self.assertEqual(answer["game"], {"name": "Quiet Game", "page_url": None})

    def test_the_time_streamed_to_the_minute(self):
        # The site shows whole hours, rounded down; an AI app gets the minutes too.
        StreamerSearchStats.objects.filter(host_login="smallone").update(total_duration_seconds=156 * 3600 + 54 * 60 + 59)
        row = self._call("search_streamers", streamer_size="11-20")["streamers"][0]
        self.assertEqual((row["login"], row["time_streamed"]), ("smallone", "156 h 54 min"))

    def test_pages_and_the_cap(self):
        with mock.patch("apps.mcp.tools.STREAMERS_PAGE_SIZE", 1):
            answer = self._call("search_streamers", page=2)
        self.assertEqual((answer["page"], answer["pages"], answer["page_size"]), (2, 2, 1))
        self.assertEqual([row["login"] for row in answer["streamers"]], ["smallone"])
        with mock.patch("apps.streams.search.MAX_RESULTS", 1):
            answer = self._call("search_streamers")
        self.assertEqual((answer["total"], answer["capped"]), (1, True))

    def test_only_the_forms_own_values(self):
        self.assertIn("avg_viewers_min must be one of: 5, 10, 15, 20, 30", self._error("search_streamers", avg_viewers_min=25))
        self.assertIn("streams_min must be one of: 1, 2, 3, 4, 8", self._error("search_streamers", streams_min=0))
        self.assertIn("hours_max must be one of", self._error("search_streamers", hours_max="8"))
        self.assertIn("evening must be a list of: americas, europe, asia", self._error("search_streamers", evening=["mars"]))
        self.assertIn("Unknown language 'all'", self._error("search_streamers", language="all"))
        self.assertIn("Unknown streamer size 'huge'", self._error("search_streamers", streamer_size="huge"))
        self.assertIn("No game called 'Nothing Like It' is known", self._error("search_streamers", game="Nothing Like It"))
        self.assertIn("Unknown argument 'sort'", self._error("search_streamers", sort="peak"))

    def test_it_says_when_the_search_was_counted_and_which_days(self):
        self.assertIsNone(self._call("search_streamers")["counted"])

        def run(job, started_at, status):
            JobRun.objects.create(job=job, started_at=started_at, status=status)

        run("rebuild_search_stats", datetime(2026, 12, 15, 0, 8, 3, tzinfo=dt_timezone.utc), JobRun.Status.SUCCEEDED)
        # A run still going, or one that failed, hasn't replaced the rows a search reads.
        run("rebuild_search_stats", datetime(2026, 12, 15, 6, 8, tzinfo=dt_timezone.utc), JobRun.Status.FAILED)
        run("rebuild_search_stats", datetime(2026, 12, 15, 12, 8, tzinfo=dt_timezone.utc), JobRun.Status.RUNNING)
        run("rebuild_game_stats", datetime(2026, 12, 15, 14, 8, tzinfo=dt_timezone.utc), JobRun.Status.SUCCEEDED)
        self.assertEqual(
            self._call("search_streamers")["counted"],
            {"at": "2026-12-15T00:08:03Z", "first_day": "2026-11-18", "last_day": "2026-12-15"},
        )

    def test_its_searches_count_in_the_sites_own_bucket(self):
        user = User.objects.create_user(username="dev")
        with mock.patch.object(tools.SearchThrottle, "rate", "1/min", create=True):
            self.assertEqual(len(tools.search_streamers({}, user)["streamers"]), 2)
            with self.assertRaisesMessage(tools.ToolError, "Too many streamer searches: IndieGameBridge allows 1 a minute."):
                tools.search_streamers({}, user)
        # The key the site's search counts a signed-in user's searches under.
        self.assertEqual(len(cache.get(f"throttle_search_{user.pk}")), 1)


class GetStreamerTests(StreamersTestCase):
    def setUp(self):
        super().setUp()
        self.profile = self._streamer("bigstreamer", peak=300)
        now = timezone.now()
        for number, (days_ago, viewers) in enumerate(((1, 120), (3, 300)), 1):
            started = now - timedelta(days=days_ago, hours=3)
            Stream.objects.create(
                streamer_profile=self.profile, host_stream_id=9000 + number, status=Stream.Status.APPROVED,
                language="en", max_viewers=viewers, avg_viewers=viewers // 2, started_at=started,
                finished_at=started + timedelta(hours=2), duration=7200, host_game_ids=[self.hades.host_game_id],
                snapshots=[{"g": self.hades.host_game_id, "v": viewers, "t": int(started.timestamp()) + 600}],
            )

    def test_by_login_at_login_or_channel_link(self):
        for text in ("bigstreamer", "@BigStreamer", "https://www.twitch.tv/bigstreamer/videos", "twitch.tv/bigstreamer"):
            with self.subTest(text=text):
                self.assertEqual(self._call("get_streamer", streamer=text)["login"], "bigstreamer")

    def test_the_answer_holds_what_the_profile_shows(self):
        answer = self._call("get_streamer", streamer="bigstreamer")
        self.assertEqual(answer["profile_url"], f"{SITE}/streamers/bigstreamer")
        self.assertEqual(answer["last_4_weeks"]["streams"], 2)
        self.assertEqual(answer["last_4_weeks"]["time_streamed"], "4 h 0 min")
        self.assertEqual((answer["last_4_weeks"]["highest_viewers"]["viewers"], answer["last_4_weeks"]["highest_viewers"]["game"]), (300, "Hades"))
        self.assertEqual(answer["games"][0], {
            "name": "Hades", "genres": ["Indie"], "hours": 4.0, "streams": 2, "peak_viewers": 300, "avg_viewers": 210,
        })
        self.assertEqual(answer["genres"][0]["genre"], "Indie")
        self.assertEqual(len(answer["days"]), 28)
        self.assertEqual(sum(day["streams"] for day in answer["days"]), 2)
        self.assertEqual([window["evening_in"] for window in answer["when_they_stream"]], ["Americas", "Europe & Africa", "Asia & Oceania"])
        self.assertEqual(len(answer["newest_streams"]), 2)
        self.assertEqual((answer["newest_streams"][0]["games"], answer["newest_streams"][0]["peak_viewers"]), (["Hades"], 120))
        self.assertEqual(answer["newest_streams_about"], "All 2 of their streams in the 28 days.")
        self.assertEqual(answer["months"], [])

    def test_it_says_when_it_was_counted_and_which_days(self):
        with mock.patch.object(timezone, "now", return_value=datetime(2026, 12, 15, 0, 58, 7, tzinfo=dt_timezone.utc)):
            answer = self._call("get_streamer", streamer="bigstreamer")
        self.assertEqual(answer["counted"], {"at": "2026-12-15T00:58:07Z", "first_day": "2026-11-18", "last_day": "2026-12-15"})

    def test_a_short_list_says_how_many_it_holds_of_all(self):
        with mock.patch("apps.mcp.tools.RECENT_STREAMS", 1):
            answer = self._call("get_streamer", streamer="bigstreamer")
        self.assertEqual(len(answer["newest_streams"]), 1)
        self.assertEqual(answer["newest_streams_about"], "The newest 1 of their 2 streams in the 28 days.")
        self.assertEqual(tools._newest_about(1, 1), "Their one stream in the 28 days.")
        self.assertEqual(tools._newest_about(0, 0), "No streams in the 28 days.")

    def test_no_profile_or_not_a_login(self):
        self.assertIn("IndieGameBridge has no profile for nobodyhere", self._error("get_streamer", streamer="nobodyhere"))
        self.assertIn("isn't a Twitch login or a link to a Twitch channel", self._error("get_streamer", streamer="youtube.com/@x"))
        self.assertIn("streamer is missing", self._error("get_streamer"))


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


class GetUnderStreamedGamesTests(ToolsTestCase):
    def setUp(self):
        super().setUp()
        self.counted = JsonCache.objects.create(key=UNDER_STREAMED_CACHE_KEY, content={
            "from": "2026-12-03T20:00:00+00:00", "to": "2026-12-17T20:00:00+00:00",
            "main_windows": {"en": "americas", "de": "europe"},
        })
        self.tower = self._game("Tower", [self.indie])
        self.empire = self._game("Empire")
        for game, slug in ((self.tower, "tower"), (self.empire, "empire")):
            GamePage.objects.create(game=game, slug=slug, streamers=20)
        self._row("en", "americas", 1, self.empire, players=32_000, streams=3)
        self._row("en", "americas", 2, self.tower, players=3_000, streams=0.07)
        self._row("en", "europe", 1, self.tower, players=2_500, streams=0)
        self._row("de", "europe", 1, self.empire, players=30_000, streams=0.5)

    def _row(self, language, window, position, game, players, streams):
        UnderStreamedGame.objects.create(
            game=game, language=language, window=window, position=position, steam_app_id=game.host_game_id,
            steam_players=players, twitch_viewers=600, streams_per_hour=streams,
            players_per_stream=round(players / (streams + 1)), indie=self.indie in game.genres.all(),
        )

    def _names(self, **arguments) -> list[str]:
        return [game["name"] for game in self._call("get_under_streamed_games", **arguments)["games"]]

    def test_english_in_its_main_evening_when_nothing_is_asked_for(self):
        answer = self._call("get_under_streamed_games")
        self.assertEqual(
            (answer["language"], answer["evening_in"], answer["utc_hours"], answer["indie_only"]),
            ("English", "Americas", "23:00–07:00 UTC", False),
        )
        self.assertEqual(
            answer["about"],
            "Counted over the 14 days to 20:00 UTC on 17 December 2026: Steam players and Twitch viewers at about"
            " 03:00 UTC each day, and English streams live from 23:00 to 07:00 UTC.",
        )
        self.assertEqual(answer["list_url"], f"{SITE}/games/under-streamed?lang=en&window=americas")
        self.assertEqual((answer["total"], answer["page"], answer["pages"], answer["page_size"]), (2, 1, 1, 50))
        self.assertEqual(answer["games"][0], {
            "place": 1,
            "name": "Empire",
            "indie": False,
            "steam_players": 32_000,
            "streams_per_hour": 3,
            "players_per_stream": 8_000,
            "twitch_viewers": 600,
            "page_slug": "empire",
            "page_url": f"{SITE}/game/empire",
        })
        self.assertEqual([game["name"] for game in answer["games"]], ["Empire", "Tower"])

    def test_a_language_and_an_evening(self):
        self.assertEqual(self._names(language="de"), ["Empire"])
        self.assertEqual(self._names(language="German", evening="europe"), ["Empire"])
        self.assertEqual(self._names(language="en", evening="europe"), ["Tower"])
        self.assertEqual(self._names(language="de", evening="asia"), [])

    def test_indie_games_keep_their_place_in_the_whole_list(self):
        answer = self._call("get_under_streamed_games", indie_only=True)
        self.assertEqual([(game["place"], game["name"], game["indie"]) for game in answer["games"]], [(2, "Tower", True)])
        self.assertEqual((answer["indie_only"], answer["total"]), (True, 1))
        self.assertEqual(answer["list_url"], f"{SITE}/games/under-streamed?lang=en&window=americas&indie=1")

    def test_its_pages(self):
        with mock.patch("apps.streams.under_streamed.LIST_SIZE", 1):
            answer = self._call("get_under_streamed_games", page=2)
        self.assertEqual((answer["page"], answer["pages"], answer["page_size"], answer["total"]), (2, 2, 1, 2))
        self.assertEqual([(game["place"], game["name"]) for game in answer["games"]], [(2, "Tower")])

    def test_what_it_cant_take(self):
        self.assertIn("Unknown language 'all'. Use one of: en, fr", self._error("get_under_streamed_games", language="all"))
        for evening in ("mars", ["europe"]):
            self.assertEqual(
                self._error("get_under_streamed_games", evening=evening), "evening must be one of: americas, europe, asia.",
            )
        self.assertEqual(self._error("get_under_streamed_games", indie_only="yes"), "indie_only must be true or false.")
        self.assertIn("page must be", self._error("get_under_streamed_games", page=0))
        self.assertIn("Unknown argument 'genres'", self._error("get_under_streamed_games", genres=["Indie"]))

    def test_before_the_games_are_first_counted(self):
        self.counted.delete()
        self.assertIn("haven't been counted yet", self._error("get_under_streamed_games"))


class ListsTests(StreamersTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="dev")
        self.other = User.objects.create_user(username="other")
        self.connection = SimpleNamespace(user=self.user, scope="read lists", client=SimpleNamespace(name="Test App"))
        self.big = self._streamer("bigstreamer", peak=300, avg=150, streams=20, hours=60, genres=[32], days=[self.today])
        self.small = self._streamer("smallone", peak=15, avg=8, streams=4, hours=6, genres=[8], language="de")

    def _call(self, tool, **arguments) -> dict:
        result = tools.call(tool, arguments, self.connection)
        self.assertFalse(result["isError"], result["content"][0]["text"])
        return result["structuredContent"]

    def _error(self, tool, **arguments) -> str:
        result = tools.call(tool, arguments, self.connection)
        self.assertTrue(result["isError"])
        return result["content"][0]["text"]

    def _list(self, title, owner=None, profiles=(), **fields):
        one = UserListOfStreamers.objects.create(owner=owner or self.user, title=title, **fields)
        for profile in profiles:
            StreamerInList.objects.create(list_of_streamers=one, streamer_profile=profile)
        return one

    @staticmethod
    def _logins(one) -> list:
        return [entry.streamer_profile.host_login for entry in one.entries.select_related("streamer_profile")]

    def test_making_a_list_with_streamers_by_login_or_link(self):
        answer = self._call(
            "create_list", title="  Cozy outreach ", note="For the demo",
            streamers=["bigstreamer", "https://www.twitch.tv/SmallOne", "@bigstreamer", "nobodyhere", "not a login!"],
        )
        made = UserListOfStreamers.objects.get()
        self.assertEqual(answer, {
            "id": made.id, "title": "Cozy outreach", "list_url": f"{SITE}/lists/{made.id}", "added": 2,
            "not_found": ["nobodyhere", "not a login!"], "streamers": 2,
        })
        self.assertEqual((made.owner, made.description, made.search_filters), (self.user, "For the demo", {}))
        self.assertEqual(self._logins(made), ["bigstreamer", "smallone"])

    def test_an_empty_list(self):
        answer = self._call("create_list", title="Empty")
        self.assertEqual((answer["added"], answer["streamers"], answer["not_found"]), (0, 0, []))

    def test_a_login_two_profiles_share_is_the_older_ones(self):
        newer = self._streamer("bigstreamer", peak=1)
        self._call("create_list", title="Old", streamers=["bigstreamer"])
        self.assertEqual(list(StreamerInList.objects.values_list("streamer_profile_id", flat=True)), [self.big.id])
        self.assertGreater(newer.id, self.big.id)

    def test_making_keeps_to_the_sites_limits(self):
        self.assertEqual(self._error("create_list", title="x" * 33), "title: At most 32 characters.")
        self.assertEqual(self._error("create_list", title=" "), "title: Give the list a title.")
        self.assertEqual(self._error("create_list"), "title: Give the list a title.")
        self.assertEqual(self._error("create_list", title=5), "title must be text.")
        self.assertEqual(self._error("create_list", title="Long note", note="x" * 513), "note: At most 512 characters.")
        self.assertIn("streamers must be a list of up to 50", self._error("create_list", title="Many", streamers=["a"] * 51))
        self.assertFalse(UserListOfStreamers.objects.exists())
        for number in range(20):
            self._list(f"list {number}")
        self.assertEqual(self._error("create_list", title="One more"), "You already have the maximum of 20 lists.")

    def test_making_lists_counts_in_the_sites_bucket(self):
        with mock.patch.object(tools.ListsThrottle, "rate", "1/hour", create=True):
            self._call("create_list", title="First")
            self.assertEqual(
                self._error("create_list", title="Second"), "Too many lists made: IndieGameBridge allows 1 an hour. Try again later.",
            )
        # The key the site counts a signed-in user's saved lists under.
        self.assertEqual(len(cache.get(f"throttle_userlists_write_{self.user.pk}")), 1)
        self.assertEqual(UserListOfStreamers.objects.count(), 1)

    def test_adding_to_a_list_by_its_id_or_title(self):
        one = self._list("Shortlist")
        answer = self._call("add_to_list", list=one.id, streamers=["bigstreamer"])
        self.assertEqual(answer, {
            "id": one.id, "title": "Shortlist", "list_url": f"{SITE}/lists/{one.id}", "added": 1, "already_in_list": 0,
            "not_found": [], "streamers": 1,
        })
        answer = self._call("add_to_list", list=" shortlist", streamers=["bigstreamer", "smallone", "SmallOne", "nobodyhere"])
        self.assertEqual(
            (answer["added"], answer["already_in_list"], answer["not_found"], answer["streamers"]), (1, 1, ["nobodyhere"], 2),
        )
        self.assertEqual(self._logins(one), ["bigstreamer", "smallone"])
        self.assertEqual(self._call("add_to_list", list=str(one.id), streamers="smallone")["already_in_list"], 1)

    def test_which_list_is_meant(self):
        first, second = self._list("Same"), self._list("same")
        self._list("Theirs", owner=self.other)
        self.assertIn(
            f"More than one of your lists is called 'Same' (id {second.id}, made", self._error("add_to_list", list="Same", streamers=["smallone"]),
        )
        self.assertEqual(
            self._error("get_list", list="Nope"),
            f"You have no list called 'Nope'. Your lists: 'same' (id {second.id}); 'Same' (id {first.id}).",
        )
        self.assertIn("list is missing", self._error("get_list"))
        self.assertIn("list must be the list's id from get_lists, or its title.", self._error("get_list", list=["Same"]))
        self.assertIn("streamers must be a list of 1 to 50", self._error("add_to_list", list=first.id, streamers=[]))
        self.assertIn("streamers is missing", self._error("add_to_list", list=first.id))

    def test_another_users_lists_are_never_read_or_changed(self):
        theirs = self._list("Theirs", owner=self.other, profiles=[self.big])
        self.assertEqual(self._error("get_list", list=theirs.id), "You have no list with id %d. You have no lists yet: create_list makes one." % theirs.id)
        self.assertIn("You have no list with id", self._error("add_to_list", list=theirs.id, streamers=["smallone"]))
        self.assertIn("You have no list called 'Theirs'", self._error("get_list", list="Theirs"))
        self.assertEqual(self._call("get_lists")["lists"], [])
        self.assertEqual(self._logins(theirs), ["bigstreamer"])

    def test_an_add_past_the_most_a_list_holds_adds_none(self):
        one = self._list("Full", profiles=[self.big])
        with mock.patch("apps.userlists.lists.MAX_STREAMERS_PER_LIST", 1):
            self.assertEqual(
                self._error("add_to_list", list=one.id, streamers=["smallone"]),
                "A list holds at most 1 streamers, and this would bring it to 2.",
            )
        self.assertEqual(self._logins(one), ["bigstreamer"])

    def test_reading_the_lists(self):
        label = UserLabelForListOfStreamers.objects.create(owner=self.user, title="shooters", color="#0072B2")
        saved = self._list("Saved", profiles=[self.big], search_filters=StreamerSearch({"lang": "en", "peak": "201+"}).explicit_filters())
        by_hand = self._list("By hand", profiles=[self.big, self.small], description="Mine")
        by_hand.labels.set([label])
        answer = self._call("get_lists")
        self.assertEqual((answer["lists_url"], answer["total"]), (f"{SITE}/dashboard", 2))
        self.assertEqual(answer["lists"][0], {
            "id": by_hand.id, "title": "By hand", "note": "Mine", "labels": ["shooters"], "streamers": 2,
            "created_at": by_hand.created_at.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "saved_from_search": None, "list_url": f"{SITE}/lists/{by_hand.id}",
        })
        self.assertEqual(answer["lists"][1]["saved_from_search"]["Language"], "English")
        self.assertEqual(answer["lists"][1]["saved_from_search"]["Max Viewers"], "201+")

        answer = self._call("get_lists", streamer="https://www.twitch.tv/smallone")
        self.assertEqual(answer["streamer"], "smallone")
        self.assertEqual([(one["title"], one["holds_streamer"]) for one in answer["lists"]], [("By hand", True), ("Saved", False)])
        self.assertIn("IndieGameBridge has no profile for nobodyhere", self._error("get_lists", streamer="nobodyhere"))
        self.assertEqual(saved.title, answer["lists"][1]["title"])

    def test_reading_a_list(self):
        gone = self._streamer("gonenow", peak=5)
        one = self._list("By hand", profiles=[self.big, self.small, gone])
        one.entries.filter(streamer_profile=gone).update(description="Asked for a key")
        gone.delete()
        answer = self._call("get_list", list="By hand")
        self.assertEqual(
            (answer["title"], answer["saved_from_search"], answer["language"], answer["total"], answer["page"], answer["pages"]),
            ("By hand", None, None, 3, 1, 1),
        )
        self.assertIn("counted", answer)
        big, small, removed = answer["streamers"]
        self.assertEqual((big["login"], big["profile_url"], big["note"]), ("bigstreamer", f"{SITE}/streamers/bigstreamer", ""))
        # A list made by hand shows each streamer in their main language.
        self.assertEqual(big["last_4_weeks"]["language"], "English")
        self.assertEqual(big["last_4_weeks"]["time_streamed"], "60 h 0 min")
        self.assertEqual((small["last_4_weeks"]["language"], small["last_4_weeks"]["streams"]), ("German", 4))
        self.assertEqual({key: removed[key] for key in ("removed", "note")}, {"removed": True, "note": "Asked for a key"})
        self.assertNotIn("login", removed)

    def test_a_list_saved_from_a_search_reads_in_its_language(self):
        quiet = self._streamer("quietnow", peak=5)
        StreamerSearchStats.objects.filter(streamer_profile=quiet).delete()
        one = self._list("Saved", profiles=[self.big, self.small, quiet], search_filters=StreamerSearch({"lang": "en"}).explicit_filters())
        answer = self._call("get_list", list=one.id)
        self.assertEqual(answer["language"], "English")
        big, small, quiet = answer["streamers"]
        self.assertNotIn("language", big["last_4_weeks"])
        # No streams in the list's language: their main one, named.
        self.assertEqual(small["last_4_weeks"]["language"], "German")
        self.assertIsNone(quiet["last_4_weeks"])

    def test_a_lists_pages(self):
        one = self._list("Paged", profiles=[self.big, self.small])
        with mock.patch("apps.userlists.lists.PAGE_SIZE", 1):
            answer = self._call("get_list", list=one.id, page=2)
        self.assertEqual((answer["page"], answer["pages"], [row["login"] for row in answer["streamers"]]), (2, 2, ["smallone"]))
        self.assertIn("page must be a whole number from 1.", self._error("get_list", list=one.id, page=0))


class DefinitionsTests(ToolsTestCase):
    def test_every_tool_described_has_its_handler_and_scope(self):
        names = [tool["name"] for tool in tools.definitions()]
        self.assertEqual(names, list(tools.HANDLERS))
        self.assertEqual(names, list(tools.TOOL_SCOPES))
