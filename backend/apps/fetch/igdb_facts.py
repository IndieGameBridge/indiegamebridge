"""A game's facts from IGDB, as the game pages show them: its developers, publishers, platforms,
Steam app and official site. enrich_igdb_games reads them for each new game and reads them again
once they're FACTS_MAX_AGE old; backfill_game_facts reads them for every game at once."""

from datetime import timedelta

from django.db.models import F, Q

from apps.streams.models import Game
from core.utils.igdb_api_client import facts_of

# IGDB caps `where id = (...)` lists at 500 entries per request.
IGDB_BATCH_SIZE = 500

# A game can come to Steam, or to another platform, long after its release: its facts are read
# again once they're this old.
FACTS_MAX_AGE = timedelta(days=30)

FACT_FIELDS = ["developers", "publishers", "platforms", "steam_app_id", "website_url", "facts_read_at"]


def set_facts(game: Game, payload: dict, now) -> None:
    """Fill a game's facts from its IGDB record, unsaved."""
    facts = facts_of(payload)
    game.developers = facts.developers
    game.publishers = facts.publishers
    game.platforms = facts.platforms
    game.steam_app_id = facts.steam_app_id
    game.website_url = facts.website_url
    game.facts_read_at = now


def due_for_facts(now):
    """The games whose facts were never read, then those FACTS_MAX_AGE old, the oldest first."""
    return (
        Game.objects
        .filter(category=Game.Category.ISGAME)
        .exclude(igdb_game_id=0)
        .filter(Q(facts_read_at__isnull=True) | Q(facts_read_at__lt=now - FACTS_MAX_AGE))
        .order_by(F("facts_read_at").asc(nulls_first=True), "id")
    )


def read_facts(client, games: list[Game], now) -> tuple[int, int]:
    """Read the games' facts from IGDB, IGDB_BATCH_SIZE at a time, and save them. A game IGDB no
    longer has keeps the facts it had, and isn't asked about again until they're due.

    Returns (games read, games IGDB has no record of)."""
    read = missing = 0
    for start in range(0, len(games), IGDB_BATCH_SIZE):
        chunk = games[start:start + IGDB_BATCH_SIZE]
        found = {item["id"]: item for item in client.get_games_by_ids([game.igdb_game_id for game in chunk])}
        for game in chunk:
            payload = found.get(game.igdb_game_id)
            if payload is None:
                missing += 1
                game.facts_read_at = now
            else:
                read += 1
                set_facts(game, payload, now)
        Game.objects.bulk_update(chunk, FACT_FIELDS, batch_size=IGDB_BATCH_SIZE)
    return read, missing
