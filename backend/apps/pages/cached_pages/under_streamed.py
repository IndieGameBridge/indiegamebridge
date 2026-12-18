"""Text for the under-streamed games page, /games/under-streamed: the games many people play on Steam
and few stream on Twitch, per language and evening. The lists themselves come from the API on each
request; the rules and their numbers are apps.streams.under_streamed's."""

from apps.streams.evening_windows import EVENING_WINDOWS
from apps.streams.game_pages import EVENING_PLACES
from apps.streams.languages import LANGUAGE_NAMES, PAGE_LANGUAGES
from apps.streams.under_streamed import (
    DAYS,
    LIST_SIZE,
    MAX_STREAMS_PER_HOUR,
    MIN_READINGS,
    MIN_STEAM_PLAYERS,
    MIN_VIEWERS_PER_THOUSAND_PLAYERS,
)

from .base import BaseCachedPageBuilder


def _reading_times() -> str:
    """When each evening's Steam players are read, west to east: "03:00 UTC in the evening in the
    Americas, 19:00 UTC in Europe & Africa and 11:00 UTC in Asia & Oceania"."""
    first, second, third = (
        (f"{(window.start_hour + 4) % 24:02d}:00 UTC", EVENING_PLACES[window.code]) for window in EVENING_WINDOWS
    )
    return f"{first[0]} in the evening in {first[1]}, {second[0]} in {second[1]} and {third[0]} in {third[1]}"


def _windows_sentence() -> str:
    """"23:00–07:00 UTC is evening in the Americas, 15:00–23:00 UTC in Europe & Africa, and
    07:00–15:00 UTC in Asia & Oceania"."""
    first, second, third = ((window.utc_hours, EVENING_PLACES[window.code]) for window in EVENING_WINDOWS)
    return f"{first[0]} is evening in {first[1]}, {second[0]} in {second[1]}, and {third[0]} in {third[1]}"


def _viewers_rule() -> str:
    """"at least 4 Twitch viewers for every 1,000 Steam players"."""
    return f"at least {MIN_VIEWERS_PER_THOUSAND_PLAYERS} Twitch viewers for every 1,000 Steam players"


