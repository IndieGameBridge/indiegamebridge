"""Who may connect an AI app, what a connection may do, and the addresses the MCP server and its
sign-in give out."""

from urllib.parse import urlsplit

from django.conf import settings
from django.urls import reverse

# What a connection may do: read what the site shows the user, and use their own lists of
# streamers. An app that asks for none of these, such as one asking for a scope of its own,
# gets them all, as the sign-in page lists them.
READ_SCOPE = "read"
LISTS_SCOPE = "lists"
SCOPES = {
    READ_SCOPE: "Read what IndieGameBridge shows you",
    LISTS_SCOPE: "Read your lists of streamers, make lists and add streamers to them",
}
DEFAULT_SCOPE = " ".join(SCOPES)


def site_url() -> str:
    """The site's own origin, as visitors use it."""
    return settings.FRONTEND_URL.rstrip("/")


def issuer() -> str:
    """The sign-in's name, as apps check it: the API's origin."""
    return settings.API_URL


def resource_url() -> str:
    """The MCP server's address, which its tokens are for."""
    return settings.API_URL + reverse("mcp-server")


def resource_metadata_url() -> str:
    return settings.API_URL + reverse("mcp-resource-metadata")


def api_endpoint(name: str) -> str:
    return settings.API_URL + reverse(name)


def authorize_url() -> str:
    """The sign-in page: on the site's own address, under /auth/, which the frontend passes on to
    Django with the user's sign-in cookies."""
    return site_url() + reverse("mcp-authorize")


def game_page_url(slug: str) -> str:
    return f"{site_url()}/game/{slug}"


def may_connect(user) -> bool:
    """Whether a user may connect an AI app: MCP_ALLOWED_USERS names them, or holds * for
    everyone signed in."""
    if user is None or not user.is_active:
        return False
    allowed = {name.strip().lower() for name in settings.MCP_ALLOWED_USERS if name.strip()}
    return "*" in allowed or user.username.lower() in allowed


def granted_scope(requested: str | None) -> str:
    """The scopes asked for that exist, or all of them when none of them do."""
    asked = set((requested or "").split())
    granted = [scope for scope in SCOPES if scope in asked]
    return " ".join(granted) if granted else DEFAULT_SCOPE


def _origin(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.netloc.lower()


def resource_allowed(resource: str) -> bool:
    """Whether a token may be asked for this resource (RFC 8707): the MCP server's address, or
    any other on the API's origin, since it holds no other server. A token for a server
    elsewhere is never issued here."""
    return bool(resource) and _origin(resource) == _origin(settings.API_URL)


def allowed_origins() -> set[str]:
    """The browser pages that may call the MCP server: the site's and the API's own. Apps call
    it from their servers or from the desktop, where requests carry no Origin."""
    return {"{}://{}".format(*_origin(url)) for url in (settings.FRONTEND_URL, settings.API_URL)}
