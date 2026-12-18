from django.contrib import admin
from django.template.defaultfilters import filesizeformat

from apps.streams.models import ArchivedMonth, GamePage, JsonCache, Stream, StreamerProfileCache, UnderStreamedGame


admin.site.register(Stream)


@admin.register(UnderStreamedGame)
class UnderStreamedGameAdmin(admin.ModelAdmin):
    """View only: rebuild_under_streamed_games replaces every row every 6 hours. Filter by a language
    and a window to read one list in its order."""

    list_display = (
        "position", "game_name", "language", "window", "steam_players", "streams_per_hour", "players_per_stream",
        "twitch_viewers", "indie",
    )
    list_filter = ("window", "language", "indie")
    search_fields = ("game__host_name", "game__page__name")
    ordering = ("language", "window", "position")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Game", ordering="game__page__name")
    def game_name(self, obj):
        return obj.game.page.name or obj.game.host_name

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("game__page")


@admin.register(GamePage)
class GamePageAdmin(admin.ModelAdmin):
    """View only: rebuild_game_pages makes and refreshes these, and a page's address must never
    change or go, or links to it would break."""

    list_display = ("slug", "game_name", "streamers", "last_streamed_at", "created_at", "updated_at")
    search_fields = ("slug", "game__host_name")
    ordering = ("-streamers",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Game", ordering="game__host_name")
    def game_name(self, obj):
        return obj.game.host_name

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("game")


@admin.register(ArchivedMonth)
class ArchivedMonthAdmin(admin.ModelAdmin):
    """View only: archive_streams writes these, and a record removed by hand would
    leave its file on disk with nothing pointing at it."""

    list_display = (
        "month", "streams_count", "size", "archived_at", "stats_computed_at", "streamer_stats_computed_at",
        "deleted_through", "rows_deleted_at", "rewritten_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Size", ordering="file_size")
    def size(self, obj):
        return filesizeformat(obj.file_size)


@admin.register(JsonCache)
class JsonCacheAdmin(admin.ModelAdmin):
    list_display = ("key", "updated_at")
    readonly_fields = ("updated_at",)
    search_fields = ("key",)


@admin.register(StreamerProfileCache)
class StreamerProfileCacheAdmin(admin.ModelAdmin):
    list_display = ("streamer_profile", "refreshed_at", "last_hit_at", "created_at")
    readonly_fields = ("streamer_profile", "content", "created_at", "refreshed_at", "last_hit_at")
    search_fields = ("streamer_profile__host_login", "streamer_profile__host_display_name")
    ordering = ("-refreshed_at",)
