"""Tests for the MCP server's admin pages: the tool calls' list and its CSV file, and disconnecting
a connected app."""

import csv
import io
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.mcp.models import McpClient, McpConnection, McpToolCall
from apps.mcp.tokens import digest, new_secret
from apps.users.models import User


class McpAdminTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username="admin", password="unused"))

    def test_the_tool_calls_list_and_its_csv_file(self):
        first = McpToolCall.objects.create(sitting=1, tool="search_streamers", app="Claude", arguments={"game": "hades"}, results=606)
        McpToolCall.objects.filter(pk=first.pk).update(created_at=timezone.now() - timedelta(minutes=5))
        McpToolCall.objects.create(sitting=1, tool="get_streamer", app="Claude", error="No profile by that login")

        response = self.client.get(reverse("admin:mcp_mcptoolcall_changelist"))
        self.assertContains(response, "search_streamers")
        self.assertContains(response, "game: hades")
        self.assertContains(response, "No profile by that login")

        response = self.client.get(reverse("admin:mcp_mcptoolcall_export"), {"rows": 100})
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        rows = list(csv.reader(io.StringIO(response.content.decode())))
        self.assertEqual(rows[0], [
            "sitting", "called_at_utc", "call_in_sitting", "minutes_since_previous_call", "tool", "app", "arguments",
            "results", "error", "staff",
        ])
        # The newest first: the second call of its sitting, 5 minutes after the first.
        self.assertEqual(rows[1][2:], ["2", "5", "get_streamer", "Claude", "{}", "", "No profile by that login", "no"])
        self.assertEqual(rows[2][4:8], ["search_streamers", "Claude", '{"game": "hades"}', "606"])

    def test_disconnecting_an_app(self):
        user = User.objects.create_user(username="dev")
        app = McpClient.objects.create(client_id="app", auth_method="none", name="Claude", redirect_uris=["https://claude.ai/cb"])
        now = timezone.now()
        connection = McpConnection.objects.create(
            user=user, client=app, scope="read", access_hash=digest(new_secret()), access_expires_at=now + timedelta(hours=1),
            refresh_hash=digest(new_secret()), refresh_expires_at=now + timedelta(days=30),
        )
        changelist = reverse("admin:mcp_mcpconnection_changelist")
        self.assertContains(self.client.get(changelist), "Connected")
        self.client.post(changelist, {"action": "disconnect", "_selected_action": [connection.pk]})
        connection.refresh_from_db()
        self.assertIsNotNone(connection.revoked_at)
        self.assertContains(self.client.get(reverse("admin:mcp_mcpclient_changelist")), "Claude")
