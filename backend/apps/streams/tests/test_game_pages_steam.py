"""Tests for what the game pages show from outside Twitch: the About section, from IGDB and the
Steam store, and the Steam section, Steam players against Twitch streams at each reading."""

from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from unittest import mock

from django.test import TestCase

from apps.streams.game_pages import GameAboutContent, GameSteamContent, page_content
from apps.streams.languages import LANGUAGE_NAMES
from apps.streams.models import Game, GamePage, SteamReading, SteamStoreReading
from apps.streams.tests.test_game_pages import BASELINES, NUMBERS

NOW = datetime(2026, 12, 2, 20, 0, tzinfo=dt_timezone.utc)
# The readings' times: the middle of the evening in the Americas, in Asia & Oceania, in Europe & Africa.
AMERICAS, ASIA, EUROPE = time(3, 5), time(11, 5), time(19, 5)


class SteamTestCase(TestCase):
    def setUp(self):
        self.game = Game.objects.create(
            host_game_id=33, host_name="Tower", category=Game.Category.ISGAME, release_date=date(2024, 5, 1),
            host_url="https://www.igdb.com/games/tower", steam_app_id=413150,
            developers=["Small Studio"], publishers=["Small Studio", "Big Publisher"],
            platforms=["Linux", "PC (Microsoft Windows)"], website_url="https://tower.example/",
        )

    def _reading(self, days_ago, at, players, streams, viewers=0):
        day = (NOW - timedelta(days=days_ago)).date()
        return SteamReading.objects.create(
            game=self.game, taken_at=datetime.combine(day, at, tzinfo=dt_timezone.utc), app_id=413150,
            steam_players=players, twitch_streams=streams, twitch_viewers=viewers,
        )

    def _steam(self, numbers=None):
        return GameSteamContent(self.game, numbers if numbers is not None else NUMBERS, NOW)


class NewestSentenceTests(SteamTestCase):
    def test_each_kind_of_reading(self):
        at = "At 19:05 UTC on 1 December 2026"
        cases = [
            (53515, 63, f"{at}, 53,515 people were playing it on Steam and 63 of its streams were live on Twitch:"
                        " one stream for every 849 players."),
            (1, 1, f"{at}, 1 person was playing it on Steam and 1 of its streams was live on Twitch: about one player"
                   " for each stream."),
            (3, 5, f"{at}, 3 people were playing it on Steam, fewer than its 5 streams live on Twitch."),
            (40, 0, f"{at}, 40 people were playing it on Steam, and none of its streams were live on Twitch."),
            (0, 1, f"{at}, nobody was playing it on Steam, while 1 of its streams was live on Twitch."),
            (0, 0, f"{at}, nobody was playing it on Steam or streaming it on Twitch."),
        ]
        for players, streams, sentence in cases:
            with self.subTest(players=players, streams=streams):
                SteamReading.objects.all().delete()
                self._reading(1, EUROPE, players, streams)
                self.assertEqual(self._steam().newest_sentence(), sentence)

    def test_the_newest_reading_is_the_one_told(self):
        self._reading(2, EUROPE, 100, 1)
        self._reading(1, AMERICAS, 900, 3)
        self.assertIn("At 03:05 UTC on 1 December 2026, 900 people", self._steam().newest_sentence())

    def test_a_game_not_read_lately_keeps_its_sentence_but_has_no_section(self):
        self._reading(40, EUROPE, 100, 2)
        steam = self._steam()
        self.assertIsNone(steam.payload())
        self.assertIn("23 October 2026", steam.newest_sentence())

    def test_nothing_for_a_game_never_read(self):
        steam = self._steam()
        self.assertIsNone(steam.payload())
        self.assertIsNone(steam.newest_sentence())

    def test_an_app_shared_with_other_games_says_so(self):
        for number, name in enumerate(("Tower II", "Tower III", "Tower IV", "Tower V"), 1):
            other = Game.objects.create(host_game_id=40 + number, host_name=name, category=Game.Category.ISGAME,
                                        steam_app_id=413150)
            GamePage.objects.create(game=other, slug=f"tower-{number}", streamers=10 - number)
        self._reading(1, EUROPE, 900, 3)
        steam = self._steam()
        shared = "On Steam it's one app with Tower II, Tower III, Tower IV and 1 more, so its players there include theirs."
        self.assertTrue(steam.newest_sentence().endswith(f"one stream for every 300 players. {shared}"))
        self.assertTrue(steam.payload()["caption"].endswith(shared))

    def test_nothing_for_a_game_that_lost_its_steam_app(self):
        self._reading(1, EUROPE, 100, 2)
        self.game.steam_app_id = None
        self.assertIsNone(self._steam().newest_sentence())


