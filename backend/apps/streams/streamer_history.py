"""The streamers' past months: each streamer's numbers in each past month, counted from the
month's archive file into StreamerMonthStats, for their profile pages.

archive_streams counts a month once, right after its game history. Unlike the game history,
a month never needs counting again: an opt-out deletes the streamer's rows with their profile,
and a file's rewrite only takes out the streams of those same streamers. Nor do the page
languages matter, as a profile shows every language collected.

The numbers count as the search does: approved streams, in the languages collected; hours add
up their lengths, average viewers is the mean of their own averages, and peak viewers the most
any of them had. The days streamed are the days of the month a stream started on, a stream that
started in the month before counting on the 1st. The main games are the categories streamed
longest, each stream's time split between its categories by its snapshots, as the profile's
4-week game chart splits it.

The file is read a row group at a time, on one thread, and each group is summed before the next
is read. A month of about 8 million streams takes about 0.6 GB at its peak.
"""

from datetime import date

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from django.core.management.base import CommandError
from django.db import transaction
from django.utils import timezone

from apps.streams.archive import file_problem, files_dir, lean_arrow
from apps.streams.languages import LANGUAGE_NAMES
from apps.streams.models import Game, Stream, StreamerMonthStats, StreamerProfile

# One int64 key packs a streamer's profile id, in the highest bits, with one of: the day of
# the month (DAY_BITS), the language's place in LANGUAGE_NAMES (LANGUAGE_BITS), or the
# category's place among the games (GAME_BITS).
STREAMER_BITS = 32
DAY_BITS = 5
LANGUAGE_BITS = 5
GAME_BITS = 63 - STREAMER_BITS

# The categories a month's row names, the longest streamed first.
MAIN_GAMES = 3

# The sums of this many row groups are folded into the month's running sums at a time:
# fewer folds, but more memory between them.
MERGE_EVERY = 16

COLUMNS = ["status", "language", "streamer_profile_id", "started_at", "duration", "max_viewers", "avg_viewers", "snapshots"]

# Rows written to StreamerMonthStats per INSERT.
WRITE_BATCH = 5000

_EPOCH = date(1970, 1, 1)


def needs_counting(archived_month) -> bool:
    """Whether a month's streamer months were never counted."""
    return archived_month.streamer_stats_computed_at is None


def count_month(archived_month) -> int:
    """Count a month's streamer months from its file into StreamerMonthStats, in place of the
    rows it had; returns how many rows it wrote."""
    label = f"{archived_month.month:%Y-%m}"
    path = files_dir() / archived_month.file_name
    problem = file_problem(archived_month, path)
    if problem:
        raise CommandError(f"{label}: {problem}; its streamer months were left as they were.")

    # Every category, Just Chatting and the like included, as the profile's game chart has them;
    # in the order they became known, which breaks a tie between two of them.
    host_ids = list(Game.objects.order_by("id").values_list("host_game_id", flat=True))
    if len(host_ids) >= 2 ** GAME_BITS or len(LANGUAGE_NAMES) >= 2 ** LANGUAGE_BITS:
        raise CommandError(f"{label}: the games or the languages don't fit the streamer months' keys.")

    with lean_arrow():
        months = _count(path, archived_month.month, pa.array(host_ids, pa.int64()))

    codes = list(LANGUAGE_NAMES)
    month = archived_month.month
    written = 0
    with transaction.atomic():
        StreamerMonthStats.objects.filter(month=month).delete()
        for batch in months.to_batches(max_chunksize=WRITE_BATCH) if months is not None else ():
            rows = batch.to_pylist()
            # A streamer who opted out since the file was written has no profile left to show them.
            kept = set(
                StreamerProfile.objects.filter(id__in=[row["streamer"] for row in rows]).values_list("id", flat=True)
            )
            created = StreamerMonthStats.objects.bulk_create(
                StreamerMonthStats(
                    streamer_profile_id=row["streamer"], month=month, language=codes[row["language"]],
                    streams=row["streams"], days=row["days"], seconds=row["seconds"],
                    avg_viewers=round(row["viewers"] / row["streams"]), peak_viewers=row["peak"],
                    game_ids=[host_ids[place] for place in row["games"] or ()],
                )
                for row in rows
                if row["streamer"] in kept
            )
            written += len(created)
        archived_month.streamer_stats_computed_at = timezone.now()
        archived_month.save(update_fields=["streamer_stats_computed_at"])
    return written


