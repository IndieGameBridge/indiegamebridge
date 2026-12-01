"""Tests for the admin's streamer lookups: the list, and exporting the newest as a CSV file."""

import csv
import io
from datetime import UTC, datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.users.models import StreamerLookupSnapshot

User = get_user_model()

Outcome = StreamerLookupSnapshot.Outcome


class StreamerLookupExportTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username="admin", password="unused"))

    def _lookup(self, sitting, when, outcome=Outcome.FOUND, staff=False):
        lookup = StreamerLookupSnapshot.objects.create(sitting=sitting, outcome=outcome, staff=staff)
        StreamerLookupSnapshot.objects.filter(pk=lookup.pk).update(created_at=when)

    def test_numbers_each_sittings_lookups_and_the_minutes_between_them(self):
        self._lookup(7, datetime(2026, 10, 1, 9, 0, tzinfo=UTC), Outcome.NOT_A_LOGIN)
        # Another sitting's lookup in between doesn't count in this one.
        self._lookup(8, datetime(2026, 10, 1, 9, 1, tzinfo=UTC), staff=True)
        self._lookup(7, datetime(2026, 10, 1, 9, 3, 30, tzinfo=UTC), Outcome.NOT_FOUND)

        response = self.client.get(reverse("admin:users_streamerlookupsnapshot_export"))
        rows = list(csv.reader(io.StringIO(response.content.decode())))

        self.assertEqual(rows, [
            ["sitting", "looked_up_at_utc", "lookup_in_sitting", "minutes_since_previous_lookup", "outcome", "staff"],
            ["7", "2026-10-01 09:03", "2", "3", "not_found", "no"],
            ["8", "2026-10-01 09:01", "1", "", "found", "yes"],
            ["7", "2026-10-01 09:00", "1", "", "not_a_login", "no"],
        ])
        self.assertIn('filename="indiegamebridge-streamer-lookups-last-100-', response["Content-Disposition"])

    def test_the_list_shows_each_outcome_and_offers_the_export(self):
        self._lookup(1, datetime(2026, 10, 1, tzinfo=UTC), Outcome.NOT_FOUND)

        response = self.client.get(reverse("admin:users_streamerlookupsnapshot_changelist"))

        # The cell, not the outcome filter's link beside the list.
        self.assertContains(response, '<td class="field-outcome">Not in our data</td>', html=True)
        self.assertContains(response, f'action="{reverse("admin:users_streamerlookupsnapshot_export")}"')
