import logging
from datetime import date, timedelta
from functools import cache

from django.utils import timezone

from apps.streams.evening_windows import EVENING_WINDOW_CODES, EVENING_WINDOWS
from apps.streams.languages import LANGUAGE_NAMES, PAGE_LANGUAGES
from apps.streams.models import Game, GameGenre, StreamerSearchStats
from apps.streams.recent_days import RECENT_DAYS
from apps.streams.size_groups import SIZE_FILTER_VALUES, SIZE_GROUPS_BY_LABEL

logger = logging.getLogger(__name__)


# Hard cap on how many results a search pages through; the API slices this into
# pages of PAGE_SIZE.
MAX_RESULTS = 10000
PAGE_SIZE = 50

# Where the Max Viewers dropdown opens. Results run from the highest peak down and stop at
# MAX_RESULTS, so this group shows the same streamers the old default range of 5 to 200 did.
DEFAULT_SIZE_GROUP = "51-200"

# The genre dropdowns, in form order. These double as query-param names; the first
# keeps the original "genres" so single-genre links made before the split still work.
GENRE_FILTER_NAMES = ("genres", "genres2", "genres3")

# The "Streams in the evening in" checkboxes: which parts of the day, named after where it's
# evening then, may hold most of a streamer's time. Every box ticked is no filter.
EVENING_FILTER = "evening"

# Only the streamers who played one game: its Twitch category id, Game.host_game_id. Not in
# the form, which has no room for thousands of games: a game page's links set it, and the
# results say which game they're for.
GAME_FILTER = "game"

# Query params that arrive repeated rather than once (?evening=europe&evening=asia). Names
# must match the filter config in get_filters_config.
LIST_PARAMS = (EVENING_FILTER,)

# Params that page the results rather than filter them, so they stay out of the
# filter dict and two pages of one search normalize identically.
PAGING_PARAMS = ("p",)

# The stored stats behind a result row; _format_stats turns them into the values
# the frontend shows.
STATS_FIELDS = ("peak_viewers", "avg_viewers", "total_duration_seconds", "streams_count", "genre_ids", "active_days")

# The days a result's strip shows, as on a profile's chart: today and the 27 before it.
STRIP_DAYS = RECENT_DAYS
# The stats store a day as days since this one.
EPOCH = date(1970, 1, 1)