def _i64(values):
    return pc.cast(values, pa.int64())


def _f64(values):
    return pc.cast(values, pa.float64())


def _renamed(table, names):
    return table.rename_columns([names.get(name, name) for name in table.column_names])


def _fold_totals(parts):
    """Partial (streamer, streams, seconds, viewers, peak) rows added up per streamer."""
    table = pa.concat_tables(parts).group_by("streamer", use_threads=False).aggregate(
        [("streams", "sum"), ("seconds", "sum"), ("viewers", "sum"), ("peak", "max")])
    return _renamed(table, {"streams_sum": "streams", "seconds_sum": "seconds", "viewers_sum": "viewers", "peak_max": "peak"}) \
        .select(["streamer", "streams", "seconds", "viewers", "peak"])


def _fold_days(parts):
    """Each (streamer, day) key once. A group-by without sums, since pc.unique held three
    times the memory over a month's 7 million keys."""
    return pa.concat_tables(parts).group_by("key", use_threads=False).aggregate([])


def _fold_sums(column):
    def fold(parts):
        table = pa.concat_tables(parts).group_by("key", use_threads=False).aggregate([(column, "sum")])
        return _renamed(table, {f"{column}_sum": column}).select(["key", column])
    return fold


_FOLDS = {
    "totals": _fold_totals,
    "days": _fold_days,
    "languages": _fold_sums("streams"),
    "games": _fold_sums("seconds"),
}


def _count(path, month, host_ids):
    """The month's rows, one per streamer, as a table of streamer, streams, seconds, viewers (the
    streams' averages added up), peak, days, language (its place in LANGUAGE_NAMES) and games (the
    main games' places in host_ids); None when the file has no stream to count."""
    languages = pa.array(list(LANGUAGE_NAMES))
    first_day = (month - _EPOCH).days
    folded = dict.fromkeys(_FOLDS)
    pending = {name: [] for name in _FOLDS}
    with pq.ParquetFile(path) as source:
        for index in range(source.num_row_groups):
            group = source.read_row_group(index, columns=COLUMNS)
            group = group.filter(pc.and_(
                pc.equal(group["status"], Stream.Status.APPROVED.value),
                pc.is_in(group["language"], value_set=languages),
            )).combine_chunks()
            if not group.num_rows:
                continue
            if pc.max(group["streamer_profile_id"]).as_py() >= 2 ** STREAMER_BITS:
                raise CommandError(f"{path.name}: a streamer profile id doesn't fit the streamer months' keys.")
            for name, part in _sums(group, languages, first_day, host_ids).items():
                pending[name].append(part)
            if len(pending["totals"]) >= MERGE_EVERY:
                for name, fold in _FOLDS.items():
                    folded[name] = fold(([folded[name]] if folded[name] is not None else []) + pending[name])
                    pending[name] = []
    if folded["totals"] is None and not pending["totals"]:
        return None
    for name, fold in _FOLDS.items():
        folded[name] = fold(([folded[name]] if folded[name] is not None else []) + pending[name])
    del pending
    return _rows(folded)


