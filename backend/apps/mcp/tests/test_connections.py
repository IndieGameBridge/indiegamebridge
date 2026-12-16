"""Tests for the account page's connected AI apps, apps.mcp.connections.

Covered here:

  - the list holds the user's own apps that are connected now, the newest first, with what each
    was allowed, and says whether the account may connect apps;
  - disconnecting ends an app's tokens at once and takes it off the list; one already
    disconnected stays as it was, and another user's is a 404;
  - both need a signed-in user, and disconnecting needs the CSRF token.
"""

from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.mcp.models import McpClient, McpConnection
from apps.mcp.tokens import connection_for_access_token, digest, new_secret
from apps.users.models import User


@override_settings(MCP_ALLOWED_USERS=["dev"])
class ConnectedAppsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="dev")
        self.other = User.objects.create_user(username="other")
        self.claude = McpClient.objects.create(
            client_id="claude", auth_method="none", name="Claude", redirect_uris=["https://claude.example/callback"],
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _connect(self, user=None, client=None, scope="read lists", **changes) -> tuple[McpConnection, str]:
        token, now = new_secret(), timezone.now()
        connection = McpConnection.objects.create(**{
            "user": user or self.user, "client": client or self.claude, "scope": scope, "access_hash": digest(token),
            "access_expires_at": now + timedelta(hours=1), "refresh_hash": digest(new_secret()),
            "refresh_expires_at": now + timedelta(days=30),
        } | changes)
        return connection, token

    def _apps(self, client=None) -> dict:
        response = (client or self.client).get("/auth/mcp/apps/")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_the_users_apps_connected_now_the_newest_first(self):
        older, _ = self._connect(scope="read")
        McpConnection.objects.filter(pk=older.pk).update(created_at=timezone.now() - timedelta(days=3))
        used_at = timezone.now() - timedelta(hours=2)
        newer, _ = self._connect(last_used_at=used_at)
        # Disconnected, expired unused, and another user's: none of them listed.
        self._connect(revoked_at=timezone.now())
        self._connect(refresh_expires_at=timezone.now() - timedelta(minutes=1))
        self._connect(user=self.other)

        answer = self._apps()
        self.assertTrue(answer["may_connect"])
        self.assertEqual([app["id"] for app in answer["apps"]], [newer.id, older.id])
        self.assertEqual(answer["apps"][0], {
            "id": newer.id,
            "name": "Claude",
            "allowed": [
                "Read what IndieGameBridge shows you",
                "Read your lists of streamers, make lists and add streamers to them",
            ],
            "connected_at": newer.created_at.isoformat(),
            "last_used_at": used_at.isoformat(),
        })
        self.assertEqual(answer["apps"][1]["allowed"], ["Read what IndieGameBridge shows you"])
        self.assertIsNone(answer["apps"][1]["last_used_at"])

    def test_an_account_that_cant_connect_apps(self):
        client = APIClient()
        client.force_authenticate(self.other)
        self.assertEqual(self._apps(client), {"may_connect": False, "apps": []})

    def test_disconnecting_ends_the_apps_tokens_at_once(self):
        connection, token = self._connect()
        self.assertIsNotNone(connection_for_access_token(token))

        response = self.client.delete(f"/auth/mcp/apps/{connection.id}/")
        self.assertEqual(response.status_code, 204)
        connection.refresh_from_db()
        self.assertIsNotNone(connection.revoked_at)
        self.assertIsNone(connection_for_access_token(token))
        self.assertEqual(self._apps()["apps"], [])

    def test_disconnecting_one_already_disconnected_changes_nothing(self):
        when = timezone.now() - timedelta(days=2)
        connection, _ = self._connect(revoked_at=when)
        self.assertEqual(self.client.delete(f"/auth/mcp/apps/{connection.id}/").status_code, 204)
        connection.refresh_from_db()
        self.assertEqual(connection.revoked_at, when)

    def test_another_users_app_is_not_found(self):
        theirs, token = self._connect(user=self.other)
        self.assertEqual(self.client.delete(f"/auth/mcp/apps/{theirs.id}/").status_code, 404)
        self.assertEqual(self.client.delete(f"/auth/mcp/apps/{theirs.id + 1000}/").status_code, 404)
        self.assertIsNotNone(connection_for_access_token(token))

    def test_both_need_a_signed_in_user(self):
        connection, _ = self._connect()
        anonymous = APIClient()
        self.assertIn(anonymous.get("/auth/mcp/apps/").status_code, (401, 403))
        self.assertIn(anonymous.delete(f"/auth/mcp/apps/{connection.id}/").status_code, (401, 403))
        connection.refresh_from_db()
        self.assertIsNone(connection.revoked_at)

    def test_disconnecting_needs_the_csrf_token(self):
        connection, _ = self._connect()
        browser = APIClient(enforce_csrf_checks=True)
        browser.force_authenticate(self.user)
        self.assertEqual(browser.delete(f"/auth/mcp/apps/{connection.id}/").status_code, 403)
        connection.refresh_from_db()
        self.assertIsNone(connection.revoked_at)
