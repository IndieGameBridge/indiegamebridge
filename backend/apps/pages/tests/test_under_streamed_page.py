"""Tests for the under-streamed games page's text, apps.pages.cached_pages.under_streamed: its rules
and their numbers come from the code, its form offers every page language and evening window, and
the Games pages link to it."""

from django.test import SimpleTestCase, TestCase

from apps.pages.cached_pages import GamesPageBuilder, UnderStreamedPageBuilder
from apps.streams.languages import PAGE_LANGUAGES


class UnderStreamedPageTests(SimpleTestCase):
    def setUp(self):
        self.content = UnderStreamedPageBuilder().build_content()

    def test_the_rules_are_the_codes(self):
        rules = " ".join(self.content["notes"])

        self.assertIn("at least 1,000 Steam players", rules)
        self.assertIn("at least 4 Twitch viewers for every 1,000 Steam players", rules)
        self.assertIn("at most 10 of its streams live in the language", rules)
        self.assertIn("only the top 50 of each list are shown", rules)

    def test_it_says_when_each_evenings_players_are_read(self):
        self.assertIn(
            "taken at 03:00 UTC in the evening in the Americas, 19:00 UTC in Europe & Africa and 11:00 UTC in"
            " Asia & Oceania",
            self.content["notes"][0],
        )

    def test_it_says_the_viewers_are_those_of_every_language(self):
        # The streams beside them are the list's language's alone.
        self.assertEqual(self.content["labels"]["viewers_column"], "Twitch viewers, all languages")
        [note] = [note for note in self.content["notes"] if note.startswith("Twitch viewers:")]
        self.assertIn("in all 13 languages together", note)

    def test_it_offers_every_page_language_and_evening(self):
        form = self.content["choices"]

        self.assertEqual([one["code"] for one in form["languages"]], list(PAGE_LANGUAGES))
        self.assertEqual(
            [one["label"] for one in form["windows"]],
            ["Americas (23:00–07:00 UTC)", "Europe & Africa (15:00–23:00 UTC)", "Asia & Oceania (07:00–15:00 UTC)"],
        )


class GamesLinkTests(TestCase):
    def test_the_games_pages_link_to_it(self):
        link = GamesPageBuilder().build_content()["under_streamed"]

        self.assertEqual(link["url"], "/games/under-streamed")
