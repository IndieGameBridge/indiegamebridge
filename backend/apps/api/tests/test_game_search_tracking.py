"""Tests for recording Games page searches (GET /games/): which searches get a GameSearchSnapshot,
what it keeps of a search by name, and how one person's searches share a sitting without naming
them."""

from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework_simplejwt.tokens import AccessToken

from apps.api.views import GameSearchView
from apps.streams.game_search import GameSearch
from apps.streams.tests.test_game_stats import GameStatsTestCase
from apps.users.models import AccountSettings, GameSearchSnapshot

User = get_user_model()


class GameSearchTrackingTests(GameStatsTestCase):
    def setUp(self):
        super().setUp()
        self.factory = APIRequestFactory()
        self.user = User.objects.create_user(username="dev")
        # The most streamed first: Hollow Knight: Silksong, Hollow Knight, Stardew Valley.
        for streams, name in ((3, "Hollow Knight: Silksong"), (2, "Hollow Knight"), (1, "Stardew Valley")):
            self._streams(self._game(name), streams, age=0)
        self._rebuild()

    def _search(self, query="", user=None, page_size=2):
        request = self.factory.get(f"/games/?{query}")
        if user is not False:
            force_authenticate(request, user=user or self.user)
        # Two a page by default, so the three games make two pages.
        with mock.patch("apps.api.views.GAME_PAGE_SIZE", page_size):
            response = GameSearchView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        return response

    def _search_with_cookie(self, token):
        """The way the Games page calls: with the user's access cookie forwarded."""
        request = self.factory.get("/games/", HTTP_COOKIE=f"{settings.JWT_ACCESS_COOKIE_NAME}={token}")
        response = GameSearchView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        return response

    def test_records_a_name_search_with_every_filter_its_matches_and_the_games_it_found(self):
        self._search("lang=en&name=+hollow+")

        snapshot = GameSearchSnapshot.objects.get()
        self.assertEqual(snapshot.filters, {
            "lang": "en", "peak": "any", "genres": "any", "genres2": "any", "genres3": "any", "year": "any",
            "name": "hollow",
        })
        self.assertEqual(snapshot.filters, GameSearch({"lang": "en", "name": "hollow"}).explicit_filters())
        self.assertEqual(snapshot.matches, 2)
        self.assertEqual(snapshot.found, ["Hollow Knight: Silksong", "Hollow Knight"])
        self.assertFalse(snapshot.staff)

    def test_a_name_search_keeps_only_its_first_games(self):
        for number in range(4):
            self._streams(self._game(f"Pokémon {number}"), 1, age=1)
        self._rebuild()

        self._search("name=pokemon", page_size=50)

        snapshot = GameSearchSnapshot.objects.get()
        self.assertEqual(snapshot.matches, 4)
        self.assertEqual(len(snapshot.found), 3)

    def test_a_search_without_a_name_keeps_no_games(self):
        self._search()

        snapshot = GameSearchSnapshot.objects.get()
        self.assertEqual((snapshot.filters["lang"], snapshot.filters["name"]), ("all", ""))
        self.assertEqual((snapshot.matches, snapshot.found), (3, []))

    def test_a_name_that_finds_nothing_is_kept_too(self):
        self._search("name=hades")

        snapshot = GameSearchSnapshot.objects.get()
        self.assertEqual((snapshot.filters["name"], snapshot.matches, snapshot.found), ("hades", 0, []))

    def test_stores_nothing_that_names_the_user(self):
        self._search()

        self.assertEqual(
            set(GameSearchSnapshot.objects.values().get()),
            {"id", "sitting", "filters", "matches", "found", "staff", "created_at"},
        )

    def test_paging_on_records_nothing_new(self):
        self._search()
        self._search("p=2")

        self.assertEqual(GameSearchSnapshot.objects.count(), 1)

    def test_a_later_page_alone_records_nothing(self):
        self._search("p=2")

        self.assertFalse(GameSearchSnapshot.objects.exists())

    def test_the_same_search_again_soon_counts_once(self):
        self._search("name=hollow")
        # The same filters, spelled out differently.
        self._search("lang=all&peak=any&name=++hollow&p=1")

        self.assertEqual(GameSearchSnapshot.objects.count(), 1)

    def test_another_search_counts(self):
        self._search()
        self._search("name=stardew")

        self.assertEqual(
            [snapshot.filters["name"] for snapshot in GameSearchSnapshot.objects.order_by("created_at")], ["", "stardew"],
        )

    def test_searches_close_together_share_a_sitting_numbered_by_the_first(self):
        self._search()
        self._search("name=hollow")

        first, second = GameSearchSnapshot.objects.order_by("created_at")
        self.assertEqual((first.sitting, second.sitting), (first.pk, first.pk))

    def test_a_search_after_the_gap_starts_a_new_sitting(self):
        self._search()
        # What the cache holds about a user's searches runs out once the gap passes.
        cache.clear()
        self._search("name=hollow")

        first, second = GameSearchSnapshot.objects.order_by("created_at")
        self.assertEqual((first.sitting, second.sitting), (first.pk, second.pk))

    def test_another_users_same_search_counts_in_a_sitting_of_its_own(self):
        self._search()
        self._search(user=User.objects.create_user(username="other"))

        self.assertEqual(GameSearchSnapshot.objects.values("sitting").distinct().count(), 2)

    def test_marks_a_staff_members_search(self):
        self.user.is_staff = True
        self.user.save()

        self._search()

        self.assertTrue(GameSearchSnapshot.objects.get().staff)

    def test_the_searches_stay_when_the_account_is_deleted(self):
        self._search()

        self.user.delete()

        self.assertEqual(GameSearchSnapshot.objects.count(), 1)

    def test_records_nothing_for_a_user_who_turned_tracking_off(self):
        AccountSettings.objects.create(user=self.user, allow_tracking=False)

        self._search()

        self.assertFalse(GameSearchSnapshot.objects.exists())

    def test_records_nothing_for_a_logged_out_request(self):
        self._search(user=False)

        self.assertFalse(GameSearchSnapshot.objects.exists())

    def test_records_a_search_whose_cookie_the_page_forwards(self):
        self.user.is_staff = True
        self.user.save()

        self._search_with_cookie(AccessToken.for_user(self.user))

        # Only a signed-in search is recorded, and the staff mark comes from the cookie's user.
        self.assertTrue(GameSearchSnapshot.objects.get().staff)

    def test_a_cookie_that_doesnt_validate_reads_as_logged_out(self):
        response = self._search_with_cookie("not-a-token")

        self.assertEqual(response.data["total"], 3)
        self.assertFalse(GameSearchSnapshot.objects.exists())

    def test_the_results_still_come_when_recording_fails(self):
        with mock.patch.object(GameSearchSnapshot.objects, "create", side_effect=RuntimeError("db down")):
            with self.assertLogs("apps.api", level="ERROR"):
                response = self._search()

        self.assertEqual([row["name"] for row in response.data["results"]], ["Hollow Knight: Silksong", "Hollow Knight"])