def _sums(group, languages, first_day, host_ids) -> dict:
    """A row group's partial sums: per streamer, and per (streamer, day), (streamer, language)
    and (streamer, game) key."""
    streamer = _i64(group["streamer_profile_id"])
    totals = pa.table({
        "streamer": streamer, "seconds": _i64(group["duration"]),
        "viewers": _i64(group["avg_viewers"]), "peak": _i64(group["max_viewers"]),
    }).group_by("streamer", use_threads=False).aggregate(
        [("seconds", "count"), ("seconds", "sum"), ("viewers", "sum"), ("peak", "max")])
    totals = _renamed(totals, {"seconds_count": "streams", "seconds_sum": "seconds", "viewers_sum": "viewers", "peak_max": "peak"}) \
        .select(["streamer", "streams", "seconds", "viewers", "peak"])

    # The day of the month each stream started on, from 0; the month before counts as its 1st.
    started = pc.subtract(_i64(pc.cast(pc.cast(group["started_at"], pa.date32()), pa.int32())), first_day)
    day = pc.max_element_wise(started, 0)
    days = _fold_days([pa.table({"key": pc.bit_wise_or(pc.shift_left(streamer, DAY_BITS), day)})])

    language = _i64(pc.index_in(group["language"], value_set=languages))
    per_language = pa.table({"key": pc.bit_wise_or(pc.shift_left(streamer, LANGUAGE_BITS), language)}) \
        .group_by("key", use_threads=False).aggregate([("key", "count")])
    per_language = _renamed(per_language, {"key_count": "streams"}).select(["key", "streams"])

    # Each snapshot stands for an equal share of its stream's length, on the category it saw.
    snapshots = group["snapshots"].chunk(0)
    share = pc.divide(_f64(group["duration"]), _f64(pc.max_element_wise(pc.list_value_length(snapshots), 1)))
    parent = pc.list_parent_indices(snapshots)
    game = pc.index_in(pc.list_flatten(snapshots).field("g"), value_set=host_ids)
    known = pc.is_valid(game)
    parent, game = parent.filter(known), game.filter(known)
    per_game = pa.table({
        "key": pc.bit_wise_or(pc.shift_left(pc.take(streamer, parent), GAME_BITS), _i64(game)),
        "seconds": pc.take(share, parent),
    }).group_by("key", use_threads=False).aggregate([("seconds", "sum")])
    per_game = _renamed(per_game, {"seconds_sum": "seconds"}).select(["key", "seconds"])

    return {"totals": totals, "days": days, "languages": per_language, "games": per_game}


def _first_per_streamer(table, sort_keys, column, aggregation):
    """`aggregation` of `column` per streamer, over the rows in `sort_keys` order."""
    ordered = table.take(pc.sort_indices(table, sort_keys=sort_keys))
    result = ordered.group_by("streamer", use_threads=False).aggregate([(column, aggregation)])
    return result.select(["streamer", f"{column}_{aggregation}"])


def _rows(folded) -> pa.Table:
    """The month's sums put together: a row per streamer, in streamer order. Every streamer
    counted has days and a language; one whose snapshots saw no known category has no games."""
    keys = folded["days"]["key"]
    days = pa.table({"streamer": pc.shift_right(keys, DAY_BITS)}).group_by("streamer", use_threads=False) \
        .aggregate([("streamer", "count")])
    days = _renamed(days, {"streamer_count": "days"}).select(["streamer", "days"])

    keys, streams = folded["languages"]["key"], folded["languages"]["streams"]
    # The language with the most streams; on a tie, the one listed first.
    language = _first_per_streamer(
        pa.table({
            "streamer": pc.shift_right(keys, LANGUAGE_BITS),
            "language": pc.bit_wise_and(keys, 2 ** LANGUAGE_BITS - 1),
            "streams": streams,
        }),
        [("streamer", "ascending"), ("streams", "descending"), ("language", "ascending")],
        "language", "first",
    )
    language = _renamed(language, {"language_first": "language"})

    keys, seconds = folded["games"]["key"], folded["games"]["seconds"]
    # The longest streamed categories first; on a tie, the one known longest.
    games = _first_per_streamer(
        pa.table({
            "streamer": pc.shift_right(keys, GAME_BITS),
            "game": pc.bit_wise_and(keys, 2 ** GAME_BITS - 1),
            "seconds": seconds,
        }),
        [("streamer", "ascending"), ("seconds", "descending"), ("game", "ascending")],
        "game", "list",
    )
    games = pa.table({"streamer": games["streamer"], "games": pc.list_slice(games["game_list"], 0, MAIN_GAMES)})

    totals = folded["totals"].sort_by("streamer")
    streamer = totals["streamer"]

    def aligned(table, column):
        """The table's column in the totals' streamer order; null for a streamer it lacks."""
        return pc.take(table[column], pc.index_in(streamer, value_set=table["streamer"]))

    return totals.append_column("days", aligned(days, "days")) \
        .append_column("language", aligned(language, "language")) \
        .append_column("games", aligned(games, "games"))
