"""Tests for the admin's Games searches: the list, its name filter, and exporting the newest as a
CSV file."""

import csv
import io
from datetime import UTC, datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.streams.game_search import GameSearch
from apps.streams.models import GameGenre
from apps.users.models import GameSearchSnapshot

User = get_user_model()

HEADER = [
    "sitting", "searched_at_utc", "search_in_sitting", "minutes_since_previous_search", "matches",
    "language", "max_viewers", "genres", "release_year", "name", "found", "staff",
]


class GameSearchExportTests(TestCase):
    def setUp(self):
        for host_genre_id, name in ((15, "Strategy"), (32, "Indie")):
            GameGenre.objects.create(host_genre_id=host_genre_id, host_name=name, host_url="", slug=name.lower())
        # The form's genre options come from the rows above.
        GameSearch.get_filters_config.cache_clear()
        self.client.force_login(User.objects.create_superuser(username="admin", password="unused"))

    def _search(self, sitting, when, matches=12, found=(), staff=False, **filters):
        snapshot = GameSearchSnapshot.objects.create(
            sitting=sitting, filters=GameSearch(filters).explicit_filters(), matches=matches, found=list(found),
            staff=staff,
        )
        GameSearchSnapshot.objects.filter(pk=snapshot.pk).update(created_at=when)

    def _export(self):
        response = self.client.get(reverse("admin:users_gamesearchsnapshot_export"))
        return response, list(csv.reader(io.StringIO(response.content.decode())))

    def test_numbers_each_sittings_searches_and_lists_what_a_name_found(self):
        self._search(40, datetime(2026, 10, 1, 9, 0, tzinfo=UTC), matches=34000)
        # Another sitting's search in between doesn't count in this one.
        self._search(41, datetime(2026, 10, 1, 9, 5, tzinfo=UTC))
        self._search(
            40, datetime(2026, 10, 1, 9, 12, 40, tzinfo=UTC), matches=2,
            found=["Warhammer 40,000: Darktide", "Warhammer 40,000: Space Marine 2"], lang="de", name="warhammer 40",
        )

        response, (header, newest, other, first) = self._export()

        self.assertEqual(header, HEADER)
        self.assertEqual(newest, [
            "40", "2026-10-01 09:12", "2", "12", "2", "de", "any", "any", "any", "warhammer 40",
            "Warhammer 40,000: Darktide | Warhammer 40,000: Space Marine 2", "no",
        ])
        self.assertEqual(other[:4], ["41", "2026-10-01 09:05", "1", ""])
        self.assertEqual(first, ["40", "2026-10-01 09:00", "1", "", "34000", "all", "any", "any", "any", "", "", "no"])
        self.assertIn('filename="indiegamebridge-game-searches-last-100-', response["Content-Disposition"])

    def test_names_the_genres_and_gives_the_size_and_year(self):
        self._search(1, datetime(2026, 10, 1, tzinfo=UTC), peak="11-20", genres="15", genres3="32")

        _, (_, row) = self._export()

        self.assertEqual(row[HEADER.index("max_viewers")], "11-20")
        self.assertEqual(row[HEADER.index("genres")], "Strategy + Indie")

    def test_marks_staff_searches(self):
        self._search(1, datetime(2026, 10, 1, tzinfo=UTC), staff=True)

        _, (_, row) = self._export()

        self.assertEqual(row[HEADER.index("staff")], "yes")

    def test_the_list_describes_each_search_and_shows_what_a_name_found(self):
        self._search(1, datetime(2026, 10, 1, tzinfo=UTC), found=["Hollow Knight"], genres="32", name="hollow")

        response = self.client.get(reverse("admin:users_gamesearchsnapshot_changelist"))

        self.assertContains(response, "Language: All languages; Game Genre #1: Indie; Game Name: hollow")
        self.assertContains(response, "Hollow Knight")
        self.assertContains(response, f'action="{reverse("admin:users_gamesearchsnapshot_export")}"')

    def test_the_list_filters_the_searches_by_name(self):
        self._search(1, datetime(2026, 10, 1, tzinfo=UTC), name="stardew")
        self._search(2, datetime(2026, 10, 1, 1, tzinfo=UTC), lang="fr")

        url = reverse("admin:users_gamesearchsnapshot_changelist")
        by_name = self.client.get(url, {"by_name": "yes"})
        without = self.client.get(url, {"by_name": "no"})

        self.assertContains(by_name, "Game Name: stardew")
        self.assertNotContains(by_name, "Language: French")
        self.assertContains(without, "Language: French")
        self.assertNotContains(without, "Game Name: stardew")
