"""The sign-in's secrets: codes and tokens, how they're kept, and how a connection's tokens are
issued, refreshed and checked."""

import base64
import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.mcp.models import McpAuthorizationCode, McpClient, McpConnection

CODE_LIFETIME = timedelta(minutes=10)
ACCESS_LIFETIME = timedelta(hours=1)
# Each refresh starts it again, so a connection an app uses at least once a month stays on.
REFRESH_LIFETIME = timedelta(days=30)

# How long a refresh token just replaced still gets the same answer. An app's requests can leave
# together and each refresh the same expired token; without this, every one after the first
# would end the connection. The site's own sign-in has the same grace (apps.users.views.refresh_cookie).
ROTATION_GRACE_SECONDS = 30

# PKCE (RFC 7636): the verifier's characters and length, and an S256 challenge, a SHA-256 in
# base64url without padding.
VERIFIER = re.compile(r"[A-Za-z0-9\-._~]{43,128}")
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")

# An app that registered without ever connecting is forgotten after this long.
UNUSED_CLIENT_DAYS = 7


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def pkce_matches(verifier: str, challenge: str) -> bool:
    if not VERIFIER.fullmatch(verifier or ""):
        return False
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return same(expected, challenge)


def _token_response(access: str, refresh: str, scope: str) -> dict:
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": int(ACCESS_LIFETIME.total_seconds()),
        "refresh_token": refresh,
        "scope": scope,
    }


def _new_tokens(now) -> tuple[str, str, dict]:
    access, refresh = new_secret(), new_secret()
    fields = {
        "access_hash": digest(access),
        "access_expires_at": now + ACCESS_LIFETIME,
        "refresh_hash": digest(refresh),
        "refresh_expires_at": now + REFRESH_LIFETIME,
    }
    return access, refresh, fields


def new_code(client: McpClient, user, redirect_uri: str, challenge: str, scope: str) -> str:
    """A one-time code for what the user just allowed. Codes past their time are dropped on the way."""
    now = timezone.now()
    McpAuthorizationCode.objects.filter(expires_at__lt=now - timedelta(days=1)).delete()
    code = new_secret()
    McpAuthorizationCode.objects.create(
        code_hash=digest(code), client=client, user=user, redirect_uri=redirect_uri, code_challenge=challenge,
        scope=scope, expires_at=now + CODE_LIFETIME,
    )
    return code


class GrantError(Exception):
    """A code or refresh token that gives nothing: OAuth's invalid_grant."""


def _code_refusal(row, client: McpClient, now, redirect_uri: str, verifier: str, allowed) -> str | None:
    """Why a code gives nothing, if it doesn't."""
    if row is None or row.client_id != client.pk:
        return "The code isn't valid."
    if row.used_at is not None:
        return "The code was already used."
    if row.expires_at <= now:
        return "The code has expired."
    if redirect_uri != row.redirect_uri:
        return "The redirect URI isn't the one the code was sent to."
    if not pkce_matches(verifier, row.code_challenge):
        return "The code verifier doesn't match."
    if not allowed(row.user):
        return "This account can't connect AI apps."
    return None


def trade_code(client: McpClient, code: str, redirect_uri: str, verifier: str, allowed) -> dict:
    """A new connection's first tokens, for a code, the address it was sent to and the PKCE
    verifier. `allowed(user)` says whether its user may still connect.

    A code traded twice ends the connection it was first traded for: the second try may be
    someone who copied it on its way."""
    now = timezone.now()
    with transaction.atomic():
        row = (
            McpAuthorizationCode.objects.select_for_update().select_related("user")
            .filter(code_hash=digest(code or "")).first()
        )
        refusal = _code_refusal(row, client, now, redirect_uri, verifier, allowed)
        if refusal is None:
            access, refresh, fields = _new_tokens(now)
            connection = McpConnection.objects.create(user=row.user, client=client, scope=row.scope, **fields)
            row.used_at, row.connection = now, connection
            row.save(update_fields=["used_at", "connection"])
        elif row is not None and row.client_id == client.pk and row.used_at is not None and row.connection_id:
            McpConnection.objects.filter(pk=row.connection_id, revoked_at__isnull=True).update(revoked_at=now)
    # Refused only once the block is over: raised inside it, the error would undo the ending.
    if refusal is not None:
        raise GrantError(refusal)
    return _token_response(access, refresh, row.scope)