class StreamerSearch:
    """Single entry point for streamer search.

    Reads the precomputed StreamerSearchStats read-model (rebuilt out of band by
    the rebuild_search_stats command), so a search is just a filter + sort over a
    small per-(streamer, language) table - never a scan of the wide streams
    table. The stats are up to 6 hours old by design.
    """

    def __init__(self, filters: dict | None = None):
        self.raw_filters = filters or {}
        self.filters = self._normalize_query_params(self.raw_filters)
        self._queryset = None
        self._matches = None
        self._game = None

    @classmethod
    def from_query_params(cls, query_params) -> "StreamerSearch":
        """Build a search from a QueryDict - request.GET, or a parsed query string.

        Shared by the search endpoint and by list creation, so a list saved from a
        result page is filtered exactly the way that page was.
        """
        raw_filters = {}
        for key in query_params.keys():
            if key in PAGING_PARAMS:
                continue
            if key in LIST_PARAMS:
                raw_filters[key] = query_params.getlist(key)
            else:
                raw_filters[key] = query_params.get(key)
        return cls(raw_filters)

    def results(self, offset: int = 0, limit: int = PAGE_SIZE) -> list[dict]:
        rows = list(
            self._stats_queryset().values(
                "streamer_profile_id",
                "host_login",
                "host_display_name",
                *STATS_FIELDS,
            )[offset:offset + limit]
        )

        for row in rows:
            row["profile_id"] = row.pop("streamer_profile_id")
            row["login"] = row.pop("host_login")
            row["display_name"] = row.pop("host_display_name")
            self._format_stats(row)
        return rows

    def profile_ids(self, limit: int = MAX_RESULTS) -> list[int]:
        """Every matching streamer id, in result order, capped like the paged results.

        A search fixes one language and the stats table is unique per
        (streamer, language), so these come back distinct without a DISTINCT.
        """
        return list(
            self._stats_queryset().values_list("streamer_profile_id", flat=True)[:limit]
        )

    @classmethod
    def stats_for_profiles(cls, profile_ids, language: str) -> dict[int, dict]:
        """Given streamers' stats in one language, keyed by profile id.

        Shaped like the stats half of a results() row, so a saved list shows its
        streamers the way the search did. A streamer with no recent streams in
        that language has no stats row and is simply absent.
        """
        stats = {}
        rows = StreamerSearchStats.objects.filter(
            language=language, streamer_profile_id__in=profile_ids,
        ).values("streamer_profile_id", *STATS_FIELDS)
        for row in rows:
            stats[row.pop("streamer_profile_id")] = cls._format_stats(row)
        return stats

    @classmethod
    def main_language_stats_for_profiles(cls, profile_ids) -> dict[int, dict]:
        """Given streamers' stats in each one's main language, keyed by profile id.

        For a list's streamers it has no language to show in, or none of theirs.
        The main language is the one with the most hours streamed in the window;
        more streams, then the language code, break ties. Each row names its
        language the way the search form does, since a list can mix them.
        """
        stats = {}
        rows = (
            StreamerSearchStats.objects.filter(streamer_profile_id__in=profile_ids)
            # DISTINCT ON keeps each streamer's first row in this order.
            .order_by("streamer_profile_id", "-total_duration_seconds", "-streams_count", "language")
            .distinct("streamer_profile_id")
            .values("streamer_profile_id", "language", *STATS_FIELDS)
        )
        for row in rows:
            row["language"] = cls.language_label(row["language"])
            stats[row.pop("streamer_profile_id")] = cls._format_stats(row)
        return stats

    @classmethod
    def stats_for_list(cls, profile_ids, language: str | None) -> dict[int, dict]:
        """A saved list's streamers' stats, keyed by profile id.

        Each shows in the list's language, the one its search ran in, so the list
        reads like the results it came from. A streamer with no recent streams in
        it shows in their main language instead, and the row names that language.
        So does everyone in a list made by hand, whose language is None. Only a
        streamer with no recent streams at all is absent.
        """
        stats = cls.stats_for_profiles(profile_ids, language) if language else {}
        others = [profile_id for profile_id in profile_ids if profile_id not in stats]
        return stats | cls.main_language_stats_for_profiles(others)

    @classmethod
    def language_label(cls, language: str) -> str:
        """A language code's name, "en" being "English", for every language collected:
        the form offers only some of them yet, and stats exist for all."""
        return LANGUAGE_NAMES.get(language, language)

    def matches(self) -> int:
        """How many streamers match, counting any past MAX_RESULTS. Counted once a search."""
        if self._matches is None:
            self._matches = self._stats_queryset().count()
        return self._matches

    def total(self) -> int:
        # Capped to MAX_RESULTS to match the pageable result set.
        return min(self.matches(), MAX_RESULTS)

    def explicit_filters(self) -> dict:
        """Every filter's effective value, "any" included: the form to store a search in.

        `filters` leaves out whatever is set to "any", and normalizing that dict
        again would fill the gaps from the form's defaults - a search with no max
        would come back capped at the default one. Spelled out like this, a stored
        search re-runs as the same search even after the defaults change.
        """
        _, allowed_names = self.get_filters_config()
        explicit = {name: self.filters.get(name, "any") for name in allowed_names}
        # Only when set: no game is the one default it can have, so the searches and lists
        # without it stay stored as they were.
        if GAME_FILTER in self.filters:
            explicit[GAME_FILTER] = self.filters[GAME_FILTER]
        return explicit

    def game(self) -> dict | None:
        """The game the search is narrowed to, as the results name it; None without one."""
        if GAME_FILTER not in self.filters:
            return None
        if self._game is None:
            game = Game.objects.filter(host_game_id=self.filters[GAME_FILTER]).select_related("page").first()
            if game is None:
                return None
            # A reverse one-to-one with no row raises an AttributeError, so getattr's default.
            page = getattr(game, "page", None)
            self._game = {
                "id": game.host_game_id,
                "name": game.host_name,
                # Its page's address, or None for a game without a page.
                "slug": page.slug if page else None,
            }
        return self._game

    def describe(self) -> list[dict]:
        """The filters that narrow this search, as label/value pairs: the game first, then the
        form's in its order."""
        filters_config, _ = self.get_filters_config()
        described = []
        game = self.game()
        if game:
            described.append({"label": "Game", "value": game["name"]})
        for one_config in filters_config:
            name = one_config["name"]
            if one_config["ui_control"] == "range":
                low = self._option_label(one_config["min_values"], self.filters.get(name + "min"))
                high = self._option_label(one_config["max_values"], self.filters.get(name + "max"))
                if low and high:
                    value = f"{low}–{high}"
                elif low:
                    value = f"{low}+"
                elif high:
                    value = f"up to {high}"
                else:
                    continue
            elif one_config["ui_control"] == "multiselect":
                selected = self.filters.get(name)
                if not selected:
                    continue
                value = ", ".join(option["l"] for option in one_config["values"] if option["v"] in selected)
            else:
                value = self._option_label(one_config["values"], self.filters.get(name))
                if value is None:
                    continue
            described.append({"label": one_config["label"], "value": value})
        return described

    def _stats_queryset(self):
        if self._queryset is not None:
            return self._queryset

        qs = StreamerSearchStats.objects.filter(language=self.filters["lang"])
        size_group = SIZE_GROUPS_BY_LABEL.get(self.filters.get("peak"))
        if size_group is not None:
            if size_group.low is not None:
                qs = qs.filter(peak_viewers__gte=size_group.low)
            if size_group.high is not None:
                qs = qs.filter(peak_viewers__lte=size_group.high)
        if self.filters.get("avgmin") is not None:
            qs = qs.filter(avg_viewers__gte=self.filters["avgmin"])
        if self.filters.get("avgmax") is not None:
            qs = qs.filter(avg_viewers__lte=self.filters["avgmax"])
        if self.filters.get("streamsmin") is not None:
            qs = qs.filter(streams_count__gte=self.filters["streamsmin"])
        if self.filters.get("streamsmax") is not None:
            qs = qs.filter(streams_count__lte=self.filters["streamsmax"])
        # Hours filters are entered in whole hours but stored as seconds.
        if self.filters.get("hoursmin") is not None:
            qs = qs.filter(total_duration_seconds__gte=self.filters["hoursmin"] * 3600)
        if self.filters.get("hoursmax") is not None:
            qs = qs.filter(total_duration_seconds__lte=self.filters["hoursmax"] * 3600)
        # The genre dropdowns are ANDed: a streamer qualifies only if the window
        # covers every genre picked, so each added genre narrows the results. This
        # is `contains` rather than the `overlap` a single dropdown used, but both
        # ride the same GIN index and mean the same thing for one genre, so links
        # made before the split still behave as they did.
        genres = self._selected_genres()
        if genres:
            qs = qs.filter(genre_ids__contains=genres)
        # Some boxes unticked: only the streamers whose main part of the day is a ticked one.
        if self.filters.get(EVENING_FILTER):
            qs = qs.filter(evening_window__in=self.filters[EVENING_FILTER])
        if GAME_FILTER in self.filters:
            qs = qs.filter(game_ids__contains=[self.filters[GAME_FILTER]])

        # Matches the language-leading index, so this is an index-ordered scan.
        self._queryset = qs.order_by("-peak_viewers", "-avg_viewers", "-total_duration_seconds")
        return self._queryset

    def _selected_genres(self) -> list:
        """Genre ids picked across the dropdowns, de-duplicated, in form order.

        A dropdown left at its "any"/"None" default is dropped during normalization,
        so anything still present here is a real choice.
        """
        genres = []
        for name in GENRE_FILTER_NAMES:
            value = self.filters.get(name)
            if value is None:
                continue
            # Normalization yields a scalar for a dropdown; tolerate a list in case
            # one of these is ever switched to a multiselect.
            for one_genre in (value if isinstance(value, list) else [value]):
                if one_genre not in genres:
                    genres.append(one_genre)
        return genres

    @staticmethod
    @cache
    def _genre_name_map() -> dict:
        return dict(GameGenre.objects.values_list("host_genre_id", "host_name"))

    @classmethod
    def _format_stats(cls, row: dict) -> dict:
        """Swap a row's stored stats for their display values, in place."""
        seconds = row.pop("total_duration_seconds") or 0
        # Display value: "X hours in last 4 weeks", whole hours rounded down, so it never
        # reads as more than the hours filter counted.
        row["hours_streamed"] = seconds // 3600
        # The same to the second, for an answer that gives hours and minutes (the MCP server's).
        row["seconds_streamed"] = seconds
        genre_names = cls._genre_name_map()
        row["genres"] = sorted(
            genre_names.get(genre_id, "N/A") for genre_id in (row.pop("genre_ids") or [])
        )
        # Stored as real days so a row needn't change as they age; "days ago" is worked out
        # here. Between midnight UTC and the next rebuild, the oldest day counted is past the 28.
        today = int(timezone.now().timestamp()) // 86400
        row["days_ago"] = sorted(today - day for day in row.pop("active_days") if today - day < STRIP_DAYS)
        # The UTC date they count back from, so a page can name each day and mark the
        # weekends, even from a cached text built before midnight.
        row["today"] = (EPOCH + timedelta(days=today)).isoformat()
        return row

    @staticmethod
    def _option_label(options: list[dict], value) -> str | None:
        """The form's label for a normalized value; None for a filter left at "any"."""
        if value is None:
            return None
        for one_option in options:
            if one_option["v"] == value:
                return one_option["l"]
        return None

    @classmethod
    def _normalize_query_params(cls, raw: dict) -> dict:
        normalized_filters = {}
        filters_config, allowed_names = cls.get_filters_config()

        # Trust only configuration names and values. "any" sentinels are dropped
        # from the normalized dict so equivalent "no-filter" requests look the
        # same and _stats_queryset can use simple `key in filters` checks. Raw
        # values arrive as strings from request.GET but allowed_values are typed
        # (e.g. int 100, not "100"), so we resolve by string-equality and return
        # the typed counterpart.
        def coerce(value, allowed_values):
            if value in allowed_values:
                return value
            str_value = str(value)
            for one_allowed in allowed_values:
                if str(one_allowed) == str_value:
                    return one_allowed
            return None

        def apply(field_name: str, allowed_values: list, default, multi: bool = False):
            if field_name not in allowed_names:
                return
            if field_name in raw:
                raw_value = raw[field_name]
                if multi:
                    source = raw_value if isinstance(raw_value, list) else [raw_value]
                    resolved = []
                    for one_raw in source:
                        rv = coerce(one_raw, allowed_values)
                        if rv is not None and rv != "any" and rv not in resolved:
                            resolved.append(rv)
                    if resolved:
                        normalized_filters[field_name] = resolved
                        return
                else:
                    rv = coerce(raw_value, allowed_values)
                    if rv is not None:
                        if rv != "any":
                            normalized_filters[field_name] = rv
                        return
            if default != "any":
                normalized_filters[field_name] = list(default) if multi else default

        for one_config in filters_config:
            base_name = one_config["name"]
            is_multi = one_config["ui_control"] == "multiselect"
            apply(
                base_name,
                [value["v"] for value in one_config["values"]],
                one_config["default"],
                multi=is_multi,
            )
            # Every box ticked narrows nothing, so it's no filter, the same as no box sent.
            if is_multi and set(normalized_filters.get(base_name, [])) >= {value["v"] for value in one_config["values"]}:
                normalized_filters.pop(base_name, None)
            apply(
                base_name + "min",
                [value["v"] for value in one_config["min_values"]],
                one_config["min_default"],
            )
            apply(
                base_name + "max",
                [value["v"] for value in one_config["max_values"]],
                one_config["max_default"],
            )

        # Outside the form's config: any category IGDB lists as a game, by its id. Anything
        # else, a category that isn't a game included, is no filter.
        raw_game = str(raw.get(GAME_FILTER, "")).strip()
        if raw_game.isdigit() and Game.objects.filter(
            host_game_id=int(raw_game), category=Game.Category.ISGAME,
        ).exists():
            normalized_filters[GAME_FILTER] = int(raw_game)

        return normalized_filters

    @staticmethod
    @cache
    def get_filters_config() -> tuple[list[dict], list]:
        game_genres = list(GameGenre.objects.values_list("host_genre_id", "host_name"))
        return [
            __class__._filter_defaults(
                ui_control="dropdown",
                name="peak",
                label="Max Viewers",
                values=SIZE_FILTER_VALUES,
                default=DEFAULT_SIZE_GROUP,
            ),
            __class__._filter_defaults(
                ui_control="range",
                name="avg",
                label="Avg Viewers",
                min_values=[{"v": "any", "l": "Min"}] + __class__._get_viewers_filter_values(),
                # Opens unset: Max Viewers sets the size. An average never tops the peak, so a
                # preset range would hide most of a small group (a 3-10 channel rarely averages
                # 5) and the busiest channels of 201+.
                min_default="any",
                max_values=__class__._get_viewers_filter_values() + [{"v": "any", "l": "Max"}],
                max_default="any",
            ),
            __class__._filter_defaults(
                ui_control="range",
                name="streams",
                label="Streams",
                min_values=__class__._get_streams_filter_values(),
                min_default=8,
                max_values=__class__._get_streams_filter_values() + [{"v": "any", "l": "Max"}],
                max_default="any",
            ),
            __class__._filter_defaults(
                ui_control="range",
                name="hours",
                label="Hours",
                min_values=[{"v": "any", "l": "Min"}] + __class__._get_hours_filter_values(),
                min_default=8,
                max_values=__class__._get_hours_filter_values() + [{"v": "any", "l": "Max"}],
                max_default="any",
            ),
            # Three genre slots so a developer can describe a game that sits in more
            # than one genre. They narrow rather than widen: see _selected_genres.
            __class__._genre_filter(GENRE_FILTER_NAMES[0], "Game Genre #1", "Any genre", game_genres),
            __class__._genre_filter(GENRE_FILTER_NAMES[1], "Game Genre #2", "None", game_genres),
            __class__._genre_filter(GENRE_FILTER_NAMES[2], "Game Genre #3", "None", game_genres),
            __class__._filter_defaults(
                ui_control="dropdown",
                name="lang",
                label="Language",
                values=[{"v": code, "l": LANGUAGE_NAMES[code]} for code in PAGE_LANGUAGES],
                default="en",
            ),
            # When they stream, by where it's evening then: see apps.streams.evening_windows.
            # Opens with every box ticked, which is no filter.
            __class__._filter_defaults(
                ui_control="multiselect",
                name=EVENING_FILTER,
                label="Streams in the evening in",
                values=[{"v": window.code, "l": window.label} for window in EVENING_WINDOWS],
                default=list(EVENING_WINDOW_CODES),
            ),
        ], [
            "lang",
            "peak",
            "avgmin", "avgmax",
            "streamsmin", "streamsmax",
            "hoursmin", "hoursmax",
            *GENRE_FILTER_NAMES,
            EVENING_FILTER,
        ]

    @staticmethod
    def _get_viewers_filter_values():
        return [
            {"v": 5, "l": "5"},
            {"v": 10, "l": "10"},
            {"v": 15, "l": "15"},
            {"v": 20, "l": "20"},
            {"v": 30, "l": "30"},
            {"v": 40, "l": "40"},
            {"v": 50, "l": "50"},
            {"v": 75, "l": "75"},
            {"v": 100, "l": "100"},
            {"v": 150, "l": "150"},
            {"v": 200, "l": "200"},
            {"v": 250, "l": "250"},
            {"v": 300, "l": "300"},
            {"v": 400, "l": "400"},
            {"v": 500, "l": "500"},
            {"v": 750, "l": "750"},
            {"v": 1000, "l": "1000"},
            {"v": 2000, "l": "2000"},
            {"v": 3000, "l": "3000"},
            {"v": 4000, "l": "4000"},
            {"v": 5000, "l": "5000"},
        ]

    @staticmethod
    def _get_streams_filter_values():
        # Number of streams over the 4-week window (e.g. ~4 = weekly, ~28 = daily).
        return [{"v": n, "l": str(n)} for n in (1, 2, 3, 4, 8, 12, 16, 20, 24, 28)]

    @staticmethod
    def _get_hours_filter_values():
        # Total streamed hours over the 4-week window.
        return [{"v": n, "l": str(n)} for n in (1, 2, 3, 4, 8, 12, 16, 20, 30, 40, 50, 75, 100, 150, 200)]

    @staticmethod
    def _genre_filter(name: str, label: str, empty_label: str, game_genres: list) -> dict:
        """One genre dropdown. `empty_label` names the no-filter option, which reads
        as "Any genre" on the first slot and "None" on the optional ones - both are
        the same "any" sentinel that normalization drops."""
        return __class__._filter_defaults(
            ui_control="dropdown",
            name=name,
            label=label,
            # int genre ids (matching the stored genre_ids array); "any" drops the filter.
            values=[{"v": "any", "l": empty_label}]
                + [{"v": one_value, "l": one_label} for one_value, one_label in game_genres],
            default="any",
        )

    @staticmethod
    def _filter_defaults(**kwargs) -> dict:
        form_field = {
            "ui_control": "",
            "name": "",
            "label": "",
            "values": [],
            "default": "",
            "min_values": [],
            "min_default": "",
            "max_values": [],
            "max_default": "",
        }
        for key, value in kwargs.items():
            form_field[key] = value
        return form_field
