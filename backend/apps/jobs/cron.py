"""The scheduled jobs the admin's Job runs pages know: the management commands cron
runs, how often the crontab runs each, and what each one's runs count.
fetch_twitch_streams has records and pages of its own, FetchRun.

Keep `every` in step with the crontab: a job whose latest run is a quarter of its
interval late shows as overdue. Keep the counts in step with the commands' count()
calls: a count missing here is still recorded, but not drawn.
"""

from datetime import timedelta
from typing import NamedTuple


class Job(NamedTuple):
    name: str
    # How often the crontab runs it; None for a recorded job JOBS doesn't list.
    every: timedelta | None
    # (key, label) of each count its runs report, in the order the page shows them.
    counts: tuple = ()


JOBS = (
    Job("categorize_games", timedelta(hours=1), (
        ("games", "Categorized as games"),
        ("non_games", "Categorized as not games"),
        ("unknown", "Left new, unknown to Helix"),
    )),
    Job("approve_streams", timedelta(hours=1), (
        ("approved", "Streams approved"),
        ("deleted", "Streams deleted, no game played"),
    )),
    Job("enrich_igdb_games", timedelta(hours=1), (
        ("enriched", "Games enriched from IGDB"),
        ("not_found", "Games IGDB has no record of"),
        ("streams_updated", "Streams given new genres"),
        ("facts_read", "Games whose facts were read again"),
        ("facts_missing", "Games IGDB no longer has"),
    )),
    # A few minutes past 03:00, 11:00 and 19:00 UTC, right after the Twitch fetch it pairs with. Its calls and the
    # store's have a page of their own, Steam calls.
    Job("read_steam_players", timedelta(hours=8), (
        ("calls", "Steam calls"),
        ("read", "Games read"),
        ("games", "Games with a Steam app"),
        ("no_count", "Apps Steam keeps no count for"),
        ("errors", "Calls failed"),
        ("rate_limited", "Calls turned away"),
        ("not_read", "Apps left unread"),
    )),
    Job("read_steam_store", timedelta(days=1), (
        ("calls", "Steam store calls"),
        ("read", "Games read"),
        ("due", "Games due"),
        ("games", "Games with a Steam app"),
        ("not_on_store", "Apps with no US store page"),
        ("errors", "Calls failed"),
        ("rate_limited", "Calls turned away"),
        ("not_read", "Apps left unread"),
    )),
    Job("rebuild_search_stats", timedelta(hours=6), (
        ("rows", "Search rows"),
        ("written", "Search rows new or changed"),
        ("deleted", "Search rows deleted, no stream left"),
    )),
    Job("rebuild_game_stats", timedelta(hours=6), (
        ("rows", "Game, language and size rows"),
    )),
    # Run by rebuild_game_stats when it's done, from the hours it rebuilt.
    Job("rebuild_under_streamed_games", timedelta(hours=6), (
        ("games", "Under-streamed games"),
        ("rows", "Game, language and window rows"),
    )),
    # 2 hours after rebuild_game_stats, whose hours it reads.
    Job("rebuild_game_pages", timedelta(hours=6), (
        ("pages", "Game pages"),
        ("created", "Game pages made"),
        ("written", "Game pages changed"),
    )),
    # Daily, before update_cached_pages rebuilds the Genre Trends page.
    Job("rebuild_genre_stats", timedelta(days=1), (
        ("rows", "Genre and language rows"),
    )),
    # Every page: a run takes seconds, and it takes an opted-out streamer off Home within the hour.
    Job("update_cached_pages", timedelta(hours=1), (
        ("pages", "Pages rebuilt"),
    )),
    # Right after rebuild_search_stats, whose table it reads.
    Job("refresh_distribution", timedelta(hours=6)),
    Job("delete_expired_personal_data", timedelta(days=1), (
        ("sign_ins", "Sign-in records deleted"),
        ("contact_messages", "Contact messages deleted"),
        ("exports", "Export records deleted"),
        ("searches", "Streamer search records deleted"),
        ("game_searches", "Game search records deleted"),
        ("streamer_lookups", "Streamer lookup records deleted"),
        ("mcp_tool_calls", "MCP tool call records deleted"),
        ("mcp_connections", "Ended AI app connections deleted"),
    )),
    # Daily: the month files on the 1st, their game history and streamer months, the deletes,
    # and the opt-out cleanup on Mondays. remove_opted_out_from_archive runs that cleanup by
    # hand only.
    Job("archive_streams", timedelta(days=1), (
        ("months", "Months archived"),
        ("streams", "Streams archived"),
        ("history_months", "Months of game history counted"),
        ("streamer_months", "Months of streamer months counted"),
        ("deleted", "Streams deleted from Postgres"),
        ("rewritten", "Files rewritten for opt-outs"),
        ("removed", "Streams removed for opt-outs"),
    )),
    # Daily; its findings are on the Updates page, and the "Check now" button there runs it too.
    Job("check_updates", timedelta(days=1), (
        ("important", "Important updates"),
        ("plan", "Updates to plan"),
        ("optional", "Optional updates"),
        ("advisories", "Advisories found"),
        ("dismissed", "Advisories marked as not applying"),
        ("python_packages", "Python packages checked"),
        ("frontend_packages", "Frontend packages checked"),
        ("problems", "Lookups failed"),
    )),
)

JOBS_BY_NAME = {job.name: job for job in JOBS}


def every_text(every):
    """How often a job runs: "Every 20 min", "Hourly", "Daily", "Weekly", "Monthly"."""
    if every is None:
        return "No schedule"
    if every < timedelta(hours=1):
        return f"Every {round(every.total_seconds() / 60)} min"
    for interval, text in (
        (timedelta(hours=1), "Hourly"), (timedelta(days=1), "Daily"), (timedelta(weeks=1), "Weekly"),
    ):
        if every == interval:
            return text
    if every >= timedelta(days=28):
        return "Monthly"
    if every < timedelta(days=1):
        return f"Every {every.total_seconds() / 3600:g} h"
    return f"Every {every.days} days"
