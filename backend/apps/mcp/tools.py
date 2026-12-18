"""The MCP server's tools: what an AI app can ask IndieGameBridge.

Each answers what the site shows the user on the matching page, through the same code, so the
same rules hold: the streamer search, with its rate and its 10,000 results; a streamer's profile;
the Games list's search; a game's page, with its totals-only rule for a game few streamers
played; the under-streamed games; and the user's own lists of streamers, which an app may also
make and add to, within the site's limits. An answer is JSON: as text, for apps that read only
text, and as structured content for those that read it.

The lists tools need the user to have allowed the app their lists, the "lists" scope; the
others need "read".

Each call an app makes for a user is recorded as an McpToolCall, without the user, as the site
records its searches.
"""

import json
import logging
import re
from datetime import datetime, timezone as dt_timezone
from urllib.parse import urlencode, urlsplit

from django.db.models import Q
from rest_framework.throttling import SimpleRateThrottle

from apps.jobs.models import JobRun
from apps.mcp.access import LISTS_SCOPE, READ_SCOPE, SCOPES, game_page_url, site_url
from apps.mcp.models import McpToolCall
from apps.streams import under_streamed
from apps.streams.evening_windows import EVENING_WINDOW_CODES, EVENING_WINDOWS
from apps.streams.game_pages import BASELINE_NAMES, HIDDEN, HIDDEN_HINT, PAGE_MIN_STREAMERS, WEEK_LABELS, page_content
from apps.streams.game_search import (
    NAME_FILTER,
    NAME_MAX_LENGTH,
    PAGE_SIZE as GAMES_PAGE_SIZE,
    GameSearch,
    name_filter,
    name_words,
)
from apps.streams.languages import ALL_LANGUAGES, LANGUAGE_NAMES, PAGE_LANGUAGES
from apps.streams.models import Game, GamePage
from apps.streams.profile import StreamerProfileStreams, hours_and_minutes
from apps.streams.recent_days import RECENT_DAYS, recent_days
from apps.streams.search import (
    EVENING_FILTER,
    GAME_FILTER,
    GENRE_FILTER_NAMES,
    MAX_RESULTS,
    PAGE_SIZE as STREAMERS_PAGE_SIZE,
    StreamerSearch,
)
from apps.streams.size_groups import SIZE_GROUPS
from apps.streams.streamer_lookup import profile_for_login, profile_ids_for_logins, twitch_login_from
from apps.userlists import lists as user_lists
from apps.userlists.lists import MAX_DESCRIPTION, MAX_LISTS_PER_USER, MAX_STREAMERS_PER_LIST, MAX_TITLE
from apps.userlists.models import UserListOfStreamers
from apps.users.models import AccountSettings
from core.utils.paging import page_of

logger = logging.getLogger(__name__)

# What a connected app can do, as the sign-in page lists it, by what the user allows it.
ABILITIES = {
    READ_SCOPE: (
        "Search streamers: by language, size, viewers, how much they streamed, the genres and games they played,"
        " and when they stream.",
        "Read streamer profiles: their last 4 weeks, their games, the days they streamed and their past months.",
        "Search the Games list: the games streamed most on Twitch right now, or games found by name.",
        "Read game pages: who streamed a game on Twitch in the last 4 weeks, its Steam players against its Twitch"
        " streams, and its month-by-month history.",
        "Find under-streamed games: many people play them on Steam and few stream them on Twitch, in the language"
        " and evening you ask about.",
    ),
    LISTS_SCOPE: (
        "Use your lists of streamers: read them with your notes, make new lists and add streamers to them.",
    ),
}

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
# Adds to the user's own lists and takes nothing away.
ADDS = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}

# The streamer numbers' 28 days end on the day they're counted.
DAY_CHANGE = (
    "At midnight UTC the oldest day leaves the count and the new one starts empty, so the numbers read lower for a"
    " while after it."
)

SIZES = ["any", *(group.label for group in SIZE_GROUPS)]

# A language as the tools take it, by its code or its name: "de" or "German". The Games list
# also adds every language up; the streamer search and the under-streamed games take one.
ONE_LANGUAGE = {code: code for code in PAGE_LANGUAGES} | {LANGUAGE_NAMES[code].lower(): code for code in PAGE_LANGUAGES}
LANGUAGES = {ALL_LANGUAGES: ALL_LANGUAGES} | ONE_LANGUAGE

# A page's address on the site: /game/<slug>.
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

# How many pages a name may match before a tool asks which one is meant.
NAME_MATCHES = 5

# A profile's newest streams, of the up to 200 the site lists.
RECENT_STREAMS = 25

# A profile's month table: its columns after the month, in the order of the cells.
MONTH_KEYS = ("streams", "days_streamed", "hours", "avg_viewers", "peak_viewers", "main_games")

TWITCH_CHANNEL_URL = "https://www.twitch.tv/{}"

# How many streamers create_list and add_to_list take at a time: a page of search_streamers.
STREAMERS_AT_ONCE = STREAMERS_PAGE_SIZE

# The site's pages of the user's lists and of the under-streamed games.
LISTS_PATH = "/dashboard"
UNDER_STREAMED_PATH = "/games/under-streamed"


def abilities(scope: str) -> list[str]:
    """What a connection with these scopes can do, as the sign-in page lists it."""
    granted = scope.split()
    return [ability for name, lines in ABILITIES.items() if name in granted for ability in lines]


class ToolError(Exception):
    """What a tool can't answer, in words the model can act on. It comes back as the tool's
    result, marked as an error, rather than as a protocol error, so the model sees it.

    `record` is what the call's record keeps instead of the message, when the message names
    something the record mustn't, such as the streamer looked up."""

    def __init__(self, message: str, record: str | None = None):
        super().__init__(message)
        self.record = message if record is None else record


class NoPage(ToolError):
    """No game page by that slug, address or name."""


class UnknownTool(Exception):
    pass


def _percent(share: float) -> str:
    return "<1%" if 0 < share < 0.005 else f"{round(share * 100)}%"


def _key(label: str) -> str:
    """A column's label as an answer's key: "Players per stream" to players_per_stream."""
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")


def _only(arguments: dict, names) -> None:
    unknown = sorted(set(arguments) - set(names))
    if unknown:
        raise ToolError(f"Unknown argument {unknown[0]!r}. This tool takes: {', '.join(names)}.")


def _string(value, name: str) -> str:
    if not isinstance(value, str):
        raise ToolError(f"{name} must be text.")
    text = " ".join("".join(char if char.isprintable() else " " for char in value).split())[:NAME_MAX_LENGTH]
    if not text:
        raise ToolError(f"{name} is empty.")
    return text


def _filter_values(name: str) -> list[dict]:
    one = next(one for one in GameSearch.get_filters_config() if one["name"] == name)
    return [value for value in one["values"] if value["v"] != "any"]


