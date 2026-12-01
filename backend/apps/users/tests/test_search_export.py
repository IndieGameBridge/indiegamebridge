"""Tests for the admin's streamer searches: the list, and exporting the newest as a CSV file."""

import csv
import io
from datetime import UTC, datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.streams.models import Game, GameGenre
from apps.streams.search import StreamerSearch
from apps.users.models import SearchSnapshot

User = get_user_model()

HEADER = [
    "sitting", "searched_at_utc", "search_in_sitting", "minutes_since_previous_search", "matches",
    "language", "max_viewers", "avg_viewers_min", "avg_viewers_max", "streams_min", "streams_max",
    "hours_min", "hours_max", "genres", "evening", "game", "staff",
]


class SearchExportTests(TestCase):
    def setUp(self):
        for host_genre_id, name in ((15, "Strategy"), (32, "Indie")):
            GameGenre.objects.create(host_genre_id=host_genre_id, host_name=name, host_url="", slug=name.lower())
        # The form's genre options come from the rows above.
        StreamerSearch.get_filters_config.cache_clear()
        self.client.force_login(User.objects.create_superuser(username="admin", password="unused"))

    def _search(self, sitting, when, matches=12, staff=False, **filters):
        snapshot = SearchSnapshot.objects.create(
            sitting=sitting, filters=StreamerSearch(filters).explicit_filters(), matches=matches, staff=staff,
        )
        SearchSnapshot.objects.filter(pk=snapshot.pk).update(created_at=when)

    def _export(self):
        response = self.client.get(reverse("admin:users_searchsnapshot_export"))
        return response, list(csv.reader(io.StringIO(response.content.decode())))

    def test_numbers_each_sittings_searches_and_the_minutes_between_them(self):
        self._search(40, datetime(2026, 10, 1, 9, 0, tzinfo=UTC))
        # Another sitting's search in between doesn't count in this one.
        self._search(41, datetime(2026, 10, 1, 9, 5, tzinfo=UTC))
        self._search(40, datetime(2026, 10, 1, 9, 12, 40, tzinfo=UTC), matches=7400, lang="de", peak="any")

        _, (header, newest, other, first) = self._export()

        self.assertEqual(header, HEADER)
        self.assertEqual(newest, [
            "40", "2026-10-01 09:12", "2", "12", "7400",
            "de", "any", "any", "any", "8", "any", "8", "any", "any", "any", "any", "no",
        ])
        self.assertEqual(other[:4], ["41", "2026-10-01 09:05", "1", ""])
        self.assertEqual(first[:7], ["40", "2026-10-01 09:00", "1", "", "12", "en", "51-200"])

    def test_names_the_genres_picked(self):
        self._search(1, datetime(2026, 10, 1, tzinfo=UTC), genres="15", genres3="32")

        _, (_, row) = self._export()

        self.assertEqual(row[HEADER.index("genres")], "Strategy + Indie")

    def test_names_the_game_a_game_pages_link_narrowed_to(self):
        Game.objects.create(host_game_id=123, host_name="Hollow Knight", category=Game.Category.ISGAME)
        self._search(1, datetime(2026, 10, 1, tzinfo=UTC), game="123")

        _, (_, row) = self._export()

        self.assertEqual(row[HEADER.index("game")], "Hollow Knight")

    def test_lists_the_evening_parts_ticked(self):
        self._search(1, datetime(2026, 10, 1, tzinfo=UTC), evening=["europe", "americas"])
        # Every box ticked is no filter.
        self._search(2, datetime(2026, 10, 1, 1, tzinfo=UTC), evening=["asia", "europe", "americas"])

        _, (_, every_part, two_parts) = self._export()

        self.assertEqual(two_parts[HEADER.index("evening")], "europe + americas")
        self.assertEqual(every_part[HEADER.index("evening")], "any")

    def test_marks_staff_searches(self):
        self._search(1, datetime(2026, 10, 1, tzinfo=UTC), staff=True)

        _, (_, row) = self._export()

        self.assertEqual(row[HEADER.index("staff")], "yes")

    def test_the_list_shows_what_narrowed_each_search_and_offers_the_export(self):
        self._search(1, datetime(2026, 10, 1, tzinfo=UTC), genres="15", avgmin="5", avgmax="200", hoursmin="any")

        response = self.client.get(reverse("admin:users_searchsnapshot_changelist"))

        self.assertContains(
            response, "Max Viewers: 51-200; Avg Viewers: 5–200; Streams: 8+; Game Genre #1: Strategy; Language: English",
        )
        self.assertContains(response, f'action="{reverse("admin:users_searchsnapshot_export")}"')

    def test_the_file_is_named_for_streamer_searches(self):
        response, _ = self._export()

        self.assertIn('filename="indiegamebridge-streamer-searches-last-100-', response["Content-Disposition"])
