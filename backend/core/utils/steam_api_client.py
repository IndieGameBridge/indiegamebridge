"""Steam's player counts and store pages: two keyless endpoints.

The player counts come from the Steam Web API, whose terms allow 100,000 calls a day. The store
pages come from the store's own endpoint, which has no published terms and throttles a caller
who asks too fast, so its callers pace themselves. Neither client retries: the jobs count what
fails, and what one reading misses the next one reads.
"""

from typing import NamedTuple

import httpx

PLAYERS_URL = "https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/"
APP_DETAILS_URL = "https://store.steampowered.com/api/appdetails"

# What a store reading asks for: basic holds whether it's free; the rest, its price, reviews,
# Metacritic score, release state and genres, Early Access among them.
APP_DETAILS_FILTERS = "basic,price_overview,recommendations,metacritic,release_date,genres"
EARLY_ACCESS_GENRE = "70"


class SteamRateLimited(Exception):
    """Steam turned the call away for asking too often."""


class StoreFacts(NamedTuple):
    """What a store reading keeps of an app's store page."""

    reviews: int | None
    price_cents: int | None
    discount_percent: int
    is_free: bool
    early_access: bool
    coming_soon: bool
    metacritic: int | None


def _whole(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def store_facts_of(data: dict) -> StoreFacts:
    """An app's store page, as app_details gives it, reduced to what a store reading keeps."""
    price = data.get("price_overview") or {}
    genres = data.get("genres") or []
    return StoreFacts(
        reviews=_whole((data.get("recommendations") or {}).get("total")),
        price_cents=_whole(price.get("initial")),
        discount_percent=_whole(price.get("discount_percent")) or 0,
        is_free=data.get("is_free") is True,
        early_access=any(str(genre.get("id")) == EARLY_ACCESS_GENRE for genre in genres if isinstance(genre, dict)),
        coming_soon=(data.get("release_date") or {}).get("coming_soon") is True,
        metacritic=_whole((data.get("metacritic") or {}).get("score")),
    )


class SteamApiClient:
    def __init__(self, timeout=20, transport=None):
        # transport: what answers the calls instead of Steam, in the tests.
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def close(self):
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def current_players(self, app_id: int) -> int | None:
        """How many people play the app on Steam now; None when Steam keeps no count for it, as
        for an app id that doesn't exist, which it answers with a 404."""
        resp = self._client.get(PLAYERS_URL, params={"appid": app_id})
        if resp.status_code == 429:
            raise SteamRateLimited(f"Steam answered 429 for app {app_id}")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        answer = (resp.json() or {}).get("response") or {}
        return _whole(answer.get("player_count")) if answer.get("result") == 1 else None

    def app_details(self, app_id: int) -> dict | None:
        """The app's page in the US store, as data; None when the store has no page for it."""
        resp = self._client.get(APP_DETAILS_URL, params={
            "appids": app_id, "cc": "us", "l": "english", "filters": APP_DETAILS_FILTERS,
        })
        # The store turns away a caller who asks too fast with either.
        if resp.status_code in (403, 429):
            raise SteamRateLimited(f"The Steam store answered {resp.status_code} for app {app_id}")
        resp.raise_for_status()
        entry = (resp.json() or {}).get(str(app_id)) or {}
        data = entry.get("data") if entry.get("success") is True else None
        return data if isinstance(data, dict) else None
