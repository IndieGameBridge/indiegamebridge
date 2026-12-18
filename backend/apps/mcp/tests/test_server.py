"""Tests for the MCP server's address, apps.mcp.server: JSON-RPC over the Streamable HTTP transport.

Covered here:

  - without a good token, the answer points the app to the sign-in, and says why;
  - initialize settles the protocol version, and notifications and answers get 202;
  - tools/list and tools/call, with an unknown tool a protocol error and a tool's own trouble
    its result;
  - what isn't a request this server takes: a GET, a batch, bad JSON, a version it doesn't speak,
    another site's page;
  - the rate limit, and a connection's last use;
  - each tool call's record: without its user, in sittings, without whom a profile was asked
    for or what a call on the user's lists was given, and none for a user who turned usage
    tracking off;
  - the lists tools only for a connection the user allowed their lists.
"""

import json
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.mcp.models import McpClient, McpConnection, McpToolCall
from apps.mcp.server import PROTOCOL_VERSIONS, McpThrottle
from apps.mcp.tokens import digest, new_secret
from apps.streams.game_search import GameSearch
from apps.streams.models import StreamerProfile
from apps.streams.search import StreamerSearch
from apps.userlists.models import UserListOfStreamers
from apps.users.models import AccountSettings, User

API = "https://api.example.test"
SITE = "https://example.test"


@override_settings(API_URL=API, FRONTEND_URL=SITE, MCP_ALLOWED_USERS=["dev"])
class McpServerTestCase(TestCase):
    def setUp(self):
        cache.clear()  # the throttle counters and the sittings live there
        GameSearch.get_filters_config.cache_clear()
        StreamerSearch.get_filters_config.cache_clear()
        self.user = User.objects.create_user(username="dev")
        self.app = McpClient.objects.create(
            client_id="app", auth_method="none", name="Test App", redirect_uris=["https://app.example.test/callback"],
        )
        self.token = self._connect()

    def _connect(self, user=None, **changes) -> str:
        """A connection made the sign-in's way, and its access token."""
        token, now = new_secret(), timezone.now()
        McpConnection.objects.create(**{
            "user": user or self.user, "client": self.app, "scope": "read", "access_hash": digest(token),
            "access_expires_at": now + timedelta(hours=1), "refresh_hash": digest(new_secret()),
            "refresh_expires_at": now + timedelta(days=30),
        } | changes)
        return token

    def _post(self, body, token=None, **headers):
        if token is None:
            token = self.token
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return self.client.post(
            "/mcp", body if isinstance(body, str) else json.dumps(body), content_type="application/json",
            headers={"Accept": "application/json, text/event-stream", **headers},
        )

    def _request(self, method, params=None, message_id=1, **kwargs):
        message = {"jsonrpc": "2.0", "id": message_id, "method": method}
        if params is not None:
            message["params"] = params
        return self._post(message, **kwargs)

    def _result(self, method, params=None, **kwargs):
        response = self._request(method, params, **kwargs)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertNotIn("error", body)
        return body["result"]


