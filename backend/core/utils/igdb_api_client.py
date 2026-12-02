"""IGDB API client. Uses the same Twitch OAuth flow as Helix."""

import re
from datetime import date, datetime, timedelta, timezone
from typing import NamedTuple

from core.utils.twitch_api_base_client import TwitchApiBaseClient


_IGDB_API_URL = "https://api.igdb.com/v4"
_APICALYPSE_HEADERS = {"Content-Type": "text/plain"}

# What get_games_by_ids asks for: the name, summary, IGDB page, genres and first release date,
# then the facts the game pages show: who made and published it, its platforms, and the
# stores and sites IGDB links it to.
_GAME_FIELDS = ",".join((
    "id", "name", "summary", "url", "genres", "first_release_date",
    "involved_companies.company.name", "involved_companies.developer", "involved_companies.publisher",
    "platforms.name",
    "external_games.uid", "external_games.url", "external_games.name", "external_games.external_game_source",
    "websites.url", "websites.type",
))

# IGDB's ids for Steam, as an external game source and as a website type, and for a game's
# official site.
STEAM_SOURCE = 1
STEAM_WEBSITE = 13
OFFICIAL_WEBSITE = 1

_STEAM_APP_URL = re.compile(r"store\.steampowered\.com/app/(\d+)")


def release_date_of(game: dict) -> date | None:
    """A game's first release date from IGDB's Unix timestamp; None when it gives none.

    Counted from the epoch, since a game from before 1970 has a negative timestamp, which
    datetime.fromtimestamp can't take on Windows.
    """
    timestamp = game.get("first_release_date")
    if timestamp is None:
        return None
    return (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=timestamp)).date()


def _steam_app_in(url: str | None) -> int | None:
    match = _STEAM_APP_URL.search(url or "")
    return int(match.group(1)) if match else None


def steam_app_id_of(game: dict) -> int | None:
    """The game's app on Steam: the store page IGDB lists as its Steam website; without one, its
    external game on Steam with the game's own name, then the earliest of them, the lowest id;
    last, any of its websites that is a Steam store page. A game sold as several apps lists its
    main one as the website: Street Fighter 6, not "Street Fighter 6 - Open Beta"."""
    websites = game.get("websites") or []
    listed = [_steam_app_in(site.get("url")) for site in websites if site.get("type") == STEAM_WEBSITE]
    listed = [app for app in listed if app]
    if listed:
        return min(listed)

    name = (game.get("name") or "").casefold()
    external = []
    for one in game.get("external_games") or []:
        if one.get("external_game_source") != STEAM_SOURCE:
            continue
        uid = str(one.get("uid") or "")
        app = int(uid) if uid.isdigit() else _steam_app_in(one.get("url"))
        if app:
            # Its own name first, then the lowest id.
            external.append(((one.get("name") or "").casefold() != name, app))
    if external:
        return min(external)[1]

    other = [app for app in (_steam_app_in(site.get("url")) for site in websites) if app]
    return min(other) if other else None


def companies_of(game: dict, role: str) -> list[str]:
    """The names of the companies IGDB credits with a role, "developer" or "publisher", in the
    order they were added to it; porting and supporting studios aren't counted."""
    involved = sorted(game.get("involved_companies") or [], key=lambda one: one.get("id", 0))
    names = []
    for one in involved:
        name = ((one.get("company") or {}).get("name") or "").strip()[:255]
        if one.get(role) and name and name not in names:
            names.append(name)
    return names


def platforms_of(game: dict) -> list[str]:
    """The platforms it came out on, by IGDB's names, alphabetically: "Mac", "Nintendo Switch",
    "PC (Microsoft Windows)"."""
    names = {(one.get("name") or "").strip()[:64] for one in game.get("platforms") or []}
    return sorted(names - {""}, key=str.casefold)


def official_site_of(game: dict) -> str:
    """Its official website, the first IGDB lists; empty when it lists none, and when the one it
    lists is the Steam store page, which the pages link to anyway."""
    sites = sorted(
        (site for site in game.get("websites") or [] if site.get("type") == OFFICIAL_WEBSITE),
        key=lambda site: site.get("id", 0),
    )
    for site in sites:
        url = (site.get("url") or "").strip()
        if url.startswith(("https://", "http://")) and len(url) <= 1024 and not _steam_app_in(url):
            return url
    return ""


class GameFacts(NamedTuple):
    """What a game page says about the game itself, from its IGDB record."""

    developers: list[str]
    publishers: list[str]
    platforms: list[str]
    steam_app_id: int | None
    website_url: str


def facts_of(game: dict) -> GameFacts:
    return GameFacts(
        developers=companies_of(game, "developer"),
        publishers=companies_of(game, "publisher"),
        platforms=platforms_of(game),
        steam_app_id=steam_app_id_of(game),
        website_url=official_site_of(game),
    )


class IgdbApiClient(TwitchApiBaseClient):
    """Client for the IGDB API.

    Note: IGDB uses Apicalypse (POST with a text body) rather than REST query
    params. Implementations of methods below should use ``self._request`` with
    ``content=<query>`` and ``headers={"Content-Type": "text/plain"}``.
    """

    def get_genres(self, limit=500, offset=0):
        query = f"fields *; limit {limit}; offset {offset};"
        resp = self._request(
            "POST",
            f"{_IGDB_API_URL}/genres/",
            content=query,
            headers=_APICALYPSE_HEADERS,
        )
        return resp.json()

    def get_games_by_ids(self, ids):
        """Fetches game metadata for a batch of host game ids: _GAME_FIELDS, which facts_of reads.

        IGDB caps `where id = (...)` queries at 500 ids per request; the caller
        must chunk accordingly.
        """
        if not ids:
            return []
        ids_list = ",".join(str(i) for i in ids)
        query = (
            f"fields {_GAME_FIELDS};"
            f" where id = ({ids_list});"
            f" limit {len(ids)};"
        )
        resp = self._request(
            "POST",
            f"{_IGDB_API_URL}/games/",
            content=query,
            headers=_APICALYPSE_HEADERS,
        )
        return resp.json()
