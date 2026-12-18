"""The under-streamed games: games many people play on Steam and few stream on Twitch, ranked for
each page language and evening window.

Over the last 14 days, for each game with a page and a Steam app:

  - its Steam players in the middle of the window: the median of read_steam_players' readings
    there, one a day. Steam counts them worldwide; it can't tell their language.
  - its streams in the language: from the Games page's hours (GameStats, every streamer size),
    the streams live in an hour of the window, on average.

A game is listed when
  - at least MIN_STEAM_PLAYERS play it;
  - people watch it: at the same readings, at least MIN_VIEWERS_PER_THOUSAND_PLAYERS Twitch
    viewers, in all the languages collected, for every 1,000 Steam players. Idle games, left
    running while nobody watches, fail this, and so do games many play and few watch;
  - at most MAX_STREAMS_PER_HOUR of its streams are live in the language in an hour of the
    window, so a new stream would still be seen in its Twitch directory.

Each list runs from the most Steam players per stream, counting one stream more than there were,
so that a game nobody streams doesn't come first by its players alone. Pages that share a Steam
app, such as a game and its remaster, are listed once, with their streams added up, under the
page with the most streams in that window.

The page and the AI apps read the lists with read_list.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone

from django.db import connection

from apps.streams.evening_windows import (
    EVENING_WINDOW_CODES,
    EVENING_WINDOWS,
    FIRST_BOUNDARY_SECONDS,
    WINDOW_SECONDS,
    WINDOWS_BY_STEP,
    EveningWindow,
)
from apps.streams.game_pages import INDIE_GENRE_ID
from apps.streams.languages import ALL_LANGUAGES, LANGUAGE_NAMES, PAGE_LANGUAGES, day_month_year
from apps.streams.models import Game, GameStats, JsonCache, UnderStreamedGame
from core.utils.paging import page_of

DAYS = 14
# Every window is 8 hours of each day, so any 14 days hold 112 of its hours.
WINDOW_HOURS = DAYS * 8
# A game has one reading a day in each window, so 14 at most. With fewer than this its median is
# left out: it got its page or its Steam app within the 14 days.
MIN_READINGS = 10
MIN_STEAM_PLAYERS = 1000
# Twitch viewers for every 1,000 Steam players. In December 2026 nearly every idle game had under
# 4, and games some people do watch, such as Hearts of Iron IV, had more.
MIN_VIEWERS_PER_THOUSAND_PLAYERS = 4
MAX_STREAMS_PER_HOUR = 10

# How many games of a list the page shows, and an AI app gets at a time.
LIST_SIZE = 50
DEFAULT_LANGUAGE = "en"

# Where rebuild_under_streamed_games keeps the 14 days it counted, each window's readings and each
# language's main window.
CACHE_KEY = "under_streamed_games"

# Counted in 8-hour steps from 07:00 UTC, a moment's step number modulo 3 is its window's index
# in WINDOWS_BY_STEP, as in evening_windows and rebuild_search_stats.
#
# Each Steam app's readings in the 14 days: at each reading, its players (the same for every page
# sharing the app) and the Twitch viewers of all those pages added up; then, per window, the
# median of each. A reading of an app the game no longer has is left out.
READINGS_SQL = """
    SELECT app, ((extract(epoch FROM taken_at)::bigint - %(boundary)s) / %(window_seconds)s) %% 3 AS step,
           count(*) AS readings,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY players) AS players,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY viewers) AS viewers
    FROM (
        SELECT game.steam_app_id AS app, reading.taken_at,
               max(reading.steam_players) AS players, sum(reading.twitch_viewers) AS viewers
        FROM streams_steamreading AS reading
        JOIN streams_game AS game ON game.id = reading.game_id AND game.steam_app_id = reading.app_id
        JOIN streams_gamepage AS page ON page.game_id = game.id
        WHERE reading.taken_at >= %(since)s AND reading.taken_at < %(until)s
        GROUP BY 1, 2
    ) AS per_reading
    GROUP BY 1, 2