def _size(value) -> str:
    if value is None:
        return "any"
    if value not in SIZES:
        raise ToolError(f"Unknown streamer size {value!r}. Use one of: {', '.join(SIZES)}.")
    return value


def _genres(value) -> list[int]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or len(value) > len(GENRE_FILTER_NAMES):
        raise ToolError(f"genres must be a list of up to {len(GENRE_FILTER_NAMES)} genre names.")
    known = {one["l"].lower(): one["v"] for one in _filter_values(GENRE_FILTER_NAMES[0])}
    ids = []
    for name in value:
        genre_id = known.get(str(name).strip().lower())
        if genre_id is None:
            names = ", ".join(one["l"] for one in _filter_values(GENRE_FILTER_NAMES[0]))
            raise ToolError(f"Unknown genre {name!r}. The genres are: {names}.")
        ids.append(genre_id)
    return ids


def _one_language(value) -> str:
    if value is None:
        return "en"
    code = ONE_LANGUAGE.get(str(value).strip().lower())
    if code is None:
        raise ToolError(f"Unknown language {value!r}. Use one of: {', '.join(PAGE_LANGUAGES)}.")
    return code


def _page_number(value) -> int:
    if value is None:
        return 1
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ToolError("page must be a whole number from 1.")
    return value


# search_streamers

def _search_values(name: str, part: str) -> list[int]:
    """A streamer search range's values, as its form offers them: avg, streams or hours."""
    config, _ = StreamerSearch.get_filters_config()
    one = next(one for one in config if one["name"] == name)
    return [value["v"] for value in one[part] if value["v"] != "any"]


class SiteThrottle(SimpleRateThrottle):
    """One of the site's own rates, counted per user in the bucket the site counts it in: a call
    from an AI app counts the same as the site's request."""

    def get_cache_key(self, request, view):
        # The request is the user: there's no web request behind a tool call.
        return self.cache_format % {"scope": self.scope, "ident": request.pk}


class SearchThrottle(SiteThrottle):
    """The streamer search's rate."""

    scope = "search"


class ListsThrottle(SiteThrottle):
    """The rate of saving lists, which the site also spends on adding a whole search to a list."""

    scope = "userlists_write"


def _choice(value, name: str, allowed: list[int], default="any"):
    """A range's end as the search takes it: one of the form's values, or `default` when not given."""
    if value is None:
        return default
    if isinstance(value, bool) or value not in allowed:
        raise ToolError(f"{name} must be one of: {', '.join(str(one) for one in allowed)}.")
    return value


def _evening(value) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value or any(one not in EVENING_WINDOW_CODES for one in value):
        raise ToolError(f"evening must be a list of: {', '.join(EVENING_WINDOW_CODES)}.")
    return value


def _game_id(value) -> int:
    """A game's Twitch category id, for the search's game filter: from its page's slug or address,
    its name, or the id itself."""
    text = _string(value, "game")
    if text.isdigit() and Game.objects.filter(host_game_id=int(text), category=Game.Category.ISGAME).exists():
        return int(text)
    try:
        return _find_page(text).game.host_game_id
    except NoPage:
        pass
    # A game with no page of its own, by its exact name.
    games = list(
        Game.objects.filter(host_name__iexact=text, category=Game.Category.ISGAME)
        .order_by("-release_date").values_list("host_game_id", "host_name", "release_date")[:NAME_MATCHES]
    )
    if len(games) == 1:
        return games[0][0]
    if games:
        listed = "; ".join(f"{name} ({released.year if released else 'no date'}, id {game_id})" for game_id, name, released in games)
        raise ToolError(f"More than one game is called {text!r}: {listed}. Ask again with the id of the one meant.")
    raise ToolError(f"No game called {text!r} is known. search_games finds games by name.")


def _counted(at: datetime) -> dict:
    """When a streamer answer's numbers were counted, and the UTC days they cover."""
    first, last = recent_days(at)
    return {
        "at": _moment(at),
        "first_day": first.isoformat(),
        "last_day": last.isoformat(),
    }


def _search_counted() -> dict | None:
    """When the search's numbers were counted: as the newest rebuild that succeeded started, whose
    rows a search reads until the next one's. None before the first."""
    started = (
        JobRun.objects.filter(job="rebuild_search_stats", status=JobRun.Status.SUCCEEDED)
        .order_by("-started_at").values_list("started_at", flat=True).first()
    )
    return _counted(started) if started else None


def _moment(at: datetime) -> str:
    return at.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _streamer(login: str, display_name: str) -> dict:
    return {
        "login": login,
        "display_name": display_name,
        "profile_url": f"{site_url()}/streamers/{login}",
        "twitch_url": TWITCH_CHANNEL_URL.format(login),
    }


def _stats(row: dict) -> dict:
    """A streamer's numbers of the last 4 weeks in one language, as the search counts them."""
    return {
        "peak_viewers": row["peak_viewers"],
        "avg_viewers": row["avg_viewers"],
        "streams": row["streams_count"],
        "time_streamed": hours_and_minutes(row["seconds_streamed"]),
        "genres": row["genres"],
        "days_streamed": len(row["days_ago"]),
        # Which of the last 28 days they streamed on: 0 is today, UTC.
        "streamed_days_ago": row["days_ago"],
    }


def _streamer_row(row: dict) -> dict:
    return _streamer(row["login"], row["display_name"]) | _stats(row)


def search_streamers(arguments: dict, user=None) -> dict:
    _only(arguments, (
        "language", "game", "streamer_size", "avg_viewers_min", "avg_viewers_max", "streams_min", "streams_max",
        "hours_min", "hours_max", "genres", "evening", "page",
    ))
    viewers, streams, hours = (_search_values(name, "min_values") for name in ("avg", "streams", "hours"))
    raw = {
        "lang": _one_language(arguments.get("language")),
        "peak": _size(arguments.get("streamer_size")),
        "avgmin": _choice(arguments.get("avg_viewers_min"), "avg_viewers_min", viewers),
        "avgmax": _choice(arguments.get("avg_viewers_max"), "avg_viewers_max", viewers),
        # The form's least is 1 stream, which every streamer in the search has.
        "streamsmin": _choice(arguments.get("streams_min"), "streams_min", streams, default=streams[0]),
        "streamsmax": _choice(arguments.get("streams_max"), "streams_max", streams),
        "hoursmin": _choice(arguments.get("hours_min"), "hours_min", hours),
        "hoursmax": _choice(arguments.get("hours_max"), "hours_max", hours),
    }
    for param, genre_id in zip(GENRE_FILTER_NAMES, _genres(arguments.get("genres"))):
        raw[param] = genre_id
    if arguments.get("evening") is not None:
        raw[EVENING_FILTER] = _evening(arguments["evening"])
    if arguments.get("game") is not None:
        raw[GAME_FILTER] = str(_game_id(arguments["game"]))
    page_asked = _page_number(arguments.get("page"))
    if user is not None:
        throttle = SearchThrottle()
        if not throttle.allow_request(user, None):
            raise ToolError(f"Too many streamer searches: IndieGameBridge allows {throttle.num_requests} a minute."
                            " Wait a minute and search again.")
    search = StreamerSearch(raw)
    total = search.total()
    page, pages = page_of(page_asked, total, STREAMERS_PAGE_SIZE)
    rows = search.results(offset=(page - 1) * STREAMERS_PAGE_SIZE, limit=STREAMERS_PAGE_SIZE)
    game = search.game()
    return {
        "filters": {one["label"]: str(one["value"]) for one in search.describe()},
        "game": {"name": game["name"], "page_url": game_page_url(game["slug"]) if game["slug"] else None} if game else None,
        "counted": _search_counted(),
        "total": total,
        # More matched than a search pages through, as the site's "Found 10,000" says.
        "capped": search.matches() > total,
        "page": page,
        "pages": pages,
        "page_size": STREAMERS_PAGE_SIZE,
        "streamers": [_streamer_row(row) for row in rows],
    }