class UnderStreamedPageBuilder(BaseCachedPageBuilder):
    key = "under_streamed"
    log_label = "Under-streamed games page"

    def build_content(self) -> dict:
        return {
            "title": "Under-Streamed Games on Twitch",
            "description": "Games many people play on Steam and few stream on Twitch, in your language and evening.",
            "seo_title": "Under-Streamed Twitch Games: Many Steam Players, Few Streams | IndieGameBridge",
            "seo_description": "Find games many people play on Steam but few stream on Twitch, in"
                f" {len(PAGE_LANGUAGES)} broadcast languages and in the evening in the Americas, Europe & Africa or"
                " Asia & Oceania. Rebuilt every 6 hours.",
            "intro": "A game few others stream is one where a new stream is easy to find in the game's Twitch"
                " directory, and the people who play it on Steam show there's interest in it. This list puts the two"
                " together: the games with the most Steam players for each stream live on Twitch in your language,"
                " in the evening you pick. Open a game to see who streams it, and when.",
            # Links that pick a list: a language's opens on its main evening.
            "choices": {
                "language_label": "Language",
                "window_label": "Streams in the evening in",
                "games_label": "Games",
                "all_games": "All games",
                "indie_only": "Indie games only",
                "languages": [{"code": code, "label": LANGUAGE_NAMES[code]} for code in PAGE_LANGUAGES],
                "windows": [
                    {"code": window.code, "label": f"{window.label} ({window.utc_hours})"} for window in EVENING_WINDOWS
                ],
            },
            "labels": {
                "position_column": "#",
                "game_column": "Game",
                "players_column": "Steam players",
                # {language} is the list's language, as in "English streams an hour".
                "streams_column": "{language} streams an hour",
                "ratio_column": "Players per stream",
                # In every language collected, unlike the streams.
                "viewers_column": "Twitch viewers, all languages",
                "indie": "Indie",
                # A streams number under a tenth, which one decimal would show as 0.0.
                "under_a_tenth": "under 0.1",
                "found_one": "1 game meets the rules.",
                "found_count": "{count} games meet the rules.",
                "found_top": "{count} games meet the rules. Here are the top {shown}.",
                "no_results": "No game meets the rules in this language and evening.",
                "no_data": "The lists are being built. Check back soon.",
            },
            "notes_title": "How the list is counted",
            "notes": [
                f"Steam players: how many people played the game on Steam in the middle of the evening, the median of"
                    f" the last {DAYS} days' readings, taken at {_reading_times()}. Steam counts them worldwide: it"
                    " can't tell their language.",
                f"Streams an hour: the game's streams live in the language in an hour of the evening, on average over"
                    f" the same {DAYS} days.",
                "Players per stream: the Steam players divided by one more than the streams an hour, so that a game"
                    " nobody streams doesn't come first by its players alone.",
                "Twitch viewers: how many people watched the game on Twitch when its Steam players were read, the"
                    f" median again. They're counted in all {len(PAGE_LANGUAGES)} languages together, so they show"
                    " how many watch the game at all, not how many watch it in your language.",
                f"A game is listed when it has at least {MIN_STEAM_PLAYERS:,} Steam players; {_viewers_rule()},"
                    " which keeps out idle games left running while nobody watches; and at most"
                    f" {MAX_STREAMS_PER_HOUR} of its streams live in the language in an hour of the evening.",
                "Games that share a Steam app, such as a game and its remaster, are listed once, under the page with"
                    " the most streams, with their streams added up.",
                f"Only games with a page on IndieGameBridge and a Steam app can be listed, and only the top {LIST_SIZE}"
                    " of each list are shown. With Indie games only, each game keeps its number in the whole list.",
            ],
            "faq": {
                "title": "Questions about under-streamed games",
                "items": [
                    {
                        "question": "What is an under-streamed game?",
                        "answer": "A game many people play and few stream. Here it's a game with many Steam players for"
                            " each of its streams live on Twitch in your language, in the evening you pick. Few streams"
                            " mean a new one is easier to find in the game's Twitch directory, and the players show"
                            " there's interest in the game.",
                    },
                    {
                        "question": "Why does the list depend on the evening?",
                        "answer": "Viewers mostly watch live in their own evening, and a game's streams can be scarce"
                            " in one part of the day and plentiful in another. The day is split into three parts of 8"
                            f" hours: {_windows_sentence()}. They say when to stream, not where you live. A list opens"
                            " on the evening when most of its language's streams are live.",
                    },
                    {
                        "question": "Why are the Steam players counted worldwide?",
                        "answer": "Steam tells how many people play a game, not where they are or which language they"
                            " speak. So a game played by many worldwide can head the list of a smaller language that"
                            " few of its streams are in. Pick Indie games only to see smaller games.",
                    },
                    {
                        "question": "Why isn't a game on the list?",
                        "answer": f"It needs a page on IndieGameBridge, a Steam app, and {MIN_READINGS} of the"
                            f" {DAYS} days' Steam readings, so a game new to Steam or to IndieGameBridge waits a few"
                            f" days. Then at least {MIN_STEAM_PLAYERS:,} Steam players in the middle of the evening,"
                            f" {_viewers_rule()}, and at most {MAX_STREAMS_PER_HOUR} streams an hour in your language."
                            " Games that aren't sold on Steam can't be counted.",
                    },
                    {
                        "question": "What counts as an indie game?",
                        "answer": "A game that IGDB lists in its Indie genre.",
                    },
                    {
                        "question": "How fresh are the lists?",
                        "answer": f"They're rebuilt every 6 hours from the last {DAYS} days. Steam players are read once"
                            " a day in the middle of each evening, and live Twitch streams every 20 minutes.",
                    },
                ],
            },
        }
