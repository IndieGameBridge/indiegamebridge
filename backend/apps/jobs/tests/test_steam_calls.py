"""Tests for the admin's Job runs > Steam calls page: the Steam jobs' calls against their budget."""

from datetime import datetime, timedelta, timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.jobs.models import JobRun
from apps.jobs.steam_calls import steam_calls
from core.utils.admin_charts import day_text

User = get_user_model()

# Wednesday evening, UTC.
NOW = datetime(2026, 12, 2, 20, 0, tzinfo=dt_timezone.utc)


def _run(job, started_at, counts, duration=60, status=JobRun.Status.SUCCEEDED):
    return JobRun.objects.create(
        job=job, started_at=started_at, counts=counts, status=status,
        finished_at=None if duration is None else started_at + timedelta(seconds=duration),
        duration_seconds=duration,
    )


def _tiles(context):
    return {tile.label: tile for tile in context["tiles"]}


def _table(figure):
    return [[cell.text for cell in row] for row in figure.table_rows]


class SteamCallsTests(TestCase):
    def test_nothing_to_show_before_a_steam_job_ran(self):
        _run("approve_streams", NOW - timedelta(hours=1), {"approved": 5})

        context = steam_calls(14, now=NOW)

        self.assertEqual(context["empty_text"], "No Steam job has run yet.")
        self.assertEqual([link["label"] for link in context["page_links"]], ["read_steam_players runs", "read_steam_store runs"])

    def test_the_tiles(self):
        players = _run("read_steam_players", NOW - timedelta(hours=1), {
            "calls": 7000, "read": 6990, "games": 7000, "errors": 3, "rate_limited": 1,
        })
        store = _run("read_steam_store", NOW - timedelta(hours=14), {"calls": 1100, "read": 1000, "due": 1200, "games": 7000})
        _run("read_steam_players", NOW - timedelta(hours=30), {"calls": 7000, "read": 7000, "games": 7000})

        tiles = _tiles(steam_calls(14, now=NOW))

        last_day = tiles["Calls in the last 24 hours"]
        self.assertEqual(last_day.value, "8,100")
        self.assertEqual(last_day.note, "10% of the budget of 80,000; Valve allows 100,000 a day")
        self.assertEqual(last_day.marker, "")
        self.assertEqual(tiles["Calls today"].value, "8,100")
        self.assertEqual(tiles["Latest players run"].value, "60 min ago")
        self.assertEqual(tiles["Latest players run"].note, "Succeeded: 6,990 of 7,000 games read")
        self.assertIn(f"/{players.pk}/", tiles["Latest players run"].url)
        self.assertEqual(tiles["Latest store pages run"].note, "Succeeded: 1,000 games read, of 1,200 due")
        self.assertIn(f"/{store.pk}/", tiles["Latest store pages run"].url)
        self.assertEqual((tiles["Calls turned away"].value, tiles["Calls turned away"].marker), ("1", "warning"))
        self.assertEqual(tiles["Failed calls"].value, "3")

    def test_near_the_budget_says_so(self):
        _run("read_steam_players", NOW - timedelta(hours=2), {"calls": 61_000})

        last_day = _tiles(steam_calls(14, now=NOW))["Calls in the last 24 hours"]

        self.assertEqual(last_day.marker, "warning")
        self.assertTrue(last_day.note.endswith("Near the budget: read quiet games less often"))

    def test_a_run_still_going_counts_its_calls_so_far(self):
        _run("read_steam_players", NOW - timedelta(minutes=3), {"calls": 2500, "read": 2400, "games": 7000}, duration=None,
             status=JobRun.Status.RUNNING)

        tiles = _tiles(steam_calls(14, now=NOW))

        self.assertEqual(tiles["Calls in the last 24 hours"].value, "2,500")
        self.assertEqual(tiles["Latest players run"].note, "Running now: 2,400 of 7,000 games read")
        self.assertEqual(tiles["Latest store pages run"].value, "None yet")

    def test_a_run_that_stopped_early(self):
        _run("read_steam_players", NOW - timedelta(hours=1), {"calls": 10, "read": 10, "games": 30, "not_read": 20})

        note = _tiles(steam_calls(14, now=NOW))["Latest players run"].note

        self.assertEqual(note, "Succeeded: 10 of 30 games read, 20 apps left unread")

    def test_the_tables_run_newest_first(self):
        _run("read_steam_players", datetime(2026, 12, 1, 3, 5, tzinfo=dt_timezone.utc), {"calls": 7000, "read": 7000})
        _run("read_steam_store", datetime(2026, 12, 1, 5, 20, tzinfo=dt_timezone.utc), {"calls": 1000, "read": 990})
        _run("read_steam_players", datetime(2026, 12, 2, 19, 5, tzinfo=dt_timezone.utc), {"calls": 7100, "read": 7050,
                                                                                           "errors": 2})

        calls, runs = steam_calls(14, now=NOW)["figures"]

        self.assertEqual(_table(calls), [
            ["Wed 2 Dec, so far", "7,100", "0", "7,100", "7,050", "0", "2", "0"],
            ["Tue 1 Dec", "7,000", "1,000", "8,000", "7,000", "990", "0", "0"],
        ])
        self.assertEqual([row[:3] for row in _table(runs)], [
            ["Wed 2 Dec, 19:05 UTC", "Players", "7,100"],
            ["Tue 1 Dec, 05:20 UTC", "Store pages", "1,000"],
            ["Tue 1 Dec, 03:05 UTC", "Players", "7,000"],
        ])


class SteamCallsPageTests(TestCase):
    def setUp(self):
        self.url = reverse("admin:jobs_jobrun_steam_calls")

    def _admin(self):
        self.client.force_login(User.objects.create_superuser(username="admin", password="unused"))

    def test_shows_the_page(self):
        _run("read_steam_players", timezone.now() - timedelta(hours=1), {"calls": 7000, "read": 7000, "games": 7000})
        self._admin()

        response = self.client.get(self.url, {"days": "30"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Steam calls each day")
        self.assertContains(response, "Calls in the last 24 hours")

    def test_a_days_link_lists_that_days_steam_runs(self):
        started_at = timezone.now() - timedelta(minutes=1)
        steam = _run("read_steam_players", started_at, {"calls": 7000})
        _run("approve_streams", started_at, {"approved": 1})
        _run("read_steam_store", started_at - timedelta(days=1), {"calls": 900})
        self._admin()

        day = day_text(started_at.astimezone(dt_timezone.utc).date())
        row = next(row for row in steam_calls(14)["hover_sources"][0].rows if row["title"].startswith(day))
        response = self.client.get(row["url"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["cl"].result_list), [steam])

    def test_the_list_and_the_graphs_link_to_it(self):
        self._admin()

        for url in (reverse("admin:jobs_jobrun_changelist"), reverse("admin:jobs_jobrun_graphs")):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), f'href="{self.url}"')

    def test_needs_the_view_permission(self):
        self.client.force_login(User.objects.create_user(username="staff", is_staff=True))

        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_needs_a_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
