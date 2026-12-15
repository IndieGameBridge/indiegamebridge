"""The MCP server's tools: what an AI app can ask IndieGameBridge.

Each answers what the site shows the user on the matching page, through the same code, so the
same rules hold: the streamer search, with its rate and its 10,000 results; a streamer's profile;
the Games list's search; and a game's page, with its totals-only rule for a game few streamers
played. An answer is JSON: as text, for apps that read only text, and as structured content for
those that read it.

Each call an app makes for a user is recorded as an McpToolCall, without the user, as the site
records its searches.
"""

import json
import logging
import re
from datetime import datetime, timezone as dt_timezone
from urllib.parse import urlsplit

from django.db.models import Q
from rest_framework.throttling import SimpleRateThrottle

from apps.jobs.models import JobRun
from apps.mcp.access import game_page_url, site_url
from apps.mcp.models import McpToolCall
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
from apps.streams.profile import StreamerProfileStreams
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
from apps.streams.streamer_lookup import profile_for_login, twitch_login_from
from apps.users.models import AccountSettings
from core.utils.paging import page_of

logger = logging.getLogger(__name__)

# What a connected app can do, as the sign-in page lists it.
ABILITIES = (
    "Search streamers: by language, size, viewers, how much they streamed, the genres and games they played, and"
    " when they stream.",
    "Read streamer profiles: their last 4 weeks, their games, the days they streamed and their past months.",
    "Search the Games list: the games streamed most on Twitch right now, or games found by name.",
    "Read game pages: who streamed a game on Twitch in the last 4 weeks, its Steam players against its Twitch"
    " streams, and its month-by-month history.",
)

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

SIZES = ["any", *(group.label for group in SIZE_GROUPS)]

# A language as the searches take it, by its code or its name: "de" or "German". The Games
# list also adds every language up; the streamer search takes one.
STREAMER_LANGUAGES = {code: code for code in PAGE_LANGUAGES} | {LANGUAGE_NAMES[code].lower(): code for code in PAGE_LANGUAGES}
LANGUAGES = {ALL_LANGUAGES: ALL_LANGUAGES} | STREAMER_LANGUAGES

# A page's address on the site: /game/<slug>.
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

# How many pages a name may match before a tool asks which one is meant.
NAME_MATCHES = 5

# A profile's newest streams, of the up to 200 the site lists.
RECENT_STREAMS = 25

# A profile's month table: its columns after the month, in the order of the cells.
MONTH_KEYS = ("streams", "days_streamed", "hours", "avg_viewers", "peak_viewers", "main_games")

TWITCH_CHANNEL_URL = "https://www.twitch.tv/{}"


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


class SearchThrottle(SimpleRateThrottle):
    """The site's own streamer search rate, "search", counted per user in the bucket the site's
    search uses: a search from an AI app counts the same as one from the site."""

    scope = "search"

    def get_cache_key(self, request, view):
        # The request is the user: there's no web request behind a tool call's search.
        return self.cache_format % {"scope": self.scope, "ident": request.pk}


def _streamer_language(value) -> str:
    if value is None:
        return "en"
    code = STREAMER_LANGUAGES.get(str(value).strip().lower())
    if code is None:
        raise ToolError(f"Unknown language {value!r}. Use one of: {', '.join(PAGE_LANGUAGES)}.")
    return code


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
        "at": at.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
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


def _streamer_row(row: dict) -> dict:
    login = row["login"]
    return {
        "login": login,
        "display_name": row["display_name"],
        "profile_url": f"{site_url()}/streamers/{login}",
        "twitch_url": TWITCH_CHANNEL_URL.format(login),
        "peak_viewers": row["peak_viewers"],
        "avg_viewers": row["avg_viewers"],
        "streams": row["streams_count"],
        "hours_streamed": row["hours_streamed"],
        "genres": row["genres"],
        "days_streamed": len(row["days_ago"]),
        # Which of the last 28 days they streamed on: 0 is today, UTC.
        "streamed_days_ago": row["days_ago"],
    }


def search_streamers(arguments: dict, user=None) -> dict:
    _only(arguments, (
        "language", "game", "streamer_size", "avg_viewers_min", "avg_viewers_max", "streams_min", "streams_max",
        "hours_min", "hours_max", "genres", "evening", "page",
    ))
    viewers, streams, hours = (_search_values(name, "min_values") for name in ("avg", "streams", "hours"))
    raw = {
        "lang": _streamer_language(arguments.get("language")),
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


def get_streamer(arguments: dict, user=None) -> dict:
    _only(arguments, ("streamer",))
    text = arguments.get("streamer")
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
                " the day of the count included, each stream counted on the day it started. The numbers are counted"
                " every 6 hours; counted gives when, and the days they cover. get_streamer reads a streamer's"
                " profile."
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
                " the days add up to them. A profile is counted at most an hour before it's read and the search every"
                " 6 hours, so the two can differ by the streams between their counted times."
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
    ]


HANDLERS = {
    "search_streamers": search_streamers,
    "get_streamer": get_streamer,
    "search_games": search_games,
    "get_game": get_game,
}


def _result(answer: dict | None, error: str | None = None) -> dict:
    if error is not None:
        return {"content": [{"type": "text", "text": error}], "isError": True}
    return {
        "content": [{"type": "text", "text": json.dumps(answer, ensure_ascii=False)}],
        "structuredContent": answer,
        "isError": False,
    }


def _kept_arguments(name: str, arguments: dict) -> dict:
    """What a call's record keeps of its arguments: everything but whom a profile was asked for,
    each text cut to a name's length."""
    if name == "get_streamer":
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


def _record(connection, name: str, arguments: dict, answer: dict | None, error: str) -> None:
    """Records a call for a user who allows feature-usage tracking, never at the cost of its answer."""
    if connection is None:
        return
    user = connection.user
    try:
        if AccountSettings.tracking_allowed(user):
            McpToolCall.record(
                user, tool=name, app=connection.client.name[:100], arguments=_kept_arguments(name, arguments),
                results=None if answer is None else answer.get("total", 1), error=error[:300],
            )
    except Exception:
        logger.exception("Failed to record an MCP tool call for %s", user)


def call(name, arguments, connection=None) -> dict:
    """A tools/call's result, recorded when it comes from a connection. An unknown tool is the
    caller's mistake, a protocol error; what the tool can't answer is its result, marked as an
    error."""
    handler = HANDLERS.get(name) if isinstance(name, str) else None
    if handler is None:
        raise UnknownTool(f"Unknown tool: {name}")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        _record(connection, name, {}, None, "The arguments weren't an object.")
        return _result(None, "The arguments must be an object.")
    try:
        answer = handler(arguments, connection.user if connection else None)
    except ToolError as exc:
        _record(connection, name, arguments, None, exc.record)
        return _result(None, str(exc))
    _record(connection, name, arguments, answer, "")
    return _result(answer)
