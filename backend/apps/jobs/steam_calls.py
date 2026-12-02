"""The admin's Job runs > Steam calls page: the calls the Steam jobs make, against their daily
budget and Valve's limit, in the last 24 hours and day by day, and how each run went.

A run saves its counts as it goes, so the numbers include a run still going.
"""

from datetime import datetime, time, timedelta, timezone as dt_timezone
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone

from apps.fetch.steam import DAILY_CALL_BUDGET, PLAYERS_JOB, STEAM_JOBS, STORE_JOB, VALVE_DAILY_LIMIT, calls_since
from apps.jobs.graphs import NEVER_FINISHED_AFTER, _ago_text, _range_text, _window
from apps.jobs.models import JobRun
from core.utils.admin_charts import (
    COLUMN_DAY_WIDTH,
    Cell,
    Figure,
    HoverSource,
    LegendItem,
    Plot,
    Tile,
    TimeAxis,
    count_text,
    day_text,
    duration_text,
    moment_text,
)

# From this share of the budget, the last 24 hours' tile is marked: time to read quiet games
# less often, before the budget stops readings.
NEAR_BUDGET = 0.75

# The values of a day's tooltip row, in this order.
PLAYERS_CALLS, STORE_CALLS, ALL_CALLS, FAILED, TURNED_AWAY = range(5)

# Each job's name on the page.
JOB_NAMES = {PLAYERS_JOB: "Players", STORE_JOB: "Store pages"}


def _count(run, key):
    return int(run.counts.get(key, 0))


def _how_it_went(run, now):
    if run.duration_seconds is None:
        return "Running now" if now - run.started_at < NEVER_FINISHED_AFTER else "Never finished"
    return "Failed" if run.status == JobRun.Status.FAILED else "Succeeded"


def steam_calls(days, now=None):
    """The Steam calls page's context, for the last `days` days."""
    now = now or timezone.now()
    runs = JobRun.objects.filter(job__in=STEAM_JOBS)
    first_started = runs.order_by("started_at").values_list("started_at", flat=True).first()
    context = {
        "breadcrumb": "Steam calls",
        "page_links": [
            {"label": f"{job} runs", "href": f"{reverse('admin:jobs_jobrun_graphs')}?" + urlencode({"job": job, "days": days})}
            for job in STEAM_JOBS
        ],
    }
    if first_started is None:
        return {**context, "empty_text": "No Steam job has run yet."}

    first_day, today, tracked_from = _window(days, first_started, now)
    axis = TimeAxis(first_day, today, COLUMN_DAY_WIDTH, now, stretch=False)
    window_runs = list(runs.filter(started_at__gte=axis.start).defer("output").order_by("started_at"))
    by_day = {day: [] for day in axis.days}
    for run in window_runs:
        by_day[run.started_at.astimezone(dt_timezone.utc).date()].append(run)

    change_url = reverse("admin:jobs_jobrun_change", args=[0])
    days_source = _days_source(axis, by_day, today)
    return {
        **context,
        "range_text": _range_text(first_day, today, tracked_from, "Steam job runs"),
        "tiles": _tiles(window_runs, runs, now, change_url),
        "figures": [_calls_figure(axis, by_day, today, days_source), _runs_figure(window_runs, now, change_url)],
        "hover_sources": [days_source],
    }


def _tiles(window_runs, runs, now, change_url):
    last_day = calls_since(now - timedelta(hours=24))
    midnight = datetime.combine(now.astimezone(dt_timezone.utc).date(), time(), tzinfo=dt_timezone.utc)
    near = last_day >= DAILY_CALL_BUDGET * NEAR_BUDGET
    tiles = [
        Tile(
            "Calls in the last 24 hours",
            count_text(last_day),
            f"{last_day / DAILY_CALL_BUDGET:.0%} of the budget of {DAILY_CALL_BUDGET:,}; Valve allows"
            f" {VALVE_DAILY_LIMIT:,} a day" + (". Near the budget: read quiet games less often" if near else ""),
            "",
            "warning" if near else "",
        ),
        Tile("Calls today", count_text(calls_since(midnight)), "Since 00:00 UTC"),
    ]
    for job in STEAM_JOBS:
        latest = runs.filter(job=job).defer("output").order_by("-started_at").first()
        if latest is None:
            tiles.append(Tile(f"Latest {JOB_NAMES[job].lower()} run", "None yet"))
            continue
        went = _how_it_went(latest, now)
        note = f"{went}: {_count(latest, 'read'):,} of {_count(latest, 'games'):,} games read"
        if job == STORE_JOB:
            note = f"{went}: {_count(latest, 'read'):,} games read, of {_count(latest, 'due'):,} due"
        if _count(latest, "not_read"):
            note += f", {_count(latest, 'not_read'):,} apps left unread"
        tiles.append(Tile(
            f"Latest {JOB_NAMES[job].lower()} run",
            _ago_text(now - latest.started_at),
            note,
            change_url.replace("/0/", f"/{latest.pk}/"),
            "critical" if went in ("Failed", "Never finished") else "",
        ))
    turned_away = sum(_count(run, "rate_limited") for run in window_runs)
    tiles.append(Tile(
        "Calls turned away", count_text(turned_away), "Steam answered: too many calls", "", "warning" if turned_away else "",
    ))
    tiles.append(Tile("Failed calls", count_text(sum(_count(run, "errors") for run in window_runs))))
    return tiles


