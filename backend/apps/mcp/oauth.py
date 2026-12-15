"""The MCP server's sign-in: OAuth 2.1, as the MCP specification asks for it.

- The server's metadata (/.well-known/oauth-protected-resource/mcp, RFC 9728) tells an app where to
  sign in, and the sign-in's (/.well-known/oauth-authorization-server, RFC 8414) what it offers.
- /oauth/register lets an app register itself (RFC 7591). There's no form to fill in, so any app
  that speaks MCP can connect.
- /auth/mcp/authorize/ is the page the app sends the user to. It's on the site's own address,
  under /auth/, so it reaches Django through the frontend's proxy with the user's sign-in cookies,
  and a user who isn't signed in signs in with Twitch first, as anywhere on the site. There they
  allow the app, or don't.
- /oauth/token trades the page's one-time code, with the app's PKCE verifier (RFC 7636), for a
  connection's tokens, and a refresh token for new ones. /oauth/revoke ends a connection (RFC 7009).

The server never fetches an address an app gives it, such as a logo or a metadata document: the
request would show the app the server's own address, which Cloudflare keeps hidden.
"""

import base64
import binascii
import re
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlsplit, urlunsplit

from django.http import HttpResponse
from django.shortcuts import render
from django.views import View
from rest_framework.permissions import AllowAny
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.mcp import tokens
from apps.mcp.access import (
    LISTS_SCOPE,
    SCOPES,
    api_endpoint,
    authorize_url,
    granted_scope,
    issuer,
    may_connect,
    resource_allowed,
    resource_url,
    site_url,
)
from apps.mcp.models import McpClient
from apps.mcp.tools import abilities
from apps.users.authentication import OptionalJWTCookieAuthentication

# How an app may prove itself when it asks for tokens.
AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")

# Redirect URIs: https anywhere; http only back to the user's own computer, where a desktop app
# listens; or an app's own scheme (cursor://..., com.example.app:/callback). Never a scheme a
# browser would run or open itself.
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
BLOCKED_SCHEMES = {"javascript", "data", "file", "vbscript", "about", "blob", "ftp", "ws", "wss", "mailto", "tel", "sms"}
APP_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*")
MAX_REDIRECT_URIS = 10
MAX_URI_LENGTH = 2000
MAX_NAME_LENGTH = 100

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def valid_redirect_uri(uri) -> bool:
    if not isinstance(uri, str) or not uri or len(uri) > MAX_URI_LENGTH:
        return False
    parts = urlsplit(uri)
    scheme = parts.scheme.lower()
    if not scheme or parts.fragment:
        return False
    if scheme == "https":
        return bool(parts.hostname)
    if scheme == "http":
        return parts.hostname in LOOPBACK_HOSTS
    return scheme not in BLOCKED_SCHEMES and bool(APP_SCHEME.fullmatch(scheme))


def redirect_registered(uri: str, registered: list[str]) -> bool:
    """Whether a redirect URI is one the app registered. Back to the user's own computer, any port
    will do, as RFC 8252 asks: a desktop app listens on whichever port is free."""
    if uri in registered:
        return True
    parts = urlsplit(uri)
    if parts.scheme != "http" or parts.hostname not in LOOPBACK_HOSTS:
        return False
    for one in registered:
        other = urlsplit(one)
        if (other.scheme, other.hostname, other.path, other.query) == ("http", parts.hostname, parts.path, parts.query):
            return True
    return False


def _clean_name(value) -> str:
    """An app's name as the sign-in page can show it: printable, one line, not too long."""
    text = "".join(char if char.isprintable() else " " for char in str(value or ""))
    name = " ".join(text.split())[:MAX_NAME_LENGTH].strip()
    return name or "An AI app"


class OAuthError(Exception):
    """An answer in OAuth's error format: {"error": ..., "error_description": ...}."""

    def __init__(self, error: str, description: str = "", status: int = 400):
        super().__init__(description or error)
        self.error, self.description, self.status = error, description, status