# get_streamer

def _newest_about(shown: int, total: int) -> str:
    """What a profile's newest_streams holds, so a short list doesn't read as streams missing."""
    if shown < total:
        return f"The newest {shown} of their {total:,} streams in the {RECENT_DAYS} days."
    if total == 1:
        return f"Their one stream in the {RECENT_DAYS} days."
    return f"All {total} of their streams in the {RECENT_DAYS} days." if total else f"No streams in the {RECENT_DAYS} days."


def _profile_answer(profile, payload: dict) -> dict:
    login = profile.host_login
    stats = payload.get("stats") or {}
    recent = stats.get("recent") or {}
    peak = recent.get("maxv")
    streams = payload.get("streams") or []
    counted_at = payload.get("counted_at")
    return {
        "login": login,
        "display_name": profile.host_display_name,
        "profile_url": f"{site_url()}/streamers/{login}",
        "twitch_url": TWITCH_CHANNEL_URL.format(login),
        "counted": _counted(datetime.fromisoformat(counted_at)) if counted_at else None,
        "last_4_weeks": {
            "streams": recent.get("streams", 0),
            "time_streamed": recent.get("duration"),
            "highest_viewers": {"viewers": peak["val"], "at": peak["at"], "game": peak["game"]} if peak else None,
        },
        "when_they_stream": [
            {"evening_in": one["label"], "utc_hours": one["utc_hours"], "hours": one["hours"], "share": f"{one['share']}%"}
            for one in stats.get("windows") or []
        ],
        "games": [
            {
                "name": game["name"], "genres": game["genres"], "hours": game["hours"], "streams": game["streams"],
                "peak_viewers": game["maxv"], "avg_viewers": game["avgv"],
            }
            for game in stats.get("per_game") or []
        ],
        "genres": [
            {"genre": genre["x"], "hours": genre["hours"], "peak_viewers": genre["peak"], "avg_viewers": genre["avg"]}
            for genre in stats.get("per_genre") or []
        ],
        # The newest day first, UTC, each stream counted on the day it started.
        "days": [
            {
                "day": f"{day['x']} {day['month']}", "weekend": day["weekend"], "streams": day["streams"],
                "hours": day["hours"], "peak_viewers": day["peak"], "avg_viewers": day["avg"],
            }
            for day in stats.get("daily") or []
        ],
        "months": [{"month": month["month"], **dict(zip(MONTH_KEYS, month["cells"]))} for month in payload.get("months") or []],
        "newest_streams": [
            {
                "started_at": stream["started_at"], "finished_at": stream["finished_at"], "length": stream["duration"],
                "language": stream["language"], "peak_viewers": stream["max_viewers"], "games": stream["games"],
            }
            for stream in streams[:RECENT_STREAMS]
        ],
        "newest_streams_about": _newest_about(min(len(streams), RECENT_STREAMS), recent.get("streams", 0)),
    }


def _streamer_profile(text):
    """The profile of the streamer a tool was given, by login, "@login" or channel link. What
    names no one is an error that doesn't keep, in the call's record, whom it named."""
    if not isinstance(text, str) or not text.strip():
        raise ToolError("streamer is missing: give a Twitch login or a link to the channel.", record="No streamer given")
    login = twitch_login_from(text)
    if login is None:
        raise ToolError(
            f"{text.strip()[:100]!r} isn't a Twitch login or a link to a Twitch channel.",
            record="Not a Twitch login or channel link",
        )
    profile = profile_for_login(login)
    if profile is None:
        raise ToolError(
            f"IndieGameBridge has no profile for {login}: it has the streamers it saw streaming a game in its"
            f" {len(PAGE_LANGUAGES)} languages.",
            record="No profile by that login",
        )
    return profile


def get_streamer(arguments: dict, user=None) -> dict:
    _only(arguments, ("streamer",))
    profile = _streamer_profile(arguments.get("streamer"))
    return _profile_answer(profile, StreamerProfileStreams(profile).results())


# search_games

def _language(value) -> str:
    if value is None:
        return ALL_LANGUAGES
    code = LANGUAGES.get(str(value).strip().lower())
    if code is None:
        raise ToolError(f"Unknown language {value!r}. Use all, or one of: {', '.join(PAGE_LANGUAGES)}.")
    return code


