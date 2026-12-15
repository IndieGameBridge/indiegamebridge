"""Tests for a streamer profile's numbers, apps.streams.profile: the 28 days they cover, the same days
as its day by day chart, and the time they were counted at."""

from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from apps.streams.models import Stream, StreamerProfile, StreamerProfileCache
from apps.streams.profile import StreamerProfileStreams


def utc(*moment):
    return datetime(*moment, tzinfo=dt_timezone.utc)


# Counted at 00:58 UTC on 15 December, the profile covers 18 November to 15 December.
NOW = utc(2026, 12, 15, 0, 58)


class ProfileDaysTests(TestCase):
    def setUp(self):
        self.profile = StreamerProfile.objects.create(
            host=StreamerProfile.Host.TWITCH, host_user_id=1, host_login="solo", host_display_name="Solo",
        )
        self.next_id = 0

    def _stream(self, started_at, hours=2.0):
        self.next_id += 1
        Stream.objects.create(
            streamer_profile=self.profile, host_stream_id=self.next_id, status=Stream.Status.APPROVED,
            language="en", started_at=started_at, finished_at=started_at + timedelta(hours=hours),
            duration=int(hours * 3600), max_viewers=10, avg_viewers=5, snapshots=[],
        )

    def _results(self):
        with mock.patch.object(timezone, "now", return_value=NOW):
            return StreamerProfileStreams(self.profile).results()

    def test_the_numbers_count_the_streams_the_chart_shows(self):
        # It ended inside the last 28 times 24 hours, but started the day before the chart's first day.
        self._stream(utc(2026, 11, 17, 22), hours=3)
        self._stream(utc(2026, 11, 18, 0))
        self._stream(utc(2026, 12, 15, 0, 5), hours=0.5)

        payload = self._results()

        daily = payload["stats"]["daily"]
        self.assertEqual(len(daily), 28)
        self.assertEqual((daily[0]["x"], daily[0]["month"], daily[0]["streams"]), ("Tue 15", "December", 1))
        self.assertEqual((daily[-1]["x"], daily[-1]["month"], daily[-1]["streams"]), ("Wed 18", "November", 1))
        self.assertEqual(payload["stats"]["recent"]["streams"], 2)
        self.assertEqual(sum(day["streams"] for day in daily), 2)
        self.assertEqual(payload["stats"]["recent"]["duration"], "2 h 30 min")
        self.assertEqual(len(payload["streams"]), 2)

    def test_it_says_when_it_was_counted(self):
        self.assertEqual(self._results()["counted_at"], NOW.isoformat())

    def test_one_cached_before_it_said_so_is_counted_again(self):
        self._stream(utc(2026, 12, 14, 20))
        with mock.patch.object(timezone, "now", return_value=NOW):
            StreamerProfileCache.objects.create(streamer_profile=self.profile, content={"streams": [], "stats": None})

        payload = self._results()

        self.assertEqual(payload["counted_at"], NOW.isoformat())
        self.assertEqual(payload["stats"]["recent"]["streams"], 1)
        self.assertIn("counted_at", StreamerProfileCache.objects.get().content)

    def test_one_counted_within_the_hour_is_read_from_the_cache(self):
        self._results()
        self._stream(utc(2026, 12, 14, 20))

        self.assertEqual(self._results()["stats"]["recent"]["streams"], 0)
