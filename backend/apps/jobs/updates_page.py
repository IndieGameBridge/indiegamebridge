"""The admin's Updates page, and the line every admin page shows about updates: what the
newest update check found, by priority, as updates.py describes them."""

import subprocess
import sys
from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.conf import settings
from django.db import DatabaseError
from django.urls import reverse
from django.utils import timezone

from apps.jobs.graphs import _ago_text
from apps.jobs.models import DismissedAdvisory, JobRun, UpdateCheck
from apps.jobs.updates import IMPORTANT, NPM, OPTIONAL, PLAN, PYPI, severity_rank, version_key
from core.utils.admin_charts import moment_text

JOB = "check_updates"

# A newest check older than this means the daily one stopped running.
STALE_AFTER = timedelta(days=2)

# "Check now" starts the job and the page reloads until it's done, for this long at most: a
# run takes seconds, or about half a minute when OSV is slow to answer.
WAIT_FOR_CHECK = timedelta(minutes=2)
RELOAD_SECONDS = 5

# A run of the job that started this recently and hasn't ended is still going.
RUNNING_FOR = timedelta(minutes=10)


def check_running(now=None):
    """Whether a run of the check is going: one started within RUNNING_FOR that hasn't ended."""
    now = now or timezone.now()
    return JobRun.objects.filter(job=JOB, status=JobRun.Status.RUNNING, started_at__gt=now - RUNNING_FOR).exists()


