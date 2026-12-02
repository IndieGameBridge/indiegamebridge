import logging

from django.core.management.base import CommandError
from django.db import connection, transaction
from django.utils import timezone

from core.utils.igdb_api_client import IgdbApiClient, release_date_of
from apps.fetch.igdb_facts import FACT_FIELDS, IGDB_BATCH_SIZE, due_for_facts, read_facts, set_facts
from apps.jobs.recording import RecordedCommand
from apps.streams.models import Game, GameGenre

logger = logging.getLogger(__name__)

# At most this many games' facts are read again in one run, a few requests: an hourly run
# keeps every game's facts younger than FACTS_MAX_AGE with room to spare.
FACTS_REFRESH_LIMIT = 1000


class Command(RecordedCommand):
    help = (
        "Enriches `isgame` Game rows with IGDB metadata (summary, url, release date, genres, and the"
        " facts the game pages show: developers, publishers, platforms, Steam app and official site)."
        " A Game is treated as unenriched if its `genres` M2M is empty AND it"
        " has been categorized as `isgame` by the categorize_games command."
        " IGDB lookup uses the `igdb_game_id` field, which Helix populated"
        " during categorization. Then it reads again the facts of games whose facts are 30 days old."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Maximum number of unenriched games to process this run."
                " Default: drain all unenriched games.",
        )

    def handle(self, *args, **options):
        limit = options.get("limit")

        unenriched_qs = (
            Game.objects.filter(
                category=Game.Category.ISGAME,
                genres__isnull=True,
            ).order_by("id")
        )
        if limit:
            unenriched_qs = unenriched_qs[:limit]

        unenriched = list(unenriched_qs)
        if unenriched:
            self.stdout.write(f"Enriching {len(unenriched)} games...")
        else:
            self.stdout.write("No unenriched games to process.")

        # Cache existing genres in process memory so per-game genre lookups
        # during enrichment hit the dict rather than the database.
        genres_by_host_id = {g.host_genre_id: g for g in GameGenre.objects.all()}

        try:
            with IgdbApiClient() as client:
                processed = 0
                for chunk in self._chunked(unenriched, IGDB_BATCH_SIZE):
                    self._enrich_chunk(client, chunk, genres_by_host_id)
                    processed += len(chunk)
                    self.stdout.write(f"  ...processed {processed}/{len(unenriched)}")
                if unenriched:
                    self.stdout.write(self.style.SUCCESS(f"Enrichment finished. Processed: {processed}"))

                now = timezone.now()
                due = list(due_for_facts(now)[:FACTS_REFRESH_LIMIT])
                facts_read, facts_missing = read_facts(client, due, now)
        except Exception as e:
            raise CommandError(f"Enrichment failed: {e}")

        self.count(facts_read=facts_read, facts_missing=facts_missing)
        self.stdout.write(f"Facts read again: {facts_read:,} games; {facts_missing:,} no longer on IGDB.")

    @staticmethod
    def _chunked(seq, n):
        for i in range(0, len(seq), n):
            yield seq[i:i + n]

    def _enrich_chunk(self, client, chunk, genres_by_host_id):
        chunk_ids = [g.igdb_game_id for g in chunk]
        response = client.get_games_by_ids(chunk_ids)
        response_by_id = {item["id"]: item for item in response}

        # If the response references any genre id we haven't stored yet, refresh
        # the genre table once for the whole chunk before linking.
        unknown_genre_ids = {
            gid
            for item in response
            for gid in item.get("genres", [])
            if gid not in genres_by_host_id
        }
        if unknown_genre_ids:
            self._refresh_genres(client, genres_by_host_id)

        games_to_update = []
        through_links = []
        through_model = Game.genres.through
        now = timezone.now()

        for game in chunk:
            payload = response_by_id.get(game.igdb_game_id)
            if not payload:
                # IGDB has no record for this id; row stays unenriched and will be
                # retried on the next run. Acceptable for now.
                continue
            # Twitch's name stays: it tells apart what one IGDB entry can't, like
            # "Pokemon X/Y" or "God Of War (2005)". IGDB only fills a missing one.
            game.host_name = game.host_name or (payload.get("name") or "")[:255]
            game.host_summary = payload.get("summary") or ""
            game.host_url = (payload.get("url") or "")[:1024]
            game.release_date = release_date_of(payload)
            set_facts(game, payload, now)
            games_to_update.append(game)

            for gid in payload.get("genres") or []:
                genre = genres_by_host_id.get(gid)
                if genre is not None:
                    through_links.append(through_model(game_id=game.id, gamegenre_id=genre.id))

        streams_updated = 0
        with transaction.atomic():
            if games_to_update:
                Game.objects.bulk_update(
                    games_to_update,
                    ["host_name", "host_summary", "host_url", "release_date", *FACT_FIELDS],
                    batch_size=500,
                )
            if through_links:
                through_model.objects.bulk_create(
                    through_links,
                    batch_size=1000,
                    ignore_conflicts=True,
                )
                # The just-linked genres are now reachable from any approved Stream
                # whose host_game_ids reference one of these games. Recompute the
                # denormalized Stream.genre_ids for that affected slice so the home
                # page (and future search) can filter by genre_ids directly.
                streams_updated = self._refresh_stream_genre_ids(
                    [g.host_game_id for g in games_to_update]
                )
        self.count(
            enriched=len(games_to_update),
            not_found=len(chunk) - len(games_to_update),
            streams_updated=streams_updated,
        )

    @staticmethod
    def _refresh_stream_genre_ids(enriched_host_game_ids):
        """Recomputes Stream.genre_ids for approved streams whose host_game_ids
        overlap the just-enriched games, and returns how many streams it changed.

        Expressed as a single UPDATE ... FROM (SELECT ... GROUP BY) so Postgres
        does the per-stream aggregation server-side. The WHERE clause uses the
        GIN index on host_game_ids to narrow the row set before joining through
        the Game / GameGenre tables.
        """
        if not enriched_host_game_ids:
            return 0
        with connection.cursor() as cur:
            cur.execute(
                """
                UPDATE streams_stream s
                SET genre_ids = sub.ids
                FROM (
                    SELECT s2.id AS stream_id,
                           array_agg(DISTINCT gg.host_genre_id ORDER BY gg.host_genre_id) AS ids
                    FROM streams_stream s2
                    JOIN streams_game g ON g.host_game_id = ANY(s2.host_game_ids)
                    JOIN streams_game_genres link ON link.game_id = g.id
                    JOIN streams_gamegenre gg ON gg.id = link.gamegenre_id
                    WHERE s2.status = 'approved'
                      AND s2.host_game_ids && %s::bigint[]
                    GROUP BY s2.id
                ) sub
                WHERE s.id = sub.stream_id
                  AND s.genre_ids IS DISTINCT FROM sub.ids;
                """,
                [list(enriched_host_game_ids)],
            )
            return cur.rowcount

    def _refresh_genres(self, client, genres_by_host_id):
        """Pulls the full genre list from IGDB and inserts any new rows.

        Mutates `genres_by_host_id` in place so the caller picks up the new rows.
        """
        all_genres = client.get_genres(limit=500)
        new_rows = [
            GameGenre(
                host_genre_id=item["id"],
                host_name=(item.get("name") or "")[:64],
                slug=(item.get("slug") or "")[:64],
                host_url=(item.get("url") or "")[:1024],
            )
            for item in all_genres
            if item["id"] not in genres_by_host_id
        ]
        if new_rows:
            GameGenre.objects.bulk_create(new_rows, ignore_conflicts=True)
            inserted_ids = [r.host_genre_id for r in new_rows]
            for genre in GameGenre.objects.filter(host_genre_id__in=inserted_ids):
                genres_by_host_id[genre.host_genre_id] = genre