class AuthTests(McpServerTestCase):
    def test_without_a_token_the_answer_points_to_the_sign_in(self):
        response = self._request("ping", token="")
        self.assertEqual(response.status_code, 401)
        challenge = response["WWW-Authenticate"]
        self.assertTrue(challenge.startswith("Bearer "))
        self.assertIn(f'resource_metadata="{API}/.well-known/oauth-protected-resource/mcp"', challenge)
        self.assertIn('scope="read lists"', challenge)
        self.assertNotIn("error=", challenge)

    def test_a_token_thats_no_good_says_so(self):
        expired = self._connect(access_expires_at=timezone.now() - timedelta(seconds=1))
        revoked = self._connect(revoked_at=timezone.now())
        for token in ("made-up", expired, revoked):
            with self.subTest(token=token):
                response = self._request("ping", token=token)
                self.assertEqual(response.status_code, 401)
                self.assertIn('error="invalid_token"', response["WWW-Authenticate"])

    def test_a_user_taken_off_the_early_access(self):
        with override_settings(MCP_ALLOWED_USERS=[]):
            self.assertEqual(self._request("ping").status_code, 401)

    def test_an_inactive_user(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertEqual(self._request("ping").status_code, 401)

    def test_the_token_must_be_in_the_header(self):
        response = self.client.post(f"/mcp?access_token={self.token}", "{}", content_type="application/json")
        self.assertEqual(response.status_code, 401)


class ProtocolTests(McpServerTestCase):
    def test_initialize(self):
        result = self._result("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"},
        })
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(result["serverInfo"]["name"], "indiegamebridge")
        self.assertIn("search_games", result["instructions"])

    def test_a_version_it_doesnt_speak_gets_the_newest(self):
        result = self._result("initialize", {"protocolVersion": "2099-01-01", "capabilities": {}})
        self.assertEqual(result["protocolVersion"], PROTOCOL_VERSIONS[0])

    def test_notifications_and_answers_get_202(self):
        for message in (
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}},
            {"jsonrpc": "2.0", "id": 5, "result": {}},
        ):
            with self.subTest(message=message):
                response = self._post(message)
                self.assertEqual(response.status_code, 202)
                self.assertEqual(response.content, b"")

    def test_ping(self):
        self.assertEqual(self._request("ping", message_id="a1").json(), {"jsonrpc": "2.0", "id": "a1", "result": {}})

    def test_tools_list(self):
        tools = self._result("tools/list")["tools"]
        self.assertEqual([tool["name"] for tool in tools], [
            "search_streamers", "get_streamer", "search_games", "get_game", "get_under_streamed_games", "get_lists",
            "get_list", "create_list", "add_to_list",
        ])
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertTrue(tool["description"])
            # Only making a list and adding to one change anything, and neither takes anything away.
            self.assertEqual(tool["annotations"]["readOnlyHint"], tool["name"] not in ("create_list", "add_to_list"))
            self.assertFalse(tool["annotations"]["destructiveHint"])

    def test_an_unknown_method(self):
        body = self._request("resources/list").json()
        self.assertEqual(body["error"]["code"], -32601)

    def test_an_unknown_tool_is_a_protocol_error(self):
        body = self._request("tools/call", {"name": "delete_everything", "arguments": {}}).json()
        self.assertEqual(body["error"]["code"], -32602)

    def test_a_tools_own_trouble_is_its_result(self):
        result = self._result("tools/call", {"name": "search_games", "arguments": {"language": "xx"}})
        self.assertTrue(result["isError"])
        self.assertIn("Unknown language 'xx'", result["content"][0]["text"])

    def test_params_must_be_an_object(self):
        self.assertEqual(self._request("tools/call", ["search_games"]).json()["error"]["code"], -32602)

    def test_a_failure_is_an_internal_error_and_logged(self):
        with mock.patch("apps.mcp.server.tools.call", side_effect=RuntimeError("boom")):
            with self.assertLogs("apps.mcp.server", level="ERROR"):
                body = self._request("tools/call", {"name": "search_games"}).json()
        self.assertEqual(body["error"]["code"], -32603)