def start_check():
    """Starts the check as cron would, in a process of its own, so a slow source can't hold a
    web worker past its timeout; its run is recorded like cron's."""
    subprocess.Popen(
        [sys.executable, str(settings.BASE_DIR / "manage.py"), JOB],
        cwd=settings.BASE_DIR,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def started_param(moment) -> str:
    """A moment as the ?started= that "Check now" adds to the page's address: Unix time in whole
    milliseconds, rounded down, so it's never later than the moment itself, and a check saved
    after it never looks older."""
    return str(int(moment.timestamp() * 1000))


def started_from(raw):
    """The ?started= of the page's address as a datetime; None for anything else."""
    try:
        return datetime.fromtimestamp(int(raw) / 1000, tz=dt_timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None

# The notice names this many of the important updates, then counts the rest.
NAMED = 3

# Each section's priority, title and intro, and whether its packages' advisories are folded
# into a line each: the important ones are all shown.
SECTIONS = (
    (IMPORTANT, "Important", "Security fixes for packages the site runs, a newer Django release once its line gets "
                             "security fixes only, and support that ends within 60 days.", False),
    (PLAN, "To plan", "Advisories with no fix yet or in packages only the frontend's build uses, and support "
                      "that ends within 6 months.", True),
    (OPTIONAL, "Optional", "Newer versions of the packages the requirements pin or package.json lists, with no "
                           "advisory.", True),
)


def _newest_check():
    return UpdateCheck.objects.order_by("-checked_at").first()


def _failed_since(check):
    """The newest run of the check, when it failed after the newest check it saved."""
    run = JobRun.objects.filter(job=JOB).order_by("-started_at").first()
    if run is None or run.status != JobRun.Status.FAILED:
        return None
    return run if check is None or run.started_at > check.checked_at else None


def _dismissed():
    return {mark.key: mark for mark in DismissedAdvisory.objects.all()}


def _where(finding):
    if finding.get("ecosystem") == PYPI:
        return "Server"
    if finding.get("ecosystem") == NPM:
        return "Frontend build" if finding.get("build_only") else "Frontend"
    return ""


def _name(finding):
    return finding.get("package") or finding.get("product") or ""


def notice(now=None):
    """The line about updates every admin page shows, with the Updates page's address: what's
    important, or that the check is days old, has failed or hasn't run. None while all is
    well, and when it can't be read: it mustn't break the pages it's on."""
    now = now or timezone.now()
    try:
        check = _newest_check()
        failed = _failed_since(check)
        dismissed = _dismissed() if check else {}
    except DatabaseError:
        return None
    parts = []
    if check is None:
        parts.append("The update check hasn't run yet.")
    elif now - check.checked_at > STALE_AFTER:
        parts.append(f"The update check last ran {_ago_text(now - check.checked_at)}.")
    if failed is not None:
        subject = "Its" if parts else "The update check's"
        parts.append(f"{subject} newest run failed, {_ago_text(now - failed.started_at)}.")
    if check is not None:
        important = [f for f in check.findings if f["priority"] == IMPORTANT and f["key"] not in dismissed]
        names = list(dict.fromkeys(_name(finding) for finding in important))
        if names:
            shown = ", ".join(names[:NAMED]) + (f" and {len(names) - NAMED} more" if len(names) > NAMED else "")
            parts.append(f"Important updates: {shown}.")
    if not parts:
        return None
    return {"text": " ".join(parts), "url": reverse("admin:jobs_updatecheck_changelist")}


def _since(findings):
    first = min((finding.get("first_seen") or "" for finding in findings), default="")
    return _date_text(datetime.fromisoformat(first).date()) if first else ""


def _date_text(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def _ends_text(ends, today):
    if not ends:
        return "No date announced"
    day = date.fromisoformat(ends)
    days = (day - today).days
    if days < 0:
        return f"Ended {_date_text(day)}"
    return f"{_date_text(day)}, in {days:,} day{'' if days == 1 else 's'}"


def _newest_text(finding):
    """A support finding's newest release in its line, or who patches the one in use instead."""
    if finding.get("patched_by"):
        return f"Patched by {finding['patched_by']}"
    return finding.get("newest") or ""


def _package_rows(findings):
    """A section's advisories and newer releases of security-only lines, one row per package
    with them, the gravest first: the package whose advisory is gravest first, then by name."""
    by_package = {}
    for finding in findings:
        by_package.setdefault((finding["ecosystem"], finding["package"], finding["installed"]), []).append(finding)
    rows = []
    for (_, package, installed), advisories in by_package.items():
        advisories.sort(key=lambda advisory: (severity_rank(advisory), advisory["advisory"]))
        fixes = [advisory["fixed_in"] for advisory in advisories if advisory["fixed_in"]]
        rows.append({
            "package": package,
            "installed": installed,
            "where": _where(advisories[0]),
            "update_to": max(fixes, key=version_key) if fixes else "",
            "since": _since(advisories),
            "gravest": advisories[0]["severity"].capitalize(),
            "advisories": [{**advisory, "severity_text": advisory["severity"].capitalize()} for advisory in advisories],
        })
    rows.sort(key=lambda row: (severity_rank(row["advisories"][0]), row["package"].casefold()))
    return rows


def updates_page(now=None, started=None):
    """The Updates page's context. started: when "Check now" started a check, which the page
    waits for, reloading, while it hasn't saved a check or failed."""
    now = now or timezone.now()
    today = now.date()
    check = _newest_check()
    failed = _failed_since(check)
    ended = started is not None and (
        (check is not None and check.checked_at >= started) or (failed is not None and failed.started_at >= started)
    )
    waiting = started is not None and not ended and timedelta(0) <= now - started
    context = {
        "check": check,
        "failed_run": failed,
        "failed_ago": _ago_text(now - failed.started_at) if failed else "",
        "job_runs_url": f"{reverse('admin:jobs_jobrun_changelist')}?job={JOB}",
        "waiting": waiting and now - started < WAIT_FOR_CHECK,
        "waited_too_long": waiting and now - started >= WAIT_FOR_CHECK,
        "reload_seconds": RELOAD_SECONDS,
    }
    if check is None:
        return context
    dismissed = _dismissed()
    open_findings = [finding for finding in check.findings if finding["key"] not in dismissed]
    sections = []
    for priority, title, intro, folded in SECTIONS:
        findings = [finding for finding in open_findings if finding["priority"] == priority]
        section = {
            "title": title,
            "intro": intro,
            "folded": folded,
            "packages": _package_rows([f for f in findings if f["kind"] in ("advisory", "release")]),
            "support": [
                {**f, "ends_text": _ends_text(f["ends"], today), "newest_text": _newest_text(f), "since": _since([f])}
                for f in findings if f["kind"] == "support"
            ],
            "newer": [{**f, "where": _where(f), "since": _since([f])} for f in findings if f["kind"] == "newer"],
        }
        section["count"] = len(section["packages"]) + len(section["support"]) + len(section["newer"])
        sections.append(section)
    context.update({
        "checked_text": moment_text(check.checked_at),
        "checked_ago": _ago_text(now - check.checked_at),
        "stale": now - check.checked_at > STALE_AFTER,
        "sections": sections,
        "dismissed": [
            {**finding, "mark": dismissed[finding["key"]], "marked_text": _date_text(dismissed[finding["key"]].marked_at.date())}
            for finding in check.findings if finding["key"] in dismissed
        ],
        "support_dates": [
            {**f, "ends_text": _ends_text(f["ends"], today), "newest_text": _newest_text(f)}
            for f in check.findings if f["kind"] == "support"
        ],
    })
    return context