def _year(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError("release_year must be a whole number, such as 2025.")
    if value not in {one["v"] for one in _filter_values("year")}:
        raise ToolError(f"No game IndieGameBridge knows came out in {value}.")
    return value


def _hour(hour: int | None) -> str | None:
    """An hour of the Games list's stats, as whole hours since the Unix epoch, as the time it starts."""
    if hour is None:
        return None
    return datetime.fromtimestamp(hour * 3600, tz=dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def search_games(arguments: dict, user=None) -> dict:
    _only(arguments, ("name", "language", "streamer_size", "genres", "release_year", "page"))
    filters = {"lang": _language(arguments.get("language")), "peak": _size(arguments.get("streamer_size"))}
    for param, genre_id in zip(GENRE_FILTER_NAMES, _genres(arguments.get("genres"))):
        filters[param] = genre_id
    if arguments.get("release_year") is not None:
        filters["year"] = _year(arguments["release_year"])
    if arguments.get("name") is not None:
        filters[NAME_FILTER] = _string(arguments["name"], "name")
    search = GameSearch(filters)
    total = search.total()
    page, pages = page_of(_page_number(arguments.get("page")), total, GAMES_PAGE_SIZE)
    rows = search.results(offset=(page - 1) * GAMES_PAGE_SIZE, limit=GAMES_PAGE_SIZE)
    return {
        "filters": {one["label"]: str(one["value"]) for one in search.describe()},
        "newest_hour_utc": _hour(search.newest_hour()),
        "total": total,
        "page": page,
        "pages": pages,
        "page_size": GAMES_PAGE_SIZE,
        "games": [
            {
                "place": row["place"],
                "name": row["name"],
                "release_year": row["release_year"],
                "genres": row["genres"],
                "live_streams": row["recent_streams"][0] if row["recent_streams"] else None,
                "page_slug": row["slug"],
                "page_url": game_page_url(row["slug"]) if row["slug"] else None,
            }
            for row in rows
        ],
    }


# get_game

def _slug_of(text: str) -> str | None:
    """The slug in a page's address, or the text itself when it could be one."""
    if "/game/" in text:
        path = urlsplit(text).path if "://" in text else text
        text = path.split("/game/", 1)[1].split("/", 1)[0]
    candidate = text.strip().lower()
    return candidate if SLUG.fullmatch(candidate) else None


def _find_page(text: str) -> GamePage:
    pages = GamePage.objects.select_related("game")
    slug = _slug_of(text)
    page = pages.filter(slug=slug).first() if slug else None
    if page is None:
        page = pages.filter(Q(name__iexact=text) | Q(game__host_name__iexact=text)).order_by("-streamers", "id").first()
    if page is not None:
        return page
    words = name_words(text)
    matches = list(pages.filter(name_filter("game__host_name", words)).order_by("-streamers", "id")[:NAME_MATCHES + 1]) if words else []
    if len(matches) == 1:
        return matches[0]
    if matches:
        listed = "; ".join(f"{one.name or one.game.host_name} (slug {one.slug})" for one in matches[:NAME_MATCHES])
        raise ToolError(f"More than one game's name matches {text!r}: {listed}. Ask again with the slug of the one meant.")
    raise NoPage(
        f"IndieGameBridge has no page for a game called {text!r}. A game gets a page once {PAGE_MIN_STREAMERS} different"
        " streamers played it within 4 weeks. search_games finds games by name."
    )


def _rows(table: dict) -> list[dict]:
    """A table of the page as a list of rows, each keyed by its columns' names."""
    keys = [_key(column["label"]) for column in table["columns"]]
    return [dict(zip(keys, [row.get("month", row.get("label")), *row["cells"]])) for row in table["rows"]]


def _shares(section: dict, label_key: str, compared_with: str) -> dict:
    bars = section["bars"]
    compared = any(bar.get("baseline") is not None for bar in bars)
    return {
        **({"compared_with": compared_with} if compared else {}),
        "shares": [
            {label_key: bar["label"], "share": bar["value"]}
            | ({"share_for_comparison": _percent(bar["baseline"])} if bar.get("baseline") is not None else {})
            for bar in bars
        ],
    }


def _steam(section: dict) -> dict:
    by_evening = []
    for row, cells in zip(section["windows"]["rows"], _rows(section["windows"])):
        cells["read_at"] = row["note"]
        if row.get("href"):
            # The search for its streamers who stream mostly in that evening, as the page links it.
            cells["streamers_search_url"] = site_url() + row["href"]
        by_evening.append(cells)
    return {
        "summary": section["text"],
        "about": section["caption"],
        "by_evening": by_evening,
        "by_week": _rows(section["weeks"]),
    }


def _history(section: dict) -> dict:
    by_language = section["by_language"] or {}
    return {
        "summary": section["text"],
        "about": section["caption"],
        "months": _rows(section["table"]),
        "by_language": [
            {"title": table["heading"], "summary": table["text"], "months": _rows(table["table"])}
            for table in by_language.get("tables", [])
        ],
        "other_languages": by_language.get("others"),
        "dashes": f"{HIDDEN} means {HIDDEN_HINT[0].lower()}{HIDDEN_HINT[1:]}",
    }


def _page_answer(page: GamePage, content: dict) -> dict:
    numbers = page.numbers or {}
    indie = "Indie" in page.game.genres.values_list("host_name", flat=True)
    compared_with = BASELINE_NAMES["indie" if indie else "all"]["plural"]
    answer = {
        "name": content["name"],
        "page_url": game_page_url(page.slug),
        "page_slug": page.slug,
        "genres_and_release": content["info"],
        "summary": content["summary"]["paragraphs"],
        "last_4_weeks": {
            "streamers": page.streamers,
            "streams": numbers.get("streams", 0),
            "hours_played": numbers.get("hours", 0),
        },
    }
    # The sections the page shows: with fewer than 5 streamers in the 4 weeks, totals only.
    if content["sizes"]:
        answer["streamer_sizes"] = {
            "about": "Its streamers' sizes: each one's highest viewer count in the last 4 weeks.",
            **_shares(content["sizes"], "size", compared_with),
        }
    if content["languages"]:
        answer["languages"] = {
            "about": "The share of its streams in each broadcast language.",
            **_shares(content["languages"], "language", compared_with),
        }
    if content["hours_of_day"]:
        answer["hours_of_day_utc"] = {
            "summary": content["hours_of_day"]["summary"] + ".",
            "share_of_its_streaming_by_hour": {
                bar["label"][:5]: _percent(bar["share"]) for bar in content["hours_of_day"]["bars"]
            },
        }
    if content["weeks"]:
        answer["streamers_by_week"] = [
            {"week": label, "streamers": count} for label, count in zip(WEEK_LABELS, numbers.get("weeks") or [])
        ]
    if content["also_played"]:
        answer["its_streamers_also_played"] = {
            "about": "Games its streamers played far more often than streamers in general did.",
            "games": [
                {
                    "name": game["name"],
                    "page_url": game_page_url(game["slug"]),
                    "streamers": game["streamers"],
                    "times_as_often": round(game["lift"]),
                }
                for game in numbers.get("also_played") or []
            ],
        }
    if content["steam"]:
        answer["steam_players_and_twitch_streams"] = _steam(content["steam"])
    if content["about"]:
        about = content["about"]
        answer["about_the_game"] = {
            "facts": {fact["label"]: fact["value"] for fact in about["facts"]},
            "links": {link["label"]: link["href"] for link in about["links"]},
            "sources": about["caption"],
        }
    if content["history"]:
        answer["month_by_month"] = _history(content["history"])
    answer["how_its_counted"] = content["notes"]["items"]
    return answer


def get_game(arguments: dict, user=None) -> dict:
    _only(arguments, ("game",))
    if arguments.get("game") is None:
        raise ToolError("game is missing: give the page's slug from search_games, its address, or the game's name.")
    page = _find_page(_string(arguments["game"], "game"))
    return _page_answer(page, page_content(page))


# get_under_streamed_games

def _one_evening(value) -> str | None:
    """A part of the day by its code; None for the language's main one."""
    if value is not None and value not in EVENING_WINDOW_CODES:
        raise ToolError(f"evening must be one of: {', '.join(EVENING_WINDOW_CODES)}.")
    return value


def _flag(value, name: str) -> bool:
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ToolError(f"{name} must be true or false.")
    return value


def get_under_streamed_games(arguments: dict, user=None) -> dict:
    _only(arguments, ("language", "evening", "indie_only", "page"))
    listing = under_streamed.read_list(
        _one_language(arguments.get("language")), _one_evening(arguments.get("evening")),
        _flag(arguments.get("indie_only"), "indie_only"), _page_number(arguments.get("page")),
    )
    if listing.counted is None:
        raise ToolError("The under-streamed games haven't been counted yet. They're counted every 6 hours: ask again later.")
    params = {"lang": listing.language, "window": listing.window} | ({"indie": 1} if listing.indie_only else {})
    return {
        "language": LANGUAGE_NAMES[listing.language],
        "evening_in": listing.evening.label,
        "utc_hours": listing.evening.utc_hours,
        "indie_only": listing.indie_only,
        "about": listing.about,
        "list_url": f"{site_url()}{UNDER_STREAMED_PATH}?{urlencode(params)}",
        "total": listing.total,
        "page": listing.page,
        "pages": listing.pages,
        "page_size": under_streamed.LIST_SIZE,
        "games": [
            {
                "place": game["position"],
                "name": game["name"],
                "indie": game["indie"],
                "steam_players": game["steam_players"],
                "streams_per_hour": game["streams_per_hour"],
                "players_per_stream": game["players_per_stream"],
                "twitch_viewers": game["twitch_viewers"],
                "page_slug": game["slug"],
                "page_url": game_page_url(game["slug"]),
            }
            for game in listing.games
        ],
    }


# The lists tools: get_lists, get_list, create_list and add_to_list. What names a list or a
# streamer is the user's own, so the call's record keeps none of it (_kept_arguments).

def _owner(user):
    if user is None:
        raise ToolError("Lists belong to a signed-in user: connect the app to IndieGameBridge first.")
    return user


def _list_url(list_id: int) -> str:
    return f"{site_url()}/lists/{list_id}"


def _saved_from(search: StreamerSearch | None) -> dict | None:
    """The search a list was saved from, as its filters read; None for a list made by hand."""
    return {one["label"]: str(one["value"]) for one in search.describe()} if search else None


def _list_text(value, name: str, clean, field: str) -> str:
    """A list's title or note, cleaned and checked as the site's form checks them."""
    if value is not None and not isinstance(value, str):
        raise ToolError(f"{name} must be text.")
    text, error = clean({field: value})
    if error:
        raise ToolError(f"{name}: {error[field]}")
    return text


def _find_list(user, value) -> UserListOfStreamers:
    """One of the user's lists, by its id from get_lists or by its title."""
    if value is None:
        raise ToolError("list is missing: give the list's id from get_lists, or its title.")
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ToolError("list must be the list's id from get_lists, or its title.")
    owned = UserListOfStreamers.objects.filter(owner=user)
    text = " ".join(str(value).split())
    if text.isdigit() and (found := owned.filter(id=int(text)).first()):
        return found
    matches = list(owned.filter(title__iexact=text)) if isinstance(value, str) and text else []
    if len(matches) == 1:
        return matches[0]
    if matches:
        listed = "; ".join(f"id {one.id}, made {one.created_at:%Y-%m-%d}" for one in matches)
        raise ToolError(
            f"More than one of your lists is called {text!r} ({listed}). Ask again with the id of the one meant.",
            record="More than one list by that title",
        )
    yours = "; ".join(f"{one.title!r} (id {one.id})" for one in owned[:MAX_LISTS_PER_USER * 2])
    asked = f"with id {text}" if text.isdigit() else f"called {text!r}"
    raise ToolError(
        f"You have no list {asked}. " + (f"Your lists: {yours}." if yours else "You have no lists yet: create_list makes one."),
        record="No list by that id or title",
    )


def _streamers(value, required: bool) -> tuple[list[int], list[str]]:
    """The streamers a lists tool was given, by login or channel link: their profile ids, in the
    order given, and what was given that names no streamer IndieGameBridge has."""
    if value is None:
        if required:
            raise ToolError("streamers is missing: give their Twitch logins, as search_streamers gives them.")
        return [], []
    if isinstance(value, str):
        value = [value]
    least = 1 if required else 0
    if (
        not isinstance(value, list) or not least <= len(value) <= STREAMERS_AT_ONCE
        or not all(isinstance(one, str) for one in value)
    ):
        how_many = f"1 to {STREAMERS_AT_ONCE}" if required else f"up to {STREAMERS_AT_ONCE}"
        raise ToolError(f"streamers must be a list of {how_many} Twitch logins or channel links.")
    logins = [twitch_login_from(text) for text in value]
    found = profile_ids_for_logins(login for login in logins if login)
    profile_ids, not_found = [], []
    for text, login in zip(value, logins):
        if login in found:
            profile_ids.append(found[login])
        else:
            not_found.append(text.strip()[:100])
    return profile_ids, list(dict.fromkeys(not_found))


def _list_entry(entry, stats: dict) -> dict:
    profile = entry.streamer_profile
    if profile is None:
        # The streamer opted out: their details are gone, the user's note stays.
        return {"removed": True, "note": entry.description, "added_at": _moment(entry.added_at)}
    row = stats.get(profile.id)
    numbers = None
    if row is not None:
        # The language is named when it isn't the list's own.
        numbers = ({"language": row["language"]} if "language" in row else {}) | _stats(row)
    return _streamer(profile.host_login, profile.host_display_name) | {
        "note": entry.description,
        "added_at": _moment(entry.added_at),
        "last_4_weeks": numbers,
    }


def get_lists(arguments: dict, user=None) -> dict:
    _only(arguments, ("streamer",))
    owner = _owner(user)
    holding = _streamer_profile(arguments["streamer"]) if arguments.get("streamer") is not None else None
    lists = list(user_lists.lists_of(owner, holding=holding.id if holding else None))
    return {
        "lists_url": site_url() + LISTS_PATH,
        "total": len(lists),
        **({"streamer": holding.host_login} if holding else {}),
        "lists": [
            {
                "id": one.id,
                "title": one.title,
                "note": one.description,
                "labels": [label.title for label in one.labels.all()],
                "streamers": one.streamers_count,
                "created_at": _moment(one.created_at),
                "saved_from_search": _saved_from(user_lists.list_search(one)),
                "list_url": _list_url(one.id),
                **({"holds_streamer": one.contains_streamer} if holding else {}),
            }
            for one in lists
        ],
    }


def get_list(arguments: dict, user=None) -> dict:
    _only(arguments, ("list", "page"))
    one = _find_list(_owner(user), arguments.get("list"))
    page = user_lists.list_page(one, _page_number(arguments.get("page")))
    language = page.search.filters["lang"] if page.search else None
    return {
        "id": one.id,
        "title": one.title,
        "note": one.description,
        "labels": [label.title for label in one.labels.all()],
        "created_at": _moment(one.created_at),
        "list_url": _list_url(one.id),
        "saved_from_search": _saved_from(page.search),
        # The language its numbers are in, when it was saved from a search.
        "language": StreamerSearch.language_label(language) if language else None,
        "counted": _search_counted(),
        "total": page.streamers_count,
        "page": page.page,
        "pages": page.pages,
        "page_size": STREAMERS_PAGE_SIZE,
        "streamers": [_list_entry(entry, page.stats) for entry in page.entries],
    }


def create_list(arguments: dict, user=None) -> dict:
    _only(arguments, ("title", "note", "streamers"))
    owner = _owner(user)
    title = _list_text(arguments.get("title"), "title", user_lists.clean_title, "title")
    note = _list_text(arguments.get("note"), "note", user_lists.clean_description, "description")
    profile_ids, not_found = _streamers(arguments.get("streamers"), required=False)
    throttle = ListsThrottle()
    if not throttle.allow_request(owner, None):
        raise ToolError(f"Too many lists made: IndieGameBridge allows {throttle.num_requests} an hour. Try again later.")
    try:
        made = user_lists.create_list(owner, title, note, profile_ids=profile_ids)
    except (user_lists.TooManyLists, user_lists.ListTooLong) as exc:
        raise ToolError(str(exc)) from exc
    return {
        "id": made.id,
        "title": made.title,
        "list_url": _list_url(made.id),
        "added": made.streamers_count,
        "not_found": not_found,
        "streamers": made.streamers_count,
    }


def add_to_list(arguments: dict, user=None) -> dict:
    _only(arguments, ("list", "streamers"))
    owner = _owner(user)
    one = _find_list(owner, arguments.get("list"))
    profile_ids, not_found = _streamers(arguments.get("streamers"), required=True)
    try:
        added = user_lists.add_streamers(owner, one.id, profile_ids)
    except UserListOfStreamers.DoesNotExist as exc:
        raise ToolError("That list was deleted a moment ago.") from exc
    except user_lists.ListTooLong as exc:
        raise ToolError(str(exc)) from exc
    return {
        "id": one.id,
        "title": one.title,
        "list_url": _list_url(one.id),
        "added": added.added,
        "already_in_list": added.already_in_list,
        "not_found": not_found,
        "streamers": added.streamers_count,
    }


# The tools as tools/list describes them.

def definitions() -> list[dict]:
    genres = [one["l"] for one in _filter_values(GENRE_FILTER_NAMES[0])]
    language_names = ", ".join(f"{code} ({LANGUAGE_NAMES[code]})" for code in PAGE_LANGUAGES)
    viewers, streams, hours = (_search_values(name, "min_values") for name in ("avg", "streams", "hours"))
    genres_schema = {
        "type": "array",
        "items": {"type": "string", **({"enum": genres} if genres else {})},
        "maxItems": len(GENRE_FILTER_NAMES),
    }

    def page_schema(size: int, what: str) -> dict:
        return {"type": "integer", "minimum": 1, "default": 1, "description": f"Which page of results, {size} {what} to a page."}

    def range_end(values: list[int], description: str) -> dict:
        return {"type": "integer", "enum": values, "description": description}

    list_schema = {"type": ["integer", "string"], "description": "The list: its id from get_lists, or its title."}
    streamers_schema = {
        "type": "array",
        "items": {"type": "string", "description": "A Twitch login or a link to the channel."},
        "maxItems": STREAMERS_AT_ONCE,
    }

    evenings = "; ".join(f"{window.code}, {window.label}: {window.utc_hours}" for window in EVENING_WINDOWS)
    return [
        {
            "name": "search_streamers",
            "title": "Search streamers",
            "description": (
                "Search IndieGameBridge's streamers: the Twitch streamers who streamed a game in one broadcast language"
                " in the last 4 weeks, with their numbers in that language. Narrow them by their size (their highest"
                " viewer count), their average viewers, how many streams and hours they streamed, the IGDB genres of"
                " the games they played, a game they played, and the part of the day most of their streaming falls in."
                " A filter left out narrows nothing. Results run from the highest peak viewers down,"
                f" {STREAMERS_PAGE_SIZE} to a page, up to {MAX_RESULTS:,}. The last 4 weeks are {RECENT_DAYS} days, UTC,"
                f" the day of the count included, each stream counted on the day it started. {DAY_CHANGE} The numbers"
                " are counted every 6 hours; counted gives when, and the days they cover. get_streamer reads a"
                " streamer's profile; create_list and add_to_list put streamers in the user's lists."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "language": {
                        "type": "string",
                        "enum": list(PAGE_LANGUAGES),
                        "default": "en",
                        "description": f"The broadcast language, one of {language_names}. A streamer's numbers are"
                            " those of their streams in it.",
                    },
                    "game": {
                        "type": "string",
                        "description": "Only the streamers who played this game in the last 4 weeks: its page_slug from"
                            " search_games or get_game, else its name.",
                    },
                    "streamer_size": {
                        "type": "string",
                        "enum": SIZES,
                        "default": "any",
                        "description": "Their size: their highest viewer count in the last 4 weeks.",
                    },
                    "avg_viewers_min": range_end(viewers, "Their least average viewers."),
                    "avg_viewers_max": range_end(viewers, "Their most average viewers."),
                    "streams_min": range_end(streams, "Their fewest streams in the last 4 weeks: 4 is about weekly,"
                        " 28 about daily."),
                    "streams_max": range_end(streams, "Their most streams in the last 4 weeks."),
                    "hours_min": range_end(hours, "Their fewest hours streamed in the last 4 weeks."),
                    "hours_max": range_end(hours, "Their most hours streamed in the last 4 weeks."),
                    "genres": genres_schema | {
                        "description": "IGDB genres of the games they played, all of which they must have played, up to 3.",
                    },
                    "evening": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(EVENING_WINDOW_CODES)},
                        "description": "Only the streamers most of whose streaming falls in these parts of the day, each"
                            f" named after where it's evening then: {evenings}. It says when they stream, not where"
                            " they live.",
                    },
                    "page": page_schema(STREAMERS_PAGE_SIZE, "streamers"),
                },
                "additionalProperties": False,
            },
            "annotations": {"title": "Search streamers", **READ_ONLY},
        },
        {
            "name": "get_streamer",
            "title": "Read a streamer's profile",
            "description": (
                "Read a streamer's profile on IndieGameBridge: their last 4 weeks on Twitch, with their streams, the"
                " time they streamed and their highest viewer count; the share of their streaming in each part of the"
                " day, named after where it's evening then; the games and genres they played, with hours and viewers;"
                f" each of the last {RECENT_DAYS} days; their past months, counted from the archive; and their newest"
                f" streams. Its last 4 weeks are those {RECENT_DAYS} days, each stream counted on the day it started, so"
                f" the days add up to them. {DAY_CHANGE} A profile is counted at most an hour before it's read and the"
                " search every 6 hours, so the two can differ by the streams between their counted times."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "streamer": {
                        "type": "string",
                        "description": "Their Twitch login, as search_streamers gives it, or a link to their channel.",
                    },
                },
                "required": ["streamer"],
                "additionalProperties": False,
            },
            "annotations": {"title": "Read a streamer's profile", **READ_ONLY},
        },
        {
            "name": "search_games",
            "title": "Search the Games list",
            "description": (
                "Search IndieGameBridge's Games list: the games streamed most on Twitch right now, from the streams"
                f" IndieGameBridge collects in {len(PAGE_LANGUAGES)} broadcast languages. The list runs by how many"
                " streams were live on each game in the newest hour, an older hour breaking a tie; a name narrows it"
                " to the games whose names hold every word given, each keeping its place in the list. Each game comes"
                " with its place, genres, release year, the streams live on it in the newest hour, and the address of"
                " its IndieGameBridge page when it has one, which get_game reads. The list is rebuilt every 6 hours"
                f" from the last 4 weeks' streams. {GAMES_PAGE_SIZE} games to a page."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Words of the game's name, in any order; case and accents don't matter. Leave"
                            " it out to list the most streamed games.",
                    },
                    "language": {
                        "type": "string",
                        "enum": [ALL_LANGUAGES, *PAGE_LANGUAGES],
                        "default": ALL_LANGUAGES,
                        "description": f"The streams' broadcast language: all of them together, or one of {language_names}.",
                    },
                    "streamer_size": {
                        "type": "string",
                        "enum": SIZES,
                        "default": "any",
                        "description": "Count only the streams of streamers of this size: their highest viewer count in"
                            " the last 4 weeks.",
                    },
                    "genres": genres_schema | {"description": "IGDB genres the game must all have, up to 3."},
                    "release_year": {
                        "type": "integer",
                        "description": "The year the game came out.",
                    },
                    "page": page_schema(GAMES_PAGE_SIZE, "games"),
                },
                "additionalProperties": False,
            },
            "annotations": {"title": "Search the Games list", **READ_ONLY},
        },
        {
            "name": "get_game",
            "title": "Read a game's page",
            "description": (
                "Read a game's page on IndieGameBridge: how many different streamers played it on Twitch in the last"
                " 4 weeks, in how many streams and hours; their sizes and languages, compared with indie games or"
                " with every game; the hours of the day it's streamed, UTC; its streamers week by week; the games"
                " its streamers also played far more often than streamers in general; facts about it from IGDB and"
                " its Steam store page; its players on Steam against its streams on Twitch, by evening in the"
                " Americas, Europe & Africa and Asia & Oceania, and by week; and its history month by month. A game"
                f" gets a page once {PAGE_MIN_STREAMERS} different streamers played it within 4 weeks, and keeps it;"
                " while fewer than 5 played it in the last 4 weeks, the page shows totals only."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "game": {
                        "type": "string",
                        "description": "The game: best its page_slug from search_games, else its page's address or its"
                            " name.",
                    },
                },
                "required": ["game"],
                "additionalProperties": False,
            },
            "annotations": {"title": "Read a game's page", **READ_ONLY},
        },
        {
            "name": "get_under_streamed_games",
            "title": "Find under-streamed games",
            "description": (
                "Find games many people play on Steam and few stream on Twitch, in one broadcast language and in the"
                " evening of one part of the world: for a streamer choosing what to play, since a new stream is easy"
                " to find in the Twitch directory of a game few others stream. Each game comes with its numbers over"
                f" the last {under_streamed.DAYS} days: steam_players, how many people played it on Steam in the"
                " middle of that evening, on the median day, counted worldwide since Steam can't tell their language;"
                " streams_per_hour, its streams live in the language in an hour of the evening, on average;"
                " players_per_stream, the players divided by one more than those streams, which orders the list, the"
                " most first; and twitch_viewers, its viewers in every language collected, at the moments the players"
                f" were counted. A game is listed with at least {under_streamed.MIN_STEAM_PLAYERS:,} Steam players,"
                f" {under_streamed.MIN_VIEWERS_PER_THOUSAND_PLAYERS} or more Twitch viewers for every 1,000 of them,"
                " which keeps out idle games left running while nobody watches, and at most"
                f" {under_streamed.MAX_STREAMS_PER_HOUR} streams an hour in the language. It also needs a page on"
                " IndieGameBridge, which get_game reads, and a Steam app. The lists are rebuilt every 6 hours; about"
                f" says what they cover. {under_streamed.LIST_SIZE} games to a page."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "language": {
                        "type": "string",
                        "enum": list(PAGE_LANGUAGES),
                        "default": under_streamed.DEFAULT_LANGUAGE,
                        "description": f"The streams' broadcast language, one of {language_names}.",
                    },
                    "evening": {
                        "type": "string",
                        "enum": list(EVENING_WINDOW_CODES),
                        "description": f"The part of the day, named after where it's evening then: {evenings}. Left out,"
                            " it's the one with most of the language's streams of these games.",
                    },
                    "indie_only": {
                        "type": "boolean",
                        "default": False,
                        "description": "Only the games IGDB lists in its Indie genre. Each keeps its place in the whole"
                            " list.",
                    },
                    "page": page_schema(under_streamed.LIST_SIZE, "games"),
                },
                "additionalProperties": False,
            },
            "annotations": {"title": "Find under-streamed games", **READ_ONLY},
        },
        {
            "name": "get_lists",
            "title": "Read your lists",
            "description": (
                "Read the user's own lists of streamers on IndieGameBridge, the newest first: each list's id, title,"
                " note, labels, how many streamers it holds, when it was made, the search it was saved from if it"
                " was, and its page on IndieGameBridge. With streamer, each list also says whether it holds that"
                f" streamer. Lists are private to the user, up to {MAX_LISTS_PER_USER} of them. get_list reads a"
                " list's streamers."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "streamer": {
                        "type": "string",
                        "description": "A streamer's Twitch login or a link to their channel: each list then says in"
                            " holds_streamer whether it holds them.",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {"title": "Read your lists", **READ_ONLY},
        },
        {
            "name": "get_list",
            "title": "Read a list",
            "description": (
                "Read one of the user's lists of streamers: its streamers in the order they were added,"
                f" {STREAMERS_PAGE_SIZE} to a page, each with the user's note on them and their numbers of the last 4"
                " weeks as search_streamers counts them: in the list's language when it was saved from a search, else"
                " in the streamer's main language, which is named. last_4_weeks is null for a streamer with no streams"
                " in them. A streamer who asked IndieGameBridge to remove their data shows as removed, with the user's"
                " note."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "list": list_schema,
                    "page": page_schema(STREAMERS_PAGE_SIZE, "streamers"),
                },
                "required": ["list"],
                "additionalProperties": False,
            },
            "annotations": {"title": "Read a list", **READ_ONLY},
        },
        {
            "name": "create_list",
            "title": "Make a list",
            "description": (
                "Make a new list of streamers for the user on IndieGameBridge, with a title and a note, and the"
                " streamers to put in it, by their Twitch logins as search_streamers and get_streamer give them, up"
                f" to {STREAMERS_AT_ONCE} at a time; add_to_list adds more. A user keeps up to {MAX_LISTS_PER_USER}"
                f" lists of up to {MAX_STREAMERS_PER_LIST:,} streamers each. A login IndieGameBridge has no streamer"
                " for is skipped and named in not_found. Each call makes another list, even with the same title."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "maxLength": MAX_TITLE, "description": "The list's title."},
                    "note": {
                        "type": "string",
                        "maxLength": MAX_DESCRIPTION,
                        "description": "The user's note on what the list is for.",
                    },
                    "streamers": streamers_schema | {"description": "The streamers to put in it, in the order to list them."},
                },
                "required": ["title"],
                "additionalProperties": False,
            },
            "annotations": {"title": "Make a list", **ADDS, "idempotentHint": False},
        },
        {
            "name": "add_to_list",
            "title": "Add streamers to a list",
            "description": (
                "Add streamers to the end of one of the user's lists, by their Twitch logins as search_streamers and"
                f" get_streamer give them, up to {STREAMERS_AT_ONCE} at a time. A streamer already in the list is"
                " skipped and counted in already_in_list; a login IndieGameBridge has no streamer for is skipped and"
                f" named in not_found. A list holds up to {MAX_STREAMERS_PER_LIST:,} streamers: an add that would take"
                " it past that adds none."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "list": list_schema,
                    "streamers": streamers_schema | {"minItems": 1, "description": "The streamers to add, in order."},
                },
                "required": ["list", "streamers"],
                "additionalProperties": False,
            },
            "annotations": {"title": "Add streamers to a list", **ADDS, "idempotentHint": True},
        },
    ]


