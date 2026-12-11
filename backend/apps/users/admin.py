from datetime import timezone as dt_timezone

from allauth.socialaccount.models import SocialAccount
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.db.models import CharField, Exists, F, OuterRef, Window
from django.db.models.functions import Cast, Lag, RowNumber
from django.utils import formats

from apps.streams.game_search import NAME_FILTER, GameSearch
from apps.streams.models import Game, GameGenre
from apps.streams.search import EVENING_FILTER, GAME_FILTER, GENRE_FILTER_NAMES, StreamerSearch
from apps.users.models import (
    AccountSettings,
    GameSearchSnapshot,
    LoginSnapshot,
    SearchSnapshot,
    StreamerLookupSnapshot,
    TwitchExclusion,
    User,
)
from apps.users.new_entries import NewEntriesAdminMixin
from core.utils.admin_export import CsvExportAdminMixin, days_between, minutes_between, utc_minute

# A streamer search's filters other than the genres, the evening parts and the game, each with
# its column in the CSV file. The columns hold the values the form sends: "51-200" for a size,
# 5 for a minimum.
SEARCH_FILTER_COLUMNS = (
    ("lang", "language"),
    ("peak", "max_viewers"),
    ("avgmin", "avg_viewers_min"),
    ("avgmax", "avg_viewers_max"),
    ("streamsmin", "streams_min"),
    ("streamsmax", "streams_max"),
    ("hoursmin", "hours_min"),
    ("hoursmax", "hours_max"),
)


def _utc(value):
    if not value:
        return "-"
    # Django's standard datetime rendering, e.g. "June 11, 2026, 12:18 p.m."
    return formats.date_format(value.astimezone(dt_timezone.utc), "DATETIME_FORMAT")


@admin.register(User)
class CustomUserAdmin(NewEntriesAdminMixin, UserAdmin):
    # The menu counts the users who signed up since the list was last opened.
    new_entries_field = "date_joined"
    new_entries_staff = "is_staff"
    # UserAdmin.list_display minus last_name (field kept, just not shown -
    # it's unused for Twitch-login accounts).
    list_display = (
        "username",
        "email",
        "first_name",
        "is_staff",
        "date_joined",
        "last_login_utc",
        "streams_opt_out",
    )

    def get_queryset(self, request):
        # TwitchExclusion is keyed by Twitch UID, not a user FK - bridge via
        # the allauth SocialAccount. twitch_id (bigint) is cast to text for
        # the uid comparison; the reverse cast could error on a non-numeric
        # uid, this direction never can.
        qs = super().get_queryset(request)
        twitch_account = SocialAccount.objects.filter(
            user=OuterRef("pk"), provider="twitch"
        )
        excluded_ids = TwitchExclusion.objects.annotate(
            tid=Cast("twitch_id", CharField())
        ).values("tid")
        return qs.annotate(
            has_twitch=Exists(twitch_account),
            twitch_excluded=Exists(twitch_account.filter(uid__in=excluded_ids)),
        )

    @admin.display(description="Last login", ordering="last_login")
    def last_login_utc(self, obj):
        return _utc(obj.last_login)

    @admin.display(description="Streams opt-out", boolean=True, ordering="twitch_excluded")
    def streams_opt_out(self, obj):
        if not obj.has_twitch:
            return None  # no Twitch account linked - renders as "unknown"
        return obj.twitch_excluded


@admin.register(LoginSnapshot)
class LoginSnapshotAdmin(NewEntriesAdminMixin, CsvExportAdminMixin, admin.ModelAdmin):
    """Rows are created by the login signal only - no adding or editing here.
    Deleting stays enabled on purpose: snapshots are user PII and admins may
    need to purge them. The newest can be exported for studying who comes back."""

    new_entries_staff = "user__is_staff"
    change_list_template = "admin/export/change_list.html"
    export_name = "logins"
    list_display = ("user", "created_at_utc", "ip_address", "location")
    search_fields = ("user__username", "ip_address")
    list_select_related = ("user",)
    date_hierarchy = "created_at"
    ordering = ("-created_at",)

    @admin.display(description="Logged in at (UTC)", ordering="created_at")
    def created_at_utc(self, obj):
        return _utc(obj.created_at)

    @admin.display(description="Location")
    def location(self, obj):
        parts = [p for p in (obj.city, obj.region, obj.country_code) if p]
        return ", ".join(parts) or "-"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def export_rows(self, size):
        """The newest logins, each with which of its user's logins it is and how long after
        the one before. Both count every login on record, so a returning user shows as one
        even when their first login is older than the file's. No IP, name, region or city."""
        by_user = {"partition_by": [F("user_id")], "order_by": F("created_at").asc()}
        logins = (
            LoginSnapshot.objects.select_related("user")
            .annotate(
                login_number=Window(RowNumber(), **by_user),
                previous_login=Window(Lag("created_at"), **by_user),
            )
            .order_by("-created_at")[:size]
        )
        header = [
            "user", "logged_in_at_utc", "login_number", "days_since_previous_login",
            "user_joined_utc", "country", "staff",
        ]
        return header, [
            [
                login.user_id,
                utc_minute(login.created_at),
                login.login_number,
                days_between(login.previous_login, login.created_at),
                utc_minute(login.user.date_joined),
                login.country_code,
                "yes" if login.user.is_staff else "no",
            ]
            for login in logins
        ]


