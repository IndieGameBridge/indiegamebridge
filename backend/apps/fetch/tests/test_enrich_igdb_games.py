"""Tests for the enrich_igdb_games management command (IGDB enrichment).

The command pulls Game rows that are categorized as `isgame` AND have no
genres linked yet, queries IGDB by `igdb_game_id`, and fills in summary/url,
a missing name, plus M2M genres. Games with other categories (`new`, `isnongame`) must
not be touched by this command.

Covers:
- Filter is "category=isgame AND genres empty" — other categories skipped.
- Game returned by IGDB gets fields filled and genre links created.
- A name Twitch already gave stays, whatever IGDB calls the game.
- Game NOT returned by IGDB stays unenriched and remains a candidate next run.
- Unknown genre id in the IGDB response triggers a single genre-table refresh,
  and the new genre is then linked to the game.
- --limit caps how many games are processed in a run.
"""

from datetime import date, datetime, timedelta, timezone as dt_timezone
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.streams.models import Game, GameGenre, Stream, StreamerProfile


def _patch_igdb_client(get_games_by_ids_response=None, get_genres_response=None):
    """Patches IgdbApiClient so the command sees a mock context manager.

    Returns (patcher, instance). Caller is responsible for `patcher.stop()`.
    """
    patcher = mock.patch(
        "apps.fetch.management.commands.enrich_igdb_games.IgdbApiClient"
    )
    mock_cls = patcher.start()
    instance = mock_cls.return_value
    instance.__enter__.return_value = instance
    instance.__exit__.return_value = False
    instance.get_games_by_ids.return_value = get_games_by_ids_response or []
    instance.get_genres.return_value = get_genres_response or []
    return patcher, instance


def _make_genre(host_genre_id=32, name="Indie", slug="indie", url="https://igdb/genre/indie"):
    return GameGenre.objects.create(
        host_genre_id=host_genre_id, host_name=name, slug=slug, host_url=url,
    )


def _make_isgame(host_game_id, igdb_game_id):
    """Helper: a game that's been categorized as isgame and is ready for IGDB enrichment."""
    return Game.objects.create(
        host_game_id=host_game_id,
        igdb_game_id=igdb_game_id,
        category=Game.Category.ISGAME,
    )