def _refresh_refusal(connection: McpConnection, client: McpClient, now, requested_scope: str | None, allowed) -> str | None:
    """Why a connection's refresh token gives nothing, if it doesn't."""
    if connection.client_id != client.pk or connection.revoked_at is not None:
        return "The refresh token isn't valid."
    if connection.refresh_expires_at <= now:
        return "The refresh token has expired."
    if not allowed(connection.user):
        return "This account can't connect AI apps."
    if requested_scope and not set(requested_scope.split()) <= set(connection.scope.split()):
        return "A refresh can't add to what the user allowed."
    return None


def refresh_tokens(client: McpClient, refresh: str, requested_scope: str | None, allowed) -> dict:
    """New tokens for a connection, for its refresh token; both old ones stop working.

    The refresh token just replaced gets the same answer for ROTATION_GRACE_SECONDS. After that,
    using it again ends the connection: someone else may hold it."""
    now = timezone.now()
    key = digest(refresh or "")
    cache_key = f"mcp-refreshed:{key}"
    answer = None
    with transaction.atomic():
        connection = (
            McpConnection.objects.select_for_update().select_related("user").filter(refresh_hash=key).first()
        )
        if connection is None:
            refusal = "The refresh token isn't valid."
            replaced = (
                McpConnection.objects.select_for_update()
                .filter(previous_refresh_hash=key, client=client, revoked_at__isnull=True).first()
            )
            if replaced is not None:
                answer = cache.get(cache_key)
                if answer is not None:
                    refusal = None
                else:
                    replaced.revoked_at = now
                    replaced.save(update_fields=["revoked_at"])
        else:
            refusal = _refresh_refusal(connection, client, now, requested_scope, allowed)
            if refusal is None:
                scope = " ".join(requested_scope.split()) if requested_scope else connection.scope
                access, new_refresh, fields = _new_tokens(now)
                for name, value in fields.items():
                    setattr(connection, name, value)
                connection.previous_refresh_hash = key
                connection.refreshed_at = now
                connection.scope = scope
                connection.save(update_fields=[*fields, "previous_refresh_hash", "refreshed_at", "scope"])
                answer = _token_response(access, new_refresh, scope)
                cache.set(cache_key, answer, ROTATION_GRACE_SECONDS)
    # Refused only once the block is over: raised inside it, the error would undo the ending.
    if refusal is not None:
        raise GrantError(refusal)
    return answer


def revoke(client: McpClient, token: str) -> None:
    """Ends the connection an access or refresh token belongs to, if it's the app's (RFC 7009:
    any other token is ignored)."""
    key = digest(token or "")
    (
        McpConnection.objects
        .filter(Q(access_hash=key) | Q(refresh_hash=key), client=client, revoked_at__isnull=True)
        .update(revoked_at=timezone.now())
    )


def connection_for_access_token(token: str) -> McpConnection | None:
    """The connection an access token is for, while the token and the connection are good."""
    return (
        McpConnection.objects.select_related("user", "client")
        .filter(access_hash=digest(token), access_expires_at__gt=timezone.now(), revoked_at__isnull=True)
        .first()
    )


def forget_unused_clients() -> None:
    """Drops apps that registered a while ago and never connected anyone: any app can register,
    and an app that never finished signing in leaves nothing worth keeping."""
    (
        McpClient.objects
        .filter(created_at__lt=timezone.now() - timedelta(days=UNUSED_CLIENT_DAYS), connections__isnull=True)
        .delete()
    )