class SteamSectionTests(SteamTestCase):
    def _two_weeks(self):
        """Two days a week apart, each read three times: 100 players a stream in the Americas'
        evening, 500 in Asia & Oceania's, 50 in Europe & Africa's."""
        for days_ago in (1, 8):
            self._reading(days_ago, AMERICAS, 1000, 10, viewers=300)
            self._reading(days_ago, ASIA, 500, 1, viewers=20)
            self._reading(days_ago, EUROPE, 2000, 40, viewers=900)

    def test_the_evenings_west_to_east_with_their_averages(self):
        self._two_weeks()
        windows = self._steam().payload()["windows"]
        self.assertEqual(
            [column["label"] for column in windows["columns"]],
            ["Evening in", "Steam players", "Twitch streams", "Twitch viewers", "Players per stream", "Readings"],
        )
        self.assertEqual([(row["label"], row["note"], row["cells"]) for row in windows["rows"]], [
            ("Americas", "read at about 03:00 UTC", ["1,000", "10", "300", "100", "2"]),
            ("Europe & Africa", "read at about 19:00 UTC", ["2,000", "40", "900", "50", "2"]),
            ("Asia & Oceania", "read at about 11:00 UTC", ["500", "1.0", "20", "500", "2"]),
        ])

    def test_the_weeks_newest_first(self):
        self._two_weeks()
        self._reading(2, EUROPE, 4000, 80)
        weeks = self._steam().payload()["weeks"]
        self.assertEqual([(row["label"], row["cells"][-1]) for row in weeks["rows"]], [
            ("Last week", "4"), ("2 weeks ago", "3"),
        ])

    def test_the_scarcest_evening_against_the_commonest(self):
        self._two_weeks()
        self.assertEqual(
            self._steam().payload()["text"],
            "Its streams were scarcest against its players in the evening in Asia & Oceania: 500 players per stream,"
            " against 50 in the evening in Europe & Africa.",
        )

    def test_evenings_close_to_each_other(self):
        self._reading(1, AMERICAS, 1000, 10)
        self._reading(1, EUROPE, 1100, 10)
        self.assertEqual(
            self._steam().payload()["text"], "Its players per stream were close in every evening: from 100 to 110."
        )
        self._reading(1, ASIA, 1000, 10)
        self._reading(2, EUROPE, 900, 10)
        self.assertEqual(self._steam().payload()["text"], "Its players per stream were close in every evening: about 100.")

    def test_an_evening_with_players_but_no_streams(self):
        self._reading(1, ASIA, 100, 0)
        self._reading(1, EUROPE, 100, 2)
        section = self._steam().payload()
        self.assertEqual(
            section["text"],
            "In the evening in Asia & Oceania, it had players on Steam but no streams on Twitch at any reading.",
        )
        asia = next(row for row in section["windows"]["rows"] if row["label"] == "Asia & Oceania")
        self.assertEqual(asia["cells"][3], "No streams")

    def test_the_americas_take_the(self):
        self._reading(1, AMERICAS, 100, 0)
        self._reading(1, EUROPE, 100, 1)
        self._reading(1, ASIA, 100, 4)
        self.assertEqual(
            self._steam().payload()["text"],
            "In the evening in the Americas, it had players on Steam but no streams on Twitch at any reading. Its"
            " streams were scarcest against its players in the evening in Europe & Africa: 100 players per stream,"
            " against 25 in the evening in Asia & Oceania.",
        )

    def test_each_evening_opens_the_search_in_its_top_language(self):
        self._two_weeks()
        section = self._steam().payload()
        self.assertEqual(
            section["windows"]["rows"][0]["href"],
            "/streamers?game=33&lang=en&evening=americas&peak=any&streamsmin=1&hoursmin=any",
        )
        self.assertEqual(section["links_text"], "Each evening opens the search for its English streamers who stream mostly then.")

    def test_no_search_links_without_streamers(self):
        self._two_weeks()
        section = self._steam(numbers={}).payload()
        self.assertEqual({row["href"] for row in section["windows"]["rows"]}, {None})
        self.assertIsNone(section["links_text"])

    def test_the_caption_says_when_its_readings_start(self):
        self._two_weeks()
        self.assertIn("In these 4 weeks, its readings start on 24 November 2026.", self._steam().payload()["caption"])
        self._reading(27, EUROPE, 10, 1)
        self.assertNotIn("its readings start", self._steam().payload()["caption"])

    def test_readings_older_than_4_weeks_are_left_out(self):
        self._reading(1, EUROPE, 100, 2)
        self._reading(29, EUROPE, 999_999, 1)
        rows = self._steam().payload()["windows"]["rows"]
        self.assertEqual([row["cells"][0] for row in rows], ["100"])