class WhatItTurnsAwayTests(McpServerTestCase):
    def test_no_stream_of_its_own(self):
        for method in ("get", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)("/mcp", headers={"Authorization": f"Bearer {self.token}"})
                self.assertEqual(response.status_code, 405)
                self.assertEqual(response["Allow"], "POST")

    def test_a_get_without_a_token_still_points_to_the_sign_in(self):
        self.assertEqual(self.client.get("/mcp").status_code, 401)

    def test_bad_json(self):
        response = self._post("{not json")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (400, -32700))

    def test_a_batch(self):
        response = self._post([{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (400, -32600))

    def test_not_json_rpc(self):
        for body in ({"id": 1, "method": "ping"}, "42", {"jsonrpc": "2.0", "id": None, "method": "ping"},
                     {"jsonrpc": "2.0", "id": True, "method": "ping"}):
            with self.subTest(body=body):
                self.assertEqual(self._post(body).status_code, 400)

    def test_a_protocol_version_it_doesnt_speak(self):
        # As an app that speaks the stateless 2026-07-28 revision probes first: it's told the versions
        # this server speaks, and falls back to the initialize handshake.
        response = self._request("server/discover", message_id=7, **{"MCP-Protocol-Version": "2026-07-28"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"jsonrpc": "2.0", "id": 7, "error": {
            "code": -32022,
            "message": "Unsupported protocol version: 2026-07-28",
            "data": {"supported": list(PROTOCOL_VERSIONS), "requested": "2026-07-28"},
        }})
        self.assertEqual(self._request("ping", **{"MCP-Protocol-Version": "2025-11-25"}).status_code, 200)

    def test_server_discover_without_the_header_isnt_a_method_here(self):
        self.assertEqual(self._request("server/discover").json()["error"]["code"], -32601)

    def test_another_sites_page(self):
        self.assertEqual(self._request("ping", Origin="https://elsewhere.test").status_code, 403)
        self.assertEqual(self._request("ping", Origin=SITE).status_code, 200)


class LimitTests(McpServerTestCase):
    def test_the_rate_limit_counts_each_user(self):
        with mock.patch.object(McpThrottle, "rate", "2/min", create=True):
            self.assertEqual(self._request("ping").status_code, 200)
            self.assertEqual(self._request("ping").status_code, 200)
            response = self._request("ping")
            self.assertEqual(response.status_code, 429)
            self.assertTrue(response.has_header("Retry-After"))
            # Another user's count is their own.
            other = self._connect(user=User.objects.create_user(username="other"))
            with override_settings(MCP_ALLOWED_USERS=["dev", "other"]):
                self.assertEqual(self._request("ping", token=other).status_code, 200)

    def test_the_last_use_is_written_once_a_minute(self):
        self._request("ping")
        connection = McpConnection.objects.get(access_hash=digest(self.token))
        first = connection.last_used_at
        self.assertIsNotNone(first)
        self._request("ping")
        connection.refresh_from_db()
        self.assertEqual(connection.last_used_at, first)
        # Two minutes later, it's written again. (The clock may not have moved since the first
        # request, so the new time is compared with the old one, not with the first.)
        McpConnection.objects.filter(pk=connection.pk).update(last_used_at=first - timedelta(minutes=2))
        self._request("ping")
        connection.refresh_from_db()
        self.assertGreaterEqual(connection.last_used_at, first)


class RecordTests(McpServerTestCase):
    def _call(self, name, arguments):
        return self._result("tools/call", {"name": name, "arguments": arguments})

    def test_each_call_is_recorded_without_its_user(self):
        self._call("search_games", {"name": "hollow", "language": "en"})
        call = McpToolCall.objects.get()
        self.assertEqual((call.tool, call.app, call.arguments), ("search_games", "Test App", {"name": "hollow", "language": "en"}))
        self.assertEqual((call.results, call.error, call.staff), (0, "", False))
        self.assertEqual(call.sitting, call.pk)
        self.assertFalse(any(field.name == "user" for field in McpToolCall._meta.get_fields()))

    def test_calls_close_together_share_a_sitting(self):
        self._call("search_games", {})
        self._call("search_games", {"language": "de"})
        self.assertEqual(len(set(McpToolCall.objects.values_list("sitting", flat=True))), 1)
        self.assertEqual(McpToolCall.objects.count(), 2)

    def test_what_a_tool_couldnt_answer_is_recorded_with_its_answer(self):
        result = self._call("search_games", {"language": "xx"})
        call = McpToolCall.objects.get()
        self.assertIsNone(call.results)
        self.assertEqual(call.error, result["content"][0]["text"])

    def test_a_profile_asked_for_keeps_neither_its_login_nor_its_streamer(self):
        result = self._call("get_streamer", {"streamer": "somebodysecret"})
        self.assertIn("somebodysecret", result["content"][0]["text"])
        call = McpToolCall.objects.get()
        self.assertEqual((call.tool, call.arguments, call.results, call.error), ("get_streamer", {}, None, "No profile by that login"))

    def test_a_call_on_the_users_lists_keeps_none_of_what_it_was_given(self):
        token = self._connect(scope="read lists")
        StreamerProfile.objects.create(
            host=StreamerProfile.Host.TWITCH, host_user_id=1, host_login="someone", host_display_name="Someone",
        )
        arguments = {"title": "Secret plans", "note": "call them", "streamers": ["someone", "nobodyhere"]}
        result = self._result("tools/call", {"name": "create_list", "arguments": arguments}, token=token)
        self.assertFalse(result["isError"])
        self._result("tools/call", {"name": "get_lists", "arguments": {}}, token=token)
        self.assertEqual(
            list(McpToolCall.objects.order_by("created_at", "id").values_list("tool", "arguments", "results", "error")),
            # How many it added, then how many lists there are.
            [("create_list", {}, 1, ""), ("get_lists", {}, 1, "")],
        )

    def test_a_user_who_turned_tracking_off(self):
        AccountSettings.objects.create(user=self.user, allow_tracking=False)
        self._call("search_games", {})
        self.assertFalse(McpToolCall.objects.exists())

    def test_a_failed_record_doesnt_cost_the_answer(self):
        with mock.patch("apps.mcp.tools.McpToolCall.record", side_effect=RuntimeError("down")):
            with self.assertLogs("apps.mcp.tools", level="ERROR"):
                result = self._call("search_games", {})
        self.assertFalse(result["isError"])


class ScopeTests(McpServerTestCase):
    def _call(self, name, arguments, token):
        return self._result("tools/call", {"name": name, "arguments": arguments}, token=token)

    def test_a_connection_allowed_to_read_only_cant_use_the_lists(self):
        # self.token's connection was allowed "read", as every connection was before the lists tools.
        for name, arguments in (("get_lists", {}), ("create_list", {"title": "New"})):
            with self.subTest(tool=name):
                result = self._call(name, arguments, self.token)
                self.assertTrue(result["isError"])
                self.assertIn(
                    "doesn't allow it to read your lists of streamers, make lists and add streamers to them",
                    result["content"][0]["text"],
                )
                self.assertIn("disconnect IndieGameBridge in the app and connect it again", result["content"][0]["text"])
        self.assertFalse(UserListOfStreamers.objects.exists())
        self.assertFalse(self._call("search_games", {}, self.token)["isError"])

    def test_a_connection_allowed_the_lists(self):
        token = self._connect(scope="read lists")
        made = self._call("create_list", {"title": "New"}, token)["structuredContent"]
        self.assertEqual(UserListOfStreamers.objects.get().owner, self.user)
        self.assertEqual(self._call("get_lists", {}, token)["structuredContent"]["lists"][0]["id"], made["id"])

    def test_a_connection_allowed_the_lists_alone(self):
        token = self._connect(scope="lists")
        self.assertFalse(self._call("get_lists", {}, token)["isError"])
        self.assertIn("doesn't allow it to read what IndieGameBridge shows you", self._call("search_games", {}, token)["content"][0]["text"])