class EnrichIgdbGamesTests(TestCase):
    def test_already_enriched_isgame_skips_igdb_call(self):
        """An `isgame` Game with at least one linked genre, and facts read lately, is treated as
        enriched and must not trigger an IGDB request."""
        genre = _make_genre()
        game = _make_isgame(host_game_id=100, igdb_game_id=12345)
        game.genres.add(genre)
        Game.objects.filter(pk=game.pk).update(facts_read_at=timezone.now() - timedelta(days=29))

        patcher, instance = _patch_igdb_client()
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        instance.get_games_by_ids.assert_not_called()
        instance.get_genres.assert_not_called()

    def test_new_category_games_are_not_enriched(self):
        """`category='new'` games haven't been categorized yet and must not
        be sent to IGDB."""
        _make_genre()
        Game.objects.create(host_game_id=100)  # default category=NEW

        patcher, instance = _patch_igdb_client()
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        instance.get_games_by_ids.assert_not_called()

    def test_isnongame_category_is_not_enriched(self):
        """`isnongame` rows represent non-game Helix categories and must be
        excluded from IGDB enrichment entirely."""
        _make_genre()
        Game.objects.create(
            host_game_id=509658,
            host_name="Just Chatting",
            category=Game.Category.ISNONGAME,
        )

        patcher, instance = _patch_igdb_client()
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        instance.get_games_by_ids.assert_not_called()

    def test_unenriched_isgame_is_filled_and_linked_to_known_genre(self):
        _make_genre(host_genre_id=32)
        game = _make_isgame(host_game_id=100, igdb_game_id=12345)

        # IGDB response is keyed on igdb_game_id, not host_game_id.
        response = [{
            "id": 12345,
            "name": "Some Indie Game",
            "summary": "A short summary.",
            "url": "https://igdb/game/some-indie-game",
            "genres": [32],
        }]
        patcher, _ = _patch_igdb_client(get_games_by_ids_response=response)
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        game.refresh_from_db()
        self.assertEqual(game.host_name, "Some Indie Game")
        self.assertEqual(game.host_summary, "A short summary.")
        self.assertEqual(game.host_url, "https://igdb/game/some-indie-game")
        self.assertEqual(
            list(game.genres.values_list("host_genre_id", flat=True)),
            [32],
        )

    def test_twitch_name_stays_when_igdb_calls_the_game_something_else(self):
        """Twitch's name can say more than the IGDB entry's, like a year or both
        games of a pair, so enrichment keeps it and only fills a missing one."""
        _make_genre(host_genre_id=32)
        game = Game.objects.create(
            host_game_id=100,
            igdb_game_id=12345,
            host_name="Pokemon X/Y",
            category=Game.Category.ISGAME,
        )

        response = [{
            "id": 12345,
            "name": "Pokemon X",
            "summary": "",
            "url": "",
            "genres": [32],
        }]
        patcher, _ = _patch_igdb_client(get_games_by_ids_response=response)
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        game.refresh_from_db()
        self.assertEqual(game.host_name, "Pokemon X/Y")

    def test_stores_the_first_release_date(self):
        _make_genre(host_genre_id=32)
        game = _make_isgame(host_game_id=100, igdb_game_id=12345)

        response = [{
            "id": 12345,
            "name": "G",
            "summary": "",
            "url": "",
            "first_release_date": 1767225600,
            "genres": [32],
        }]
        patcher, _ = _patch_igdb_client(get_games_by_ids_response=response)
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        game.refresh_from_db()
        self.assertEqual(game.release_date, date(2026, 1, 1))

    def test_igdb_lookup_uses_igdb_game_id_not_host_game_id(self):
        """Regression guard: the chunk ids sent to IGDB must be the
        `igdb_game_id` values, never the Twitch `host_game_id`."""
        _make_genre(host_genre_id=32)
        _make_isgame(host_game_id=100, igdb_game_id=12345)
        _make_isgame(host_game_id=200, igdb_game_id=67890)

        patcher, instance = _patch_igdb_client(get_games_by_ids_response=[])
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        called_ids = instance.get_games_by_ids.call_args.args[0]
        self.assertEqual(sorted(called_ids), [12345, 67890])

    def test_game_with_multiple_genres_links_all_of_them(self):
        _make_genre(host_genre_id=32, name="Indie", slug="indie")
        _make_genre(host_genre_id=31, name="Adventure", slug="adventure", url="u")
        game = _make_isgame(host_game_id=100, igdb_game_id=12345)

        response = [{
            "id": 12345,
            "name": "G",
            "summary": "",
            "url": "",
            "genres": [32, 31],
        }]
        patcher, _ = _patch_igdb_client(get_games_by_ids_response=response)
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        linked = sorted(game.genres.values_list("host_genre_id", flat=True))
        self.assertEqual(linked, [31, 32])

    def test_game_missing_from_response_stays_unenriched(self):
        """If IGDB returns no row for an igdb id, that Game stays untouched
        so it gets retried next run."""
        _make_genre(host_genre_id=32)
        present = _make_isgame(host_game_id=100, igdb_game_id=12345)
        absent = _make_isgame(host_game_id=200, igdb_game_id=99999)

        response = [{
            "id": 12345,
            "name": "Present",
            "summary": "ok",
            "url": "u",
            "genres": [32],
        }]
        patcher, _ = _patch_igdb_client(get_games_by_ids_response=response)
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        present.refresh_from_db()
        self.assertEqual(present.host_name, "Present")

        absent.refresh_from_db()
        # host_name from categorize stays empty here since we never set it
        self.assertEqual(absent.host_summary, "")
        self.assertEqual(absent.host_url, "")
        self.assertEqual(absent.genres.count(), 0)

    def test_unknown_genre_in_response_triggers_one_refresh(self):
        """An IGDB response referencing a genre id we don't have should pull
        the full genre list once and link the new row afterwards."""
        self.assertEqual(GameGenre.objects.count(), 0)
        game = _make_isgame(host_game_id=100, igdb_game_id=12345)

        games_response = [{
            "id": 12345,
            "name": "G",
            "summary": "",
            "url": "",
            "genres": [32],
        }]
        genres_response = [{
            "id": 32,
            "name": "Indie",
            "slug": "indie",
            "url": "https://igdb/genre/indie",
        }]
        patcher, instance = _patch_igdb_client(
            get_games_by_ids_response=games_response,
            get_genres_response=genres_response,
        )
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        instance.get_genres.assert_called_once()
        self.assertEqual(GameGenre.objects.count(), 1)

        game.refresh_from_db()
        self.assertEqual(
            list(game.genres.values_list("host_genre_id", flat=True)),
            [32],
        )

    def test_limit_caps_work_per_run(self):
        """--limit 3 over 10 unenriched isgame games processes exactly 3."""
        _make_genre(host_genre_id=32)
        Game.objects.bulk_create([
            Game(
                host_game_id=i,
                igdb_game_id=10000 + i,
                category=Game.Category.ISGAME,
            )
            for i in range(1, 11)
        ])

        def fake_response(ids):
            return [{
                "id": gid,
                "name": f"G{gid}",
                "summary": "",
                "url": "",
                "genres": [32],
            } for gid in ids]

        patcher = mock.patch(
            "apps.fetch.management.commands.enrich_igdb_games.IgdbApiClient"
        )
        mock_cls = patcher.start()
        instance = mock_cls.return_value
        instance.__enter__.return_value = instance
        instance.__exit__.return_value = False
        instance.get_games_by_ids.side_effect = fake_response
        try:
            call_command("enrich_igdb_games", "--limit", "3", stdout=mock.Mock())
        finally:
            patcher.stop()

        # The first request enriches; the one after reads the facts of the games left for later,
        # which stay unenriched.
        called_ids = instance.get_games_by_ids.call_args_list[0].args[0]
        self.assertEqual(len(called_ids), 3)
        self.assertEqual(Game.objects.exclude(host_name="").count(), 3)

    def test_enrichment_refreshes_genre_ids_only_for_approved_streams_referencing_enriched_games(self):
        """When enrich_igdb_games links genres to a Game, the denormalized
        Stream.genre_ids must be recomputed - but only for APPROVED streams
        whose host_game_ids actually reference one of the just-enriched games.
        Streams in other statuses or with no host_game_ids overlap must stay
        untouched.
        """
        profile = StreamerProfile.objects.create(
            host=StreamerProfile.Host.TWITCH,
            host_user_id=2001,
            host_login="x",
            host_display_name="X",
        )

        def make_stream(host_stream_id, status, host_game_ids):
            return Stream.objects.create(
                streamer_profile=profile,
                host_stream_id=host_stream_id,
                status=status,
                language="en",
                started_at=datetime(2025, 1, 1, tzinfo=dt_timezone.utc),
                finished_at=timezone.now() - timedelta(days=1),
                host_game_ids=host_game_ids,
            )

        _make_genre(host_genre_id=31, name="Adventure", slug="adv")
        _make_genre(host_genre_id=32, name="Indie", slug="indie")
        # An extra genre that's NOT in the IGDB response - must not leak into
        # genre_ids for any stream.
        _make_genre(host_genre_id=99, name="Other", slug="other")

        _make_isgame(host_game_id=100, igdb_game_id=12345)

        approved_match = make_stream(1, Stream.Status.APPROVED, [100])
        offline_match = make_stream(2, Stream.Status.OFFLINE, [100])  # wrong status
        approved_no_overlap = make_stream(3, Stream.Status.APPROVED, [999])  # no overlap

        response = [{
            "id": 12345,
            "name": "G",
            "summary": "",
            "url": "",
            # IGDB order is intentionally reversed - the stored array must come
            # out sorted by host_genre_id thanks to ORDER BY in array_agg.
            "genres": [32, 31],
        }]
        patcher, _ = _patch_igdb_client(get_games_by_ids_response=response)
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        approved_match.refresh_from_db()
        offline_match.refresh_from_db()
        approved_no_overlap.refresh_from_db()

        self.assertEqual(approved_match.genre_ids, [31, 32])
        self.assertEqual(offline_match.genre_ids, [])
        self.assertEqual(approved_no_overlap.genre_ids, [])

    def test_field_truncation_protects_against_oversized_igdb_strings(self):
        """name/url get clipped to model max_lengths to avoid raising on the
        rare oversized IGDB value."""
        _make_genre(host_genre_id=32)
        game = _make_isgame(host_game_id=100, igdb_game_id=12345)

        response = [{
            "id": 12345,
            "name": "X" * 1000,
            "summary": "fine",
            "url": "https://igdb/" + ("y" * 2000),
            "genres": [32],
        }]
        patcher, _ = _patch_igdb_client(get_games_by_ids_response=response)
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        game.refresh_from_db()
        self.assertEqual(len(game.host_name), 255)
        self.assertEqual(len(game.host_url), 1024)


