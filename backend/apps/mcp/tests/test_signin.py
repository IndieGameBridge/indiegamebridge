"""Tests for the MCP server's sign-in, apps.mcp.oauth: OAuth 2.1 as the MCP specification asks for it.

Covered here:

  - the two metadata documents point an app to the sign-in and say what it offers;
  - an app registers itself, with a secret only if it asks for one, and only safe redirect URIs;
  - the sign-in page checks the app before anything else, sends a signed-out user to sign in,
    turns away a user the early access doesn't list, and asks the others;
  - a code is traded once, with its PKCE verifier and its redirect URI, for a connection's tokens;
  - a refresh replaces both tokens; the refresh token it replaced gets the same answer for a
    moment, and after that ends the connection;
  - an app's secret is checked, and revoking a token ends its connection.
"""

import base64
import hashlib
import secrets
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit

from django.conf import settings
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from apps.mcp.models import McpAuthorizationCode, McpClient, McpConnection
from apps.mcp.tokens import connection_for_access_token, digest
from apps.users.models import User

API = "https://api.example.test"
SITE = "https://example.test"
REDIRECT = "https://app.example.test/callback"


@override_settings(API_URL=API, FRONTEND_URL=SITE, MCP_ALLOWED_USERS=["dev"])
class SignInTestCase(TestCase):
    def setUp(self):
        cache.clear()  # the throttle counters and the refresh grace live there
        self.user = User.objects.create_user(username="dev")
        self.verifier = secrets.token_urlsafe(48)
        self.challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()
        )

    def _register(self, **metadata):
        """Registers an app; a field given as None is left out."""
        body = {"client_name": "Test App", "redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"} | metadata
        body = {name: value for name, value in body.items() if value is not None}
        return self.client.post("/oauth/register", body, content_type="application/json")

    def _client_id(self, **metadata):
        response = self._register(**metadata)
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["client_id"]

    def _sign_in(self, user=None, client=None):
        (client or self.client).cookies[settings.JWT_ACCESS_COOKIE_NAME] = str(
            RefreshToken.for_user(user or self.user).access_token
        )

    def _authorize_url(self, client_id, **changes):
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "code_challenge": self.challenge,
            "code_challenge_method": "S256",
            "state": "xyz",
            "scope": "read",
            "resource": f"{API}/mcp",
        } | changes
        return "/auth/mcp/authorize/?" + urlencode({name: value for name, value in params.items() if value is not None})

    @staticmethod
    def _query(response) -> dict:
        return dict(parse_qsl(urlsplit(response["Location"]).query))

    def _allow(self, client_id, **changes) -> dict:
        """Signs in and allows the app; the query of the address it's sent back to."""
        self._sign_in()
        response = self.client.post(self._authorize_url(client_id, **changes), {"decision": "allow"})
        self.assertEqual(response.status_code, 302)
        return self._query(response)

    def _token(self, **data):
        return self.client.post("/oauth/token", urlencode(data), content_type="application/x-www-form-urlencoded")

    def _trade(self, client_id, code, **changes):
        return self._token(**{
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "client_id": client_id,
            "code_verifier": self.verifier, "resource": f"{API}/mcp",
        } | changes)

    def _connect(self, client_id=None) -> tuple[str, dict]:
        client_id = client_id or self._client_id()
        response = self._trade(client_id, self._allow(client_id)["code"])
        self.assertEqual(response.status_code, 200, response.content)
        return client_id, response.json()

    def _refresh(self, client_id, refresh_token, **changes):
        return self._token(**{"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id} | changes)


class MetadataTests(SignInTestCase):
    def test_the_servers_metadata_points_to_the_sign_in(self):
        for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {
                "resource": f"{API}/mcp",
                "authorization_servers": [API],
                "scopes_supported": ["read", "lists"],
                "bearer_methods_supported": ["header"],
                "resource_name": "IndieGameBridge",
            })

    def test_the_sign_ins_metadata(self):
        response = self.client.get("/.well-known/oauth-authorization-server")
        metadata = response.json()
        self.assertEqual(metadata["issuer"], API)
        # The page is on the site's own address, where the user's sign-in cookies are.
        self.assertEqual(metadata["authorization_endpoint"], f"{SITE}/auth/mcp/authorize/")
        self.assertEqual(metadata["token_endpoint"], f"{API}/oauth/token")
        self.assertEqual(metadata["registration_endpoint"], f"{API}/oauth/register")
        self.assertEqual(metadata["revocation_endpoint"], f"{API}/oauth/revoke")
        self.assertEqual(metadata["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(metadata["grant_types_supported"], ["authorization_code", "refresh_token"])
        self.assertEqual(response["Access-Control-Allow-Origin"], "*")

    def test_an_app_in_a_browser_may_ask_first(self):
        response = self.client.options("/oauth/token")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response["Access-Control-Allow-Origin"], "*")
        self.assertIn("Authorization", response["Access-Control-Allow-Headers"])


class RegisterTests(SignInTestCase):
    def test_an_app_without_a_secret(self):
        response = self._register()
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body["token_endpoint_auth_method"], "none")
        self.assertNotIn("client_secret", body)
        self.assertEqual(body["redirect_uris"], [REDIRECT])
        self.assertEqual(body["grant_types"], ["authorization_code", "refresh_token"])
        client = McpClient.objects.get(client_id=body["client_id"])
        self.assertEqual((client.name, client.secret_hash), ("Test App", ""))
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_an_app_that_asks_for_a_secret_gets_one_shown_once(self):
        body = self._register(token_endpoint_auth_method="client_secret_post").json()
        client = McpClient.objects.get(client_id=body["client_id"])
        self.assertEqual(client.secret_hash, digest(body["client_secret"]))
        self.assertEqual(body["client_secret_expires_at"], 0)

    def test_rfc_7591s_default_is_a_secret_in_the_header(self):
        body = self._register(token_endpoint_auth_method=None).json()
        self.assertEqual(body["token_endpoint_auth_method"], "client_secret_basic")
        self.assertIn("client_secret", body)

    def test_a_method_it_doesnt_know_becomes_none(self):
        body = self._register(token_endpoint_auth_method="private_key_jwt").json()
        self.assertEqual(body["token_endpoint_auth_method"], "none")
        self.assertNotIn("client_secret", body)

    def test_the_redirect_uris_it_takes(self):
        for uri in (
            "https://claude.ai/api/mcp/auth_callback",
            "http://localhost:33418/callback",
            "http://127.0.0.1:5000/cb",
            "http://[::1]:5000/cb",
            "cursor://anysphere.cursor-retrieval/oauth/callback",
            "com.example.app:/oauth2redirect",
        ):
            with self.subTest(uri=uri):
                self.assertEqual(self._register(redirect_uris=[uri]).status_code, 201)

    def test_the_redirect_uris_it_refuses(self):
        for uris in (
            ["http://app.example.test/callback"],  # plain http away from the user's computer
            ["https://app.example.test/callback#part"],
            ["javascript:alert(1)"],
            ["data:text/html,hi"],
            ["https:///no-host"],
            [""],
            [42],
            [],
            "https://app.example.test/callback",
            [f"https://app.example.test/{number}" for number in range(11)],
        ):
            with self.subTest(uris=uris):
                response = self._register(redirect_uris=uris)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"], "invalid_redirect_uri")

    def test_only_the_code_flow(self):
        for metadata in ({"grant_types": ["implicit"]}, {"grant_types": ["client_credentials"]}, {"response_types": ["token"]}):
            with self.subTest(metadata=metadata):
                response = self._register(**metadata)
                self.assertEqual(response.json()["error"], "invalid_client_metadata")

    def test_the_apps_name_is_cleaned(self):
        body = self._register(client_name="Claude\n" + "x" * 300).json()
        self.assertEqual(body["client_name"], ("Claude " + "x" * 300)[:100])
        self.assertEqual(self._register(client_name=None).json()["client_name"], "An AI app")

    def test_apps_that_never_connected_are_forgotten_after_a_week(self):
        unused = McpClient.objects.create(client_id="unused", auth_method="none", name="Unused", redirect_uris=[REDIRECT])
        used_id, _ = self._connect()
        McpClient.objects.filter(client_id__in=["unused", used_id]).update(created_at=timezone.now() - timedelta(days=8))
        self._register()
        self.assertFalse(McpClient.objects.filter(pk=unused.pk).exists())
        self.assertTrue(McpClient.objects.filter(client_id=used_id).exists())


class AuthorizeTests(SignInTestCase):
    def test_an_unknown_app_gets_a_page_rather_than_a_redirect(self):
        self._sign_in()
        response = self.client.get(self._authorize_url("unknown"))
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "isn&#x27;t registered with IndieGameBridge", status_code=400)

    def test_an_address_the_app_didnt_register_gets_a_page(self):
        self._sign_in()
        response = self.client.get(self._authorize_url(self._client_id(), redirect_uri="https://elsewhere.test/cb"))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.has_header("Location"))

    def test_a_signed_out_user_signs_in_first(self):
        url = self._authorize_url(self._client_id())
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        login = urlsplit(response["Location"])
        self.assertEqual(f"{login.scheme}://{login.netloc}{login.path}", f"{SITE}/login")
        # The sign-in page comes back here, with everything the app asked.
        self.assertEqual(dict(parse_qsl(login.query))["next"], url)

    def test_pkce_with_s256_is_required(self):
        client_id = self._client_id()
        self._sign_in()
        for changes in ({"code_challenge_method": None}, {"code_challenge_method": "plain"}, {"code_challenge": None},
                        {"code_challenge": "short"}):
            with self.subTest(changes=changes):
                response = self.client.get(self._authorize_url(client_id, **changes))
                self.assertTrue(response["Location"].startswith(REDIRECT + "?"))
                query = self._query(response)
                self.assertEqual((query["error"], query["state"], query["iss"]), ("invalid_request", "xyz", API))

    def test_only_the_code_flow(self):
        self._sign_in()
        response = self.client.get(self._authorize_url(self._client_id(), response_type="token"))
        self.assertEqual(self._query(response)["error"], "unsupported_response_type")

    def test_a_token_for_another_server_is_refused(self):
        self._sign_in()
        response = self.client.get(self._authorize_url(self._client_id(), resource="https://elsewhere.test/mcp"))
        self.assertEqual(self._query(response)["error"], "invalid_target")

    def test_a_user_the_early_access_doesnt_list_is_turned_away(self):
        self._sign_in(User.objects.create_user(username="someone"))
        response = self.client.get(self._authorize_url(self._client_id()))
        self.assertContains(response, "in early access", status_code=403)
        # The way back tells the app no.
        self.assertContains(response, "error=access_denied", status_code=403)
        self.assertContains(response, "Back to Test App", status_code=403)

    def test_everyone_signed_in_when_the_list_holds_a_star(self):
        self._sign_in(User.objects.create_user(username="someone"))
        with override_settings(MCP_ALLOWED_USERS=["*"]):
            response = self.client.get(self._authorize_url(self._client_id()))
        self.assertContains(response, "Allow")

    def test_the_page_asks_the_user(self):
        self._sign_in()
        response = self.client.get(self._authorize_url(self._client_id()))
        self.assertContains(response, "Connect Test App to IndieGameBridge?")
        self.assertContains(response, "Signed in with Twitch as <strong>dev</strong>")
        self.assertContains(response, "Search the Games list")
        # Where the user goes back to, so a fake app's name doesn't fool them.
        self.assertContains(response, "you go back to app.example.test")
        self.assertContains(response, "csrfmiddlewaretoken")
        self.assertContains(response, 'name="robots" content="noindex, nofollow"')
        self.assertEqual(McpAuthorizationCode.objects.count(), 0)

    def test_the_apps_name_is_escaped(self):
        self._sign_in()
        response = self.client.get(self._authorize_url(self._client_id(client_name="<b>Claude</b>")))
        self.assertContains(response, "&lt;b&gt;Claude&lt;/b&gt;")
        self.assertNotContains(response, "<b>Claude</b>")

    def test_allowing_sends_a_code_back(self):
        client_id = self._client_id()
        query = self._allow(client_id)
        self.assertEqual((query["state"], query["iss"]), ("xyz", API))
        code = McpAuthorizationCode.objects.get(code_hash=digest(query["code"]))
        self.assertEqual((code.client.client_id, code.user, code.scope), (client_id, self.user, "read"))
        self.assertEqual(code.redirect_uri, REDIRECT)

    def test_cancelling_tells_the_app_no(self):
        self._sign_in()
        response = self.client.post(self._authorize_url(self._client_id()), {"decision": "deny"})
        self.assertEqual(self._query(response)["error"], "access_denied")
        self.assertEqual(McpAuthorizationCode.objects.count(), 0)

    def test_the_choice_needs_the_pages_csrf_token(self):
        browser = Client(enforce_csrf_checks=True)
        self._sign_in(client=browser)
        response = browser.post(self._authorize_url(self._client_id()), {"decision": "allow"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(McpAuthorizationCode.objects.count(), 0)

    def test_a_scope_it_doesnt_know_gets_them_all(self):
        query = self._allow(self._client_id(), scope="claudeai")
        self.assertEqual(McpAuthorizationCode.objects.get(code_hash=digest(query["code"])).scope, "read lists")

    def test_the_page_lists_what_the_app_asks_for(self):
        self._sign_in()
        response = self.client.get(self._authorize_url(self._client_id(), scope="read lists"))
        self.assertContains(response, "Search the Games list")
        self.assertContains(response, "Use your lists of streamers: read them with your notes, make new lists")
        self.assertContains(response, "It can't delete your lists or take streamers out of them")
        # Asked for reading alone: nothing about the lists, and nothing in the account changes.
        response = self.client.get(self._authorize_url(self._client_id(), scope="read"))
        self.assertNotContains(response, "Use your lists of streamers")
        self.assertContains(response, "It can't change anything in your account.")

    def test_the_lists_alone(self):
        query = self._allow(self._client_id(), scope="lists")
        self.assertEqual(McpAuthorizationCode.objects.get(code_hash=digest(query["code"])).scope, "lists")

    def test_a_desktop_app_on_another_port_or_with_its_own_scheme(self):
        loopback = self._client_id(redirect_uris=["http://127.0.0.1:5000/callback"])
        self._sign_in()
        response = self.client.post(
            self._authorize_url(loopback, redirect_uri="http://127.0.0.1:6123/callback"), {"decision": "allow"},
        )
        self.assertTrue(response["Location"].startswith("http://127.0.0.1:6123/callback?code="))
        own_scheme = self._client_id(redirect_uris=["cursor://anysphere.cursor-retrieval/oauth/callback"])
        response = self.client.post(
            self._authorize_url(own_scheme, redirect_uri="cursor://anysphere.cursor-retrieval/oauth/callback"),
            {"decision": "allow"},
        )
        self.assertTrue(response["Location"].startswith("cursor://anysphere.cursor-retrieval/oauth/callback?code="))


class TokenTests(SignInTestCase):
    def test_a_code_for_a_connections_tokens(self):
        client_id, tokens = self._connect()
        self.assertEqual((tokens["token_type"], tokens["expires_in"], tokens["scope"]), ("Bearer", 3600, "read"))
        connection = McpConnection.objects.get()
        self.assertEqual((connection.user, connection.client.client_id), (self.user, client_id))
        # Kept as hashes only.
        self.assertEqual(connection.access_hash, digest(tokens["access_token"]))
        self.assertEqual(connection.refresh_hash, digest(tokens["refresh_token"]))
        self.assertEqual(connection_for_access_token(tokens["access_token"]), connection)

    def test_the_tokens_arent_cached(self):
        client_id = self._client_id()
        response = self._trade(client_id, self._allow(client_id)["code"])
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_the_verifier_must_match(self):
        client_id = self._client_id()
        response = self._trade(client_id, self._allow(client_id)["code"], code_verifier=secrets.token_urlsafe(48))
        self.assertEqual((response.status_code, response.json()["error"]), (400, "invalid_grant"))
        self.assertFalse(McpConnection.objects.exists())

    def test_a_code_traded_twice_ends_its_connection(self):
        client_id = self._client_id()
        code = self._allow(client_id)["code"]
        self.assertEqual(self._trade(client_id, code).status_code, 200)
        response = self._trade(client_id, code)
        self.assertEqual(response.json()["error"], "invalid_grant")
        self.assertIsNotNone(McpConnection.objects.get().revoked_at)

    def test_an_expired_code(self):
        client_id = self._client_id()
        code = self._allow(client_id)["code"]
        McpAuthorizationCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self._trade(client_id, code).json()["error"], "invalid_grant")

    def test_the_redirect_uri_must_be_the_codes(self):
        client_id = self._client_id(redirect_uris=[REDIRECT, "https://app.example.test/other"])
        code = self._allow(client_id)["code"]
        response = self._trade(client_id, code, redirect_uri="https://app.example.test/other")
        self.assertEqual(response.json()["error"], "invalid_grant")

    def test_another_apps_code(self):
        code = self._allow(self._client_id())["code"]
        response = self._trade(self._client_id(), code)
        self.assertEqual(response.json()["error"], "invalid_grant")

    def test_a_user_taken_off_the_early_access_gets_no_tokens(self):
        client_id = self._client_id()
        code = self._allow(client_id)["code"]
        with override_settings(MCP_ALLOWED_USERS=[]):
            response = self._trade(client_id, code)
        self.assertEqual(response.json()["error"], "invalid_grant")

    def test_whats_missing_or_unknown(self):
        client_id = self._client_id()
        self.assertEqual(self._token(grant_type="password", client_id=client_id).json()["error"], "unsupported_grant_type")
        self.assertEqual(self._token(grant_type="authorization_code", client_id=client_id).json()["error"], "invalid_request")
        response = self._token(grant_type="authorization_code", code="x", redirect_uri=REDIRECT, code_verifier="y")
        self.assertEqual((response.status_code, response.json()["error"]), (401, "invalid_client"))

    def test_a_token_for_another_server_is_refused(self):
        client_id = self._client_id()
        response = self._trade(client_id, self._allow(client_id)["code"], resource="https://elsewhere.test/mcp")
        self.assertEqual(response.json()["error"], "invalid_target")

    def test_an_app_with_a_secret_must_give_it(self):
        body = self._register(token_endpoint_auth_method="client_secret_post").json()
        client_id, secret = body["client_id"], body["client_secret"]
        for wrong in ({}, {"client_secret": "wrong"}):
            with self.subTest(wrong=wrong):
                response = self._trade(client_id, self._allow(client_id)["code"], **wrong)
                self.assertEqual((response.status_code, response.json()["error"]), (401, "invalid_client"))
        self.assertEqual(self._trade(client_id, self._allow(client_id)["code"], client_secret=secret).status_code, 200)
        # Or in the Authorization header, as client_secret_basic sends it.
        code = self._allow(client_id)["code"]
        basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
        response = self.client.post(
            "/oauth/token",
            urlencode({"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "code_verifier": self.verifier}),
            content_type="application/x-www-form-urlencoded",
            headers={"Authorization": f"Basic {basic}"},
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_a_sign_ins_token_works_on_the_server(self):
        _, tokens = self._connect()
        response = self.client.post(
            "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, content_type="application/json",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        self.assertEqual(response.json(), {"jsonrpc": "2.0", "id": 1, "result": {}})


class RefreshTests(SignInTestCase):
    def test_a_refresh_replaces_both_tokens(self):
        client_id, old = self._connect()
        response = self._refresh(client_id, old["refresh_token"])
        self.assertEqual(response.status_code, 200, response.content)
        new = response.json()
        self.assertNotEqual(new["access_token"], old["access_token"])
        self.assertNotEqual(new["refresh_token"], old["refresh_token"])
        self.assertIsNone(connection_for_access_token(old["access_token"]))
        self.assertIsNotNone(connection_for_access_token(new["access_token"]))
        # Still the same connection.
        self.assertEqual(McpConnection.objects.count(), 1)

    def test_the_replaced_refresh_token_gets_the_same_answer_for_a_moment(self):
        client_id, old = self._connect()
        first = self._refresh(client_id, old["refresh_token"]).json()
        second = self._refresh(client_id, old["refresh_token"])
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json(), first)

    def test_after_the_grace_the_replaced_refresh_token_ends_the_connection(self):
        client_id, old = self._connect()
        new = self._refresh(client_id, old["refresh_token"]).json()
        cache.clear()  # the grace is over
        self.assertEqual(self._refresh(client_id, old["refresh_token"]).json()["error"], "invalid_grant")
        self.assertIsNotNone(McpConnection.objects.get().revoked_at)
        self.assertEqual(self._refresh(client_id, new["refresh_token"]).json()["error"], "invalid_grant")
        self.assertIsNone(connection_for_access_token(new["access_token"]))

    def test_an_expired_refresh_token(self):
        client_id, old = self._connect()
        McpConnection.objects.update(refresh_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self._refresh(client_id, old["refresh_token"]).json()["error"], "invalid_grant")

    def test_a_refresh_cant_add_to_what_the_user_allowed(self):
        client_id, old = self._connect()
        # Allowed to read only (_authorize_url asks for read): its tokens never reach the lists.
        response = self._refresh(client_id, old["refresh_token"], scope="read lists")
        self.assertEqual(response.json()["error"], "invalid_grant")

    def test_another_apps_refresh_token(self):
        _, old = self._connect()
        self.assertEqual(self._refresh(self._client_id(), old["refresh_token"]).json()["error"], "invalid_grant")


class RevokeTests(SignInTestCase):
    def test_revoking_a_token_ends_its_connection(self):
        client_id, tokens = self._connect()
        response = self.client.post(
            "/oauth/revoke", urlencode({"token": tokens["refresh_token"], "client_id": client_id}),
            content_type="application/x-www-form-urlencoded",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(McpConnection.objects.get().revoked_at)
        self.assertIsNone(connection_for_access_token(tokens["access_token"]))

    def test_another_apps_token_is_left_alone(self):
        _, tokens = self._connect()
        response = self.client.post(
            "/oauth/revoke", urlencode({"token": tokens["access_token"], "client_id": self._client_id()}),
            content_type="application/x-www-form-urlencoded",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(McpConnection.objects.get().revoked_at)