class AboutSectionTests(SteamTestCase):
    def test_the_facts_links_and_structured_data(self):
        SteamStoreReading.objects.create(
            game=self.game, taken_on=date(2026, 11, 30), app_id=413150, reviews=909135, price_cents=1499,
            metacritic=89,
        )
        about = GameAboutContent(self.game, ["Indie", "Simulator"]).payload()
        self.assertEqual(about["title"], "About Tower")
        self.assertEqual(about["facts"], [
            {"label": "Developer", "value": "Small Studio"},
            {"label": "Publishers", "value": "Small Studio and Big Publisher"},
            {"label": "Platforms", "value": "Linux, PC (Microsoft Windows)"},
            {"label": "Released", "value": "1 May 2024"},
            {"label": "On Steam", "value": "$14.99 · 909,135 reviews · Metacritic 89"},
        ])
        self.assertEqual(about["links"], [
            {"label": "Steam store page", "href": "https://store.steampowered.com/app/413150/", "nofollow": False},
            {"label": "IGDB", "href": "https://www.igdb.com/games/tower", "nofollow": False},
            {"label": "Official website", "href": "https://tower.example/", "nofollow": True},
        ])
        self.assertEqual(about["caption"], "The facts come from IGDB; the Steam numbers from its store page on 30 November 2026.")
        self.assertEqual(about["structured"], {
            "name": "Tower",
            "genres": ["Indie", "Simulator"],
            "developers": ["Small Studio"],
            "publishers": ["Small Studio", "Big Publisher"],
            "platforms": ["Linux", "PC (Microsoft Windows)"],
            "released": "2024-05-01",
            "same_as": [
                "https://store.steampowered.com/app/413150/", "https://www.igdb.com/games/tower", "https://tower.example/",
            ],
        })

    def test_the_newest_store_reading_is_the_one_shown(self):
        SteamStoreReading.objects.create(game=self.game, taken_on=date(2026, 11, 20), app_id=413150, price_cents=999)
        SteamStoreReading.objects.create(
            game=self.game, taken_on=date(2026, 11, 27), app_id=413150, is_free=True, early_access=True,
            coming_soon=True, price_cents=999,
        )
        facts = GameAboutContent(self.game, []).payload()["facts"]
        self.assertEqual(facts[-1], {"label": "On Steam", "value": "Coming soon · Early Access · Free"})

    def test_without_a_store_reading_the_facts_alone(self):
        about = GameAboutContent(self.game, []).payload()
        self.assertNotIn("On Steam", [fact["label"] for fact in about["facts"]])
        self.assertEqual(about["caption"], "The facts come from IGDB.")

    def test_no_section_for_a_game_igdb_says_nothing_about(self):
        game = Game.objects.create(host_game_id=34, host_name="Unknown", category=Game.Category.ISGAME)
        self.assertIsNone(GameAboutContent(game, ["Indie"]).payload())


class PageContentTests(SteamTestCase):
    def _content(self):
        page = GamePage.objects.create(game=self.game, slug="tower", streamers=100, numbers=NUMBERS)
        with mock.patch("apps.streams.game_pages.baselines", return_value=BASELINES):
            return page_content(page, now=NOW)

    def test_a_page_with_steam_readings(self):
        self._reading(1, EUROPE, 2000, 40)
        content = self._content()
        self.assertEqual(content["steam"]["title"], "Steam players and Twitch streams")
        self.assertEqual(content["about"]["title"], "About Tower")
        self.assertTrue(content["summary"]["paragraphs"][-1].startswith("At 19:05 UTC on 1 December 2026, 2,000 people"))
        self.assertIn("its Steam players against its Twitch streams", content["seo_description"])
        notes = content["notes"]["items"]
        self.assertIn(
            "The facts about the game come from IGDB, and the Steam store numbers from its Steam store page in the US,"
            " read about once a week.",
            notes,
        )
        self.assertIn(f"the {len(LANGUAGE_NAMES)} broadcast languages the site collects: English, French", notes[-1])

    def test_a_page_without_steam_readings(self):
        content = self._content()
        self.assertIsNone(content["steam"])
        self.assertNotIn("Steam players", content["seo_description"])
        self.assertFalse(any(paragraph.startswith("At ") for paragraph in content["summary"]["paragraphs"]))
        self.assertFalse(any("three times a day" in note for note in content["notes"]["items"]))

    def test_a_page_with_nothing_from_outside_twitch(self):
        for field, value in (("steam_app_id", None), ("developers", []), ("publishers", []), ("platforms", []),
                             ("website_url", ""), ("host_url", ""), ("release_date", None)):
            setattr(self.game, field, value)
        self.game.save()
        content = self._content()
        self.assertIsNone(content["about"])
        self.assertFalse(any("The facts about the game" in note for note in content["notes"]["items"]))
