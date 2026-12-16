"""The signed-in user's connected AI apps, for their account page: each app, what the user
allowed it, when they connected it and when it was last used, and a way to disconnect it.

Reached on the site's own address, through the frontend's proxy for /auth/, with the site's
sign-in cookies, like the rest of the account page's calls.
"""

from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.mcp.access import SCOPES, may_connect
from apps.mcp.models import McpConnection


def connected_apps(user):
    """The user's apps that are connected now: not disconnected, and still able to renew
    their sign-in. The newest first."""
    return (
        McpConnection.objects.filter(user=user, revoked_at__isnull=True, refresh_expires_at__gt=timezone.now())
        .select_related("client")
        .order_by("-created_at", "-id")
    )


@method_decorator(csrf_protect, name="dispatch")
class ConnectedAppsView(APIView):
    """GET: the user's connected AI apps, and whether they may connect one."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({
            "may_connect": may_connect(request.user),
            "apps": [
                {
                    "id": connection.id,
                    # The app's own claim, as it registered.
                    "name": connection.client.name,
                    "allowed": [SCOPES[scope] for scope in connection.scope.split() if scope in SCOPES],
                    "connected_at": connection.created_at.isoformat(),
                    "last_used_at": connection.last_used_at.isoformat() if connection.last_used_at else None,
                }
                for connection in connected_apps(request.user)
            ],
        })


@method_decorator(csrf_protect, name="dispatch")
class ConnectedAppView(APIView):
    """DELETE: disconnects one of the user's apps. Its tokens stop working at once, and it has to
    be connected again, with the sign-in page, to use IndieGameBridge. Disconnecting one already
    disconnected changes nothing; another user's is a 404, the same as a missing one."""

    permission_classes = [IsAuthenticated]

    def delete(self, request, connection_id):
        connection = get_object_or_404(McpConnection, pk=connection_id, user=request.user)
        McpConnection.objects.filter(pk=connection.pk, revoked_at__isnull=True).update(revoked_at=timezone.now())
        return Response(status=status.HTTP_204_NO_CONTENT)
