"""Tests for the Home page's streamer finder: the login read from what's typed or pasted, the
lookup endpoint (GET /api/streamers/find/?q=...), and the records of its use."""

from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from rest_framework_simplejwt.tokens import AccessToken

from apps.streams.models import StreamerProfile
from apps.streams.streamer_lookup import twitch_login_from
from apps.users.models import AccountSettings, StreamerLookupSnapshot

User = get_user_model()


class TwitchLoginFromTests(SimpleTestCase):
    def test_reads_the_login_from_a_login_a_mention_or_a_channel_link(self):
        for text in (
            "shroud",
            " Shroud ",
            "@shroud",
            "twitch.tv/shroud",
            "www.twitch.tv/shroud",
            "https://www.twitch.tv/shroud",
            "http://m.twitch.tv/Shroud/videos?filter=archives",
            "https://twitch.tv/shroud#chat",
        ):
            with self.subTest(text=text):
                self.assertEqual(twitch_login_from(text), "shroud")

    def test_finds_no_login_in_anything_else(self):
        for text in (
            "",
            "   ",
            "@",
            "twitch.tv/",
            "two words",
            "https://www.youtube.com/@shroud",
            "https://clips.twitch.tv/SomeClip",
            # Twitch logins stop at 25 characters.
            "x" * 26,
            "shroud" + " " * 300 + "x",
        ):
            with self.subTest(text=text):
                self.assertIsNone(twitch_login_from(text))


class StreamerLookupViewTests(TestCase):
    def setUp(self):
        # The throttles count in the cache, which outlives a test.
        cache.clear()
        StreamerProfile.objects.create(
            host=StreamerProfile.Host.TWITCH, host_user_id=1, host_login="shroud", host_display_name="Shroud",
        )

    def _find(self, text):
        response = self.client.get(reverse("streamer-lookup"), {"q": text})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_finds_a_streamer_by_a_pasted_channel_link(self):
        self.assertEqual(
            self._find("https://www.twitch.tv/Shroud/videos"),
            {"valid": True, "profile": {"login": "shroud", "display_name": "Shroud"}},
        )

    def test_says_when_no_streamer_has_the_login(self):
        self.assertEqual(self._find("nobody_here"), {"valid": True, "profile": None})

    def test_says_when_the_text_holds_no_login(self):
        self.assertEqual(self._find("https://www.youtube.com/@shroud"), {"valid": False, "profile": None})

    def test_takes_no_notice_of_a_bad_access_token(self):
        # A stale or forged token reads as logged out, so it can't turn the lookup into a 401.
        self.client.cookies[settings.JWT_ACCESS_COOKIE_NAME] = "not-a-token"

        self.assertEqual(self._find("shroud")["profile"]["login"], "shroud")


class StreamerLookupTrackingTests(TestCase):
    """A signed-in user's lookups are recorded: their outcome, never the text or the streamer."""

    def setUp(self):
        # The throttles and the sittings live in the cache, which outlives a test.
        cache.clear()
        StreamerProfile.objects.create(
            host=StreamerProfile.Host.TWITCH, host_user_id=1, host_login="shroud", host_display_name="Shroud",
        )
        self.user = User.objects.create_user(username="dev")

    def _find(self, text, user=None):
        """The way the finder calls, through the proxy that passes the browser's cookies on."""
        if user is not False:
            self.client.cookies[settings.JWT_ACCESS_COOKIE_NAME] = str(AccessToken.for_user(user or self.user))
        response = self.client.get(reverse("streamer-lookup"), {"q": text})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _outcomes(self):
        return list(StreamerLookupSnapshot.objects.order_by("created_at").values_list("outcome", flat=True))

    def test_records_each_lookups_outcome(self):
        self._find("twitch.tv/Shroud")
        self._find("nobody_here")
        self._find("two words")

        self.assertEqual(self._outcomes(), ["found", "not_found", "not_a_login"])

    def test_stores_neither_the_text_nor_the_streamer_nor_the_user(self):
        self._find("shroud")

        self.assertEqual(
            set(StreamerLookupSnapshot.objects.values().get()), {"id", "sitting", "outcome", "staff", "created_at"},
        )

    def test_the_same_lookup_again_counts_again(self):
        # Each is a form sent on purpose: neither a reload nor Back sends it again.
        self._find("shroud")
        self._find("shroud")

        self.assertEqual(self._outcomes(), ["found", "found"])

    def test_lookups_close_together_share_a_sitting_numbered_by_the_first(self):
        self._find("shroud")
        self._find("nobody_here")

        first, second = StreamerLookupSnapshot.objects.order_by("created_at")
        self.assertEqual((first.sitting, second.sitting), (first.pk, first.pk))

    def test_a_lookup_after_the_gap_starts_a_new_sitting(self):
        self._find("shroud")
        cache.clear()
        self._find("shroud")

        first, second = StreamerLookupSnapshot.objects.order_by("created_at")
        self.assertEqual((first.sitting, second.sitting), (first.pk, second.pk))

    def test_marks_a_staff_members_lookup(self):
        self.user.is_staff = True
        self.user.save()

        self._find("shroud")

        self.assertTrue(StreamerLookupSnapshot.objects.get().staff)

    def test_records_nothing_for_a_user_who_turned_tracking_off(self):
        AccountSettings.objects.create(user=self.user, allow_tracking=False)

        self.assertEqual(self._find("shroud")["profile"]["login"], "shroud")
        self.assertFalse(StreamerLookupSnapshot.objects.exists())

    def test_records_nothing_for_a_logged_out_visitor(self):
        self._find("shroud", user=False)

        self.assertFalse(StreamerLookupSnapshot.objects.exists())

    def test_records_nothing_for_a_token_that_doesnt_validate(self):
        self.client.cookies[settings.JWT_ACCESS_COOKIE_NAME] = "not-a-token"

        self._find("shroud", user=False)

        self.assertFalse(StreamerLookupSnapshot.objects.exists())

    def test_the_answer_still_comes_when_recording_fails(self):
        with mock.patch.object(StreamerLookupSnapshot.objects, "create", side_effect=RuntimeError("db down")):
            with self.assertLogs("apps.api", level="ERROR"):
                data = self._find("shroud")

        self.assertEqual(data["profile"]["login"], "shroud")
