"""The broadcast languages IndieGameBridge collects from Twitch, and the ones its pages
offer."""

from calendar import monthrange
from datetime import date

# Every language fetch_twitch_streams collects, by ISO 639-1 code - the code Twitch
# gives a stream's language, and Stream.language keeps - with its name, in the order
# the pages list them.
LANGUAGE_NAMES = {
    "en": "English",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "pt": "Portuguese",
    "ja": "Japanese",
    "it": "Italian",
    "zh": "Chinese",
    "ru": "Russian",
    "pl": "Polish",
    "uk": "Ukrainian",
    "tr": "Turkish",
    "ko": "Korean",
}

# The ones the pages offer: the search form, Genre Trends, and the home page's numbers
# and chart. A language added to LANGUAGE_NAMES stays out of here until it has been
# collected long enough to show; till then its streams are collected and its stats
# built, but no page lists it.
PAGE_LANGUAGES = ("en", "fr", "de", "es", "pt", "ja", "it", "zh", "ru", "pl", "uk", "tr", "ko")

# Stands for the page languages added up, where a language is expected.
ALL_LANGUAGES = "all"

# When collecting began for each language (UTC), as the first streams kept show. Until a
# language's 4-week window has filled, the pages showing it say so; the game pages' month
# by month history counts each language from here.
COLLECTED_SINCE = {
    "en": date(2026, 5, 4),
    "fr": date(2026, 5, 4),
    "de": date(2026, 5, 4),
    "es": date(2026, 8, 16),
    "pt": date(2026, 11, 2),
    "ja": date(2026, 11, 2),
    "it": date(2026, 11, 2),
    "zh": date(2026, 11, 2),
    "ru": date(2026, 11, 21),
    "pl": date(2026, 11, 21),
    "uk": date(2026, 11, 21),
    "tr": date(2026, 11, 21),
    "ko": date(2026, 11, 21),
}


def collected_since(code: str, today: date, window_days: int) -> date | None:
    """When collecting began for a language whose window of `window_days` hasn't
    filled yet by `today`; None once it has, before it began, and for the languages
    collected from the start."""
    since = COLLECTED_SINCE.get(code)
    return since if since is not None and 0 <= (today - since).days < window_days else None


def names_of(codes) -> str:
    """Languages as a sentence writes them: "Japanese", "Japanese and Italian",
    "Portuguese, Japanese and Italian"."""
    names = [LANGUAGE_NAMES[code] for code in codes]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def day_month_year(day: date) -> str:
    """A date as pages write it: "2 November 2026"."""
    return f"{day.day} {day:%B %Y}"


def month_label(month: date, counted_from: date | None = None) -> str:
    """A month as tables write it, "Oct 2026"; in the month counting began in, after its 1st,
    with the days counted, as in "16–31 Aug 2026"."""
    label = f"{month:%b %Y}"
    if counted_from and (counted_from.year, counted_from.month) == (month.year, month.month) and counted_from.day > 1:
        return f"{counted_from.day}–{monthrange(month.year, month.month)[1]} {label}"
    return label
