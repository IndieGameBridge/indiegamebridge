"""Tests for delete_expired_personal_data: what goes after the retention period, and what stays."""

from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.contact.models import ContactMessage
from apps.exports.models import Export
from apps.mcp.models import McpClient, McpConnection, McpToolCall
from apps.mcp.tokens import digest, new_secret
from apps.users.management.commands.delete_expired_personal_data import RETENTION
from apps.users.models import GameSearchSnapshot, LoginSnapshot, SearchSnapshot, StreamerLookupSnapshot

User = get_user_model()

MODELS = (LoginSnapshot, ContactMessage, Export, SearchSnapshot, GameSearchSnapshot, StreamerLookupSnapshot, McpToolCall)

# What a run says it deleted, one of each kind.
ONE_OF_EACH = (
    "1 sign-in records, 1 contact messages, 1 export records, 1 streamer search records, 1 game search records,"
    " 1 streamer lookup records, 1 MCP tool call records"
)


class DeleteExpiredPersonalDataTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="dev")
        now = timezone.now()
        self.expired_at = now - RETENTION - timedelta(days=1)
        self.kept_at = now - RETENTION + timedelta(days=1)
        for created_at in (self.expired_at, self.kept_at):
            self._make_records(created_at)

    def _make_records(self, created_at):
        records = (
            LoginSnapshot.objects.create(user=self.user, ip_address="203.0.113.7"),
            ContactMessage.objects.create(name="Dev", email="dev@example.com", message="Hello"),
            Export.objects.create(
                user=self.user, source=Export.Source.SEARCH, file_format=Export.FileFormat.CSV, rows=1,
            ),
            SearchSnapshot.objects.create(sitting=1, filters={"lang": "en"}, matches=1),
            GameSearchSnapshot.objects.create(sitting=1, filters={"lang": "all", "name": "hollow"}, matches=2),
            StreamerLookupSnapshot.objects.create(sitting=1, outcome=StreamerLookupSnapshot.Outcome.FOUND),
            McpToolCall.objects.create(sitting=1, tool="search_games", app="Claude", arguments={}, results=3),
        )
        for record in records:
            # auto_now_add overrides a created_at passed to create(), so backdate after.
            type(record).objects.filter(pk=record.pk).update(created_at=created_at)

    def _run(self, *args):
        out = StringIO()
        call_command("delete_expired_personal_data", *args, stdout=out)
        return out.getvalue()

    def test_deletes_what_is_past_the_retention_period_and_keeps_the_rest(self):
        output = self._run()

        for model in MODELS:
            with self.subTest(model=model.__name__):
                self.assertEqual(list(model.objects.values_list("created_at", flat=True)), [self.kept_at])
        self.assertIn("Deleted personal data from before", output)
        self.assertIn(ONE_OF_EACH, output)

    def test_a_dry_run_only_counts(self):
        output = self._run("--dry-run")

        for model in MODELS:
            with self.subTest(model=model.__name__):
                self.assertEqual(model.objects.count(), 2)
        self.assertIn("Would delete personal data from before", output)
        self.assertIn(ONE_OF_EACH, output)

    def test_a_run_with_nothing_expired_deletes_nothing(self):
        for model in MODELS:
            model.objects.filter(created_at=self.expired_at).delete()

        output = self._run()

        self.assertIn(ONE_OF_EACH.replace("1 ", "0 "), output)
        self.assertEqual(LoginSnapshot.objects.count(), 1)


class EndedConnectionsTests(TestCase):
    """A connected AI app goes 12 months after it ended: disconnected, or its sign-in expired unused."""

    def setUp(self):
        self.user = User.objects.create_user(username="dev")
        self.app = McpClient.objects.create(client_id="claude", auth_method="none", name="Claude", redirect_uris=[])
        now = timezone.now()
        self.long_ago = now - RETENTION - timedelta(days=1)
        self.lately = now - RETENTION + timedelta(days=1)

    def _connection(self, name, **fields):
        return McpConnection.objects.create(**{
            "user": self.user, "client": self.app, "scope": name, "access_hash": digest(new_secret()),
            "access_expires_at": self.long_ago, "refresh_hash": digest(new_secret()),
            "refresh_expires_at": timezone.now() + timedelta(days=30),
        } | fields)

    def test_deletes_the_ones_that_ended_more_than_12_months_ago(self):
        self._connection("disconnected long ago", revoked_at=self.long_ago)
        self._connection("expired long ago", refresh_expires_at=self.long_ago)
        self._connection("disconnected lately", revoked_at=self.lately)
        self._connection("expired lately", refresh_expires_at=self.lately)
        self._connection("connected now")

        out = StringIO()
        call_command("delete_expired_personal_data", stdout=out)

        self.assertIn("2 ended AI app connections", out.getvalue())
        self.assertEqual(
            sorted(McpConnection.objects.values_list("scope", flat=True)),
            ["connected now", "disconnected lately", "expired lately"],
        )
