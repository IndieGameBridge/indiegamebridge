"""The MCP server's tools: what an AI app can ask IndieGameBridge.

Each answers what the site shows the user on the matching page, through the same code, so the
same rules hold: the Games list's search, and a game's page, with its totals-only rule for a game
few streamers played. An answer is JSON: as text, for apps that read only text, and as structured
content for those that read it.
"""

import json
import re
from datetime import datetime, timezone as dt_timezone
from urllib.parse import urlsplit

from django.db.models import Q

from apps.mcp.access import game_page_url, site_url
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
from apps.streams.models import GamePage
from apps.streams.search import GENRE_FILTER_NAMES
from apps.streams.size_groups import SIZE_GROUPS
from core.utils.paging import page_of

# What a connected app can do, as the sign-in page lists it.
ABILITIES = (
    "Search the Games list: the games streamed most on Twitch right now, or games found by name.",
    "Read game pages: who streamed a game on Twitch in the last 4 weeks, its Steam players against its Twitch"
    " streams, and its month-by-month history.",
)

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

SIZES = ["any", *(group.label for group in SIZE_GROUPS)]

# A language as the search takes it, by its code or its name: "de" or "German".
LANGUAGES = (
    {ALL_LANGUAGES: ALL_LANGUAGES}
    | {code: code for code in PAGE_LANGUAGES}
    | {LANGUAGE_NAMES[code].lower(): code for code in PAGE_LANGUAGES}
)

# A page's address on the site: /game/<slug>.
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

# How many pages a name may match before get_game asks which one is meant.
NAME_MATCHES = 5


class ToolError(Exception):
    """What a tool can't answer, in words the model can act on. It comes back as the tool's
    result, marked as an error, rather than as a protocol error, so the model sees it."""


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


# search_games

def _filter_values(name: str) -> list[dict]:
    one = next(one for one in GameSearch.get_filters_config() if one["name"] == name)
    return [value for value in one["values"] if value["v"] != "any"]


def _language(value) -> str:
    if value is None:
        return ALL_LANGUAGES
    code = LANGUAGES.get(str(value).strip().lower())
    if code is None:
        raise ToolError(f"Unknown language {value!r}. Use all, or one of: {', '.join(PAGE_LANGUAGES)}.")
    return code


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


def _year(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError("release_year must be a whole number, such as 2025.")
    if value not in {one["v"] for one in _filter_values("year")}:
        raise ToolError(f"No game IndieGameBridge knows came out in {value}.")
    return value


def _page_number(value) -> int:
    if value is None:
        return 1
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ToolError("page must be a whole number from 1.")
    return value


def _hour(hour: int | None) -> str | None:
    """An hour of the Games list's stats, as whole hours since the Unix epoch, as the time it starts."""
    if hour is None:
        return None
    return datetime.fromtimestamp(hour * 3600, tz=dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def search_games(arguments: dict) -> dict:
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
    raise ToolError(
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


def get_game(arguments: dict) -> dict:
    _only(arguments, ("game",))
    if arguments.get("game") is None:
        raise ToolError("game is missing: give the page's slug from search_games, its address, or the game's name.")
    page = _find_page(_string(arguments["game"], "game"))
    return _page_answer(page, page_content(page))


# The tools as tools/list describes them.

def definitions() -> list[dict]:
    genres = [one["l"] for one in _filter_values(GENRE_FILTER_NAMES[0])]
    language_names = ", ".join(f"{code} ({LANGUAGE_NAMES[code]})" for code in PAGE_LANGUAGES)
    return [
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
                    "genres": {
                        "type": "array",
                        "items": {"type": "string", **({"enum": genres} if genres else {})},
                        "maxItems": len(GENRE_FILTER_NAMES),
                        "description": "IGDB genres the game must all have, up to 3.",
                    },
                    "release_year": {
                        "type": "integer",
                        "description": "The year the game came out.",
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "default": 1,
                        "description": f"Which page of results, {GAMES_PAGE_SIZE} games to a page.",
                    },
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


def call(name, arguments) -> dict:
    """A tools/call's result. An unknown tool is the caller's mistake, a protocol error; what the
    tool can't answer is its result, marked as an error."""
    handler = HANDLERS.get(name) if isinstance(name, str) else None
    if handler is None:
        raise UnknownTool(f"Unknown tool: {name}")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return _result(None, "The arguments must be an object.")
    try:
        return _result(handler(arguments))
    except ToolError as exc:
        return _result(None, str(exc))
