"""Tests for the precomputed search read-model.

Two layers:
  - rebuild_search_stats turns approved streams into one StreamerSearchStats row
    per (streamer, language) for the last 4 weeks.
  - StreamerSearch filters/sorts that table and shapes the result rows.
"""

from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.streams.languages import PAGE_LANGUAGES
from apps.streams.models import (
    Game,
    GameGenre,
    GamePage,
    Stream,
    StreamerProfile,
    StreamerSearchStats,
)
from apps.streams.search import StreamerSearch

# StreamerSearch applies the search form's defaults to every call (peak 51-200, >= 8
# streams, >= 8 hours), so a bare StreamerSearch() means "the default search",
# not "no filters". The tests below probe one filter at a time against deliberately
# tiny fixtures, so they neutralise the rest explicitly: "any" is the config's
# no-filter sentinel, and streamsmin has no "any" option so it takes its lowest
# value instead. test_default_filters_apply covers the defaults themselves.
NO_FILTERS = {
    "peak": "any",
    "avgmin": "any", "avgmax": "any",
    "streamsmin": 1, "streamsmax": "any",
    "hoursmin": "any", "hoursmax": "any",
}


class RebuildAndSearchTests(TestCase):
    def setUp(self):
        # Both are process-cached; clear so each test builds them from its own
        # GameGenre rows rather than a prior test's empty snapshot.
        StreamerSearch.get_filters_config.cache_clear()
        StreamerSearch._genre_name_map.cache_clear()

    def _make_genres(self):
        for genre_id, name in ((10, "Action"), (20, "Puzzle"), (30, "Racing")):
            GameGenre.objects.create(
                host_genre_id=genre_id, host_name=name, host_url="", slug=name.lower(),
            )

    def _make_streamer(self, host_user_id, login):
        return StreamerProfile.objects.create(
            host=StreamerProfile.Host.TWITCH,
            host_user_id=host_user_id,
            host_login=login,
            host_display_name=login.title(),
        )

    def _make_stream(self, profile, host_stream_id, max_viewers, avg_viewers,
                     duration, language="en", genre_ids=None, days_ago=1, started_at=None, host_game_ids=None):
        finished_at = timezone.now() - timedelta(days=days_ago)
        return Stream.objects.create(
            streamer_profile=profile,
            host_stream_id=host_stream_id,
            status=Stream.Status.APPROVED,
            language=language,
            started_at=started_at or finished_at - timedelta(seconds=duration),
            finished_at=finished_at,
            snapshots=[],
            max_viewers=max_viewers,
            avg_viewers=avg_viewers,
            duration=duration,
            genre_ids=genre_ids or [],
            host_game_ids=host_game_ids or [],
        )

    @staticmethod
    def _make_game(host_game_id, name, category=Game.Category.ISGAME):
        return Game.objects.create(host_game_id=host_game_id, igdb_game_id=host_game_id, host_name=name, category=category)

    def _rebuild(self):
        call_command("rebuild_search_stats", stdout=StringIO())

    def _search(self, **overrides):
        """A search with only the filters under test applied (see NO_FILTERS)."""
        return StreamerSearch({**NO_FILTERS, **overrides})

    def _logins(self, results):
        return [row["login"] for row in results]

    def test_aggregates_per_streamer(self):
        streamer = self._make_streamer(1, "solo")
        self._make_stream(streamer, 1, max_viewers=100, avg_viewers=40, duration=3600, genre_ids=[10, 20])
        self._make_stream(streamer, 2, max_viewers=150, avg_viewers=80, duration=7200, genre_ids=[20, 30])

        self._rebuild()

        stats = StreamerSearchStats.objects.get(streamer_profile=streamer, language="en")
        self.assertEqual(stats.peak_viewers, 150)
        self.assertEqual(stats.avg_viewers, 60)  # mean of 40 and 80
        self.assertEqual(stats.total_duration_seconds, 10800)
        self.assertEqual(stats.streams_count, 2)
        self.assertEqual(stats.genre_ids, [10, 20, 30])  # union, de-duped, sorted

    def _started(self, profile, host_stream_id, started_at):
        # An approved stream that started then, and ended two hours later.
        stream = self._make_stream(profile, host_stream_id, 100, 50, 7200, started_at=started_at)
        stream.finished_at = started_at + timedelta(hours=2)
        stream.save(update_fields=["finished_at"])

    @staticmethod
    def _day(year, month, day):
        return int(datetime(year, month, day, tzinfo=dt_timezone.utc).timestamp()) // 86400

    @staticmethod
    def _clock(*moment):
        return mock.patch.object(timezone, "now", return_value=datetime(*moment, tzinfo=dt_timezone.utc))

    def test_active_days_are_the_utc_days_streams_started_on(self):
        streamer = self._make_streamer(1, "solo")
        # Two on one day, and one running past midnight, which counts on the day it started.
        self._started(streamer, 1, datetime(2026, 11, 3, 8, tzinfo=dt_timezone.utc))
        self._started(streamer, 2, datetime(2026, 11, 3, 20, tzinfo=dt_timezone.utc))
        self._started(streamer, 3, datetime(2026, 11, 1, 23, 30, tzinfo=dt_timezone.utc))

        with self._clock(2026, 11, 5, 12):
            self._rebuild()

        stats = StreamerSearchStats.objects.get(streamer_profile=streamer)
        self.assertEqual(stats.active_days, [self._day(2026, 11, 1), self._day(2026, 11, 3)])
        self.assertEqual(stats.streams_count, 3)

    def test_a_result_gives_its_days_as_days_ago_from_today(self):
        streamer = self._make_streamer(1, "solo")
        self._started(streamer, 1, datetime(2026, 11, 5, 8, tzinfo=dt_timezone.utc))
        self._started(streamer, 2, datetime(2026, 11, 2, 8, tzinfo=dt_timezone.utc))

        with self._clock(2026, 11, 5, 12):
            self._rebuild()
            [today_row] = self._search().results()
        with self._clock(2026, 11, 6, 1):
            [next_day_row] = self._search().results()

        self.assertEqual(today_row["days_ago"], [0, 3])
        self.assertEqual(next_day_row["days_ago"], [1, 4])
        self.assertNotIn("active_days", today_row)
        # And the date they count back from.
        self.assertEqual(today_row["today"], "2026-11-05")
        self.assertEqual(next_day_row["today"], "2026-11-06")

    def test_the_28_days_count_each_stream_on_the_day_it_started(self):
        streamer = self._make_streamer(1, "solo")
        # The 28 days counted at noon on 5 November begin on 9 October: this one ended inside
        # them but started the day before, so it isn't counted, as a profile leaves it out.
        self._started(streamer, 1, datetime(2026, 10, 8, 23, tzinfo=dt_timezone.utc))
        self._started(streamer, 2, datetime(2026, 10, 9, 0, tzinfo=dt_timezone.utc))

        with self._clock(2026, 11, 5, 12):
            self._rebuild()

        stats = StreamerSearchStats.objects.get(streamer_profile=streamer)
        self.assertEqual(stats.streams_count, 1)
        self.assertEqual(stats.active_days, [self._day(2026, 10, 9)])

    def test_days_growing_older_doesnt_rewrite_a_row(self):
        streamer = self._make_streamer(1, "solo")
        self._started(streamer, 1, datetime(2026, 11, 3, 8, tzinfo=dt_timezone.utc))
        with self._clock(2026, 11, 5, 12):
            self._rebuild()

        output = StringIO()
        with self._clock(2026, 11, 6, 12):
            call_command("rebuild_search_stats", stdout=output)

        self.assertIn("of which 0 new or changed", output.getvalue())

    def test_a_row_from_before_the_days_were_stored_gets_them(self):
        streamer = self._make_streamer(1, "solo")
        self._started(streamer, 1, datetime(2026, 11, 3, 8, tzinfo=dt_timezone.utc))
        with self._clock(2026, 11, 5, 12):
            self._rebuild()
            StreamerSearchStats.objects.update(active_days=[])
            self._rebuild()

        self.assertEqual(StreamerSearchStats.objects.get().active_days, [self._day(2026, 11, 3)])

    def test_separate_rows_per_language(self):
        bob = self._make_streamer(1, "bob")
        self._make_stream(bob, 1, max_viewers=10, avg_viewers=5, duration=3600, language="en")
        self._make_stream(bob, 2, max_viewers=20, avg_viewers=15, duration=3600, language="fr")
        self._make_stream(bob, 3, max_viewers=30, avg_viewers=25, duration=3600, language="es")

        self._rebuild()

        en = StreamerSearchStats.objects.get(streamer_profile=bob, language="en")
        fr = StreamerSearchStats.objects.get(streamer_profile=bob, language="fr")
        es = StreamerSearchStats.objects.get(streamer_profile=bob, language="es")
        self.assertEqual((en.peak_viewers, en.avg_viewers), (10, 5))
        self.assertEqual((fr.peak_viewers, fr.avg_viewers), (20, 15))
        self.assertEqual((es.peak_viewers, es.avg_viewers), (30, 25))

    def test_streams_outside_window_are_excluded(self):
        active = self._make_streamer(1, "active")
        dormant = self._make_streamer(2, "dormant")
        self._make_stream(active, 1, max_viewers=50, avg_viewers=20, duration=3600, days_ago=1)
        self._make_stream(dormant, 2, max_viewers=50, avg_viewers=20, duration=3600, days_ago=40)

        self._rebuild()

        self.assertTrue(StreamerSearchStats.objects.filter(streamer_profile=active).exists())
        self.assertFalse(StreamerSearchStats.objects.filter(streamer_profile=dormant).exists())

    def test_rebuild_prunes_now_dormant_rows(self):
        streamer = self._make_streamer(1, "solo")
        recent = self._make_stream(streamer, 1, max_viewers=50, avg_viewers=20, duration=3600, days_ago=1)
        self._rebuild()
        self.assertTrue(StreamerSearchStats.objects.filter(streamer_profile=streamer).exists())

        # Stream ages out of the window; a re-run should drop the stale row.
        recent.started_at = recent.finished_at = timezone.now() - timedelta(days=40)
        recent.save(update_fields=["started_at", "finished_at"])
        self._rebuild()

        self.assertFalse(StreamerSearchStats.objects.filter(streamer_profile=streamer).exists())

    def test_search_peak_filter(self):
        low = self._make_streamer(1, "low")
        high = self._make_streamer(2, "high")
        self._make_stream(low, 1, max_viewers=10, avg_viewers=5, duration=3600)
        self._make_stream(high, 2, max_viewers=150, avg_viewers=5, duration=3600)
        self._rebuild()

        results = self._search(peak="51-200").results()

        self.assertEqual(self._logins(results), ["high"])

    def test_search_size_groups_include_their_edges(self):
        for host_user_id, peak in enumerate((10, 11, 20, 21, 200, 201), 1):
            streamer = self._make_streamer(host_user_id, f"peak{peak}")
            self._make_stream(streamer, host_user_id, max_viewers=peak, avg_viewers=5, duration=3600)
        self._rebuild()

        self.assertEqual(self._logins(self._search(peak="3-10").results()), ["peak10"])
        self.assertEqual(self._logins(self._search(peak="11-20").results()), ["peak20", "peak11"])
        self.assertEqual(self._logins(self._search(peak="51-200").results()), ["peak200"])
        self.assertEqual(self._logins(self._search(peak="201+").results()), ["peak201"])

    def test_search_streams_count_filter(self):
        rare = self._make_streamer(1, "rare")
        frequent = self._make_streamer(2, "frequent")
        self._make_stream(rare, 1, max_viewers=50, avg_viewers=20, duration=3600)
        for i in range(5):
            self._make_stream(frequent, 10 + i, max_viewers=50, avg_viewers=20, duration=3600)
        self._rebuild()

        results = self._search(streamsmin="3").results()

        self.assertEqual(self._logins(results), ["frequent"])

    def test_search_hours_filter(self):
        short = self._make_streamer(1, "short")
        long = self._make_streamer(2, "long")
        self._make_stream(short, 1, max_viewers=50, avg_viewers=20, duration=3600)  # 1h
        self._make_stream(long, 2, max_viewers=50, avg_viewers=20, duration=36000)  # 10h
        self._rebuild()

        # hoursmin is entered in hours; rows below 5h total are filtered out.
        results = self._search(hoursmin="5").results()

        self.assertEqual(self._logins(results), ["long"])

    def test_search_sort_peak_then_avg_then_duration(self):
        top_peak = self._make_streamer(1, "toppeak")
        avg_hi = self._make_streamer(2, "avghi")
        avg_lo = self._make_streamer(3, "avglo")
        dur_hi = self._make_streamer(4, "durhi")
        self._make_stream(top_peak, 1, max_viewers=200, avg_viewers=5, duration=1)
        self._make_stream(avg_hi, 2, max_viewers=100, avg_viewers=90, duration=10)
        self._make_stream(avg_lo, 3, max_viewers=100, avg_viewers=50, duration=9000)
        self._make_stream(dur_hi, 4, max_viewers=100, avg_viewers=90, duration=8000)
        self._rebuild()

        results = self._search().results()

        self.assertEqual(self._logins(results), ["toppeak", "durhi", "avghi", "avglo"])

    def test_search_single_genre(self):
        GameGenre.objects.create(host_genre_id=10, host_name="Action", host_url="", slug="action")
        GameGenre.objects.create(host_genre_id=20, host_name="Puzzle", host_url="", slug="puzzle")
        action = self._make_streamer(1, "action")
        puzzle = self._make_streamer(2, "puzzle")
        self._make_stream(action, 1, max_viewers=50, avg_viewers=20, duration=3600, genre_ids=[10])
        self._make_stream(puzzle, 2, max_viewers=50, avg_viewers=20, duration=3600, genre_ids=[20])
        self._rebuild()

        results = self._search(genres="10").results()

        self.assertEqual(self._logins(results), ["action"])
        self.assertEqual(results[0]["genres"], ["Action"])

    def test_search_multiple_genres_are_anded(self):
        self._make_genres()
        both = self._make_streamer(1, "both")
        one_only = self._make_streamer(2, "onlyaction")
        # Two streams, one genre each: the window's genre set is the union, so the
        # streamer qualifies without ever having played a single action-puzzle game.
        self._make_stream(both, 1, max_viewers=50, avg_viewers=20, duration=3600, genre_ids=[10])
        self._make_stream(both, 2, max_viewers=50, avg_viewers=20, duration=3600, genre_ids=[20])
        self._make_stream(one_only, 3, max_viewers=50, avg_viewers=20, duration=3600, genre_ids=[10])
        self._rebuild()

        results = self._search(genres="10", genres2="20").results()

        self.assertEqual(self._logins(results), ["both"])

    def test_search_third_genre_narrows_further(self):
        self._make_genres()
        two = self._make_streamer(1, "two")
        three = self._make_streamer(2, "three")
        self._make_stream(two, 1, max_viewers=50, avg_viewers=20, duration=3600, genre_ids=[10, 20])
        self._make_stream(three, 2, max_viewers=50, avg_viewers=20, duration=3600, genre_ids=[10, 20, 30])
        self._rebuild()

        two_picked = self._search(genres="10", genres2="20").results()
        three_picked = self._search(genres="10", genres2="20", genres3="30").results()

        # Both qualify; they tie on every sort key, so order is not asserted.
        self.assertCountEqual(self._logins(two_picked), ["two", "three"])
        self.assertEqual(self._logins(three_picked), ["three"])

    def test_search_genre_slots_left_empty_are_ignored(self):
        self._make_genres()
        action = self._make_streamer(1, "action")
        self._make_stream(action, 1, max_viewers=50, avg_viewers=20, duration=3600, genre_ids=[10])
        self._rebuild()

        # "any" is the no-filter sentinel behind both "Any genre" and "None", and a
        # genre repeated across slots must not turn into a stricter filter.
        results = self._search(genres="10", genres2="any", genres3="10").results()

        self.assertEqual(self._logins(results), ["action"])

    def test_search_language_isolation(self):
        bob = self._make_streamer(1, "bob")
        self._make_stream(bob, 1, max_viewers=10, avg_viewers=5, duration=3600, language="en")
        self._make_stream(bob, 2, max_viewers=20, avg_viewers=15, duration=3600, language="fr")
        self._make_stream(bob, 3, max_viewers=30, avg_viewers=25, duration=3600, language="es")
        self._rebuild()

        en_results = self._search(lang="en").results()
        fr_results = self._search(lang="fr").results()
        es_results = self._search(lang="es").results()

        self.assertEqual(en_results[0]["peak_viewers"], 10)
        self.assertEqual(fr_results[0]["peak_viewers"], 20)
        self.assertEqual(es_results[0]["peak_viewers"], 30)

    def test_result_row_shape(self):
        streamer = self._make_streamer(1, "solo")
        self._make_stream(streamer, 1, max_viewers=100, avg_viewers=40, duration=7200)
        self._rebuild()

        (row,) = self._search().results()

        self.assertEqual(row["login"], "solo")
        self.assertEqual(row["display_name"], "Solo")
        self.assertEqual(row["profile_id"], streamer.id)
        self.assertEqual(row["peak_viewers"], 100)
        self.assertEqual(row["avg_viewers"], 40)
        self.assertEqual(row["hours_streamed"], 2)  # 7200s -> 2h
        self.assertEqual(row["streams_count"], 1)
        self.assertNotIn("total_duration_seconds", row)

    def test_default_filters_apply_when_none_are_given(self):
        # A bare search is the form's default search, not an unfiltered one. Locks
        # the defaults (>= 8 streams, >= 8 hours) that have moved before and left
        # every other search test here asserting an empty result set.
        casual = self._make_streamer(1, "casual")
        regular = self._make_streamer(2, "regular")
        self._make_stream(casual, 1, max_viewers=60, avg_viewers=20, duration=3600)
        for i in range(8):
            self._make_stream(regular, 10 + i, max_viewers=60, avg_viewers=20, duration=3 * 3600)
        self._rebuild()

        self.assertEqual(self._logins(StreamerSearch().results()), ["regular"])

    def test_avg_viewers_has_no_default_so_a_size_group_keeps_its_channels(self):
        # An average never tops the peak, so a preset range would hide most of the 3-10
        # group (here an average of 2) and the busiest of 201+ (an average of 300).
        small = self._make_streamer(1, "small")
        big = self._make_streamer(2, "big")
        for i in range(8):
            self._make_stream(small, 10 + i, max_viewers=8, avg_viewers=2, duration=3600)
            self._make_stream(big, 20 + i, max_viewers=500, avg_viewers=300, duration=3600)
        self._rebuild()

        self.assertEqual(self._logins(StreamerSearch({"peak": "3-10"}).results()), ["small"])
        self.assertEqual(self._logins(StreamerSearch({"peak": "201+"}).results()), ["big"])

    def test_language_filter_offers_the_page_languages(self):
        # This dropdown is the only whitelist ?lang= is validated against, so a
        # language surfaced elsewhere but missing here silently falls back to the
        # default one instead of erroring.
        filters_config, _ = StreamerSearch.get_filters_config()
        lang_filter = next(one for one in filters_config if one["name"] == "lang")

        self.assertEqual([one["v"] for one in lang_filter["values"]], list(PAGE_LANGUAGES))

    # Every collected language is offered now, so the pages' list goes back to the
    # first four for a language collected but not offered yet.
    @mock.patch("apps.streams.search.PAGE_LANGUAGES", ("en", "fr", "de", "es"))
    def test_a_language_collected_but_not_offered_yet_falls_back_to_the_default(self):
        self.assertEqual(StreamerSearch({"lang": "ja"}).filters["lang"], "en")
        # Its name is known all the same, for the stats that mention it.
        self.assertEqual(StreamerSearch.language_label("ja"), "Japanese")

    def test_explicit_filters_rerun_as_the_same_search(self):
        # Lists store their search to re-run it. `filters` drops what's set to
        # "any", and normalizing it again refills that from the form's defaults:
        # this no-max search would come back capped at the default peak of 200.
        big = self._make_streamer(1, "big")
        self._make_stream(big, 1, max_viewers=500, avg_viewers=40, duration=3600)
        self._rebuild()
        search = self._search()

        self.assertEqual(StreamerSearch(search.filters).results(), [])
        rerun = StreamerSearch(search.explicit_filters())
        self.assertEqual(rerun.filters, search.filters)
        self.assertEqual(self._logins(rerun.results()), ["big"])

    def test_describe_lists_the_filters_that_narrow_the_search(self):
        self._make_genres()
        search = self._search(lang="fr", peak="51-200", avgmax=100, hoursmin=8, genres=20)

        self.assertEqual(search.describe(), [
            {"label": "Max Viewers", "value": "51-200"},
            {"label": "Avg Viewers", "value": "up to 100"},
            {"label": "Streams", "value": "1+"},
            {"label": "Hours", "value": "8+"},
            {"label": "Game Genre #1", "value": "Puzzle"},
            {"label": "Language", "value": "French"},
        ])

    def test_main_language_is_the_one_streamed_most(self):
        # A list made by hand has no search language, so each streamer shows in
        # the one with the most hours; more streams break a tie on hours.
        mostly_french = self._make_streamer(1, "mostly_french")
        self._make_stream(mostly_french, 1, max_viewers=50, avg_viewers=20, duration=3600)
        self._make_stream(mostly_french, 2, max_viewers=90, avg_viewers=30, duration=7200, language="fr")
        tied = self._make_streamer(2, "tied")
        self._make_stream(tied, 3, max_viewers=50, avg_viewers=20, duration=3600, language="de")
        self._make_stream(tied, 4, max_viewers=50, avg_viewers=20, duration=1800, language="es")
        self._make_stream(tied, 5, max_viewers=50, avg_viewers=20, duration=1800, language="es")
        self._rebuild()

        stats = StreamerSearch.main_language_stats_for_profiles([mostly_french.id, tied.id])

        self.assertEqual(stats[mostly_french.id]["language"], "French")
        self.assertEqual(stats[mostly_french.id]["peak_viewers"], 90)
        self.assertEqual(stats[tied.id]["language"], "Spanish")

    def test_a_rebuild_writes_only_the_rows_that_changed(self):
        steady = self._make_streamer(1, "steady")
        busy = self._make_streamer(2, "busy")
        self._make_stream(steady, 1, max_viewers=50, avg_viewers=20, duration=3600)
        self._make_stream(busy, 2, max_viewers=50, avg_viewers=20, duration=3600)
        self._rebuild()
        long_ago = timezone.now() - timedelta(days=1)
        StreamerSearchStats.objects.update(computed_at=long_ago)

        # busy streams again and renames; steady does nothing new.
        self._make_stream(busy, 3, max_viewers=90, avg_viewers=40, duration=1800)
        busy.host_login = "busier"
        busy.save(update_fields=["host_login"])
        self._rebuild()

        self.assertEqual(StreamerSearchStats.objects.get(streamer_profile=steady).computed_at, long_ago)
        row = StreamerSearchStats.objects.get(streamer_profile=busy)
        self.assertGreater(row.computed_at, long_ago)
        self.assertEqual((row.host_login, row.peak_viewers, row.streams_count), ("busier", 90, 2))

    def test_avg_viewers_round_half_to_even_as_before(self):
        streamer = self._make_streamer(1, "solo")
        self._make_stream(streamer, 1, max_viewers=50, avg_viewers=20, duration=3600)
        self._make_stream(streamer, 2, max_viewers=50, avg_viewers=21, duration=3600)

        self._rebuild()

        # 20.5 rounds to 20, as Python's round did when the rebuild ran in Python.
        self.assertEqual(StreamerSearchStats.objects.get(streamer_profile=streamer).avg_viewers, 20)

    def _timed(self, profile, host_stream_id, started_at, hours):
        # An approved stream with that start and length, ended inside the window.
        stream = self._make_stream(profile, host_stream_id, 100, 50, int(hours * 3600), started_at=started_at)
        stream.finished_at = started_at + timedelta(hours=hours)
        stream.save(update_fields=["finished_at"])

    def _evening_streamers(self):
        # One streamer live in each part of the day, and one whose time splits across two.
        utc = dt_timezone.utc
        europe, americas, asia, split = (self._make_streamer(n, login) for n, login in enumerate(
            ("europe_one", "americas_one", "asia_one", "split_one"), 1))
        self._timed(europe, 1, datetime(2026, 11, 3, 16, tzinfo=utc), 4)
        self._timed(americas, 2, datetime(2026, 11, 3, 1, tzinfo=utc), 4)
        self._timed(asia, 3, datetime(2026, 11, 3, 9, tzinfo=utc), 4)
        # Two hours of Asia's evening, then four of Europe's.
        self._timed(split, 4, datetime(2026, 11, 3, 13, tzinfo=utc), 6)
        with self._clock(2026, 11, 5, 12):
            self._rebuild()

    def test_the_evening_window_is_the_part_of_the_day_with_the_most_time(self):
        self._evening_streamers()

        self.assertEqual(
            dict(StreamerSearchStats.objects.values_list("host_login", "evening_window")),
            {"europe_one": "europe", "americas_one": "americas", "asia_one": "asia", "split_one": "europe"},
        )

    def test_the_evening_filter_keeps_the_ticked_parts_of_the_day(self):
        self._evening_streamers()

        with self._clock(2026, 11, 5, 12):
            self.assertEqual(sorted(self._logins(self._search(evening=["asia"]).results())), ["asia_one"])
            self.assertEqual(
                sorted(self._logins(self._search(evening=["europe", "americas"]).results())),
                ["americas_one", "europe_one", "split_one"],
            )

    def test_every_box_ticked_or_none_sent_is_no_filter(self):
        self._evening_streamers()

        with self._clock(2026, 11, 5, 12):
            every = self._search(evening=["americas", "europe", "asia"])
            self.assertNotIn("evening", every.filters)
            self.assertEqual(len(every.results()), 4)
            self.assertNotIn("evening", self._search().filters)
            self.assertEqual(every.explicit_filters()["evening"], "any")

    def test_the_evening_filter_is_described_and_rerun(self):
        search = self._search(evening=["europe", "asia"])

        self.assertIn({"label": "Streams in the evening in", "value": "Europe & Africa, Asia & Oceania"}, search.describe())
        self.assertEqual(StreamerSearch(search.explicit_filters()).filters["evening"], ["europe", "asia"])

    def _game_streamers(self):
        # Two streamers played the game, one of them besides Just Chatting; a third only chatted.
        game = self._make_game(511, "Hollow Knight")
        chatting = self._make_game(509, "Just Chatting", category=Game.Category.ISNONGAME)
        both, gamer, chatter = (self._make_streamer(n, login) for n, login in enumerate(("both", "gamer", "chatter"), 1))
        self._make_stream(both, 1, 100, 50, 3600, host_game_ids=[509, 511])
        self._make_stream(gamer, 2, 90, 50, 3600, host_game_ids=[511])
        self._make_stream(chatter, 3, 80, 50, 3600, host_game_ids=[509])
        self._rebuild()
        return game, chatting

    def test_game_ids_are_the_games_played_and_only_games(self):
        self._game_streamers()

        self.assertEqual(
            dict(StreamerSearchStats.objects.values_list("host_login", "game_ids")),
            {"both": [511], "gamer": [511], "chatter": []},
        )

    def test_the_game_filter_keeps_the_streamers_who_played_it(self):
        self._game_streamers()

        self.assertEqual(self._logins(self._search(game="511").results()), ["both", "gamer"])
        self.assertEqual(self._search(game=511).total(), 2)

    def test_a_game_filter_naming_no_game_is_no_filter(self):
        self._game_streamers()

        for value in ("509", "999", "abc", ""):
            with self.subTest(value=value):
                search = self._search(game=value)
                self.assertNotIn("game", search.filters)
                self.assertEqual(search.total(), 3)

    def test_the_game_filter_is_described_first_and_stored_only_when_set(self):
        game, _ = self._game_streamers()
        GamePage.objects.create(game=game, slug="hollow-knight")

        search = self._search(game="511", lang="fr")
        self.assertEqual(search.describe()[0], {"label": "Game", "value": "Hollow Knight"})
        self.assertEqual(search.game(), {"id": 511, "name": "Hollow Knight", "slug": "hollow-knight"})
        self.assertEqual(StreamerSearch(search.explicit_filters()).filters["game"], 511)
        # A search without one stores what it always did.
        plain = self._search()
        self.assertNotIn("game", plain.explicit_filters())
        self.assertIsNone(plain.game())
