"""The MCP server: one address, /mcp, that AI apps send JSON-RPC messages to, with a token from
the sign-in (apps.mcp.oauth). It follows the MCP specification's Streamable HTTP transport.

It answers each request with one JSON object and keeps no sessions, so any Gunicorn worker can
take any message. It offers no stream of its own messages, which the transport lets a server go
without: a GET is answered 405.
"""

import json
import logging
import math
from datetime import timedelta

from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from rest_framework.throttling import SimpleRateThrottle

from apps.mcp import tools
from apps.mcp.access import SCOPES, allowed_origins, may_connect, resource_metadata_url
from apps.mcp.models import McpConnection
from apps.mcp.tokens import connection_for_access_token

logger = logging.getLogger(__name__)

# The protocol versions it speaks, the newest first: what an app asks for, if it's one of them,
# else the newest. All of them start with the initialize handshake. An app that speaks the
# stateless 2026-07-28 revision tries that first (server/discover), is told which versions these
# are, and falls back to the handshake.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SERVER_VERSION = "1.3.1"

INSTRUCTIONS = (
    "IndieGameBridge (indiegamebridge.com) shows who streams which games on Twitch, from the streams it collects"
    " in 13 broadcast languages, for indie developers looking for streamers and for streamers choosing games."
    " search_streamers finds streamers in one language by their size, viewers, how much they stream, the genres"
    " and games they played and when they stream; get_streamer reads a streamer's profile. search_games lists the"
    " games streamed most right now or finds games by name; get_game reads a game's page: its last 4 weeks on"
    " Twitch, its Steam players against its Twitch streams, and its history month by month. To find streamers for"
    " a game, read its page or search for streamers who played it or similar games. For a streamer choosing a game,"
    " get_under_streamed_games finds those many people play on Steam and few stream on Twitch, in their language and"
    " evening. The user keeps private lists of streamers: get_lists and get_list read them, create_list makes one"
    " and add_to_list adds streamers to one, by their Twitch logins. The numbers come from Twitch's API, IGDB and"
    " Steam, so IndieGameBridge can't license them for reuse: they're for reading. Link to the pages on"
    " indiegamebridge.com when the user wants more."
)

# JSON-RPC's error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
# Errors of the range JSON-RPC leaves to servers: too many requests, and a protocol version this
# server doesn't speak, with the ones it does (MCP 2026-07-28).
RATE_LIMITED = -32000
UNSUPPORTED_PROTOCOL_VERSION = -32022

# A connection's last use is written once a minute at most, not on every message.
LAST_USED_STEP = timedelta(minutes=1)


class McpThrottle(SimpleRateThrottle):
    """The "mcp" rate, per user, whichever of their apps sends the messages."""

    scope = "mcp"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": request.mcp_connection.user_id}


def _bearer(request) -> str | None:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    token = token.strip()
    return token if scheme.lower() == "bearer" and token else None


def _connection(request) -> McpConnection | None:
    token = _bearer(request)
    if token is None:
        return None
    connection = connection_for_access_token(token)
    if connection is None or not may_connect(connection.user):
        return None
    return connection


def _unauthorized(request) -> JsonResponse:
    """No token, or one that's no good: the answer points the app to the sign-in (RFC 9728), and
    says why when it brought a token (RFC 6750)."""
    challenge = f'Bearer resource_metadata="{resource_metadata_url()}", scope="{" ".join(SCOPES)}"'
    body = {"error": "unauthorized", "error_description": "Sign in to IndieGameBridge to use it."}
    if _bearer(request):
        description = "The token is invalid, expired or revoked."
        challenge += f', error="invalid_token", error_description="{description}"'
        body = {"error": "invalid_token", "error_description": description}
    response = JsonResponse(body, status=401)
    response["WWW-Authenticate"] = challenge
    return response


def _error(message_id, code: int, text: str) -> dict:
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": text}}


def _error_response(code: int, text: str, status: int) -> JsonResponse:
    """A message that couldn't be read as a request, answered at the HTTP level too."""
    return JsonResponse(_error(None, code, text), status=status)


def _touch(connection: McpConnection) -> None:
    now = timezone.now()
    if connection.last_used_at is None or connection.last_used_at <= now - LAST_USED_STEP:
        McpConnection.objects.filter(pk=connection.pk).update(last_used_at=now)


def _initialize(params: dict) -> dict:
    asked = params.get("protocolVersion")
    return {
        "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": "indiegamebridge", "title": "IndieGameBridge", "version": SERVER_VERSION},
        "instructions": INSTRUCTIONS,
    }


def _answer(message: dict, connection: McpConnection) -> dict:
    """The answer to one request: its result, or its error."""
    message_id, method = message["id"], message["method"]
    params = message.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _error(message_id, INVALID_PARAMS, "params must be an object.")
    try:
        if method == "initialize":
            result = _initialize(params)
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools.definitions()}
        elif method == "tools/call":
            result = tools.call(params.get("name"), params.get("arguments"), connection)
        else:
            return _error(message_id, METHOD_NOT_FOUND, f"Method not found: {method}")
    except tools.UnknownTool as exc:
        return _error(message_id, INVALID_PARAMS, str(exc))
    except Exception:
        logger.exception("The MCP server failed to answer %s", method)
        return _error(message_id, INTERNAL_ERROR, "Internal error.")
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


@method_decorator(csrf_exempt, name="dispatch")
class McpServerView(View):
    """POST /mcp: one JSON-RPC message, with the sign-in's token as a bearer token.

    A request gets its answer as JSON; a notification, or an answer from the app, gets 202 and
    no body. Cookies count for nothing here, so CSRF doesn't apply; a browser page may call it
    only from the site's own origin, which keeps other sites' pages out (DNS rebinding).
    """

    def dispatch(self, request, *args, **kwargs):
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/").lower() not in allowed_origins():
            return JsonResponse({"error": "forbidden_origin"}, status=403)
        connection = _connection(request)
        if connection is None:
            return _unauthorized(request)
        if request.method != "POST":
            response = HttpResponse(status=405)
            response["Allow"] = "POST"
            return response

        request.mcp_connection = connection
        throttle = McpThrottle()
        if not throttle.allow_request(request, self):
            wait = throttle.wait()
            response = _error_response(RATE_LIMITED, "Too many requests: wait a minute and try again.", status=429)
            if wait:
                response["Retry-After"] = str(math.ceil(wait))
            return response

        try:
            message = json.loads(request.body)
        except (ValueError, UnicodeDecodeError):
            return _error_response(PARSE_ERROR, "Parse error: the body isn't JSON.", status=400)
        if isinstance(message, list):
            return _error_response(INVALID_REQUEST, "Send one message per request; batches aren't taken.", status=400)
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error_response(INVALID_REQUEST, "Not a JSON-RPC 2.0 message.", status=400)
        version = request.headers.get("MCP-Protocol-Version")
        if version and version not in PROTOCOL_VERSIONS:
            error = _error(message.get("id"), UNSUPPORTED_PROTOCOL_VERSION, f"Unsupported protocol version: {version}")
            error["error"]["data"] = {"supported": list(PROTOCOL_VERSIONS), "requested": version}
            return JsonResponse(error, status=400)

        _touch(connection)
        if "method" not in message or "id" not in message:
            # A notification, or an answer to a request this server never sends: nothing to say.
            return HttpResponse(status=202)
        message_id = message["id"]
        if isinstance(message_id, bool) or not isinstance(message_id, (str, int)):
            return _error_response(INVALID_REQUEST, "A request's id must be a string or a whole number.", status=400)
        return JsonResponse(_answer(message, connection))