HANDLERS = {
    "search_streamers": search_streamers,
    "get_streamer": get_streamer,
    "search_games": search_games,
    "get_game": get_game,
    "get_under_streamed_games": get_under_streamed_games,
    "get_lists": get_lists,
    "get_list": get_list,
    "create_list": create_list,
    "add_to_list": add_to_list,
}

# What the user must have allowed an app for it to use each tool.
TOOL_SCOPES = {
    "search_streamers": READ_SCOPE,
    "get_streamer": READ_SCOPE,
    "search_games": READ_SCOPE,
    "get_game": READ_SCOPE,
    "get_under_streamed_games": READ_SCOPE,
    "get_lists": LISTS_SCOPE,
    "get_list": LISTS_SCOPE,
    "create_list": LISTS_SCOPE,
    "add_to_list": LISTS_SCOPE,
}

# The tools whose records keep none of their arguments: whom a profile was asked for, and
# what names the user's lists and the streamers in them.
UNKEPT_ARGUMENTS = {"get_streamer", "get_lists", "get_list", "create_list", "add_to_list"}


def _result(answer: dict | None, error: str | None = None) -> dict:
    if error is not None:
        return {"content": [{"type": "text", "text": error}], "isError": True}
    return {
        "content": [{"type": "text", "text": json.dumps(answer, ensure_ascii=False)}],
        "structuredContent": answer,
        "isError": False,
    }


