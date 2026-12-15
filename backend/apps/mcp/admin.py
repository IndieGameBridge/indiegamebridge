import json
from datetime import timezone as dt_timezone
from urllib.parse import urlsplit

from django.contrib import admin, messages
from django.db.models import Count, Q
from django.utils import formats, timezone

from apps.mcp.models import McpClient, McpConnection, McpToolCall
from apps.users.admin import SittingRecordAdmin
from core.utils.admin_export import minutes_between, utc_minute


@admin.register(McpToolCall)
class McpToolCallAdmin(SittingRecordAdmin):
    """The MCP server writes these, one per tool call an AI app makes, for studying whether and how
    it gets used. A streamer's profile looked up keeps only whether one was found."""

    export_name = "mcp-tool-calls"
    list_display = ("created_at_utc", "sitting", "tool", "app", "asked", "results", "error", "staff")
    list_filter = ("tool", "staff")

    @admin.display(description="Called at (UTC)", ordering="created_at")
    def created_at_utc(self, obj):
        return formats.date_format(obj.created_at.astimezone(dt_timezone.utc), "DATETIME_FORMAT")

    @admin.display(description="Asked")
    def asked(self, obj):
        return "; ".join(f"{name}: {value}" for name, value in obj.arguments.items()) or "-"

    def export_rows(self, size):
        """The newest calls, each with which call of its sitting it is and how many minutes after
        the one before; what each asked as JSON."""
        calls = self.newest_in_sittings(size, "call_in_sitting", "previous_call")
        header = [
            "sitting", "called_at_utc", "call_in_sitting", "minutes_since_previous_call", "tool", "app", "arguments",
            "results", "error", "staff",
        ]
        return header, [
            [
                call.sitting,
                utc_minute(call.created_at),
                call.call_in_sitting,
                minutes_between(call.previous_call, call.created_at),
                call.tool,
                call.app,
                json.dumps(call.arguments, ensure_ascii=False, sort_keys=True),
                "" if call.results is None else call.results,
                call.error,
                "yes" if call.staff else "no",
            ]
            for call in calls
        ]


@admin.register(McpClient)
class McpClientAdmin(admin.ModelAdmin):
    """The AI apps that registered to sign users in. Apps register themselves, so this is a
    record to read, not to edit."""

    list_display = ("name", "sends_users_back_to", "auth_method", "connected_now", "created_at")
    search_fields = ("name", "client_id")
    ordering = ("-created_at",)
    readonly_fields = ("name", "client_id", "auth_method", "redirect_uris", "created_at")
    exclude = ("secret_hash",)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            on=Count("connections", filter=Q(connections__revoked_at__isnull=True)),
        )

    @admin.display(description="Sends users back to")
    def sends_users_back_to(self, client):
        return ", ".join(sorted({urlsplit(uri).netloc or urlsplit(uri).scheme for uri in client.redirect_uris}))

    @admin.display(description="Connections on", ordering="on")
    def connected_now(self, client):
        return client.on

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class ConnectedFilter(admin.SimpleListFilter):
    title = "status"
    parameter_name = "status"

    def lookups(self, request, model_admin):
        return (("on", "Connected"), ("off", "Disconnected or expired"))

    def queryset(self, request, queryset):
        on = Q(revoked_at__isnull=True, refresh_expires_at__gt=timezone.now())
        if self.value() == "on":
            return queryset.filter(on)
        if self.value() == "off":
            return queryset.exclude(on)
        return queryset


@admin.register(McpConnection)
class McpConnectionAdmin(admin.ModelAdmin):
    """Each user's connected AI apps. Disconnecting one ends its tokens at once; the app has to
    sign in again."""

    list_display = ("user", "client", "status", "created_at", "last_used_at")
    list_filter = (ConnectedFilter,)
    search_fields = ("user__username", "client__name")
    ordering = ("-created_at",)
    list_select_related = ("user", "client")
    readonly_fields = (
        "user", "client", "scope", "status", "created_at", "last_used_at", "refreshed_at", "access_expires_at",
        "refresh_expires_at", "revoked_at",
    )
    exclude = ("access_hash", "refresh_hash", "previous_refresh_hash")
    actions = ("disconnect",)

    @admin.display(description="Status")
    def status(self, connection):
        if connection.revoked_at:
            return "Disconnected"
        if connection.refresh_expires_at <= timezone.now():
            return "Expired"
        return "Connected"

    @admin.action(description="Disconnect the selected apps")
    def disconnect(self, request, queryset):
        count = queryset.filter(revoked_at__isnull=True).update(revoked_at=timezone.now())
        self.message_user(request, f"Disconnected {count} app{'s' if count != 1 else ''}.", messages.SUCCESS)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
