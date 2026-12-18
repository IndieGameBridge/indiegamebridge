"""Rebuild the under-streamed games: for each page language and evening window, the games many
people play on Steam and few stream on Twitch (the rules are in apps.streams.under_streamed).

rebuild_game_stats runs it when it has rebuilt the hours it reads, every 6 hours. It reads two
small tables, the Steam readings and the Games page's hours, and takes seconds, so it can also
run by hand at any time. The rows are replaced in one transaction, so a reader sees the old lists
or the new ones, never a mix.
"""

from django.core.management.base import CommandError
from django.db import transaction
from django.utils import timezone

from apps.jobs.recording import RecordedCommand
from apps.streams import under_streamed
from apps.streams.management.commands.rebuild_game_stats import GAME_STATS_CACHE_KEY
from apps.streams.models import JsonCache, UnderStreamedGame

BATCH_SIZE = 2000


class Command(RecordedCommand):
    help = (
        "Rank the under-streamed games: per page language and evening window, the games with the most Steam"
        " players per stream live in that language, over the last 14 days."
    )

    def handle(self, *args, **options):
        stats = JsonCache.objects.filter(key=GAME_STATS_CACHE_KEY).first()
        if stats is None:
            raise CommandError("The Games page's hours aren't built yet: run rebuild_game_stats first.")
        first_hour, last_hour = under_streamed.period(stats.content["newest_hour"])
        ranking = under_streamed.rank(first_hour, last_hour)

        rows = [
            UnderStreamedGame(
                game_id=listed.game_id,
                language=language,
                window=window,
                position=position,
                steam_app_id=listed.steam_app_id,
                steam_players=listed.steam_players,
                twitch_viewers=listed.twitch_viewers,
                streams_per_hour=listed.streams_per_hour,
                players_per_stream=listed.players_per_stream,
                indie=listed.indie,
            )
            for (language, window), entries in ranking.lists.items()
            for position, listed in enumerate(entries, start=1)
        ]
        with transaction.atomic():
            UnderStreamedGame.objects.all().delete()
            UnderStreamedGame.objects.bulk_create(rows, batch_size=BATCH_SIZE)
            JsonCache.objects.update_or_create(
                key=under_streamed.CACHE_KEY,
                defaults={"content": {
                    "from": under_streamed.hour_start(first_hour).isoformat(),
                    "to": under_streamed.hour_start(last_hour + 1).isoformat(),
                    "readings": ranking.readings,
                    "main_windows": ranking.main_windows,
                    "counted_at": timezone.now().isoformat(),
                }},
            )

        games = len({row.steam_app_id for row in rows})
        self.count(rows=len(rows), games=games)
        self.stdout.write(f"Ranked the under-streamed games: {games:,} games in {len(rows):,} rows.")