"""

# Each game's stream-hours in each window of the 14 days, per language and in all of them: the
# streams live in each of its hours, added up.
STREAMS_SQL = """
    SELECT game.steam_app_id AS app, stats.game_id, stats.language,
           ((cell.hour::bigint * 3600 - %(boundary)s) / %(window_seconds)s) %% 3 AS step,
           sum(cell.streams) AS stream_hours
    FROM streams_gamestats AS stats
    JOIN streams_game AS game ON game.id = stats.game_id AND game.steam_app_id IS NOT NULL
    JOIN streams_gamepage AS page ON page.game_id = game.id
    CROSS JOIN LATERAL unnest(stats.hours, stats.streams) AS cell(hour, streams)
    WHERE stats.size_group = %(any_size)s AND cell.hour BETWEEN %(first_hour)s AND %(last_hour)s
    GROUP BY 1, 2, 3, 4
"""


@dataclass(frozen=True)
class Listed:
    """A game in one language's and window's list."""

    steam_app_id: int
    game_id: int
    steam_players: int
    twitch_viewers: int
    streams_per_hour: float
    players_per_stream: int
    indie: bool


@dataclass(frozen=True)
class Ranking:
    # Every list, keyed by (language, window code), each in its order.
    lists: dict[tuple[str, str], list[Listed]]
    # The readings each window had in the 14 days.
    readings: dict[str, int]
    # Each language's main window: the one its streams of these games filled most, where a list
    # opens when no window is asked for.
    main_windows: dict[str, str]


def period(newest_hour: int) -> tuple[int, int]:
    """The 14 days counted, as their first and last whole hour since the Unix epoch: the 14 days
    of the Games page's hours that end with its newest hour."""
    return newest_hour - DAYS * 24 + 1, newest_hour


def hour_start(hour: int) -> datetime:
    return datetime.fromtimestamp(hour * 3600, dt_timezone.utc)


def _window(step) -> str:
    return WINDOWS_BY_STEP[int(step)].code


def rank(first_hour: int, last_hour: int) -> Ranking:
    params = {
        "boundary": FIRST_BOUNDARY_SECONDS,
        "window_seconds": WINDOW_SECONDS,
        "since": hour_start(first_hour),
        "until": hour_start(last_hour + 1),
        "first_hour": first_hour,
        "last_hour": last_hour,
        "any_size": GameStats.ANY_SIZE,
    }
    with connection.cursor() as cur:
        cur.execute(READINGS_SQL, params)
        readings = {(app, _window(step)): (count, players, viewers) for app, step, count, players, viewers in cur}
        cur.execute(STREAMS_SQL, params)
        # (app, language, window) and (game, window): their stream-hours.
        app_hours = defaultdict(int)
        game_hours = defaultdict(int)
        for app, game_id, language, step, hours in cur:
            if language == ALL_LANGUAGES:
                game_hours[game_id, _window(step)] += hours
            else:
                app_hours[app, language, _window(step)] += hours

    pages = defaultdict(list)
    for game_id, app in Game.objects.filter(page__isnull=False, steam_app_id__isnull=False).values_list(
        "id", "steam_app_id",
    ):
        pages[app].append(game_id)
    indie = set(
        Game.genres.through.objects.filter(gamegenre__host_genre_id=INDIE_GENRE_ID).values_list("game_id", flat=True)
    )

    lists = defaultdict(list)
    window_readings = defaultdict(int)
    for (app, window), (count, players, viewers) in readings.items():
        window_readings[window] = max(window_readings[window], count)
        players, viewers = round(players), round(viewers)
        if count < MIN_READINGS or players < MIN_STEAM_PLAYERS:
            continue
        if viewers * 1000 < players * MIN_VIEWERS_PER_THOUSAND_PLAYERS or not pages[app]:
            continue
        # The page with the most streams in the window; the oldest of them on a tie.
        game_id = max(pages[app], key=lambda game: (game_hours[game, window], -game))
        for language in PAGE_LANGUAGES:
            streams = app_hours[app, language, window] / WINDOW_HOURS
            if streams > MAX_STREAMS_PER_HOUR:
                continue
            lists[language, window].append(Listed(
                steam_app_id=app,
                game_id=game_id,
                steam_players=players,
                twitch_viewers=viewers,
                streams_per_hour=round(streams, 2),
                players_per_stream=round(players / (streams + 1)),
                indie=game_id in indie,
            ))
    for rows in lists.values():
        rows.sort(key=lambda row: (-row.players_per_stream, -row.steam_players, row.steam_app_id))

    language_hours = defaultdict(int)
    for (app, language, window), hours in app_hours.items():
        language_hours[language, window] += hours
    main_windows = {
        # A tie, or a language with no streams, goes to the window listed first, west to east.
        language: max(EVENING_WINDOW_CODES, key=lambda code: (language_hours[language, code], -EVENING_WINDOW_CODES.index(code)))
        for language in PAGE_LANGUAGES
    }
    return Ranking(lists=dict(lists), readings=dict(window_readings), main_windows=main_windows)


