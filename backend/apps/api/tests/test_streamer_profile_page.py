"""Tests for the streamer profile page's content (GET /pages/streamer_profile/?twitch_login=...)."""

from datetime import date, datetime, timezone as dt_timezone

from django.test import TestCase
from rest_framework.test import APIRequestFactory

from apps.api.views import CachedPageContentView
from apps.pages.models import CachedPage
from apps.streams.models import ArchivedMonth, Game, StreamerMonthStats, StreamerProfile


class ProfilePageTestCase(TestCase):
    """The page's cached text and one streamer."""

    def setUp(self):
        self.factory = APIRequestFactory()
        CachedPage.objects.create(
            key="streamer_profile", content={"title": "Streamer: %streamer_display_name%"},
        )
        self.streamer = StreamerProfile.objects.create(
            host=StreamerProfile.Host.TWITCH,
            host_user_id=1,
            host_login="solo",
            host_display_name="Solo",
        )

    def _get(self, twitch_login):
        request = self.factory.get("/pages/streamer_profile/", {"twitch_login": twitch_login})
        return CachedPageContentView.as_view()(request, key="streamer_profile")


class StreamerProfilePageTests(ProfilePageTestCase):
    def test_carries_the_profile_id_for_add_to_list(self):
        response = self._get("solo")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["title"], "Streamer: Solo")
        self.assertEqual(response.data["profile_id"], self.streamer.id)

    def test_an_unknown_streamer_has_no_profile_id(self):
        response = self._get("nobody")

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["profile_id"])
        self.assertEqual(response.data["months"], [])


class StreamerProfileMonthsTests(ProfilePageTestCase):
    def setUp(self):
        super().setUp()
        counted = datetime(2026, 12, 1, 11, tzinfo=dt_timezone.utc)
        for month in (8, 9, 10, 11, 12):
            ArchivedMonth.objects.create(
                month=date(2026, month, 1), file_name=f"2026-{month:02}.parquet", streams_count=1,
                first_stream_id=1, last_stream_id=1, file_size=1, sha256="0" * 64,
                # December's file is written, but its streamer months aren't counted yet.
                streamer_stats_computed_at=counted if month < 12 else None,
            )
        Game.objects.create(host_game_id=33, host_name="Game 33", category=Game.Category.ISGAME)
        Game.objects.create(host_game_id=509658, host_name="Just Chatting", category=Game.Category.ISNONGAME)

    def _month(self, month, streamer=None, **numbers):
        defaults = dict(language="en", streams=14, days=11, seconds=188280, avg_viewers=34, peak_viewers=1200,
                        game_ids=[33, 509658, 777])
        StreamerMonthStats.objects.create(
            streamer_profile=streamer or self.streamer, month=date(2026, month, 1), **(defaults | numbers),
        )

    def test_lists_the_months_since_the_first_one_streamed_newest_first(self):
        self._month(9, streams=2, days=2, seconds=5400, avg_viewers=5, peak_viewers=9, game_ids=[33])
        self._month(11)

        months = self._get("solo").data["months"]

        self.assertEqual(months, [
            # A category unknown to the games table shows as N/A.
            {"month": "Nov 2026", "cells": ["14", "11", "52.3", "34", "1,200", "Game 33, Just Chatting, N/A"]},
            # No streams in October: zeros, so the gap shows.
            {"month": "Oct 2026", "cells": ["0", "0", "0", "0", "0", "None"]},
            {"month": "Sep 2026", "cells": ["2", "2", "1.5", "5", "9", "Game 33"]},
        ])

    def test_the_month_a_language_began_shows_its_days(self):
        self._month(11, language="ru")

        months = self._get("solo").data["months"]

        self.assertEqual([month["month"] for month in months], ["21–30 Nov 2026"])

    def test_another_streamers_months_stay_off(self):
        other = StreamerProfile.objects.create(
            host=StreamerProfile.Host.TWITCH, host_user_id=2, host_login="other", host_display_name="Other",
        )
        self._month(10, streamer=other)

        self.assertEqual(self._get("solo").data["months"], [])