class _AppEndpoint(APIView):
    """What every endpoint an app calls shares: no cookies, JSON out, OAuth's error format, and
    CORS for an app that runs in a browser, since none of them takes a cookie."""

    authentication_classes = []
    permission_classes = [AllowAny]
    renderer_classes = [JSONRenderer]

    def options(self, request, *args, **kwargs):
        return Response(status=204)

    def handle_exception(self, exc):
        if isinstance(exc, OAuthError):
            body = {"error": exc.error} | ({"error_description": exc.description} if exc.description else {})
            return Response(body, status=exc.status, headers=NO_STORE)
        return super().handle_exception(exc)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Access-Control-Allow-Origin"] = "*"
        response["Access-Control-Allow-Headers"] = "Authorization, Content-Type, MCP-Protocol-Version"
        response["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        return response


class ProtectedResourceMetadataView(_AppEndpoint):
    """Where the MCP server's sign-in is (RFC 9728). An app is pointed here by the server's
    answer to a request without a token."""

    def get(self, request):
        return Response({
            "resource": resource_url(),
            "authorization_servers": [issuer()],
            "scopes_supported": list(SCOPES),
            "bearer_methods_supported": ["header"],
            "resource_name": "IndieGameBridge",
        })


class AuthorizationServerMetadataView(_AppEndpoint):
    """What the sign-in offers, and its addresses (RFC 8414)."""

    def get(self, request):
        return Response({
            "issuer": issuer(),
            "authorization_endpoint": authorize_url(),
            "token_endpoint": api_endpoint("mcp-token"),
            "registration_endpoint": api_endpoint("mcp-register"),
            "revocation_endpoint": api_endpoint("mcp-revoke"),
            "scopes_supported": list(SCOPES),
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "revocation_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
        })


class RegisterView(_AppEndpoint):
    """An app registers itself (RFC 7591): its name, where to send users back to, and how it will
    prove itself. An app that asks for a secret gets one, shown this once."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "mcp_signin"

    def post(self, request):
        data = request.data
        redirect_uris = data.get("redirect_uris")
        if not isinstance(redirect_uris, list) or not 1 <= len(redirect_uris) <= MAX_REDIRECT_URIS:
            raise OAuthError("invalid_redirect_uri", f"Give 1 to {MAX_REDIRECT_URIS} redirect URIs.")
        for uri in redirect_uris:
            if not valid_redirect_uri(uri):
                raise OAuthError("invalid_redirect_uri", f"Not a redirect URI this server takes: {str(uri)[:200]}")
        grant_types = data.get("grant_types", ["authorization_code"])
        if (
            not isinstance(grant_types, list) or "authorization_code" not in grant_types
            or not set(grant_types) <= {"authorization_code", "refresh_token"}
        ):
            raise OAuthError("invalid_client_metadata", "The grant types must be authorization_code and refresh_token.")
        response_types = data.get("response_types", ["code"])
        if response_types != ["code"]:
            raise OAuthError("invalid_client_metadata", "The only response type is code.")
        # RFC 7591's default is client_secret_basic. A method this server doesn't know becomes
        # none, and the answer says so, as the RFC lets a server do.
        method = data.get("token_endpoint_auth_method", "client_secret_basic")
        if method not in AUTH_METHODS:
            method = "none"
        secret = tokens.new_secret() if method != "none" else ""
        client = McpClient.objects.create(
            client_id=tokens.new_secret()[:32],
            auth_method=method,
            secret_hash=tokens.digest(secret) if secret else "",
            name=_clean_name(data.get("client_name")),
            redirect_uris=redirect_uris,
        )
        tokens.forget_unused_clients()
        body = {
            "client_id": client.client_id,
            "client_id_issued_at": int(client.created_at.timestamp()),
            "client_name": client.name,
            "redirect_uris": client.redirect_uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": method,
        }
        if secret:
            body |= {"client_secret": secret, "client_secret_expires_at": 0}
        return Response(body, status=201, headers=NO_STORE)


def _text(data, name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value:
        raise OAuthError("invalid_request", f"{name} is missing.")
    return value


def _client(request) -> McpClient:
    """The app asking, by its id, and by its secret if it has one: in the Authorization header
    (client_secret_basic) or in the body (client_secret_post)."""
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if header[:6].lower() == "basic ":
        try:
            raw_id, _, raw_secret = base64.b64decode(header[6:].strip(), validate=True).decode().partition(":")
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise OAuthError("invalid_client", "The Authorization header can't be read.", status=401) from exc
        client_id, secret = unquote_plus(raw_id), unquote_plus(raw_secret)
    else:
        client_id, secret = request.data.get("client_id"), request.data.get("client_secret")
    if not isinstance(client_id, str) or not client_id:
        raise OAuthError("invalid_client", "client_id is missing.", status=401)
    client = McpClient.objects.filter(client_id=client_id).first()
    if client is None:
        raise OAuthError("invalid_client", "The app isn't registered.", status=401)
    if client.secret_hash and not (isinstance(secret, str) and tokens.same(tokens.digest(secret), client.secret_hash)):
        raise OAuthError("invalid_client", "The app's secret is wrong.", status=401)
    return client


class TokenView(_AppEndpoint):
    """Tokens: a new connection's, for the sign-in page's one-time code, and new ones for a
    connection's refresh token."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "mcp_signin"

    def post(self, request):
        data = request.data
        client = _client(request)
        resource = data.get("resource")
        if resource and not resource_allowed(str(resource)):
            raise OAuthError("invalid_target", "Tokens here are for this server's MCP address only.")
        grant_type = data.get("grant_type")
        try:
            if grant_type == "authorization_code":
                answer = tokens.trade_code(
                    client, _text(data, "code"), _text(data, "redirect_uri"), _text(data, "code_verifier"), may_connect,
                )
            elif grant_type == "refresh_token":
                scope = data.get("scope")
                answer = tokens.refresh_tokens(
                    client, _text(data, "refresh_token"), scope if isinstance(scope, str) else None, may_connect,
                )
            else:
                raise OAuthError("unsupported_grant_type", "The grant type must be authorization_code or refresh_token.")
        except tokens.GrantError as exc:
            raise OAuthError("invalid_grant", str(exc)) from exc
        return Response(answer, headers=NO_STORE)


class RevokeView(_AppEndpoint):
    """Ends the connection a token belongs to: an app's disconnect."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "mcp_signin"

    def post(self, request):
        client = _client(request)
        tokens.revoke(client, _text(request.data, "token"))
        return Response(status=200)


def _redirect(url: str) -> HttpResponse:
    # Built by hand: Django's redirect refuses a scheme other than http, https and ftp, and a
    # desktop app's redirect URI can have its own.
    response = HttpResponse(status=302)
    response["Location"] = url
    return response


class _Back:
    """The way back to the app: its redirect URI with the sign-in's answer added, the app's state,
    and the sign-in's name, so the app can tell which sign-in answered (RFC 9207)."""

    def __init__(self, redirect_uri: str, state: str | None):
        self.redirect_uri, self.state = redirect_uri, state

    def url(self, **answer) -> str:
        parts = urlsplit(self.redirect_uri)
        query = parse_qsl(parts.query, keep_blank_values=True) + list(answer.items())
        if self.state is not None:
            query.append(("state", self.state))
        query.append(("iss", issuer()))
        return urlunsplit(parts._replace(query=urlencode(query)))

    def redirect(self, **answer) -> HttpResponse:
        return _redirect(self.url(**answer))

    def error(self, error: str, description: str) -> HttpResponse:
        return self.redirect(error=error, error_description=description)


def _destination(redirect_uri: str) -> str:
    """Where the page sends the user back to, in words: the host of a web app, or the app on this
    computer."""
    parts = urlsplit(redirect_uri)
    if parts.scheme == "https":
        return parts.hostname
    if parts.scheme == "http":
        return "an app on this computer"
    return f"the app that opens {parts.scheme}: links"


def _signed_in_user(request):
    """The site's signed-in user, from the access cookie the frontend's proxy brings along (and
    renews on the way); None when there's none or it doesn't check out."""
    found = OptionalJWTCookieAuthentication().authenticate(request)
    return found[0] if found else None


def _message(request, title: str, text: str, status: int, back_url: str = "", back_label: str = "") -> HttpResponse:
    return render(
        request, "mcp/message.html",
        {"title": title, "text": text, "back_url": back_url, "back_label": back_label, "site_url": site_url()},
        status=status,
    )


class AuthorizeView(View):
    """The page an app sends the user to, to allow it to use IndieGameBridge as them.

    Every check comes before anything is shown, on the way in and again when the user chooses.
    While the app or its redirect URI isn't known, the page explains instead of sending the user
    anywhere; after that, a problem goes back to the app, as OAuth's error.
    """

    def get(self, request):
        return self._answer(request, decision=None)

    def post(self, request):
        return self._answer(request, decision=request.POST.get("decision", ""))

    def _answer(self, request, decision: str | None) -> HttpResponse:
        params = request.GET
        client = McpClient.objects.filter(client_id=params.get("client_id", "")).first()
        if client is None:
            return _message(
                request, "This link doesn't work",
                "The app that sent you here isn't registered with IndieGameBridge. Go back to it and connect again.",
                status=400,
            )
        redirect_uri = params.get("redirect_uri", "")
        if not redirect_registered(redirect_uri, client.redirect_uris):
            return _message(
                request, "This link doesn't work",
                "It would send you back to an address the app didn't register. Go back to the app and connect again.",
                status=400,
            )
        back = _Back(redirect_uri, params.get("state"))
        if params.get("response_type") != "code":
            return back.error("unsupported_response_type", "The only response type is code.")
        challenge = params.get("code_challenge", "")
        if params.get("code_challenge_method") != "S256" or not tokens.CHALLENGE.fullmatch(challenge):
            return back.error("invalid_request", "A PKCE code_challenge with code_challenge_method S256 is required.")
        resource = params.get("resource")
        if resource and not resource_allowed(resource):
            return back.error("invalid_target", "Tokens here are for this server's MCP address only.")

        user = _signed_in_user(request)
        if user is None:
            # The site's sign-in page, which comes back here once the user is signed in.
            return _redirect(f"{site_url()}/login?{urlencode({'next': request.get_full_path()})}")
        if not may_connect(user):
            return _message(
                request, "Not open to your account yet",
                "Connecting AI apps to IndieGameBridge is in early access, and your account isn't on the list yet.",
                status=403,
                back_url=back.url(error="access_denied", error_description="This account can't connect AI apps yet."),
                back_label=f"Back to {client.name}",
            )

        scope = granted_scope(params.get("scope"))
        if decision is None:
            return render(request, "mcp/authorize.html", {
                "title": f"Connect {client.name}",
                "client_name": client.name,
                "username": user.username,
                # What the page asks the user to allow: what the app asked for.
                "abilities": abilities(scope),
                "adds_to_lists": LISTS_SCOPE in scope.split(),
                "destination": _destination(redirect_uri),
                "action": request.get_full_path(),
                "site_url": site_url(),
            })
        if decision != "allow":
            return back.error("access_denied", "The user didn't allow the connection.")
        code = tokens.new_code(client, user, redirect_uri, challenge, scope)
        return back.redirect(code=code)