# An IGDB record with the facts the game pages show, as get_games_by_ids returns it.
def _record_with_facts(igdb_id, name="Stardew Valley"):
    return {
        "id": igdb_id,
        "name": name,
        "summary": "",
        "url": "https://www.igdb.com/games/stardew-valley",
        "genres": [32],
        "involved_companies": [
            {"id": 3, "company": {"name": "Chucklefish Games"}, "developer": False, "publisher": True},
            {"id": 1, "company": {"name": "ConcernedApe"}, "developer": True, "publisher": True},
            {"id": 2, "company": {"name": "Sickhead Games"}, "developer": False, "publisher": False, "porting": True},
        ],
        "platforms": [{"name": "Nintendo Switch"}, {"name": "Mac"}, {"name": "PC (Microsoft Windows)"}],
        "external_games": [{"uid": "413150", "url": "https://store.steampowered.com/app/413150", "external_game_source": 1}],
        "websites": [
            {"id": 9, "type": 13, "url": "https://store.steampowered.com/app/413150"},
            {"id": 7, "type": 1, "url": "http://www.stardewvalley.net"},
        ],
    }


class GameFactsTests(TestCase):
    """The facts the game pages show: read with the rest for a new game, read again once they're
    30 days old, and kept when IGDB loses the game."""

    def test_a_new_game_gets_its_facts(self):
        _make_genre(host_genre_id=32)
        game = _make_isgame(host_game_id=100, igdb_game_id=17000)

        patcher, _ = _patch_igdb_client(get_games_by_ids_response=[_record_with_facts(17000)])
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        game.refresh_from_db()
        self.assertEqual(game.developers, ["ConcernedApe"])
        self.assertEqual(game.publishers, ["ConcernedApe", "Chucklefish Games"])
        self.assertEqual(game.platforms, ["Mac", "Nintendo Switch", "PC (Microsoft Windows)"])
        self.assertEqual(game.steam_app_id, 413150)
        self.assertEqual(game.website_url, "http://www.stardewvalley.net")
        self.assertIsNotNone(game.facts_read_at)

    def test_facts_are_read_again_once_30_days_old(self):
        genre = _make_genre(host_genre_id=32)
        old = _make_isgame(host_game_id=100, igdb_game_id=17000)
        recent = _make_isgame(host_game_id=101, igdb_game_id=17001)
        for game in (old, recent):
            game.genres.add(genre)
        Game.objects.filter(pk=old.pk).update(facts_read_at=timezone.now() - timedelta(days=31), steam_app_id=1)
        Game.objects.filter(pk=recent.pk).update(facts_read_at=timezone.now() - timedelta(days=29))

        patcher, instance = _patch_igdb_client(get_games_by_ids_response=[_record_with_facts(17000)])
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        instance.get_games_by_ids.assert_called_once_with([17000])
        old.refresh_from_db()
        self.assertEqual(old.steam_app_id, 413150)
        self.assertEqual(Game.objects.get(pk=recent.pk).steam_app_id, None)
        from apps.jobs.models import JobRun
        self.assertEqual(JobRun.objects.get(job="enrich_igdb_games").counts, {"facts_read": 1, "facts_missing": 0})

    def test_a_game_igdb_lost_keeps_its_facts_till_they_are_due_again(self):
        genre = _make_genre(host_genre_id=32)
        game = _make_isgame(host_game_id=100, igdb_game_id=17000)
        game.genres.add(genre)
        Game.objects.filter(pk=game.pk).update(
            facts_read_at=timezone.now() - timedelta(days=40), steam_app_id=413150, developers=["ConcernedApe"],
        )

        patcher, _ = _patch_igdb_client(get_games_by_ids_response=[])
        try:
            call_command("enrich_igdb_games", stdout=mock.Mock())
        finally:
            patcher.stop()

        game.refresh_from_db()
        self.assertEqual((game.steam_app_id, game.developers), (413150, ["ConcernedApe"]))
        self.assertGreater(game.facts_read_at, timezone.now() - timedelta(minutes=1))


