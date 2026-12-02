from django.core.management.base import BaseCommand
from django.db.models import F
from django.utils import timezone

from apps.fetch.igdb_facts import IGDB_BATCH_SIZE, read_facts
from apps.streams.models import Game
from core.utils.igdb_api_client import IgdbApiClient


class Command(BaseCommand):
    help = (
        "One-shot backfill: reads from IGDB the facts the game pages show - developers, publishers,"
        " platforms, Steam app and official site - for every `isgame` game with an IGDB id whose facts"
        " were never read, the games with pages first, the most streamed of them first. Intended to"
        " run once after the migration that added the fields; from then on enrich_igdb_games reads"
        " them for new games and reads them again as they age. Safe to re-run or stop: a game read"
        " isn't asked for again."
    )

    def handle(self, *args, **options):
        unread = Game.objects.filter(category=Game.Category.ISGAME, facts_read_at__isnull=True).exclude(igdb_game_id=0)
        games = list(unread.order_by(F("page__streamers").desc(nulls_last=True), "id"))
        with_pages = unread.filter(page__isnull=False).count()
        self.stdout.write(f"Reading the facts of {len(games):,} games from IGDB, {with_pages:,} with pages first...")

        read = missing = 0
        with IgdbApiClient() as client:
            for start in range(0, len(games), IGDB_BATCH_SIZE):
                chunk = games[start:start + IGDB_BATCH_SIZE]
                chunk_read, chunk_missing = read_facts(client, chunk, timezone.now())
                read += chunk_read
                missing += chunk_missing
                self.stdout.write(f"  ...processed {start + len(chunk):,}/{len(games):,}")

        on_steam = Game.objects.filter(page__isnull=False, steam_app_id__isnull=False).count()
        self.stdout.write(self.style.SUCCESS(
            f"Read the facts of {read:,} games; IGDB has no record of {missing:,}."
            f" {on_steam:,} games with pages have a Steam app."
        ))