def _kept_arguments(name: str, arguments: dict) -> dict:
    """What a call's record keeps of its arguments: everything a search, a game's page or the
    under-streamed games were asked with, each text cut to a name's length, and nothing of the
    other tools'."""
    if name in UNKEPT_ARGUMENTS:
        return {}

    def kept(value):
        if isinstance(value, str):
            return value[:NAME_MAX_LENGTH]
        if isinstance(value, list):
            return [kept(one) for one in value[:10]]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return str(value)[:NAME_MAX_LENGTH]

    return {str(key)[:50]: kept(value) for key, value in list(arguments.items())[:20]}


def _results(answer: dict) -> int:
    """How many results an answer holds, for its record: a search's or a list's total, the
    streamers a list change added, else 1 for the page or profile read."""
    if "total" in answer:
        return answer["total"]
    return answer.get("added", 1)


def _record(connection, name: str, arguments: dict, answer: dict | None, error: str) -> None:
    """Records a call for a user who allows feature-usage tracking, never at the cost of its answer."""
    if connection is None:
        return
    user = connection.user
    try:
        if AccountSettings.tracking_allowed(user):
            McpToolCall.record(
                user, tool=name, app=connection.client.name[:100], arguments=_kept_arguments(name, arguments),
                results=None if answer is None else _results(answer), error=error[:300],
            )
    except Exception:
        logger.exception("Failed to record an MCP tool call for %s", user)


def _not_allowed(scope: str) -> str:
    what = SCOPES[scope]
    return (
        f"This app's connection to IndieGameBridge doesn't allow it to {what[0].lower()}{what[1:]}: it was connected"
        " before that could be allowed, or without it. To allow it, disconnect IndieGameBridge in the app and"
        " connect it again."
    )


def call(name, arguments, connection=None) -> dict:
    """A tools/call's result, recorded when it comes from a connection. An unknown tool is the
    caller's mistake, a protocol error; what the tool can't answer is its result, marked as an
    error, as is a tool the user hasn't allowed the app."""
    handler = HANDLERS.get(name) if isinstance(name, str) else None
    if handler is None:
        raise UnknownTool(f"Unknown tool: {name}")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        _record(connection, name, {}, None, "The arguments weren't an object.")
        return _result(None, "The arguments must be an object.")
    try:
        if connection is not None and TOOL_SCOPES[name] not in connection.scope.split():
            raise ToolError(_not_allowed(TOOL_SCOPES[name]))
        answer = handler(arguments, connection.user if connection else None)
    except ToolError as exc:
        _record(connection, name, arguments, None, exc.record)
        return _result(None, str(exc))
    _record(connection, name, arguments, answer, "")
    return _result(answer)