class BackfillGameFactsTests(TestCase):
    def test_reads_the_games_never_read_the_pages_first(self):
        from apps.streams.models import GamePage

        quiet = _make_isgame(host_game_id=100, igdb_game_id=1)
        busy = _make_isgame(host_game_id=101, igdb_game_id=2)
        busier = _make_isgame(host_game_id=102, igdb_game_id=3)
        done = _make_isgame(host_game_id=103, igdb_game_id=4)
        Game.objects.filter(pk=done.pk).update(facts_read_at=timezone.now() - timedelta(days=90))
        GamePage.objects.create(game=busy, slug="busy", streamers=20)
        GamePage.objects.create(game=busier, slug="busier", streamers=50)

        patcher = mock.patch("apps.fetch.management.commands.backfill_game_facts.IgdbApiClient")
        client = patcher.start().return_value.__enter__.return_value
        client.get_games_by_ids.side_effect = lambda ids: [_record_with_facts(igdb_id) for igdb_id in ids]
        try:
            call_command("backfill_game_facts", stdout=mock.Mock())
        finally:
            patcher.stop()

        client.get_games_by_ids.assert_called_once_with([3, 2, 1])
        self.assertEqual(Game.objects.filter(steam_app_id=413150).count(), 3)
        quiet.refresh_from_db()
        self.assertIsNotNone(quiet.facts_read_at)
        self.assertIsNone(Game.objects.get(pk=done.pk).steam_app_id)
