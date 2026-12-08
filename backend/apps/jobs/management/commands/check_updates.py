from django.utils import timezone

from apps.jobs.models import DismissedAdvisory, UpdateCheck
from apps.jobs.recording import RecordedCommand
from apps.jobs.updates import IMPORTANT, OPTIONAL, PLAN, UpdateSources, gather_and_check

# The checks kept: the newest is the one the page shows; the others hold when each finding
# was first found.
KEEP_CHECKS = 30


def save_check(findings, problems, python_packages, frontend_packages, now):
    """Saves a check, each finding with the time it was first found: the earlier check's
    time, when that one found it too. Keeps the newest KEEP_CHECKS."""
    previous = UpdateCheck.objects.order_by("-checked_at").first()
    first_seen = {finding["key"]: finding.get("first_seen") for finding in previous.findings} if previous else {}
    for finding in findings:
        finding["first_seen"] = first_seen.get(finding["key"]) or now.isoformat()
    check = UpdateCheck.objects.create(
        checked_at=now, findings=findings, problems=problems,
        python_packages=python_packages, frontend_packages=frontend_packages,
    )
    old = UpdateCheck.objects.order_by("-checked_at").values_list("pk", flat=True)[KEEP_CHECKS:]
    UpdateCheck.objects.filter(pk__in=list(old)).delete()
    return check


class Command(RecordedCommand):
    help = (
        "Checks the installed Python packages and the frontend's npm packages for security advisories and "
        "newer versions, and when the Python, Django, PostgreSQL, Next.js and Ubuntu releases in use lose "
        "security support. Sends package names and versions only, to OSV, PyPI, npm and endoflife.date. "
        "Meant for cron, daily; the admin's Updates page shows what it found, and every admin page says "
        "when something is important."
    )

    def handle(self, *args, **options):
        now = timezone.now()
        with UpdateSources() as sources:
            findings, problems, python_packages, frontend_packages = gather_and_check(sources, now.date())
        check = save_check(findings, problems, python_packages, frontend_packages, now)

        dismissed = set(DismissedAdvisory.objects.values_list("key", flat=True))
        open_findings = [finding for finding in check.findings if finding["key"] not in dismissed]
        self.count(
            important=sum(finding["priority"] == IMPORTANT for finding in open_findings),
            plan=sum(finding["priority"] == PLAN for finding in open_findings),
            optional=sum(finding["priority"] == OPTIONAL for finding in open_findings),
            advisories=sum(finding["kind"] == "advisory" for finding in check.findings),
            dismissed=sum(finding["key"] in dismissed for finding in check.findings),
            python_packages=python_packages,
            frontend_packages=frontend_packages,
            problems=len(problems),
        )

        self.stdout.write(f"Checked {python_packages} Python packages and {frontend_packages} frontend packages.")
        for finding in open_findings:
            if finding["priority"] in (IMPORTANT, PLAN):
                self.stdout.write(f"{finding['priority'].capitalize()}: {_line(finding)}")
        newer = sum(finding["priority"] == OPTIONAL for finding in open_findings)
        if newer:
            self.stdout.write(f"Optional: {newer} newer version{'' if newer == 1 else 's'}.")
        for problem in problems:
            self.stdout.write(f"Failed: {problem}")


def _line(finding):
    if finding["kind"] == "advisory":
        fix = f", fixed in {finding['fixed_in']}" if finding["fixed_in"] else ", no fix yet"
        severity = f", {finding['severity'].lower()}" if finding["severity"] else ""
        return f"{finding['package']} {finding['installed']}: {finding['advisory']}{severity}{fix}."
    if finding["kind"] == "release":
        return (
            f"{finding['package']} {finding['installed']}: {finding['fixed_in']} is out, and {finding['package']} "
            f"{finding['cycle']} gets security and data-loss fixes only."
        )
    if finding["kind"] == "support":
        return f"{finding['product']} {finding['cycle']}'s security support ends {finding['ends'] or 'on no date yet'}."
    return f"{finding['package']} {finding['installed']}, newest {finding['newest']}."