@dataclass(frozen=True)
class UnderStreamedList:
    """One list as the site and the AI apps read it, LIST_SIZE games at a time."""

    language: str
    window: str
    indie_only: bool
    # The games in it: all of them, or the indie ones.
    total: int
    # Which LIST_SIZE of them were read, counted from 1, and how many such pages there are.
    page: int
    pages: int
    # The games read: each with its place in the whole list, so an indie game keeps the number it
    # has among all.
    games: list[dict]
    # When and over which 14 days the lists were counted; None before the first rebuild.
    counted: dict | None

    @property
    def evening(self) -> EveningWindow:
        """Its window, with its label and hours."""
        return next(one for one in EVENING_WINDOWS if one.code == self.window)

    @property
    def about(self) -> str | None:
        """What the numbers are: "Counted over the 14 days to 20:00 UTC on 17 December 2026: Steam
        players and Twitch viewers at about 19:00 UTC each day, and English streams live from 15:00
        to 23:00 UTC."."""
        if self.counted is None:
            return None
        to = datetime.fromisoformat(self.counted["to"])
        return (
            f"Counted over the {DAYS} days to {to:%H:%M} UTC on {day_month_year(to)}: Steam players and Twitch"
            f" viewers at about {(self.evening.start_hour + 4) % 24:02d}:00 UTC each day, and"
            f" {LANGUAGE_NAMES[self.language]} streams live from {self.evening.start_hour:02d}:00 to"
            f" {self.evening.end_hour:02d}:00 UTC."
        )


def read_list(language: str | None, window: str | None, indie_only: bool = False, page: int = 1) -> UnderStreamedList:
    """A list's games, LIST_SIZE to a page, its top ones unless another page is asked for. A
    language the pages don't offer reads as English, a window that isn't one as the language's
    main window, and a page past the last as the last."""
    counted = JsonCache.objects.filter(key=CACHE_KEY).values_list("content", flat=True).first()
    if language not in PAGE_LANGUAGES:
        language = DEFAULT_LANGUAGE
    if window not in EVENING_WINDOW_CODES:
        window = (counted or {}).get("main_windows", {}).get(language, EVENING_WINDOW_CODES[0])
    rows = UnderStreamedGame.objects.filter(language=language, window=window)
    if indie_only:
        rows = rows.filter(indie=True)
    total = rows.count()
    page, pages = page_of(page, total, LIST_SIZE)
    start = (page - 1) * LIST_SIZE
    games = [
        {
            "position": row.position,
            "name": row.game.page.name or row.game.host_name,
            "slug": row.game.page.slug,
            "steam_players": row.steam_players,
            "streams_per_hour": row.streams_per_hour,
            "players_per_stream": row.players_per_stream,
            "twitch_viewers": row.twitch_viewers,
            "indie": row.indie,
        }
        for row in rows.select_related("game__page").order_by("position")[start:start + LIST_SIZE]
    ]
    return UnderStreamedList(
        language=language, window=window, indie_only=indie_only, total=total, page=page, pages=pages, games=games,
        counted=counted,
    )