def _day_numbers(of_day):
    players = sum(_count(run, "calls") for run in of_day if run.job == PLAYERS_JOB)
    store = sum(_count(run, "calls") for run in of_day if run.job == STORE_JOB)
    return players, store


def _days_source(axis, by_day, today):
    source = HoverSource("days")
    changelist_url = reverse("admin:jobs_jobrun_changelist")
    for day, of_day in by_day.items():
        players, store = _day_numbers(of_day)
        failed = sum(_count(run, "errors") for run in of_day)
        turned_away = sum(_count(run, "rate_limited") for run in of_day)
        source.add(
            axis.day_x(day),
            day_text(day) + (", so far" if day == today else ""),
            [
                count_text(players),
                count_text(store),
                count_text(players + store),
                count_text(failed) if failed else None,
                count_text(turned_away) if turned_away else None,
            ],
            f"{changelist_url}?" + urlencode({
                "job__in": ",".join(STEAM_JOBS),
                "started_at__year": day.year, "started_at__month": day.month, "started_at__day": day.day,
            }),
        )
    return source


def _calls_figure(axis, by_day, today, days_source):
    totals = {day: _day_numbers(of_day) for day, of_day in by_day.items()}
    plot = Plot(
        axis,
        label=f"Steam calls each day, against the budget of {DAILY_CALL_BUDGET:,} and Valve's limit of"
            f" {VALVE_DAILY_LIMIT:,} a day",
        height=238,
        max_value=max(VALVE_DAILY_LIMIT, *(sum(numbers) for numbers in totals.values())) * 1.05,
    )
    plot.add_reference(DAILY_CALL_BUDGET, f"Budget, {DAILY_CALL_BUDGET // 1000}K")
    plot.add_reference(VALVE_DAILY_LIMIT, f"Valve's limit, {VALVE_DAILY_LIMIT // 1000}K")
    plot.add_columns([(axis.day_x(day), list(totals[day])) for day in axis.days], ["series-1", "series-2"])
    plot.hover_on(days_source, [
        {"field": PLAYERS_CALLS, "label": "players", "color": "series-1"},
        {"field": STORE_CALLS, "label": "store pages", "color": "series-2"},
        {"field": ALL_CALLS, "label": "all", "color": None},
        {"field": FAILED, "label": "failed", "color": None},
        {"field": TURNED_AWAY, "label": "turned away", "color": None},
    ], crosshair=False)

    rows = []
    # The newest day first, as the plot reads.
    for day, of_day in reversed(by_day.items()):
        players, store = totals[day]
        rows.append([
            day_text(day) + (", so far" if day == today else ""),
            count_text(players),
            count_text(store),
            count_text(players + store),
            count_text(sum(_count(run, "read") for run in of_day if run.job == PLAYERS_JOB)),
            count_text(sum(_count(run, "read") for run in of_day if run.job == STORE_JOB)),
            count_text(sum(_count(run, "errors") for run in of_day)),
            count_text(sum(_count(run, "rate_limited") for run in of_day)),
        ])
    return Figure(
        key="calls",
        title="Steam calls each day",
        subtitle="The calls the Steam jobs made each day, UTC, by the day their run started: the players readings"
            " three times a day, and the store pages, about one a game a week. The jobs stop once the last 24"
            " hours' calls reach the budget, well below the 100,000 a day Valve's terms allow. Weekends are"
            " shaded.",
        plots=[plot],
        legend=[
            LegendItem("Players readings", "series-1", "rect"),
            LegendItem("Store pages", "series-2", "rect"),
        ],
        table_headers=[
            "Day", "Players calls", "Store calls", "All calls", "Games read", "Store pages read", "Failed",
            "Turned away",
        ],
        table_rows=rows,
    )


def _runs_figure(window_runs, now, change_url):
    rows = []
    # The newest first.
    for run in reversed(window_runs):
        went = _how_it_went(run, now)
        rows.append([
            Cell(moment_text(run.started_at), change_url.replace("/0/", f"/{run.pk}/"), number=False),
            Cell(JOB_NAMES.get(run.job, run.job), number=False),
            count_text(_count(run, "calls")),
            count_text(_count(run, "read")),
            count_text(_count(run, "not_read")),
            count_text(_count(run, "errors")),
            count_text(_count(run, "rate_limited")),
            duration_text(run.duration_seconds) if run.duration_seconds is not None else "-",
            Cell(went, marker="critical" if went in ("Failed", "Never finished") else "", number=False),
        ])
    return Figure(
        key="runs",
        title="Runs",
        subtitle="Each run of the Steam jobs in the time range, the newest first: its calls, the games it read,"
            " the apps it left unread when it stopped early, and the calls that failed or Steam turned away.",
        plots=[],
        table_headers=[
            Cell("Started", number=False), Cell("Reading", number=False), "Calls", "Games read", "Left unread",
            "Failed", "Turned away", "Run time", Cell("How it went", number=False),
        ],
        table_rows=rows,
    )
