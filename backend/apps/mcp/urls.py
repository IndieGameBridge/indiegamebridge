from django.urls import path

from apps.mcp.connections import ConnectedAppsView, ConnectedAppView
from apps.mcp.oauth import (
    AuthorizationServerMetadataView,
    AuthorizeView,
    ProtectedResourceMetadataView,
    RegisterView,
    RevokeView,
    TokenView,
)
from apps.mcp.server import McpServerView

# No trailing slashes on what apps call: an app POSTs to the exact address it's given, and
# Django's redirect to an address with a slash would drop the body.
urlpatterns = [
    path("mcp", McpServerView.as_view(), name="mcp-server"),
    # The server's metadata, at the address RFC 9728 derives from the server's (/mcp), and at the
    # origin's, where an app looks next.
    path(".well-known/oauth-protected-resource/mcp", ProtectedResourceMetadataView.as_view(), name="mcp-resource-metadata"),
    path(".well-known/oauth-protected-resource", ProtectedResourceMetadataView.as_view()),
    path(".well-known/oauth-authorization-server", AuthorizationServerMetadataView.as_view(), name="mcp-signin-metadata"),
    path("oauth/register", RegisterView.as_view(), name="mcp-register"),
    path("oauth/token", TokenView.as_view(), name="mcp-token"),
    path("oauth/revoke", RevokeView.as_view(), name="mcp-revoke"),
    # Reached on the site's own address, through the frontend's proxy for /auth/.
    path("auth/mcp/authorize/", AuthorizeView.as_view(), name="mcp-authorize"),
    # The account page's list of the user's connected apps, and disconnecting one.
    path("auth/mcp/apps/", ConnectedAppsView.as_view(), name="mcp-connected-apps"),
    path("auth/mcp/apps/<int:connection_id>/", ConnectedAppView.as_view(), name="mcp-connected-app"),
]