class SittingRecordAdmin(NewEntriesAdminMixin, CsvExportAdminMixin, admin.ModelAdmin):
    """What the usage records grouped in sittings share. The site writes them, so there's no
    adding or editing here; deleting stays allowed. No row names who it was; a sitting holds
    one person's records made close together. The newest can be exported as a CSV file."""

    new_entries_staff = "staff"
    change_list_template = "admin/export/change_list.html"
    list_filter = ("staff",)
    date_hierarchy = "created_at"
    ordering = ("-created_at",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def newest_in_sittings(self, size: int, number: str, previous: str):
        """The newest `size` rows, each with which row of its sitting it is (`number`, from 1)
        and when the row before it in the sitting was (`previous`, None for the first)."""
        by_sitting = {"partition_by": [F("sitting")], "order_by": F("created_at").asc()}
        return (
            self.model.objects
            .annotate(**{number: Window(RowNumber(), **by_sitting), previous: Window(Lag("created_at"), **by_sitting)})
            .order_by("-created_at")[:size]
        )


@admin.register(SearchSnapshot)
class SearchSnapshotAdmin(SittingRecordAdmin):
    """The streamer search writes these, for studying what people search for and which
    searches find few streamers."""

    export_name = "streamer-searches"
    list_display = ("created_at_utc", "sitting", "search", "matches", "staff")

    @admin.display(description="Searched at (UTC)", ordering="created_at")
    def created_at_utc(self, obj):
        return _utc(obj.created_at)

    @admin.display(description="Search")
    def search(self, obj):
        """The filters that narrowed it, as the form names them."""
        return _described(StreamerSearch(obj.filters).describe())

    def export_rows(self, size):
        """The newest searches, each with which search of its sitting it is and how many
        minutes after the one before. A filter left open reads "any", the genres picked and a
        game page's game are named, and the evening parts ticked are their codes."""
        searches = list(self.newest_in_sittings(size, "search_in_sitting", "previous_search"))
        genre_names = dict(GameGenre.objects.values_list("host_genre_id", "host_name"))
        game_names = dict(
            Game.objects
            .filter(host_game_id__in={search.filters[GAME_FILTER] for search in searches if GAME_FILTER in search.filters})
            .values_list("host_game_id", "host_name")
        )
        header = [
            "sitting", "searched_at_utc", "search_in_sitting", "minutes_since_previous_search", "matches",
            *(column for _, column in SEARCH_FILTER_COLUMNS), "genres", "evening", "game", "staff",
        ]
        return header, [
            [
                search.sitting,
                utc_minute(search.created_at),
                search.search_in_sitting,
                minutes_between(search.previous_search, search.created_at),
                search.matches,
                *(search.filters.get(name, "any") for name, _ in SEARCH_FILTER_COLUMNS),
                _genres_text(search.filters, genre_names),
                _evening_text(search.filters.get(EVENING_FILTER, "any")),
                _game_text(search.filters.get(GAME_FILTER), game_names),
                "yes" if search.staff else "no",
            ]
            for search in searches
        ]


class ByNameFilter(admin.SimpleListFilter):
    """The Games searches with a game name typed, or those without."""

    title = "game name typed"
    parameter_name = "by_name"

    def lookups(self, request, model_admin):
        return (("yes", "Yes"), ("no", "No"))

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.exclude(**{f"filters__{NAME_FILTER}": ""})
        if self.value() == "no":
            return queryset.filter(**{f"filters__{NAME_FILTER}": ""})
        return queryset


@admin.register(GameSearchSnapshot)
class GameSearchSnapshotAdmin(SittingRecordAdmin):
    """The Games page's search writes these, for studying which games people look for by name
    and what they browse by."""

    export_name = "game-searches"
    list_display = ("created_at_utc", "sitting", "search", "matches", "found_games", "staff")
    list_filter = ("staff", ByNameFilter)

    @admin.display(description="Searched at (UTC)", ordering="created_at")
    def created_at_utc(self, obj):
        return _utc(obj.created_at)

    @admin.display(description="Search")
    def search(self, obj):
        """The filters that narrowed it, as the form names them, and any name typed."""
        return _described(GameSearch(obj.filters).describe())

    @admin.display(description="First games found")
    def found_games(self, obj):
        return ", ".join(obj.found) or "-"

    def export_rows(self, size):
        """The newest searches, each with which search of its sitting it is and how many
        minutes after the one before. A dropdown left open reads "any", the genres picked are
        named, and a name search lists its first games found."""
        searches = self.newest_in_sittings(size, "search_in_sitting", "previous_search")
        genre_names = dict(GameGenre.objects.values_list("host_genre_id", "host_name"))
        header = [
            "sitting", "searched_at_utc", "search_in_sitting", "minutes_since_previous_search", "matches",
            "language", "max_viewers", "genres", "release_year", "name", "found", "staff",
        ]
        return header, [
            [
                search.sitting,
                utc_minute(search.created_at),
                search.search_in_sitting,
                minutes_between(search.previous_search, search.created_at),
                search.matches,
                search.filters.get("lang", "any"),
                search.filters.get("peak", "any"),
                _genres_text(search.filters, genre_names),
                search.filters.get("year", "any"),
                search.filters.get(NAME_FILTER, ""),
                # Names hold commas ("Warhammer 40,000: Darktide"), so they're kept apart by a bar.
                " | ".join(search.found),
                "yes" if search.staff else "no",
            ]
            for search in searches
        ]


@admin.register(StreamerLookupSnapshot)
class StreamerLookupSnapshotAdmin(SittingRecordAdmin):
    """The Home page's streamer finder writes these, for studying whether and when it gets used.
    They hold the outcome only: neither the text typed nor the streamer found."""

    export_name = "streamer-lookups"
    list_display = ("created_at_utc", "sitting", "outcome", "staff")
    list_filter = ("outcome", "staff")

    @admin.display(description="Looked up at (UTC)", ordering="created_at")
    def created_at_utc(self, obj):
        return _utc(obj.created_at)

    def export_rows(self, size):
        """The newest lookups, each with which lookup of its sitting it is and how many minutes
        after the one before."""
        lookups = self.newest_in_sittings(size, "lookup_in_sitting", "previous_lookup")
        header = [
            "sitting", "looked_up_at_utc", "lookup_in_sitting", "minutes_since_previous_lookup", "outcome", "staff",
        ]
        return header, [
            [
                lookup.sitting,
                utc_minute(lookup.created_at),
                lookup.lookup_in_sitting,
                minutes_between(lookup.previous_lookup, lookup.created_at),
                lookup.outcome,
                "yes" if lookup.staff else "no",
            ]
            for lookup in lookups
        ]


def _described(described: list[dict]) -> str:
    """A search's label/value pairs on one line, as "Language: English; Game Name: hollow"."""
    return "; ".join(f"{item['label']}: {item['value']}" for item in described) or "-"


def _genres_text(filters: dict, genre_names: dict) -> str:
    """The genres a search narrowed to, by name, as "Strategy + Indie"; "any" for none."""
    picked = [filters.get(name, "any") for name in GENRE_FILTER_NAMES]
    return " + ".join(genre_names.get(genre, str(genre)) for genre in picked if genre != "any") or "any"


def _evening_text(evening) -> str:
    """The parts of the day a streamer search ticked, as "europe + americas"; "any" when every
    box was ticked, which is no filter."""
    return " + ".join(evening) if isinstance(evening, list) and evening else "any"


def _game_text(game_id, game_names: dict) -> str:
    """The game a game page's link narrowed a streamer search to, by name; "any" for none."""
    if game_id is None:
        return "any"
    return game_names.get(game_id, str(game_id))


@admin.register(TwitchExclusion)
class TwitchExclusionAdmin(NewEntriesAdminMixin, admin.ModelAdmin):
    new_entries_field = "optout_at"
    list_display = ("twitch_id", "optout_at")
    search_fields = ("twitch_id",)
    ordering = ("-optout_at",)
    readonly_fields = ("optout_at",)


@admin.register(AccountSettings)
class AccountSettingsAdmin(admin.ModelAdmin):
    list_display = ("user", "allow_tracking")
    search_fields = ("user__username",)
